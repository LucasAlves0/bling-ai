"""Sessões fictícias sobre as pessoas de access_support, com o tempo controlado pelo teste."""

import uuid

import psycopg
from access_support import ANA, FABIO, A, B
from invitation_support import PASSWORD, SETTINGS, InvitationTestCase

from app.access import sessions
from app.access.sessions import CurrentSession, OpenedSession, SignOut, Step
from app.access.tokens import hash_token
from app.config import AdminDatabase

LIMITS = {  # em bilionésimos de dólar, menos o último; folgados, para quem não testa o orçamento
    "question_limit": 10**9,
    "person_day_limit": 10**10,
    "company_day_limit": 10**10,
    "company_month_limit": 10**11,
    "person_minute_calls": 60,
}


def approve(case, company=A, *models: str, enabled: bool = True, fallback: bool = False, **limits: int) -> None:
    """Deixa a empresa como se o proprietário tivesse aprovado `models` e um orçamento. Sem nenhum, o simulado."""
    values = {"enabled": enabled, "fallback": fallback, "models": list(models or ("simulado",)), **LIMITS, **limits}
    case.query("DELETE FROM assistant_settings WHERE company_id = %s", company)
    names, places = ", ".join(values), ", %s" * len(values)
    insert = f"INSERT INTO assistant_settings (company_id, version, changed_at, {names}) VALUES (%s, 1, now(){places})"  # noqa: S608
    case.query(insert, company, *values.values())


_CONTEXTS: dict[str, str] = {}
_running: list["SessionTestCase"] = []


def context_of(code: str) -> str:
    """O que uma aba que acabou de perguntar por esta sessão saberia dela. Vazio para um código que não existe.

    Lido por fora, para um teste que conta ou interrompe consultas não encontrar uma a mais, e desfeito, porque ler uma
    sessão vencida a encerra. Só a de uma sessão pronta é guardada: durante a entrada, cada etapa pode mudá-la. Quem
    testa a aba parada é test_company_context.py.
    """
    if code in _CONTEXTS or not code or not _running:
        return _CONTEXTS.get(code, "")
    with psycopg.connect(**_running[-1].settings(AdminDatabase).connection("contexto")) as connection:
        step, session, person, company, epoch = connection.execute(
            "SELECT step, session_id, user_id, company_id, epoch FROM read_session(%s, false, 30, 60)",
            [hash_token(code)],
        ).fetchone()
        connection.rollback()
    step = Step(step)
    if not step.alive:
        return ""
    context = CurrentSession(step, session, person, company if step.identified else None, epoch=epoch).context
    if step is Step.READY:
        _CONTEXTS[code] = context
    return context


class SessionTestCase(InvitationTestCase):
    """Ana só está em A. Fábio é vendedor em A e gerente em B."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        _running.append(self)
        self.addCleanup(_running.remove, self)
        self.backdate_links()

    def backdate_links(self) -> None:
        """Vínculos antigos, para `age` poder recuar as sessões. Só sem os gatilhos: eles desfazem isto."""
        self.query(
            "SET session_replication_role = replica; "
            "UPDATE company_memberships SET access_since = access_since - interval '30 days'; "
            "SET session_replication_role = DEFAULT"
        )

    def email(self, person: uuid.UUID) -> str:
        return self.value("SELECT email FROM users WHERE id = %s", person)

    async def enter(self, person: uuid.UUID, company: uuid.UUID | None = None, database=None) -> str:
        """O código de uma sessão nova, já na empresa pedida."""
        database = database or self.database
        opened = await sessions.open_session(database, SETTINGS, self.email(person), PASSWORD)
        if company is None or opened.step is Step.READY:
            return opened.token
        return (await self.choose(opened.token, company, database)).token

    async def choose(self, token: str, company: uuid.UUID, database=None) -> OpenedSession | None:
        return await sessions.choose_company(database or self.database, SETTINGS, token, company)

    async def read(self, token: str, activity: bool = True, database=None) -> CurrentSession:
        return await sessions.read_session(database or self.database, SETTINGS, token, activity=activity)

    async def leave(self, token: str, database=None) -> SignOut:
        return await sessions.close_session(database or self.database, SETTINGS, token)

    async def leave_all(self, token: str, database=None) -> int:
        return await sessions.close_all_sessions(database or self.database, SETTINGS, token)

    async def step(self, token: str, database=None) -> Step:
        return (await self.read(token, False, database)).step

    async def steps(self, *tokens: str) -> list[Step]:
        return [await self.step(token) for token in tokens]

    def age(self, token: str, idle: float = 0, total: float = 0) -> None:
        """Como se a sessão tivesse sido aberta há `total` minutos e usada há `idle`. Sem esperar."""
        self.query(
            "WITH m AS (SELECT clock_timestamp() - %s * interval '1 minute' AS opened, "
            "                  clock_timestamp() - %s * interval '1 minute' AS used) "
            "UPDATE sessions SET created_at = m.opened, password_confirmed_at = m.opened, "
            "last_activity_at = least(m.used, m.opened + interval '12 hours'), "
            "expires_at = m.opened + interval '12 hours' FROM m WHERE token_hash = %s",
            max(idle, total),
            idle,
            hash_token(token),
        )

    def retire(self, token: str, seconds: float) -> None:
        """Como se todas as trocas de código desta sessão tivessem sido feitas `seconds` antes."""
        self.query(
            "UPDATE sessions SET retired_at = ARRAY(SELECT at - %s * interval '1 second' "
            "FROM unnest(retired_at) WITH ORDINALITY AS r (at, n) ORDER BY n) WHERE token_hash = %s",
            seconds,
            hash_token(token),
        )

    def row(self, token: str, columns: str) -> tuple:
        return self.query(f"SELECT {columns} FROM sessions WHERE token_hash = %s", hash_token(token))[0]  # noqa: S608

    def reason(self, token: str) -> str | None:
        return self.row(token, "end_reason")[0]

    def trail(self, person: uuid.UUID) -> list[tuple[str, str]]:
        return self.query("SELECT action, outcome FROM account_events WHERE user_id = %s ORDER BY id", person)


__all__ = ["ANA", "FABIO", "SETTINGS", "A", "B", "SessionTestCase"]
