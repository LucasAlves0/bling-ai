"""Conferência da sessão em cada rota, e o cookie que a leva.

AINDA NÃO ESTÁ LIGADA: a aplicação não usa `SessionGuard` antes da entrega 4.2.2, que precisa também
do login e da regra do proprietário. Os testes a exercitam em uma aplicação só deles.
"""

from collections.abc import Awaitable, Callable

from fastapi import HTTPException, Request
from starlette.responses import Response

from app.access.context import Identity
from app.access.sessions import SessionIncomplete, Step, read_session
from app.config import AccessSettings
from app.database.engine import Database
from app.database.errors import DatabaseUnavailable
from app.http_security import SESSION_COOKIE
from app.route_rules import RouteAccess, RouteMap

# Decide se a pessoa alcança as rotas comerciais. Sem valor padrão: não dá para ligar a conferência
# sem escolher essa regra.
CommercialCheck = Callable[[Database, Identity], Awaitable[bool]]


def set_session_cookie(response: Response, token: str) -> None:
    # Sem prazo no cookie: quem decide a validade é o banco. Sem Domain, que o prefixo __Host- proíbe.
    response.set_cookie(SESSION_COOKIE, token, path="/", secure=True, httponly=True, samesite="lax")


def clear_session_cookie(response: Response) -> None:
    # Com os mesmos atributos: sem Secure, o Chrome ignora a ordem de apagar um cookie __Host-.
    response.delete_cookie(SESSION_COOKIE, path="/", secure=True, httponly=True, samesite="lax")


class SessionGuard:
    """Dependência global da aplicação. Recusa o que não estiver previsto, inclusive etapas novas."""

    def __init__(self, routes: RouteMap, settings: AccessSettings, commercial: CommercialCheck) -> None:
        self._routes, self._settings, self._commercial = routes, settings, commercial

    async def __call__(self, request: Request) -> None:
        rule = self._routes.find(request.scope.get("route"), request.method)
        if rule is None:
            raise HTTPException(403, "Rota sem classificação de acesso.")
        if not rule.needs_session:
            return
        database: Database | None = request.app.state.database
        if database is None:
            raise DatabaseUnavailable()  # 503: sem banco não há como conferir, então não há acesso
        if rule.access is RouteAccess.LEAVING:
            # Sem `request.state.session`: quem sai não ganha identidade. A origem já foi conferida por
            # SameOriginMiddleware, que a exige de toda ação que traga o cookie.
            return
        token = request.cookies.get(SESSION_COOKIE, "")
        current = await read_session(database, self._settings, token, activity=rule.activity)
        if not current.step.alive:
            # O cookie não é apagado aqui: uma consulta automática que saiu com o código anterior
            # apagaria o novo, que a página acabou de receber.
            raise HTTPException(401, str(SessionIncomplete(current.step)))
        if rule.access is not RouteAccess.ANY_SESSION and current.step is not Step.READY:
            raise HTTPException(403, str(SessionIncomplete(current.step)))
        if rule.recent_password and not current.password_is_recent:
            raise HTTPException(403, "Confirme sua senha para continuar.")
        if rule.access is RouteAccess.COMMERCIAL and not await self._commercial(database, current.identity()):
            raise HTTPException(403, "Você não tem permissão para esta operação.")
        request.state.session = current
