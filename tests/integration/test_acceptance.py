"""Aceite de convites no PostgreSQL real: identidade, revalidação, recontratação e concorrência."""

import asyncio
import unittest
from unittest.mock import patch

from access_support import ANA, BRUNO, CARLA, DAVI, ELISA, FABIO, GABI, HUGO, A, B, identity
from argon2 import PasswordHasher
from invitation_support import DAY, DEPOSITO, NEW_PASSWORD, NORTE, PASSWORD, WRONG, InvitationTestCase, sign_in
from sqlalchemy import text

from app.access import accounts, invitations, passwords
from app.access.accounts import SignInRefused, TooManyAttempts
from app.access.context import company_transaction
from app.access.invitations import State
from app.access.passwords import PasswordRejected, PasswordsBusy
from app.access.permissions import Permission, Role
from app.database.errors import DatabaseFailure

IARA = "iara@demo.example"


class NewPersonTests(InvitationTestCase):
    async def test_opening_the_link_does_not_use_it(self):
        issued = await self.issue(IARA, Role.MANAGER, ["Norte", "Centro"])
        for _ in range(3):
            found = await invitations.preview(self.database, issued.token)
        self.assertEqual(
            (found.state, found.company, found.role, found.units, found.email, found.expires_at),
            (State.PENDING, "Peças Aurora (fictícia)", Role.MANAGER, ("Centro", "Norte"), IARA, issued.expires_at),
        )
        self.assertEqual(self.status(issued), "pending")

    async def test_acceptance_creates_person_link_units_and_audit(self):
        issued = await self.issue(IARA, Role.MANAGER, ["Norte", "Centro"], actor=HUGO)
        self.assertEqual(await self.accept(issued), State.ACCEPTED)
        iara = self.person(IARA)
        self.assertEqual(self.link(iara), ("manager", True, False, False, ["Centro", "Norte"]))
        self.assertEqual(
            self.query("SELECT status, accepted_by, closed_at IS NOT NULL FROM invitations"), [("accepted", iara, True)]
        )
        self.assertEqual(self.events(issued.id)[-1], ("invitation.accepted", "succeeded", iara))
        self.assertEqual(self.events(iara), [("membership.created", "succeeded", iara)])
        same = "SELECT count(DISTINCT correlation_id) FROM audit_events WHERE actor_id = %s"
        self.assertEqual(self.value(same, iara), 1)
        self.assertEqual(await sign_in(self.database, IARA, NEW_PASSWORD), iara)
        async with company_transaction(self.database, identity(iara)) as operation:
            self.assertTrue(operation.access.allows(Permission.VIEW_ORDERS, NORTE))
            self.assertFalse(operation.access.allows(Permission.VIEW_ORDERS, DEPOSITO))

    async def test_link_that_no_longer_works_says_nothing_about_the_offer(self):
        used = await self.issue(IARA)
        await self.accept(used)
        expired = await self.issue("joao@demo.example")
        self.expire(expired)
        cancelled = await self.issue("lia@demo.example")
        await invitations.cancel(self.database, identity(ANA), "lia@demo.example")
        for issued, state in ((used, State.USED), (expired, State.EXPIRED), (cancelled, State.CANCELLED)):
            people = self.value("SELECT count(*) FROM users")
            with self.subTest(state=state):
                self.assertEqual(await invitations.preview(self.database, issued.token), invitations.Preview(state))
                self.assertEqual(await self.accept(issued), state)
                self.assertEqual(self.value("SELECT count(*) FROM users"), people)
        for token in ("", "x", "A" * 43, issued.token + "A", "é" * 43):
            self.assertEqual((await invitations.preview(self.database, token)).state, State.INVALID)
            self.assertEqual(await invitations.accept(self.database, token, NEW_PASSWORD, "Iara"), State.INVALID)

    async def test_expired_or_cancelled_after_the_page_was_opened(self):
        """A conferência que vale é a de dentro da transação do aceite."""
        for change, state in (
            ("expires_at = now(), created_at = now() - interval '1 h'", State.EXPIRED),
            ("status = 'cancelled', closed_at = now()", State.CANCELLED),
        ):
            issued = await self.issue(IARA)
            real = passwords.hash_password

            async def interfere(password, change=change, real=real):
                self.query(f"UPDATE invitations SET {change} WHERE status = 'pending'")  # noqa: S608
                return await real(password)

            with patch.object(passwords, "hash_password", interfere), self.assertLogs("app.access", "WARNING"):
                self.assertEqual(await self.accept(issued), state)
            self.assertIsNone(self.person(IARA))

    async def test_weak_password_does_not_count_as_an_attempt(self):
        issued = await self.issue(IARA)
        for password in ("curta", "Iara Exemplo dos Santos", IARA):
            with self.subTest(password=password), self.assertRaises(PasswordRejected):
                await self.accept(issued, password, "Iara Exemplo dos Santos")
        self.assertEqual(self.value("SELECT failed_attempts FROM invitations"), 0)

    async def test_busy_server_does_not_count_as_an_attempt(self):
        issued = await self.issue(IARA)
        with patch.object(passwords, "_in_use", 1000), self.assertRaises(PasswordsBusy):
            await self.accept(issued)
        self.assertEqual(self.value("SELECT failed_attempts FROM invitations"), 0)


class RevalidationTests(InvitationTestCase):
    async def test_what_changed_since_the_invitation(self):
        changes = {
            "emissor rebaixado": "UPDATE company_memberships SET role = 'seller' WHERE user_id = %s",
            "emissor desligado": "UPDATE company_memberships SET deactivated_at = now() WHERE user_id = %s",
            "emissor bloqueado": "UPDATE users SET deactivated_at = now() WHERE id = %s",
            "unidade desativada": "UPDATE units SET deactivated_at = now() WHERE name = 'Norte' AND %s IS NOT NULL",
            "empresa desativada": "UPDATE companies SET deactivated_at = now() WHERE %s IS NOT NULL",
        }
        undo = (
            "UPDATE company_memberships SET role = 'admin', deactivated_at = NULL WHERE user_id = %s",
            "UPDATE users SET deactivated_at = NULL WHERE id = %s",
            "UPDATE units SET deactivated_at = NULL WHERE %s IS NOT NULL",
            "UPDATE companies SET deactivated_at = NULL WHERE %s IS NOT NULL",
        )
        issued = await self.issue(IARA, actor=HUGO)
        for number, (reason, change) in enumerate(changes.items()):
            self.query(change, HUGO)
            with self.subTest(reason=reason):
                self.assertEqual(
                    await invitations.preview(self.database, issued.token), invitations.Preview(State.WITHDRAWN)
                )
                self.assertEqual(await self.accept(issued), State.WITHDRAWN)
                self.assertIsNone(self.person(IARA))
                if number == 0:  # repetir o pedido não enche a trilha
                    self.assertEqual(self.events(issued.id)[-1], ("invitation.accepted", "failed", None))
            for statement in undo:
                self.query(statement, HUGO)
        self.assertEqual(len(self.events(issued.id)), 2)
        # Nada foi gasto: se a situação volta ao que era, o convite ainda vale.
        self.assertEqual(await self.accept(issued), State.ACCEPTED)

    async def test_authority_is_checked_again_inside_the_acceptance(self):
        issued = await self.issue(IARA, actor=HUGO)
        real = passwords.hash_password

        async def demote(password):
            self.query("UPDATE company_memberships SET role = 'manager' WHERE user_id = %s", HUGO)
            return await real(password)

        with patch.object(passwords, "hash_password", demote), self.assertLogs("app.access", "WARNING"):
            self.assertEqual(await self.accept(issued), State.WITHDRAWN)
        self.assertIsNone(self.person(IARA))

    async def test_owner_who_became_administrator_no_longer_offers_ownership(self):
        self.query("UPDATE company_memberships SET role = 'owner' WHERE user_id = %s", BRUNO)
        issued = await self.issue(IARA, Role.OWNER, [], actor=BRUNO)
        self.query("UPDATE company_memberships SET role = 'admin' WHERE user_id = %s", BRUNO)
        self.assertEqual(await self.accept(issued), State.WITHDRAWN)


class ExistingAccountTests(InvitationTestCase):
    async def test_person_of_another_company_keeps_one_account(self):
        before = self.query("SELECT * FROM users WHERE id = %s", DAVI)
        stored = self.value("SELECT password_hash FROM user_credentials WHERE user_id = %s", DAVI)
        other = self.link(DAVI, B)
        issued = await self.issue("davi@demo.example")
        self.assertEqual(await self.accept(issued, PASSWORD, None), State.ACCEPTED)
        self.assertEqual(self.link(DAVI), ("seller", True, False, False, ["Norte"]))
        self.assertEqual(self.link(DAVI, B), other)
        self.assertEqual(self.query("SELECT * FROM users WHERE id = %s", DAVI), before)
        self.assertEqual(self.value("SELECT password_hash FROM user_credentials WHERE user_id = %s", DAVI), stored)
        # A trilha da outra empresa não fica sabendo.
        self.assertEqual(self.value("SELECT count(*) FROM audit_events WHERE company_id = %s", B), 0)

    async def test_first_access_does_not_replace_an_existing_password(self):
        issued = await self.issue("davi@demo.example")
        with self.assertLogs("app.access", "WARNING") as logs:
            self.assertEqual(await self.accept(issued, NEW_PASSWORD, "Invasor"), State.REFUSED)
        self.assertNotIn("davi", "".join(logs.output))
        self.assertIsNone(self.link(DAVI))
        self.assertEqual(await sign_in(self.database, "davi@demo.example", PASSWORD), DAVI)
        self.assertEqual(self.events(issued.id)[-1], ("invitation.accepted", "denied", None))

    async def test_refusals_look_the_same_from_outside(self):
        """Quem convidou também tem o link: ele não pode servir para descobrir quem tem conta."""
        self.query("UPDATE users SET deactivated_at = now() WHERE id = %s", FABIO)
        self.query(
            "UPDATE company_memberships SET deactivated_at = now() WHERE user_id = %s AND company_id = %s", FABIO, A
        )
        cases = {
            "conta existe, senha errada": ("davi@demo.example", WRONG, None),
            "conta existe, primeiro acesso": ("davi@demo.example", NEW_PASSWORD, "Alguém"),
            "conta não existe": (IARA, WRONG, None),
            "cadastro sem senha em outra empresa": ("elisa@demo.example", NEW_PASSWORD, "Elisa"),
            "conta bloqueada, senha certa": ("fabio@demo.example", PASSWORD, None),
        }
        issued = {email: await self.issue(email) for email in {email for email, *_ in cases.values()}}
        previews = set()
        for reason, (email, password, name) in cases.items():
            offer = await invitations.preview(self.database, issued[email].token)
            previews.add((offer.state, offer.company, offer.role, offer.units))
            with self.subTest(reason=reason), self.assertLogs("app.access", "WARNING"):
                self.assertEqual(await self.accept(issued[email], password, name), State.REFUSED)
        self.assertEqual(len(previews), 1)
        self.assertIsNone(self.link(ELISA))
        self.assertIsNotNone(self.value("SELECT deactivated_at FROM users WHERE id = %s", FABIO))

    async def test_password_changed_during_the_check(self):
        issued = await self.issue("davi@demo.example")
        real = passwords.verify_password

        async def change(stored, password):
            answer = await real(stored, password)
            self.query("UPDATE user_credentials SET password_hash = %s", passwords.compute_hash(NEW_PASSWORD))
            return answer

        with patch.object(passwords, "verify_password", change), self.assertLogs("app.access", "WARNING"):
            self.assertEqual(await self.accept(issued, PASSWORD, None), State.REFUSED)


class ReturnTests(InvitationTestCase):
    async def test_former_member_returns_with_what_the_new_invitation_says(self):
        self.query("UPDATE company_memberships SET can_view_costs = true, can_curate = true WHERE user_id = %s", BRUNO)
        self.query(
            "UPDATE company_memberships SET deactivated_at = now(), can_view_costs = false, can_curate = false "
            "WHERE user_id = %s",
            BRUNO,
        )
        issued = await self.issue("bruno@demo.example", Role.SELLER, ["Depósito"])
        self.assertEqual(await self.accept(issued, PASSWORD, None), State.ACCEPTED)
        # Era gerente no Centro e no Norte, com permissões adicionais: nada disso volta.
        self.assertEqual(self.link(BRUNO), ("seller", True, False, False, ["Depósito"]))
        self.assertEqual(self.events(BRUNO)[-1], ("membership.reactivated", "succeeded", BRUNO))

    async def test_former_member_does_not_get_a_new_password_from_the_link(self):
        """Só nesta empresa, então nenhuma outra regra barraria: é a senha existente que impede."""
        self.query("UPDATE company_memberships SET deactivated_at = now() WHERE user_id = %s", BRUNO)
        issued = await self.issue("bruno@demo.example")
        with self.assertLogs("app.access", "WARNING"):
            self.assertEqual(await self.accept(issued, NEW_PASSWORD, "Bruno"), State.REFUSED)
        self.assertEqual(self.link(BRUNO)[1], False)
        self.assertEqual(await sign_in(self.database, "bruno@demo.example", PASSWORD), BRUNO)

    async def test_return_to_a_previous_unit(self):
        self.query("UPDATE company_memberships SET deactivated_at = now() WHERE user_id = %s", BRUNO)
        self.query("UPDATE unit_memberships SET deactivated_at = now() WHERE user_id = %s", BRUNO)
        issued = await self.issue("bruno@demo.example", Role.MANAGER, ["Norte"])
        self.assertEqual(await self.accept(issued, PASSWORD, None), State.ACCEPTED)
        self.assertEqual(self.link(BRUNO), ("manager", True, False, False, ["Norte"]))

    async def test_globally_blocked_account_does_not_come_back(self):
        # Carla foi desligada da empresa e também bloqueada como pessoa.
        self.give_password(CARLA)
        issued = await self.issue("carla@demo.example")
        with self.assertLogs("app.access", "WARNING"):
            self.assertEqual(await self.accept(issued, PASSWORD, None), State.REFUSED)
        self.assertEqual(self.link(CARLA)[1], False)

    async def test_old_record_of_this_company_only_sets_the_first_password(self):
        """Gabi veio da versão anterior: tem vínculo ativo, sem senha, e só nesta empresa."""
        self.query("UPDATE company_memberships SET can_curate = true WHERE user_id = %s", GABI)
        issued = await self.issue("gabi@demo.example", Role.MANAGER, ["Sul"], actor=DAVI, company=B)
        self.assertEqual(await self.accept(issued, NEW_PASSWORD, "Outro Nome"), State.ACCEPTED)
        self.assertEqual(self.link(GABI, B), ("manager", True, False, False, ["Sul"]))
        self.assertEqual(self.value("SELECT name FROM users WHERE id = %s", GABI), "Gabi Exemplo")  # preservado
        self.assertEqual(self.events(GABI), [("membership.changed", "succeeded", GABI)])

    async def test_old_record_in_another_company_needs_the_local_procedure(self):
        for actor, company, units in ((ANA, A, ["Norte"]), (DAVI, B, ["Sul"])):
            if company == B:  # também quando a outra empresa é a que só tem um vínculo desligado
                self.join(GABI, A, "seller")
                self.query("UPDATE company_memberships SET deactivated_at = now() WHERE user_id = %s", GABI)
            issued = await self.issue("gabi@demo.example", units=units, actor=actor, company=company)
            with self.subTest(company=company), self.assertLogs("app.access", "WARNING"):
                self.assertEqual(await self.accept(issued), State.REFUSED)
        self.assertEqual(self.value("SELECT count(*) FROM user_credentials WHERE user_id = %s", GABI), 0)

    async def test_member_who_joined_meanwhile_is_not_changed(self):
        issued = await self.issue("gabi@demo.example", Role.MANAGER, ["Sul"], actor=DAVI, company=B)
        self.give_password(GABI)
        with self.assertLogs("app.access", "WARNING"):
            self.assertEqual(await self.accept(issued, PASSWORD, None), State.WITHDRAWN)
        self.assertEqual(self.link(GABI, B)[0], "seller")


class AttemptTests(InvitationTestCase):
    async def attempt(self, issued, password=WRONG) -> State:
        self.forget_the_wait()
        return await self.accept(issued, password, None)

    async def test_five_wrong_passwords_cancel_the_invitation(self):
        issued = await self.issue("davi@demo.example")
        with self.assertLogs("app.access", "WARNING"):
            results = [await self.attempt(issued) for _ in range(5)]
        self.assertEqual(results, [State.REFUSED] * 4 + [State.CANCELLED])
        self.assertEqual(self.status(issued), "locked")
        self.assertEqual(await self.attempt(issued, PASSWORD), State.CANCELLED)
        self.assertEqual(self.events(issued.id)[-1], ("invitation.cancelled", "succeeded", None))
        self.assertEqual([outcome for _, outcome, _ in self.events(issued.id)].count("denied"), 5)
        # Não bloqueia a pessoa: ela entra normalmente com a própria senha.
        self.assertEqual(await sign_in(self.database, "davi@demo.example", PASSWORD), DAVI)

    async def test_wait_grows_and_survives_a_new_invitation(self):
        waits = "SELECT round(extract(epoch FROM blocked_until - last_attempt_at)) FROM password_attempts"
        seen = []
        with self.assertLogs("app.access", "WARNING"):
            for _ in range(2):
                issued = await self.issue("davi@demo.example")
                for _ in range(5):
                    await self.attempt(issued)
                    seen.append(self.value(waits))
        self.assertEqual(seen, [None, None, 15, 30, 60, 120, 240, 480, 900, 900])
        third = await self.issue("davi@demo.example")
        with self.assertRaises(TooManyAttempts) as caught:
            await self.accept(third, PASSWORD, None)
        self.assertGreater(caught.exception.seconds, 800)
        self.assertEqual(self.value("SELECT failed_attempts FROM invitations WHERE id = %s", third.id), 0)
        # Um dia depois, a conta volta ao começo.
        self.query("UPDATE password_attempts SET last_attempt_at = now() - interval '25 hours'")
        self.assertEqual(await self.accept(third, PASSWORD, None), State.ACCEPTED)
        self.assertEqual(self.value("SELECT count(*) FROM password_attempts"), 0)

    async def test_simultaneous_guesses_do_not_pass_the_limit(self):
        issued, checked = await self.issue("davi@demo.example"), 0
        real = passwords.verify_password

        async def count(stored, password):
            nonlocal checked
            checked += 1
            return await real(stored, password)

        with patch.object(passwords, "verify_password", count), self.assertLogs("app.access", "WARNING"):
            await asyncio.gather(*(self.accept(issued, WRONG, None) for _ in range(12)), return_exceptions=True)
        self.assertEqual(checked, 3)  # a terceira já impõe a espera às demais

    async def test_sign_in_limits_and_does_not_tell_which_accounts_exist(self):
        for email in ("davi@demo.example", "ninguem@demo.example", "elisa@demo.example", "carla@demo.example"):
            with self.subTest(email=email):
                for _ in range(3):
                    with self.assertRaisesRegex(SignInRefused, "^E-mail ou senha incorretos.$"):
                        await sign_in(self.database, email, WRONG)
                with self.assertRaises(TooManyAttempts):
                    await sign_in(self.database, email, PASSWORD)
        self.forget_the_wait()
        self.assertEqual(await sign_in(self.database, " DAVI@demo.example", PASSWORD), DAVI)

    async def test_sign_in_updates_the_cost_of_an_old_hash(self):
        stronger = PasswordHasher(time_cost=2, memory_cost=16, parallelism=1)
        stored = "SELECT password_hash FROM user_credentials WHERE user_id = %s"
        with patch.object(passwords, "_HASHER", stronger):
            await sign_in(self.database, "davi@demo.example", PASSWORD)
        self.assertIn("m=16,t=2", self.value(stored, DAVI))
        self.assertEqual(await sign_in(self.database, "davi@demo.example", PASSWORD), DAVI)

    async def test_account_blocked_during_the_check(self):
        async def block(stored, password):
            self.query("UPDATE users SET deactivated_at = now() WHERE id = %s", HUGO)
            return True

        with patch.object(accounts.passwords, "verify_password", block), self.assertRaises(SignInRefused):
            await sign_in(self.database, "hugo@demo.example", PASSWORD)


class ConcurrencyTests(InvitationTestCase):
    def links(self) -> int:
        return self.value(
            "SELECT count(*) FROM company_memberships m JOIN users u ON u.id = m.user_id WHERE u.email = %s", IARA
        )

    async def test_same_link_confirmed_twice_at_once(self):
        issued = await self.issue(IARA)
        with self.assertLogs("app.access", "WARNING"), self.meet_before_finishing():
            results = await asyncio.gather(*(self.accept(issued) for _ in range(2)))
        self.assertEqual(sorted(results), [State.ACCEPTED, State.USED])
        self.assertEqual((self.links(), self.value("SELECT count(*) FROM users WHERE email = %s", IARA)), (1, 1))
        self.assertEqual([e[:2] for e in self.events(issued.id)].count(("invitation.accepted", "succeeded")), 1)

    async def test_two_companies_accepted_at_once_make_one_person(self):
        first = await self.issue(IARA)
        second = await self.issue(IARA, units=["Sul"], actor=DAVI, company=B)
        with self.meet_before_finishing():
            results = await asyncio.gather(self.accept(first), self.accept(second), return_exceptions=True)
        self.assertEqual(self.value("SELECT count(*) FROM users WHERE email = %s", IARA), 1)
        self.assertEqual(results.count(State.ACCEPTED), 1, results)
        self.assertIn(({*results} - {State.ACCEPTED}).pop(), {State.CONFLICT, State.REFUSED})
        # A segunda empresa entra depois, com a senha que a pessoa acabou de criar.
        self.forget_the_wait()
        waiting = second if results[0] is State.ACCEPTED else first
        self.assertEqual(await self.accept(waiting, NEW_PASSWORD, None), State.ACCEPTED)

    async def test_acceptance_against_cancellation(self):
        for number in range(6):
            email = f"corrida{number}@demo.example"
            issued = await self.issue(email)
            accepted, cancelled = await asyncio.gather(
                self.accept(issued), invitations.cancel(self.database, identity(ANA), email), return_exceptions=True
            )
            status = self.status(issued)
            with self.subTest(number=number, status=status):
                self.assertIn((status, accepted), {("accepted", State.ACCEPTED), ("cancelled", State.CANCELLED)})
                self.assertEqual(self.person(email) is not None, status == "accepted")
                self.assertEqual(cancelled is None, status == "cancelled")

    async def test_acceptance_against_reissue(self):
        for number in range(6):
            email = f"troca{number}@demo.example"
            old = await self.issue(email)
            accepted, new = await asyncio.gather(
                self.accept(old), invitations.reissue(self.database, identity(ANA), email, DAY), return_exceptions=True
            )
            status = self.status(old)
            with self.subTest(number=number, status=status):
                self.assertIn((status, accepted), {("accepted", State.ACCEPTED), ("replaced", State.CANCELLED)})
                # Ou a pessoa entrou, ou há um link novo que funciona. Nunca os dois, nunca nenhum.
                self.assertEqual(self.person(email) is not None, status == "accepted")
                self.assertEqual(isinstance(new, invitations.Issued), status == "replaced")
                if status == "replaced":
                    found = await invitations.preview(self.database, (await self.mailed(new)).token)
                    self.assertEqual(found.state, State.PENDING)

    async def test_acceptance_waits_for_whoever_is_changing_the_issuer(self):
        """Sem o bloqueio, o aceite leria o perfil antigo e o vínculo nasceria depois do rebaixamento."""
        issued = await self.issue(IARA, actor=HUGO)
        async with self.raw(ANA, A) as session:
            await session.execute(
                text("INSERT INTO unit_memberships (company_id, user_id, unit_id) VALUES (:c, :u, :p)"),
                {"c": A, "u": HUGO, "p": NORTE},
            )
            await session.execute(
                text("UPDATE company_memberships SET role = 'seller' WHERE user_id = :u"), {"u": HUGO}
            )
            accepting = asyncio.create_task(self.accept(issued))
            with self.assertRaises(TimeoutError):
                await asyncio.wait_for(asyncio.shield(accepting), 1)
        with self.assertLogs("app.access", "WARNING"):
            self.assertEqual(await accepting, State.WITHDRAWN)

    async def test_failure_in_the_middle_leaves_nothing(self):
        issued = await self.issue(IARA)
        self.query("ALTER TABLE unit_memberships ADD CONSTRAINT quebra CHECK (unit_id IS NULL) NOT VALID")
        with self.assertRaises(DatabaseFailure):
            await self.accept(issued)
        self.assertIsNone(self.person(IARA))
        self.assertEqual((self.status(issued), len(self.events(issued.id))), ("pending", 1))
        self.query("ALTER TABLE unit_memberships DROP CONSTRAINT quebra")
        self.assertEqual(await self.accept(issued), State.ACCEPTED)


class RestrictedFunctionTests(InvitationTestCase):
    """A DT-34: a API não tem outro caminho para criar ou devolver um vínculo."""

    async def test_api_does_not_create_or_return_a_link(self):
        create = "INSERT INTO company_memberships (company_id, user_id, role) VALUES (:c, :u, 'seller')"
        upsert = f"{create} ON CONFLICT (company_id, user_id) DO UPDATE SET deactivated_at = NULL"
        for statement, person in ((create, DAVI), (upsert, CARLA)):
            with self.subTest(statement=statement), self.assertRaises(DatabaseFailure) as caught:
                async with self.raw(ANA, A) as session:
                    await session.execute(text(statement), {"c": A, "u": person})
            self.assertEqual(caught.exception.sqlstate, "42501")
        async with self.raw(ANA, A) as session:
            back = await session.execute(
                text("UPDATE company_memberships SET deactivated_at = NULL WHERE user_id = :u"), {"u": CARLA}
            )
            self.assertEqual(back.rowcount, 0)
            # E continua sem enxergar quem é de outra empresa, mesmo conhecendo o identificador.
            self.assertIsNone(await session.scalar(text("SELECT name FROM users WHERE id = :u"), {"u": DAVI}))

    async def test_only_the_link_opens_the_functions(self):
        await self.issue(IARA)
        async with self.database.transaction() as session:
            view = (await session.execute(text("SELECT * FROM view_invitation(:t)"), {"t": b"0" * 32})).one()
            begin = await session.execute(
                text("SELECT * FROM begin_acceptance(:t, gen_random_uuid())"), {"t": b"0" * 32}
            )
            finish = await session.execute(
                text("SELECT * FROM accept_invitation(:t, 'x', '$argon2id$x', NULL, gen_random_uuid(), NULL, NULL)"),
                {"t": b"0" * 32},
            )
        self.assertEqual(tuple(view), ("invalid", None, None, None, None, None))
        self.assertEqual(tuple(begin.one()), ("invalid", 0, *[None] * 6))
        self.assertEqual(tuple(finish.one()), ("invalid", []))

    async def test_plain_text_is_never_stored_as_a_password(self):
        issued = await self.issue(IARA, lifetime=DAY)
        with self.assertRaises(DatabaseFailure) as caught:
            async with self.database.transaction() as session:
                await session.execute(
                    text("SELECT accept_invitation(:t, 'Iara', 'texto puro', NULL, gen_random_uuid(), NULL, NULL)"),
                    {"t": invitations.hash_token(issued.token)},
                )
        self.assertEqual(caught.exception.constraint, "ck_user_credentials_argon2id_only")


if __name__ == "__main__":
    unittest.main()
