"""Entrar, comprovar o e-mail, escolher a empresa, confirmar a senha e sair.

O código da sessão só existe no cookie: nunca em uma resposta, em um endereço ou no log. O pedido diz o
e-mail e a senha, ou a empresa desejada. Quem é a pessoa e o que ela pode vem sempre do banco.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field, SecretStr, StringConstraints

from app.access.accounts import InvalidEmail, SignInRefused, TooManyAttempts
from app.access.context import load_profile
from app.access.email_proof import ProofLimit, ProofRefused, delivery, prove, request_proof
from app.access.invitations import Delivery
from app.access.passwords import PasswordsBusy
from app.access.permissions import AccessDenied, Role
from app.access.sessions import (
    CodeReplaced,
    CurrentSession,
    OpenedSession,
    ReauthenticationRequired,
    SessionIncomplete,
    SignOut,
    Step,
    choose_company,
    close_all_sessions,
    close_session,
    confirm_identity,
    open_session,
)
from app.http_security import SESSION_COOKIE
from app.routers.guard import (
    AccessRefused,
    Reason,
    clear_session_cookie,
    commercial_refusal,
    database_of,
    refuse_step,
    set_session_cookie,
)

router = APIRouter(prefix="/sessao", tags=["sessão"])

Password = Annotated[SecretStr, Field(min_length=1, max_length=1000)]
StepName = Literal["email", "empresa", "pronta"]
_STEPS: dict[Step, StepName] = {Step.EMAIL: "email", Step.COMPANY: "empresa", Step.READY: "pronta"}


class SignIn(BaseModel):
    email: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=254)]
    senha: Password


class CompanyChoice(BaseModel):
    empresa: UUID


class PasswordAgain(BaseModel):
    senha: Password
    empresa: UUID | None = Field(None, description="Onde continuar. Sem ela, na empresa atual.")


class Entered(BaseModel):
    etapa: StepName


class CompanyLink(BaseModel):
    id: UUID
    nome: str
    perfil: Role


class EmailCode(BaseModel):
    codigo: Annotated[SecretStr, Field(max_length=200)]


class ProofRequested(BaseModel):
    resultado: Literal["pedido"] = "pedido"


class SessionView(BaseModel):
    """Antes de a pessoa provar quem é, só a etapa, o e-mail que ela digitou e a situação do envio."""

    etapa: StepName
    email: str
    expira_em: datetime
    envio: Delivery | None = Field(None, description="Do último link pedido, na etapa do e-mail.")
    nome: str | None = None
    empresa: CompanyLink | None = Field(None, description="A escolhida nesta sessão.")
    empresas: list[CompanyLink] = Field([], description="Todas as da própria pessoa.")
    impedimento: str | None = Field(None, description="Por que esta pessoa não consulta pedidos; null se puder.")


class Left(BaseModel):
    resultado: Literal["encerrada", "vencida", "ja_encerrada", "nenhuma"]


class LeftEverywhere(BaseModel):
    encerradas: int


_LEFT = {
    SignOut.CLOSED: "encerrada",
    SignOut.EXPIRED: "vencida",
    SignOut.ENDED: "ja_encerrada",
    SignOut.NONE: "nenhuma",
}


@contextmanager
def _explained(refused_status: int) -> Iterator[None]:
    """As recusas de senha e de sessão, com a espera quando houver uma."""
    try:
        yield
    except InvalidEmail as exc:
        raise AccessRefused(422, Reason.REFUSED, str(exc)) from None
    except SignInRefused as exc:
        raise AccessRefused(refused_status, Reason.REFUSED, str(exc), wait=exc.seconds) from None
    except TooManyAttempts as exc:
        raise AccessRefused(429, Reason.WAIT, str(exc), wait=exc.seconds) from None
    except ProofLimit as exc:
        raise AccessRefused(429, Reason.WAIT, str(exc)) from None
    except ProofRefused as exc:
        raise AccessRefused(410 if exc.expired else 403, Reason.LINK, str(exc)) from None
    except PasswordsBusy as exc:
        raise AccessRefused(503, Reason.BUSY, str(exc), wait=5) from None
    except SessionIncomplete as exc:
        raise refuse_step(exc.step) from None
    except ReauthenticationRequired:
        raise AccessRefused(
            403, Reason.PASSWORD, "Seu acesso a esta empresa mudou. Confirme sua senha para usá-la."
        ) from None
    except CodeReplaced as exc:
        raise AccessRefused(409, Reason.CHANGED, str(exc)) from None


def _enter(response: Response, opened: OpenedSession) -> Entered:
    set_session_cookie(response, opened.token)
    return Entered(etapa=_step_name(opened.step))


def _step_name(step: Step) -> StepName:
    if step not in _STEPS:
        raise refuse_step(step)  # uma etapa de uma entrega futura: não há tela para ela
    return _STEPS[step]


@router.post("")
async def sign_in(answer: SignIn, request: Request, response: Response) -> Entered:
    """Abre uma sessão e encerra a que este navegador já tinha."""
    with _explained(refused_status=401):
        opened = await open_session(
            database_of(request),
            request.app.state.access,
            answer.email,
            answer.senha.get_secret_value(),
            previous=request.cookies.get(SESSION_COOKIE, ""),
        )
    return _enter(response, opened)


@router.get("")
async def current(request: Request) -> SessionView:
    """Quem entrou, onde está e até quando. A página pergunta sozinha: não conta como atividade."""
    session: CurrentSession = request.state.session
    try:
        profile = await load_profile(database_of(request), session.user_id)
    except AccessDenied:
        raise refuse_step(Step.ENDED) from None
    if not session.step.identified:
        sent = await delivery(database_of(request), session.user_id) if session.step is Step.EMAIL else None
        return SessionView(
            etapa=_step_name(session.step), email=profile.email, expira_em=session.expires_at, envio=sent
        )
    companies = [CompanyLink(id=row.id, nome=row.name, perfil=row.role) for row in profile.companies]
    chosen = next((company for company in companies if company.id == session.company_id), None)
    if chosen is None and session.step is Step.READY:
        # O acesso acabou entre a conferência da sessão e esta leitura. O banco já a encerrou.
        raise refuse_step(Step.ENDED)
    return SessionView(
        etapa=_step_name(session.step),
        nome=profile.name,
        email=profile.email,
        empresa=chosen,
        empresas=companies,
        impedimento=commercial_refusal(request.app.state.access, session) if session.step is Step.READY else None,
        expira_em=session.expires_at,
    )


@router.post("/email/envio", status_code=202)
async def request_link(request: Request) -> ProofRequested:
    """Pede o link ao endereço da conta desta sessão. A resposta nunca traz o link."""
    with _explained(refused_status=403):
        await request_proof(database_of(request), request.app.state.access, request.cookies.get(SESSION_COOKIE, ""))
    return ProofRequested()


@router.post("/email/confirmacao")
async def confirm_email(answer: EmailCode, request: Request, response: Response) -> Entered:
    """O código vem no corpo, depois de um clique: abrir o link, sozinho, não confirma nada."""
    with _explained(refused_status=403):
        opened = await prove(
            database_of(request),
            request.app.state.access,
            request.cookies.get(SESSION_COOKIE, ""),
            answer.codigo.get_secret_value(),
        )
    return _enter(response, opened)


@router.post("/empresa")
async def choose(choice: CompanyChoice, request: Request, response: Response) -> Entered:
    """Entra em uma empresa ou troca de empresa. O código da sessão muda; o prazo total, não."""
    token = request.cookies.get(SESSION_COOKIE, "")
    with _explained(refused_status=403):
        opened = await choose_company(database_of(request), request.app.state.access, token, choice.empresa)
    if opened is None:
        # A mesma resposta para uma empresa que não existe.
        raise AccessRefused(403, Reason.NOT_ALLOWED, "Você não tem acesso a esta empresa.")
    return _enter(response, opened)


@router.post("/confirmacao")
async def confirm(answer: PasswordAgain, request: Request, response: Response) -> Entered:
    """A senha de novo: uma sessão nova no lugar desta. Só a pessoa desta sessão serve."""
    session: CurrentSession = request.state.session
    with _explained(refused_status=403):
        opened = await confirm_identity(
            database_of(request),
            request.app.state.access,
            request.cookies.get(SESSION_COOKIE, ""),
            answer.senha.get_secret_value(),
            answer.empresa or session.company_id,
        )
    return _enter(response, opened)


@router.post("/saida")
async def leave(request: Request, response: Response) -> Left:
    """Só apaga o cookie depois de o banco responder: sem isso, a página não poderia tentar de novo."""
    found = await close_session(database_of(request), request.app.state.access, request.cookies.get(SESSION_COOKIE, ""))
    clear_session_cookie(response)
    return Left(resultado=_LEFT[found])


@router.post("/saida-geral")
async def leave_everywhere(request: Request, response: Response) -> LeftEverywhere:
    """Encerra as sessões da pessoa em todos os aparelhos. Sem o código atual, nada muda e a resposta diz."""
    with _explained(refused_status=403):
        total = await close_all_sessions(
            database_of(request), request.app.state.access, request.cookies.get(SESSION_COOKIE, "")
        )
    clear_session_cookie(response)
    return LeftEverywhere(encerradas=total)
