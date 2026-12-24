"""Conferência da sessão em cada rota, e o cookie que a leva.

É uma dependência global: uma rota nova nasce protegida, e só deixa de ser se a tabela em
app/route_rules.py disser isso com todas as letras.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.responses import Response

from app.access.capabilities import refusal
from app.access.permissions import Access, Permission
from app.access.sessions import CurrentSession, SessionIncomplete, Step, current_access, read_session
from app.config import AccessSettings
from app.database.engine import Database
from app.database.errors import DatabaseUnavailable
from app.http_security import SESSION_COOKIE
from app.route_rules import RouteAccess, RouteMap


class Reason(StrEnum):
    """O que a página faz com uma recusa. A frase é para a pessoa; isto, para o código."""

    NO_SESSION = "sem_sessao"
    EXPIRED = "sessao_vencida"
    ENDED = "sessao_encerrada"
    COMPANY = "escolher_empresa"
    EMAIL = "confirmar_email"
    FACTOR = "segundo_fator"
    ENROLLMENT = "cadastrar_fator"
    DONE = "etapa_concluida"
    INCOMPLETE = "entrada_incompleta"
    PASSWORD = "confirmar_senha"  # noqa: S105 (não é uma senha)
    NOT_ALLOWED = "sem_permissao"
    CHANGED = "sessao_mudou"
    REFUSED = "senha_recusada"
    WEAK = "senha_fraca"
    LINK = "link_recusado"
    CODE = "codigo_recusado"
    CONFLICT = "nao_se_aplica"
    REJECTED = "corrigir"  # a frase diz o que falta ou o que impede
    UNAVAILABLE = "indisponivel"
    WAIT = "aguardar"
    BUSY = "ocupado"


class AccessRefused(Exception):
    def __init__(self, status_code: int, reason: Reason, detail: str, *, wait: int = 0) -> None:
        self.status_code, self.reason, self.detail, self.wait = status_code, reason, detail, wait
        super().__init__(detail)


async def explain_refusal(_: Request, exc: AccessRefused) -> JSONResponse:
    body: dict[str, Any] = {"detail": exc.detail, "motivo": exc.reason}
    headers = None
    if exc.wait:
        body["espera"] = exc.wait
        headers = {"Retry-After": str(exc.wait)}
    return JSONResponse(body, exc.status_code, headers)


_WITHOUT_SESSION = {Step.EXPIRED: Reason.EXPIRED, Step.ENDED: Reason.ENDED}
_UNFINISHED = {
    Step.EMAIL: Reason.EMAIL,
    Step.SECOND_FACTOR: Reason.FACTOR,
    Step.ENROLLMENT: Reason.ENROLLMENT,
    Step.COMPANY: Reason.COMPANY,
}


def refuse_step(step: Step) -> AccessRefused:
    """O cookie não é apagado aqui: uma consulta automática que saiu com o código anterior apagaria o
    novo, que a página acabou de receber."""
    detail = str(SessionIncomplete(step))
    if not step.alive:
        return AccessRefused(401, _WITHOUT_SESSION.get(step, Reason.NO_SESSION), detail)
    return AccessRefused(403, _UNFINISHED.get(step, Reason.INCOMPLETE), detail)


@dataclass(frozen=True)
class CompanyUse:
    """O uso da empresa por uma sessão, conferido no banco a cada pergunta. Rotas e chat passam por aqui.

    A resposta nunca é guardada: entre uma consulta e outra, a pessoa pode ter sido desligada.
    """

    database: Database
    settings: AccessSettings
    current: CurrentSession

    async def require(self, permission: Permission) -> Access:
        """Recusa se a sessão acabou ou se o perfil, a unidade ou a conexão da empresa não permitirem."""
        access = await self.access()
        if reason := refusal(access, permission, self.settings.bling_company):
            raise AccessRefused(403, Reason.NOT_ALLOWED, reason)
        return access

    async def allows(self, permission: Permission) -> bool:
        return refusal(await self.access(), permission, self.settings.bling_company) is None

    async def run[T](self, permission: Permission, call: Callable[[], Awaitable[T]]) -> T:
        """Confere, consulta e confere de novo, sem transação aberta durante a espera.

        Sem a segunda conferência, quem fosse desligado enquanto o Bling responde ainda receberia os dados.
        """
        await self.require(permission)
        result = await call()
        await self.require(permission)
        return result

    async def access(self) -> Access:
        access = await current_access(self.database, self.settings, self.current)
        if access is None:
            raise refuse_step(Step.ENDED)
        return access


async def still_allowed(
    database: Database, settings: AccessSettings, current: CurrentSession, permission: Permission
) -> bool:
    """O mesmo que `CompanyUse.allows`, para quem já não tem uma requisição a recusar: o fim da sessão é um não."""
    try:
        return await CompanyUse(database, settings, current).allows(permission)
    except AccessRefused:
        return False


def company_use(request: Request) -> CompanyUse:
    return CompanyUse(database_of(request), request.app.state.access, request.state.session)


def set_session_cookie(response: Response, token: str) -> None:
    # Sem prazo no cookie: quem decide a validade é o banco. Sem Domain, que o prefixo __Host- proíbe.
    response.set_cookie(SESSION_COOKIE, token, path="/", secure=True, httponly=True, samesite="lax")


def clear_session_cookie(response: Response) -> None:
    # Com os mesmos atributos: sem Secure, o Chrome ignora a ordem de apagar um cookie __Host-.
    response.delete_cookie(SESSION_COOKIE, path="/", secure=True, httponly=True, samesite="lax")


def database_of(request: Request) -> Database:
    database: Database | None = request.app.state.database
    if database is None:
        raise DatabaseUnavailable()  # 503: sem banco não há como conferir, então não há acesso
    return database


class SessionGuard:
    """Recusa o que não estiver previsto, inclusive etapas novas."""

    def __init__(self, routes: RouteMap, settings: AccessSettings) -> None:
        self._routes, self._settings = routes, settings

    async def __call__(self, request: Request) -> None:
        rule = self._routes.find(request.scope.get("route"), request.method)
        if rule is None:
            raise AccessRefused(403, Reason.NOT_ALLOWED, "Rota sem classificação de acesso.")
        if not rule.needs_session:
            return
        database = database_of(request)
        if rule.access is RouteAccess.LEAVING:
            # Sem `request.state.session`: quem sai não ganha identidade. A origem já foi conferida por
            # SameOriginMiddleware, que a exige de toda ação que traga o cookie.
            return
        token = request.cookies.get(SESSION_COOKIE, "")
        current = await read_session(database, self._settings, token, activity=rule.activity)
        allowed = rule.steps or {Step.READY}
        if current.step not in allowed:
            if current.step is Step.READY:  # um botão antigo em outra aba: a pessoa já passou por ali
                raise AccessRefused(409, Reason.DONE, "Esta etapa da entrada já foi concluída.")
            raise refuse_step(current.step)
        if rule.recent_password and not current.password_is_recent:
            raise AccessRefused(403, Reason.PASSWORD, "Confirme sua senha para continuar.")
        if rule.permission is not None:
            await CompanyUse(database, self._settings, current).require(rule.permission)
        request.state.session = current


async def guard_every_route(request: Request) -> None:
    """A dependência global. O guard só existe depois de a tabela ser conferida com todas as rotas."""
    await request.app.state.guard(request)
