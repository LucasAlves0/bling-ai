"""Convites sobre as duas empresas fictícias de access_support, com senhas de teste."""

import asyncio
import uuid
from dataclasses import dataclass, field
from datetime import timedelta
from unittest.mock import patch

from access_support import ANA, AURORA, BRUNO, DAVI, FABIO, HUGO, A, AccessTestCase, identity, unit
from argon2 import PasswordHasher
from cryptography.fernet import Fernet
from mail_support import code_for

from app.access import invitations, passwords, sessions
from app.access.invitations import Issued, State
from app.access.permissions import Role
from app.config import AccessSettings, WorkerDatabase

# O custo real tornaria a suíte lenta; ele é conferido em tests/test_passwords.py.
CHEAP = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)
PASSWORD = "frase fictícia de teste"
NEW_PASSWORD = "outra frase fictícia nova"
WRONG = "frase errada de propósito"
DAY = timedelta(days=1)
# Uma chave só desta execução, para cifrar os segredos fictícios do segundo fator.
SETTINGS = AccessSettings(_env_file=None, factor_keys=f"1:{Fernet.generate_key().decode()}")
NORTE, CENTRO, DEPOSITO = (unit(AURORA, name) for name in ("Norte", "Centro", "Depósito"))


async def sign_in(database, email: str, password: str) -> uuid.UUID:
    """Entra e diz de quem é a sessão, segundo o servidor."""
    opened = await sessions.open_session(database, SETTINGS, email, password)
    return (await sessions.read_session(database, SETTINGS, opened.token)).user_id


@dataclass(frozen=True)
class Sent(Issued):
    """O convite com o código que só a pessoa convidada recebe."""

    token: str = field(repr=False)


class InvitationTestCase(AccessTestCase):
    # A maioria destes testes fala só de senha, convite e sessão. Neles, o banco descartável não exige o
    # segundo fator de ninguém. A regra de verdade é testada em test_factors.py e no roteiro do navegador.
    factor_required = False

    def setUp(self) -> None:
        super().setUp()
        cheap = patch.object(passwords, "_HASHER", CHEAP)
        cheap.start()
        self.addCleanup(cheap.stop)
        passwords._decoy.cache_clear()
        self.addCleanup(passwords._decoy.cache_clear)

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.worker = self.open(WorkerDatabase)
        if not self.factor_required:
            self.query(
                "CREATE OR REPLACE FUNCTION needs_factor(p_user uuid, p_company uuid) RETURNS boolean "
                "LANGUAGE sql STABLE SET search_path = '' AS 'SELECT false'"
            )
        for person in (ANA, HUGO, BRUNO, FABIO, DAVI):
            self.give_password(person)

    def give_password(self, person: uuid.UUID, password: str = PASSWORD, *, verified: bool = True) -> None:
        if verified:
            self.query("UPDATE users SET email_verified_at = now() WHERE id = %s", person)
        self.query(
            "INSERT INTO user_credentials (user_id, password_hash) VALUES (%s, %s)",
            person,
            passwords.compute_hash(password),
        )

    async def issue(
        self, email: str, role: Role = Role.SELLER, units=("Norte",), actor=ANA, company=A, lifetime=DAY
    ) -> Sent:
        return await self.mailed(
            await invitations.issue(self.database, identity(actor, company), email, role, units, lifetime)
        )

    async def mailed(self, issued: Issued) -> Sent:
        """O que o worker faria com o convite."""
        message = self.value("SELECT id FROM outgoing_emails WHERE invitation_id = %s AND closed_at IS NULL", issued.id)
        return Sent(issued.id, issued.expires_at, await code_for(self.worker, message))

    async def accept(self, issued: Sent, password: str = NEW_PASSWORD, name: str | None = "Iara Exemplo") -> State:
        return await invitations.accept(self.database, issued.token, password, name)

    def meet_before_finishing(self, people: int = 2):
        """Todos chegam juntos à última etapa. Sem isso, o segundo poderia só encontrar tudo pronto."""
        barrier, real = asyncio.Barrier(people), passwords.hash_password

        async def wait_for_the_others(password: str) -> str:
            hashed = await real(password)
            await barrier.wait()
            return hashed

        return patch.object(passwords, "hash_password", wait_for_the_others)

    def person(self, email: str) -> uuid.UUID | None:
        found = self.query("SELECT id FROM users WHERE email = %s", email)
        return found[0][0] if found else None

    def link(self, person: uuid.UUID | None, company: uuid.UUID = A) -> tuple | None:
        """(perfil, ativo, custos, curadoria, unidades ativas)"""
        found = self.query(
            "SELECT m.role, m.deactivated_at IS NULL, m.can_view_costs, m.can_curate, ARRAY("
            "  SELECT u.name::text FROM unit_memberships um JOIN units u ON u.id = um.unit_id"
            "  WHERE um.user_id = m.user_id AND um.company_id = m.company_id AND um.deactivated_at IS NULL"
            "  ORDER BY u.name) FROM company_memberships m WHERE m.user_id = %s AND m.company_id = %s",
            person,
            company,
        )
        return found[0] if found else None

    def status(self, issued: Issued) -> str:
        return self.value("SELECT status FROM invitations WHERE id = %s", issued.id)

    def events(self, resource: uuid.UUID | None = None) -> list[tuple]:
        return self.query(
            "SELECT action, outcome, actor_id FROM audit_events WHERE %s::uuid IS NULL OR resource_id = %s ORDER BY id",
            resource,
            resource,
        )

    def expire(self, issued: Issued) -> None:
        self.query(
            "UPDATE invitations SET created_at = now() - interval '2 days', expires_at = now() - interval '1 second' "
            "WHERE id = %s",
            issued.id,
        )

    def forget_the_wait(self) -> None:
        """Como se o tempo de espera tivesse passado, sem esquecer quantas foram as tentativas."""
        self.query("UPDATE password_attempts SET blocked_until = NULL")
