"""A comprovação do e-mail de quem já tinha conta, os limites e o que acontece quando o envio falha."""

import asyncio
import unittest
import uuid

from access_support import ANA, BRUNO, DAVI, FABIO, HUGO, A, B, identity
from invitation_support import DAY, NEW_PASSWORD, PASSWORD, InvitationTestCase
from mail_support import PUBLIC_URL, MemoryMailer, code_for, code_of
from session_support import SETTINGS, SessionTestCase
from sqlalchemy import text
from support import eventually

from app.access import email_proof, invitations, sessions
from app.access.accounts import TooManyAttempts
from app.access.email_proof import ProofLimit, ProofRefused
from app.access.invitations import InvitationRefused, State
from app.access.permissions import Role
from app.access.sessions import SessionIncomplete, Step
from app.access.tokens import new_token
from app.config import WorkerDatabase
from app.jobs.mail import EMAIL, RETRY, deliver, register_mail_tasks
from app.jobs.queue import create_queue
from app.jobs.worker import Worker, WorkerOptions
from app.mail import DeliveryFailed, DeliveryRefused

IARA = "iara@demo.example"


class ProofTestCase(SessionTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.query("UPDATE users SET email_verified_at = NULL")

    async def ask(self, token: str) -> uuid.UUID:
        await email_proof.request_proof(self.database, SETTINGS, token)
        return self.value("SELECT id FROM outgoing_emails WHERE closed_at IS NULL AND kind = 'verify'")

    async def code(self, token: str) -> str:
        return await code_for(self.worker, await self.ask(token))

    async def prove(self, token: str, code: str) -> sessions.OpenedSession:
        return await email_proof.prove(self.database, SETTINGS, token, code)

    def a_minute_later(self) -> None:
        self.query("UPDATE outgoing_emails SET created_at = created_at - interval '61 seconds'")

    def verified(self, person: uuid.UUID) -> bool:
        return self.value("SELECT email_verified_at IS NOT NULL FROM users WHERE id = %s", person)


class ProofTests(ProofTestCase):
    async def test_right_password_only_opens_the_confirmation(self):
        token = await self.enter(ANA)
        current = await self.read(token)
        # Nem a empresa única dela aparece: a senha certa pode ter sido escolhida por quem digitou o e-mail.
        self.assertEqual((current.step, current.company_id, current.role), (Step.EMAIL, None, None))
        for attempt in (
            self.choose(token, A),
            self.leave_all(token),
            sessions.confirm_identity(self.database, SETTINGS, token, PASSWORD),
        ):
            with self.assertRaises(SessionIncomplete) as caught:
                await attempt
            self.assertIs(caught.exception.step, Step.EMAIL)
        with self.assertRaises(SessionIncomplete):
            current.identity()
        self.assertEqual((await self.leave(token)).value, "closed")

    async def test_link_confirms_and_the_entrance_goes_on(self):
        alone, both = await self.enter(ANA), await self.enter(FABIO)
        for token, person, step in ((alone, ANA, Step.READY), (both, FABIO, Step.COMPANY)):
            code = await self.code(token)
            opened = await self.prove(token, code)
            with self.subTest(person=person):
                self.assertEqual((opened.step, self.verified(person)), (step, True))
                self.assertNotEqual(opened.token, token)
                self.assertEqual(await self.steps(token, opened.token), [Step.NONE, step])
                self.assertIn(("email.verified", "succeeded"), self.trail(person))
                # Um segundo clique, agora com a sessão nova, encontra a etapa já feita.
                with self.assertRaises(SessionIncomplete) as caught:
                    await self.prove(opened.token, code)
                self.assertIs(caught.exception.step, step)
        # Da próxima vez, a senha basta.
        self.assertIs((await self.read(await self.enter(ANA))).step, Step.READY)

    async def test_code_is_worth_nothing_outside_the_session_of_its_person(self):
        """A dona da caixa não pode confirmar, sem querer, uma conta que outra pessoa abriu com o e-mail dela."""
        ana, bruno = await self.enter(ANA), await self.enter(BRUNO)
        code = await self.code(ana)
        for token, error in ((bruno, ProofRefused), ("x" * 43, SessionIncomplete), ("", SessionIncomplete)):
            with self.subTest(token=token[:3]), self.assertRaises(error):
                await self.prove(token, code)
        with self.assertLogs("app.access", "WARNING") as logs, self.assertRaises(ProofRefused) as caught:
            await self.prove(bruno, code)
        self.assertFalse(caught.exception.expired)  # não diz que o link é bom, só que não é desta conta
        self.assertNotIn(code, "".join(logs.output))
        self.assertEqual((self.verified(ANA), self.verified(BRUNO)), (False, False))
        # Outro navegador serve, se a pessoa entrar nele.
        self.assertIs((await self.prove(await self.enter(ANA), code)).step, Step.READY)

    async def test_wrong_used_expired_and_replaced_codes(self):
        token = await self.enter(ANA)
        for code in ("", "curto", new_token()[0]):
            with self.subTest(code=code), self.assertRaises(ProofRefused) as caught:
                await self.prove(token, code)
            self.assertFalse(caught.exception.expired)
        first = await self.code(token)
        self.a_minute_later()
        second = await self.code(token)
        self.query(
            "UPDATE outgoing_emails SET created_at = now() - interval '2 days', expires_at = now() - interval '1 s' "
            "WHERE closed_at IS NULL"
        )
        for code in (first, second):
            with self.assertRaises(ProofRefused) as caught:
                await self.prove(token, code)
            self.assertTrue(caught.exception.expired)
        self.assertFalse(self.verified(ANA))

    async def test_two_clicks_at_once_confirm_once(self):
        token = await self.enter(ANA)
        code = await self.code(token)
        results = await asyncio.gather(*(self.prove(token, code) for _ in range(4)), return_exceptions=True)
        opened = [result for result in results if isinstance(result, sessions.OpenedSession)]
        self.assertEqual(len(opened), 1, results)
        self.assertTrue(all(isinstance(r, sessions.OpenedSession | SessionIncomplete) for r in results), results)
        self.assertEqual(self.trail(ANA).count(("email.verified", "succeeded")), 1)

    async def test_changing_the_address_forgets_the_proof_and_the_links(self):
        token = await self.enter(ANA)
        code = await self.code(token)
        self.query("UPDATE users SET email = 'outra@demo.example' WHERE id = %s", ANA)
        with self.assertRaises(ProofRefused):
            await self.prove(token, code)
        self.query("UPDATE users SET email_verified_at = now() WHERE id = %s", ANA)
        self.query("UPDATE users SET email = 'mais-uma@demo.example' WHERE id = %s", ANA)
        self.assertFalse(self.verified(ANA))

    async def test_blocked_person_receives_nothing(self):
        message = await self.ask(await self.enter(BRUNO))
        self.query("UPDATE users SET deactivated_at = now() WHERE id = %s", BRUNO)
        self.assertEqual(await code_for(self.worker, message), "")

    async def test_late_message_of_a_replaced_or_expired_link_is_not_sent(self):
        """A fila pode atrasar. Sem isto, a pessoa receberia um link que não funciona, talvez depois do que funciona."""
        token = await self.enter(ANA)
        first = await self.ask(token)
        self.a_minute_later()
        second = await self.ask(token)
        self.assertEqual(await code_for(self.worker, first), "")
        self.assertNotEqual(await code_for(self.worker, second), "")
        self.query(
            "UPDATE outgoing_emails SET created_at = now() - interval '2 days', expires_at = now() WHERE id = %s",
            second,
        )
        self.assertEqual(await code_for(self.worker, second), "")

    async def test_limits_of_requests(self):
        token = await self.enter(ANA)
        await self.ask(token)
        with self.assertRaises(TooManyAttempts) as caught:
            await self.ask(token)
        self.assertTrue(0 < caught.exception.seconds <= 60)
        for _ in range(9):
            self.a_minute_later()
            await self.ask(token)
        self.a_minute_later()
        with self.assertRaises(ProofLimit):
            await self.ask(token)
        self.assertEqual(self.value("SELECT count(*) FROM fila.procrastinate_jobs"), 10)
        self.query("UPDATE outgoing_emails SET created_at = created_at - interval '1 day'")
        await self.ask(token)

    async def test_two_requests_at_once_send_one(self):
        tokens = [await self.enter(ANA) for _ in range(2)]
        results = await asyncio.gather(
            *(email_proof.request_proof(self.database, SETTINGS, token) for token in tokens), return_exceptions=True
        )
        self.assertEqual(sorted(type(result).__name__ for result in results), ["NoneType", "TooManyAttempts"])
        self.assertEqual(self.value("SELECT count(*) FROM fila.procrastinate_jobs"), 1)

    async def test_request_needs_this_step(self):
        self.query("UPDATE users SET email_verified_at = now() WHERE id = %s", ANA)
        ready, gone = await self.enter(ANA), await self.enter(BRUNO)
        await self.leave(gone)
        for token, step in ((ready, Step.READY), (gone, Step.ENDED), ("", Step.NONE), ("x" * 43, Step.NONE)):
            with self.subTest(step=step), self.assertRaises(SessionIncomplete) as caught:
                await email_proof.request_proof(self.database, SETTINGS, token)
            self.assertIs(caught.exception.step, step)
        idle = await self.enter(BRUNO)
        self.age(idle, idle=31)
        with self.assertRaises(SessionIncomplete) as caught:
            await email_proof.request_proof(self.database, SETTINGS, idle)
        self.assertIs(caught.exception.step, Step.EXPIRED)


class InvitationProofTests(InvitationTestCase):
    async def test_acceptance_proves_the_address(self):
        """Só quem lê a caixa tem o link: vale para uma conta nova e para uma antiga."""
        self.query("UPDATE users SET email_verified_at = NULL")
        self.assertEqual(await self.accept(await self.issue(IARA)), State.ACCEPTED)
        self.assertEqual(await self.accept(await self.issue("davi@demo.example"), PASSWORD, None), State.ACCEPTED)
        proven = "SELECT email FROM users WHERE email_verified_at IS NOT NULL ORDER BY 1"
        self.assertEqual(self.query(proven), [("davi@demo.example",), (IARA,)])
        self.assertEqual(
            self.query("SELECT DISTINCT action, session_id FROM account_events"), [("email.verified", None)]
        )

    async def test_refused_acceptance_proves_nothing(self):
        self.query("UPDATE users SET email_verified_at = NULL")
        issued = await self.issue("davi@demo.example")
        with self.assertLogs("app.access", "WARNING"):
            self.assertEqual(await self.accept(issued, NEW_PASSWORD, None), State.REFUSED)
        self.assertEqual(self.value("SELECT count(*) FROM users WHERE email_verified_at IS NOT NULL"), 0)

    async def test_who_invites_only_follows_the_delivery(self):
        issued = await invitations.issue(self.database, identity(ANA), IARA, Role.SELLER, ["Norte"], DAY)
        self.assertEqual({*vars(issued)}, {"id", "expires_at"})
        for change, delivery in (
            ("delivery = 'waiting'", "waiting"),
            ("created_at = created_at - interval '31 minutes'", "unknown"),
            ("delivery = 'sent', delivered_at = now()", "sent"),
        ):
            self.query(f"UPDATE outgoing_emails SET {change}")  # noqa: S608
            (row,) = await invitations.list_pending(self.database, identity(HUGO))
            self.assertEqual((row.state, row.delivery), ("pending", delivery))

    async def test_nobody_asks_for_an_invitation_out_of_reach(self):
        owner = await self.issue(IARA, Role.OWNER, [])
        other = await self.issue("lia@demo.example", units=["Sul"], actor=DAVI, company=B)
        for actor, company, invitation in ((HUGO, A, owner), (BRUNO, A, owner), (ANA, A, other), (None, None, owner)):
            with self.subTest(actor=actor), self.assertRaisesRegex(Exception, "42501|recusou|permiss"):
                async with self.raw(actor, company) as session:
                    await session.execute(text("SELECT request_invitation_email(:i)"), {"i": invitation.id})
        self.assertEqual(self.value("SELECT count(*) FROM outgoing_emails"), 2)

    async def test_daily_limits_leave_nothing_behind(self):
        """Dez mensagens por endereço, somando empresas, e cem por empresa."""
        fill = (
            "INSERT INTO outgoing_emails (kind, user_id, email, expires_at, closed_at, close_reason) "
            "SELECT 'verify', %s, %s, now() + interval '1 day', now(), 'cancelled' FROM generate_series(1, 10)"
        )
        self.query(fill, ANA, IARA)
        with self.assertLogs("app.access", "WARNING"), self.assertRaisesRegex(InvitationRefused, "amanhã"):
            await self.issue(IARA)
        self.assertEqual(self.value("SELECT count(*) FROM invitations"), 0)
        issued = await self.issue("lia@demo.example")
        self.query(
            "INSERT INTO outgoing_emails (kind, invitation_id, email, expires_at, closed_at, close_reason) "
            "SELECT 'invitation', %s, 'x' || n || '@demo.example', now() + interval '1 day', now(), 'cancelled' "
            "FROM generate_series(1, 99) AS n",
            issued.id,
        )
        with self.assertLogs("app.access", "WARNING"), self.assertRaisesRegex(InvitationRefused, "amanhã"):
            await self.issue("rui@demo.example")
        await self.issue("rui@demo.example", units=["Sul"], actor=DAVI, company=B)  # outra empresa não é afetada


class DeliveryTests(InvitationTestCase):
    """O worker de verdade, com um servidor de e-mail que falha quando o teste manda."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.mailer = MemoryMailer()

    async def invite(self) -> uuid.UUID:
        await invitations.issue(self.database, identity(ANA), IARA, Role.SELLER, ["Norte"], DAY)
        return self.message()

    def message(self) -> uuid.UUID:
        return self.value("SELECT id FROM outgoing_emails ORDER BY created_at DESC LIMIT 1")

    async def send(self, message: uuid.UUID, last: bool = False) -> str:
        return (await deliver(self.worker, self.mailer, PUBLIC_URL, message, last=last))["entrega"]

    async def state(self, code: str) -> State:
        return (await invitations.preview(self.database, code)).state

    async def work(self, until: str, value: object) -> None:
        register = register_mail_tasks(self.worker, self.mailer, PUBLIC_URL)
        queue = create_queue(self.settings(WorkerDatabase), register)
        worker = Worker(self.worker, queue, WorkerOptions(poll_seconds=0.2))
        working = asyncio.create_task(worker.run())
        try:
            await eventually(lambda: self.value(until) == value)
        finally:
            worker.stop()
            await asyncio.wait_for(working, 20)

    async def test_from_the_queue_to_the_mailbox(self):
        await self.invite()
        arguments = self.value("SELECT args FROM fila.procrastinate_jobs")
        self.assertEqual({*arguments}, {"key", "mensagem"})
        with self.assertLogs("app", "INFO") as logs:
            await self.work("SELECT delivery FROM outgoing_emails", "sent")
        (mail,) = self.mailer.sent
        self.assertEqual((mail.to, mail.link.split("#")[0]), (IARA, f"{PUBLIC_URL}/convite"))
        code = code_of(mail)
        for secret in (code, IARA):
            self.assertNotIn(secret, "".join(logs.output) + str(arguments) + repr(mail))
            self.assertNotIn(secret, str(self.query("SELECT result FROM task_results")))
        self.assertIs(await self.state(code), State.PENDING)

    async def test_uncertain_delivery_keeps_the_last_two_codes(self):
        """O servidor recebeu e caiu ao responder: a pessoa pode ter qualquer uma das mensagens."""
        message = await self.invite()
        self.mailer.failure = DeliveryFailed("caiu")
        for _ in range(3):
            with self.assertRaises(DeliveryFailed):
                await self.send(message)
        first, second, third = (code_of(mail) for mail in self.mailer.sent)
        self.assertEqual(
            [await self.state(code) for code in (first, second, third)],
            [State.INVALID, State.PENDING, State.PENDING],
        )
        # Usar um inutiliza o outro.
        self.assertEqual(await invitations.accept(self.database, second, NEW_PASSWORD, "Iara"), State.ACCEPTED)
        self.assertEqual(await self.state(third), State.USED)
        self.assertEqual(await self.send(message), "dispensada")

    async def test_refused_and_exhausted_deliveries_are_told_apart_from_sent(self):
        message = await self.invite()
        self.mailer.failure = DeliveryRefused("não existe")
        self.assertEqual(await self.send(message), "recusada")
        self.mailer.failure = DeliveryFailed("caiu")
        self.assertEqual(await self.send(message, last=True), "falhou")
        await self.work("SELECT attempts FROM fila.procrastinate_jobs", 1)  # volta à fila, sem dar por enviado
        self.assertEqual(self.value("SELECT delivery FROM outgoing_emails"), "waiting")
        self.query("UPDATE fila.procrastinate_jobs SET attempts = %s, scheduled_at = now()", RETRY.max_attempts - 1)
        await self.work("SELECT delivery FROM outgoing_emails", "failed")
        self.assertEqual(self.value("SELECT status::text FROM fila.procrastinate_jobs"), "succeeded")

    async def test_late_task_does_not_revive_a_closed_request(self):
        for close in (
            lambda: invitations.cancel(self.database, identity(ANA), IARA),
            lambda: invitations.reissue(self.database, identity(ANA), IARA, DAY),
        ):
            message = await self.invite()
            code = await code_for(self.worker, message)
            await close()
            self.assertIs(await self.state(code), State.CANCELLED)
            self.assertEqual(await self.send(message), "dispensada")
            self.assertEqual(self.mailer.sent, [])
            self.query("UPDATE invitations SET status = 'cancelled', closed_at = now() WHERE status = 'pending'")

    async def test_whoever_lost_the_permission_no_longer_sends(self):
        await invitations.issue(self.database, identity(HUGO), IARA, Role.SELLER, ["Norte"], DAY)
        self.query("UPDATE company_memberships SET role = 'seller' WHERE user_id = %s", HUGO)
        self.assertEqual(await self.send(self.message()), "dispensada")
        self.assertEqual(self.mailer.sent, [])

    async def test_undone_invitation_leaves_no_task(self):
        with self.assertLogs("app.access", "WARNING"), self.assertRaises(InvitationRefused):
            await self.issue(IARA, units=["Inexistente"])
        self.assertEqual(self.value("SELECT count(*) FROM fila.procrastinate_jobs WHERE task_name = %s", EMAIL), 0)

    async def test_repeated_result_does_not_undo_a_delivery(self):
        message = await self.invite()
        async with self.worker.transaction() as session:
            for sent in (True, False):
                await session.execute(text("SELECT record_delivery(:i, :s)"), {"i": message, "s": sent})
        self.assertEqual(self.value("SELECT delivery FROM outgoing_emails"), "sent")

    async def test_old_rows_are_removed_by_the_next_request(self):
        await self.invite()
        self.query(
            "UPDATE outgoing_emails SET created_at = created_at - interval '50 days', expires_at = now() - "
            "interval '40 days'"
        )
        await self.issue("lia@demo.example")
        self.assertEqual(self.query("SELECT email FROM outgoing_emails"), [("lia@demo.example",)])


if __name__ == "__main__":
    unittest.main()
