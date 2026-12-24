"""O segundo fator nos testes: a regra de verdade no banco, e o relógio na mão de quem testa."""

import uuid
from unittest.mock import patch

import pyotp
from invitation_support import PASSWORD, SETTINGS
from session_support import SessionTestCase

from app.access import factors, sessions
from app.access.sessions import OpenedSession, Step


class FactorTestCase(SessionTestCase):
    factor_required = True

    def setUp(self) -> None:
        super().setUp()
        self.counter = 1000  # o intervalo de 30 segundos em que os testes estão
        changed = patch.object(factors, "counter_at", lambda moment: self.counter)
        changed.start()
        self.addCleanup(changed.stop)

    async def open_session(self, person: uuid.UUID, database=None) -> OpenedSession:
        return await sessions.open_session(database or self.database, SETTINGS, self.email(person), PASSWORD)

    def code(self, person: uuid.UUID, shift: int = 0, *, pending: bool = False) -> str:
        """O que o aplicativo da pessoa mostra agora, ou `shift` intervalos adiante."""
        version, sealed = self.query(
            "SELECT key_version, secret FROM totp_factors WHERE user_id = %s AND (activated_at IS NULL) = %s",
            person,
            pending,
        )[0]
        secret = SETTINGS.keys().open(person, version, bytes(sealed))
        return pyotp.TOTP(secret).generate_otp(self.counter + shift)

    def wrong(self, person: uuid.UUID) -> str:
        """Seis números que não são os de nenhum dos intervalos aceitos."""
        right = {self.code(person, shift) for shift in (-1, 0, 1)}
        return next(code for code in ("000000", "111111", "222222", "333333") if code not in right)

    async def enroll(self, person: uuid.UUID, token: str) -> factors.Protected:
        """Cadastra o fator nesta sessão e anda um intervalo, para o próximo código já servir."""
        await factors.start(self.database, SETTINGS, token, person)
        done = await factors.activate(self.database, SETTINGS, token, self.code(person, pending=True))
        self.counter += 1
        return done

    async def present(self, token: str, typed: str, database=None) -> OpenedSession:
        return await factors.present(database or self.database, SETTINGS, token, typed)

    async def protected(self, person: uuid.UUID) -> factors.Protected:
        """Alguém que já tem o fator, com uma sessão aberta."""
        return await self.enroll(person, (await self.open_session(person)).token)

    async def enter_with_factor(self, person: uuid.UUID, company: uuid.UUID | None = None) -> str:
        opened = await self.open_session(person)
        opened = await self.present(opened.token, self.code(person))
        self.counter += 1
        if company is None or opened.step is Step.READY:
            return opened.token
        return (await self.choose(opened.token, company)).token

    def notices(self, person: uuid.UUID) -> list[str]:
        rows = self.query(
            "SELECT kind FROM outgoing_emails WHERE user_id = %s AND NOT carries_link(kind) ORDER BY id", person
        )
        return [kind for (kind,) in rows]

    def lose_the_wait(self) -> None:
        self.query("UPDATE password_attempts SET blocked_until = NULL")
