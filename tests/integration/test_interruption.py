"""Aceite interrompido: queda da API ou do banco, cancelamento e confirmações próximas do limite.

Uma tentativa sem resultado não é uma senha errada. O convite continua valendo ou está encerrado, e a
consulta, a lista e o aceite dizem a mesma coisa.
"""

import asyncio
import re
import unittest
from contextlib import asynccontextmanager
from unittest.mock import patch
from urllib.parse import urlsplit

import httpx
import psycopg
from access_support import ANA, DAVI, GABI, HUGO, B, identity
from app_support import BASE, app
from invitation_support import PASSWORD, WRONG, InvitationTestCase
from sqlalchemy import text
from support import ProcessTestCase, eventually

from app.access import invitations, passwords
from app.access.accounts import TooManyAttempts
from app.access.invitations import State
from app.access.permissions import Role
from app.config import AdminDatabase
from app.database.errors import DatabaseUnavailable

EMAIL = "davi@demo.example"
IARA = "iara@demo.example"


class InterruptionTestCase(InvitationTestCase):
    async def almost_closed(self, wrong: int = 4):
        """Um convite com quatro senhas erradas: a próxima é a última."""
        issued = await self.issue(EMAIL)
        with self.assertLogs("app.access", "WARNING"):
            for _ in range(wrong):
                self.forget_the_wait()
                self.assertEqual(await self.accept(issued, WRONG, None), State.REFUSED)
        self.forget_the_wait()
        return issued

    async def shown(self, issued) -> tuple[str, list[str]]:
        """O que a página e a lista de quem convidou dizem ao mesmo tempo."""
        seen = await invitations.preview(self.database, issued.token)
        listed = await invitations.list_pending(self.database, identity(ANA))
        return seen.state.value, [row.state for row in listed]

    async def blocked_connection(self) -> int:
        """A conclusão do aceite, parada em uma linha que o teste bloqueou."""
        blocked = "SELECT pid FROM pg_stat_activity WHERE datname = %s AND wait_event_type = 'Lock'"
        await eventually(lambda: self.query(blocked, self.name))
        return self.value(blocked, self.name)

    def denied(self, issued) -> int:
        return [outcome for _, outcome, _ in self.events(issued.id)].count("denied")

    async def assert_still_works(self, issued) -> None:
        self.assertEqual(await self.shown(issued), ("pending", ["pending"]))
        self.assertEqual(self.status(issued), "pending")
        self.assertEqual(self.denied(issued), 4)  # a interrupção não vira uma recusa na trilha
        self.forget_the_wait()
        self.assertEqual(await self.accept(issued, PASSWORD, None), State.ACCEPTED)
        self.assertEqual(self.link(DAVI)[:2], ("seller", True))


class LastAttemptTests(InterruptionTestCase):
    async def test_interrupted_after_the_reservation(self):
        issued = await self.almost_closed()
        with (
            patch.object(passwords, "verify_password", side_effect=RuntimeError("queda simulada")),
            self.assertRaisesRegex(RuntimeError, "queda simulada"),
        ):
            await self.accept(issued, PASSWORD, None)
        await self.assert_still_works(issued)

    async def test_request_cancelled_during_the_calculation(self):
        issued, started = await self.almost_closed(), asyncio.Event()

        async def never_ends(stored, password):
            started.set()
            await asyncio.Event().wait()

        with patch.object(passwords, "verify_password", never_ends):
            running = asyncio.create_task(self.accept(issued, PASSWORD, None))
            await started.wait()
            running.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await running
        self.assertEqual(passwords._in_use, 0)  # a vez foi devolvida
        await self.assert_still_works(issued)

    async def test_database_lost_before_the_conclusion(self):
        """A conexão cai com a conclusão já em andamento: nada dela pode ficar gravado."""
        issued = await self.almost_closed()
        with psycopg.connect(**self.settings(AdminDatabase).connection("conferencia")) as holding:
            holding.execute("SELECT FROM users WHERE id = %s FOR UPDATE", [ANA])
            running = asyncio.create_task(self.accept(issued, PASSWORD, None))
            self.query("SELECT pg_terminate_backend(%s)", await self.blocked_connection())
            with self.assertRaises(DatabaseUnavailable):
                await running
        await self.assert_still_works(issued)

    async def test_connection_lost_right_after_the_conclusion(self):
        """O aceite foi gravado e a resposta se perdeu: repetir não muda nada e informa que já foi usado."""
        issued, real = await self.almost_closed(), self.database.transaction
        calls = 0

        @asynccontextmanager
        async def lose_the_answer():
            nonlocal calls
            async with real() as session:
                yield session
            calls += 1
            if calls == 3:  # consulta, reserva e, por fim, a conclusão, já confirmada
                raise DatabaseUnavailable()

        with patch.object(self.database, "transaction", lose_the_answer), self.assertRaises(DatabaseUnavailable):
            await self.accept(issued, PASSWORD, None)
        self.assertEqual(await self.shown(issued), ("used", []))
        self.assertEqual(await self.accept(issued, PASSWORD, None), State.USED)
        self.assertEqual([e[:2] for e in self.events(issued.id)].count(("invitation.accepted", "succeeded")), 1)

    async def test_only_five_wrong_answers_whatever_is_interrupted(self):
        """Interromper não dá palpites a mais: só cinco recusas chegam a quem tenta."""
        issued, answers = await self.issue(EMAIL), []
        with self.assertLogs("app.access", "WARNING"):
            for _ in range(5):
                self.forget_the_wait()
                with (
                    patch.object(passwords, "verify_password", side_effect=RuntimeError("queda simulada")),
                    self.assertRaises(RuntimeError),
                ):
                    await self.accept(issued, WRONG, None)
                self.forget_the_wait()
                answers.append(await self.accept(issued, WRONG, None))
        self.assertEqual(answers, [State.REFUSED] * 4 + [State.CANCELLED])
        self.assertEqual((self.status(issued), self.denied(issued)), ("locked", 5))
        self.assertEqual(await self.shown(issued), ("cancelled", []))

    async def test_interruptions_are_slowed_down_too(self):
        issued = await self.issue(EMAIL)
        waits = []
        for _ in range(9):
            self.forget_the_wait()
            with (
                patch.object(passwords, "verify_password", side_effect=RuntimeError("queda simulada")),
                self.assertRaises(RuntimeError),
            ):
                await self.accept(issued, WRONG, None)
            with self.subTest(waits=waits):
                waits.append(
                    self.value(
                        "SELECT coalesce(round(extract(epoch FROM blocked_until - last_attempt_at)), 0)::int "
                        "FROM password_attempts"
                    )
                )
        self.assertEqual(waits, [0, 0, 15, 30, 60, 120, 240, 480, 900])
        with self.assertRaises(TooManyAttempts):
            await self.accept(issued, PASSWORD, None)
        self.assertEqual(await self.shown(issued), ("pending", ["pending"]))


class NearTheLimitTests(InterruptionTestCase):
    async def test_last_valid_attempt_is_not_overtaken(self):
        """Mesmo com a contagem por e-mail já esquecida, quem chega depois não encerra o convite."""
        issued = await self.almost_closed()
        self.query("DELETE FROM password_attempts")  # como depois de 24 horas
        real, checking, others_done = passwords.verify_password, asyncio.Event(), asyncio.Event()

        async def slow_when_right(stored, password):
            if password == PASSWORD:
                checking.set()
                await others_done.wait()
            return await real(stored, password)

        with patch.object(passwords, "verify_password", slow_when_right):
            valid = asyncio.create_task(self.accept(issued, PASSWORD, None))
            await checking.wait()
            others = await asyncio.gather(*(self.accept(issued, WRONG, None) for _ in range(6)), return_exceptions=True)
            others_done.set()
            self.assertEqual(await valid, State.ACCEPTED)
        self.assertEqual({type(other) for other in others}, {TooManyAttempts}, others)
        self.assertEqual((self.status(issued), self.denied(issued)), ("accepted", 4))

    async def test_simultaneous_wrong_answers_close_it_once(self):
        issued = await self.almost_closed(3)
        real, barrier = passwords.verify_password, asyncio.Barrier(3)

        async def together(stored, password):
            answer = await real(stored, password)
            await barrier.wait()
            return answer

        async def confirm():
            self.forget_the_wait()
            return await self.accept(issued, WRONG, None)

        with patch.object(passwords, "verify_password", together), self.assertLogs("app.access", "WARNING"):
            tasks = [asyncio.create_task(confirm())]
            for number in (1, 2):  # a seguinte só começa com a anterior já conferindo a senha
                await eventually(lambda number=number: barrier.n_waiting == number)
                tasks.append(asyncio.create_task(confirm()))
            async with asyncio.timeout(20):
                results = await asyncio.gather(*tasks)
        # Três ao mesmo tempo com três recusas anteriores: a quarta, a quinta, e uma que já não conta.
        self.assertEqual(sorted(results), [State.CANCELLED, State.CANCELLED, State.REFUSED])
        self.assertEqual((self.status(issued), self.denied(issued)), ("locked", 5))
        self.assertEqual([e[0] for e in self.events(issued.id)].count("invitation.cancelled"), 1)

    async def test_calculation_holds_nothing_in_the_database(self):
        issued = await self.issue(EMAIL)
        real, seen = passwords.verify_password, []

        async def look(stored, password):
            open_transactions = (
                "SELECT count(*) FROM pg_stat_activity WHERE datname = %s AND usename = 'bling_ai_api' "
                "AND xact_start IS NOT NULL"
            )
            seen.append((self.value(open_transactions, self.name), self.database.engine.pool.checkedout()))
            # Outra operação altera o convite sem esperar.
            self.query("SET lock_timeout = '1s'; UPDATE invitations SET expires_at = expires_at")
            return await real(stored, password)

        with patch.object(passwords, "verify_password", look):
            self.assertEqual(await self.accept(issued, PASSWORD, None), State.ACCEPTED)
        self.assertEqual(seen, [(0, 0)])

    async def test_a_pending_invitation_always_has_an_attempt_left(self):
        """O banco recusa a combinação que deixava o convite preso."""
        issued = await self.issue(EMAIL)
        with self.assertRaisesRegex(psycopg.errors.CheckViolation, "ck_invitations_pending_has_attempts"):
            self.query("UPDATE invitations SET failed_attempts = 5 WHERE id = %s", issued.id)


class ListTests(InterruptionTestCase):
    async def test_list_says_what_the_link_says(self):
        issued = await self.issue(IARA, actor=HUGO)
        self.assertEqual(await self.shown(issued), ("pending", ["pending"]))
        for change, undo in (
            ("UPDATE company_memberships SET role = 'seller' WHERE user_id = %s", "SET role = 'admin'"),
            ("UPDATE company_memberships SET deactivated_at = now() WHERE user_id = %s", "SET deactivated_at = NULL"),
        ):
            self.query(change, HUGO)
            with self.subTest(change=change):
                self.assertEqual(await self.shown(issued), ("withdrawn", ["withdrawn"]))
            self.query(f"UPDATE company_memberships {undo} WHERE user_id = %s", HUGO)  # noqa: S608
        self.query("UPDATE units SET deactivated_at = now() WHERE name = 'Norte'")
        self.assertEqual(await self.shown(issued), ("withdrawn", ["withdrawn"]))
        self.query("UPDATE units SET deactivated_at = NULL")
        self.expire(issued)
        self.assertEqual(await self.shown(issued), ("expired", ["expired"]))

    async def test_list_warns_when_the_person_already_joined(self):
        """Só para quem administra. A página não diz: revelaria a quem tem o link que a conta existe."""
        issued = await self.issue("gabi@demo.example", Role.MANAGER, ["Sul"], actor=DAVI, company=B)
        self.give_password(GABI)
        listed = await invitations.list_pending(self.database, identity(DAVI, B))
        self.assertEqual([row.state for row in listed], ["withdrawn"])
        self.assertEqual((await invitations.preview(self.database, issued.token)).state, State.PENDING)

    async def test_states_of_others_are_not_told(self):
        await self.issue(IARA, Role.ADMIN, [])
        states = text("SELECT count(*) FROM pending_states()")
        for actor, company, expected in ((ANA, None, 1), (HUGO, None, 0), (DAVI, B, 0), (None, None, 0)):
            who = identity(actor) if company is None else identity(actor, company)
            async with self.raw(who.user_id, who.company_id) as session:
                with self.subTest(actor=actor):
                    self.assertEqual(await session.scalar(states), expected)


class RouteTests(InterruptionTestCase):
    async def test_infrastructure_failure_is_not_an_identity_refusal(self):
        app.state.database = self.database
        self.addCleanup(setattr, app.state, "database", None)
        issued = await self.issue(EMAIL)
        body = {"codigo": issued.token, "tipo": "conta_existente", "senha": PASSWORD}
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=BASE) as http:
            with patch.object(passwords, "verify_password", side_effect=DatabaseUnavailable()):
                lost = await http.post("/convites/aceite", json=body)
            self.query("ALTER TABLE unit_memberships ADD CONSTRAINT quebra CHECK (unit_id IS NULL) NOT VALID")
            broken = await http.post("/convites/aceite", json=body)
            self.query("ALTER TABLE unit_memberships DROP CONSTRAINT quebra")
            refused = await http.post("/convites/aceite", json=body | {"senha": WRONG})
        # Um defeito nosso não pode parecer um campo mal preenchido.
        self.assertEqual((lost.status_code, broken.status_code, refused.status_code), (503, 500, 403))
        self.assertIn("ocorrencia", broken.json())
        self.assertNotIn("identidade", lost.text + broken.text)
        self.assertEqual(self.denied(issued), 1)


class RestartTests(ProcessTestCase, InterruptionTestCase):
    async def test_application_killed_during_the_last_attempt(self):
        """O processo real morre com a senha já conferida e a conclusão esperando no banco."""
        issued = await self.almost_closed()
        body = {"codigo": issued.token, "tipo": "conta_existente", "senha": PASSWORD}
        first, http = await self.serve()
        with psycopg.connect(**self.settings(AdminDatabase).connection("conferencia")) as holding:
            holding.execute("SELECT FROM users WHERE id = %s FOR UPDATE", [ANA])
            running = asyncio.create_task(http.post("/convites/aceite", json=body))
            connection = await self.blocked_connection()
            self.kill(first)
            with self.assertRaises(httpx.TransportError):
                await running
        # O PostgreSQL termina o comando, não encontra mais ninguém para confirmar e desfaz tudo.
        await eventually(lambda: not self.query("SELECT FROM pg_stat_activity WHERE pid = %s", connection))
        self.assertEqual(await self.shown(issued), ("pending", ["pending"]))
        self.assertEqual(self.denied(issued), 4)

        _, http = await self.serve()
        self.assertEqual((await http.post("/convites/consulta", json={"codigo": issued.token})).status_code, 200)
        early = await http.post("/convites/aceite", json=body)
        self.assertEqual(early.status_code, 429)  # reiniciar não apaga a espera, que fica no banco
        self.assertTrue(0 < int(early.headers["retry-after"]) <= 60)
        self.forget_the_wait()
        self.assertEqual((await http.post("/convites/aceite", json=body)).status_code, 200)

    async def serve(self):
        process, log = self.start(
            "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "0", "--loop", "app.runtime:new_event_loop"
        )
        address = re.compile(r"Uvicorn running on (http://127\.0\.0\.1:\d+)")
        await eventually(lambda: address.search(log()) or process.poll() is not None, 40)
        self.assertIsNone(process.poll(), log())
        # O endereço público, como o navegador o enviaria; a porta de verdade é a que o sistema escolheu.
        host = {"host": urlsplit(BASE).netloc}
        http = httpx.AsyncClient(base_url=address.search(log())[1], headers=host, timeout=20, trust_env=False)
        self.addAsyncCleanup(http.aclose)
        return process, http


if __name__ == "__main__":
    unittest.main()
