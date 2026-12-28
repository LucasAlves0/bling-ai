"""Conferência da sessão em cada rota, e o cookie que a leva.

É uma dependência global: uma rota nova nasce protegida, e só deixa de ser se a tabela em
app/route_rules.py disser isso com todas as letras.
"""

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from functools import partial
from typing import Annotated, Any
from uuid import UUID

from fastapi import Request, Security
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader
from starlette.responses import Response

from app.access.capabilities import UNIT_NOT_SEPARATED, refusal
from app.access.context import ContextOver, Identity
from app.access.permissions import Access, AccessDenied, Permission
from app.access.sessions import CurrentSession, SessionIncomplete, Step, current_access, read_session
from app.bling_mcp import BlingConnection, BlingConnections, BlingReading
from app.business_rules.versions import RulesUnreadable, RulesVersion, current_rules
from app.config import AccessSettings
from app.database.engine import Database
from app.database.errors import DatabaseError, DatabaseUnavailable
from app.http_security import CONTEXT_HEADER, SESSION_COOKIE
from app.mcp_auth import ConnectionChanged
from app.route_rules import RouteAccess, RouteMap

logger = logging.getLogger("uvicorn.error")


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
    CONTEXT = "contexto_mudou"  # a aba está em uma sessão ou empresa que não é mais a deste navegador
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


def refuse_context() -> AccessRefused:
    return AccessRefused(
        409, Reason.CONTEXT, "A empresa ou a sessão mudou em outra aba, e nada foi feito aqui. Confira e tente de novo."
    )


async def explain_denied(request: Request, exc: AccessDenied) -> JSONResponse:
    """O guard já tinha aceitado a requisição: se a transação a recusa, o acesso mudou no meio dela."""
    if isinstance(exc, ContextOver):
        return await explain_refusal(request, await _why_over(request))
    return await explain_refusal(request, AccessRefused(403, Reason.NOT_ALLOWED, str(exc)))


async def _why_over(request: Request) -> AccessRefused:
    """Quem foi desligado ou saiu precisa entrar de novo. Dizer que a empresa mudou em outra aba o confundiria."""
    token = request.cookies.get(SESSION_COOKIE, "")
    try:
        current = await read_session(database_of(request), request.app.state.access, token, activity=False)
    except DatabaseError:  # a recusa já foi decidida: falta só a explicação
        return refuse_context()
    return refuse_context() if current.step.alive else refuse_step(current.step)


async def explain_unreadable_rules(_: Request, exc: RulesUnreadable) -> JSONResponse:
    logger.error("As regras de negócio gravadas não são reconhecidas.")
    return JSONResponse({"detail": str(exc), "motivo": Reason.UNAVAILABLE}, 503)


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


def only_whole_company(unit: UUID | None) -> None:
    """Recusa um recorte que o Bling não garante, antes de consultar qualquer coisa. Confira a permissão primeiro.

    Trazer os pedidos da empresa toda e esconder os das outras unidades depois não serve: a página, o total e a
    própria demora já contariam que eles existem.
    """
    if unit is not None:
        raise AccessRefused(422, Reason.REJECTED, UNIT_NOT_SEPARATED)


@dataclass(frozen=True)
class CompanyUse:
    """O uso da empresa por uma sessão, conferido no banco a cada pergunta. Rotas e chat passam por aqui.

    A resposta nunca é guardada: entre uma consulta e outra, a pessoa pode ter sido desligada.
    """

    database: Database
    settings: AccessSettings
    current: CurrentSession
    connections: BlingConnections

    async def require(self, permission: Permission) -> Access:
        """Recusa se a sessão acabou ou se o perfil ou a unidade não permitirem."""
        access = await self.access()
        if reason := refusal(access, permission):
            raise AccessRefused(403, Reason.NOT_ALLOWED, reason)
        return access

    async def connection(self, permission: Permission) -> BlingConnection:
        """A conexão da empresa desta sessão. É o único caminho até uma: ninguém a pede por identificador."""
        await self.require(permission)
        return self.connections.of(self.current.identity())

    async def run[T](
        self, permission: Permission, call: Callable[[BlingReading], Awaitable[T]], *, unit: UUID | None = None
    ) -> T:
        """Confere, consulta e confere de novo, sem transação aberta durante a espera.

        Sem a segunda conferência, quem fosse desligado enquanto o Bling responde ainda receberia os dados. E um
        total que começou em uma autorização e terminou em outra misturaria duas contas.
        """
        access = await self.require(permission)
        only_whole_company(unit)
        allowed = partial(still_allowed, self.database, self.settings, self.current, permission)
        # Quem confere a sessão é `allowed`, antes de cada consulta, e as duas perguntas em volta. A anotação e a
        # renovação do acesso são da empresa: não se perdem porque a pessoa foi para outra.
        reading = self.connections.of(Identity(access.user_id, access.company_id)).reading(allowed)
        try:
            async with reading.kept_open():
                result = await call(reading)
        except AccessDenied:  # o acesso acabou durante a espera, ou o vínculo, antes da leitura da conexão
            await self.require(permission)  # diz o motivo, se ele ainda puder ser lido
            raise refuse_step(Step.ENDED) from None
        await self.require(permission)
        if not await reading.is_current():
            raise AccessRefused(503, Reason.UNAVAILABLE, str(ConnectionChanged()))
        return result

    async def rules(self) -> RulesVersion:
        """As regras de negócio em vigor na empresa desta sessão. Uma consulta as lê uma vez e usa só estas."""
        await self.access()
        return await current_rules(self.database, self.current.identity())

    async def access(self) -> Access:
        return await read_access(self.database, self.settings, self.current)


async def read_access(database: Database, settings: AccessSettings, current: CurrentSession) -> Access:
    access = await current_access(database, settings, current)
    if access is None:  # inclusive se a sessão trocou de empresa: a pergunta leva a de antes
        raise refuse_step(Step.ENDED)
    return access


async def still_allowed(
    database: Database, settings: AccessSettings, current: CurrentSession, permission: Permission
) -> bool:
    """Para quem já não tem uma requisição a recusar: o fim da sessão é um não."""
    try:
        access = await read_access(database, settings, current)
    except AccessRefused:
        return False
    return refusal(access, permission) is None


def company_use(request: Request) -> CompanyUse:
    state = request.app.state
    return CompanyUse(database_of(request), state.access, request.state.session, state.bling)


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
        # Antes de qualquer consulta ou efeito. O cookie é do navegador inteiro: sozinho, ele leva o pedido de uma aba
        # parada em uma empresa para a empresa em que outra aba acabou de entrar.
        if not rule.without_context and request.headers.get(CONTEXT_HEADER) != current.context:
            raise refuse_context()
        if rule.recent_password and not current.password_is_recent:
            raise AccessRefused(403, Reason.PASSWORD, "Confirme sua senha para continuar.")
        if rule.permission is not None:
            access = await read_access(database, self._settings, current)
            if reason := refusal(access, rule.permission):
                raise AccessRefused(403, Reason.NOT_ALLOWED, reason)
        request.state.session = current


# Só descreve o cabeçalho em /docs, para quem testa a API por lá. Quem o confere é o guard.
_CONTEXT = APIKeyHeader(name=CONTEXT_HEADER, auto_error=False, description="O `contexto` de GET /sessao.")


async def guard_every_route(request: Request, _: Annotated[str | None, Security(_CONTEXT)] = None) -> None:
    """A dependência global. O guard só existe depois de a tabela ser conferida com todas as rotas."""
    await request.app.state.guard(request)
