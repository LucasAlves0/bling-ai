"""Entrar, comprovar o e-mail, apresentar o segundo fator, escolher a empresa, confirmar a senha e sair.

O código da sessão só existe no cookie: nunca em uma resposta, em um endereço ou no log. O pedido diz o
e-mail e a senha, ou a empresa desejada. Quem é a pessoa e o que ela pode vem sempre do banco.
"""

from collections.abc import Iterator
from contextlib import contextmanager, suppress
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field, SecretStr, StringConstraints

from app.access.accounts import InvalidEmail, SignInRefused, TooManyAttempts, normalize_email
from app.access.capabilities import capabilities, refusal
from app.access.context import load_profile
from app.access.email_proof import ProofLimit, ProofRefused, delivery, prove, request_proof
from app.access.factor_keys import FactorUnavailable
from app.access.factors import (
    FactorChange,
    FactorRefused,
    ProofNeeded,
    activate,
    confirm_saved,
    factor_state,
    present,
    remove,
    renew_codes,
    start,
)
from app.access.invitations import Delivery
from app.access.links import selectable_units
from app.access.origins import watched
from app.access.own_account import EmailTaken, SameEmail, read_preferences
from app.access.passwords import PasswordRejected, PasswordsBusy
from app.access.permissions import Access, AccessDenied, Permission, Reach, Role
from app.access.recovery import FactorRequired, ResetRefused, change_password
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
from app.access.units import own_units
from app.http_security import SESSION_COOKIE
from app.routers.guard import (
    AccessRefused,
    Reason,
    clear_session_cookie,
    company_use,
    database_of,
    refuse_step,
    set_session_cookie,
)

router = APIRouter(prefix="/sessao", tags=["sessão"])

Password = Annotated[SecretStr, Field(min_length=1, max_length=1000)]
FactorCode = Annotated[SecretStr, Field(min_length=1, max_length=60)]
Theme = Literal["light", "dark", "auto"]
StepName = Literal["email", "segundo_fator", "cadastro_fator", "empresa", "pronta"]
_STEPS: dict[Step, StepName] = {
    Step.EMAIL: "email",
    Step.SECOND_FACTOR: "segundo_fator",
    Step.ENROLLMENT: "cadastro_fator",
    Step.COMPANY: "empresa",
    Step.READY: "pronta",
}


class SignIn(BaseModel):
    email: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=254)]
    senha: Password


class NewPassword(BaseModel):
    senha: Password = Field(description="A atual.")
    nova_senha: Password
    codigo: FactorCode | None = Field(None, description="O segundo fator, de quem o tem.")


class CompanyChoice(BaseModel):
    empresa: UUID


class PasswordAgain(BaseModel):
    senha: Password
    empresa: UUID | None = Field(None, description="Onde continuar. Sem ela, na empresa atual.")
    codigo: FactorCode | None = Field(None, description="O segundo fator, de quem o tem.")


class Entered(BaseModel):
    etapa: StepName


class PasswordChange(Entered):
    trocada: bool = Field(description="Falso se faltou confirmar o segundo fator: a senha continua a mesma.")


class CompanyLink(BaseModel):
    id: UUID
    nome: str
    perfil: Role


class EmailCode(BaseModel):
    codigo: Annotated[SecretStr, Field(max_length=200)]


class ProofRequested(BaseModel):
    resultado: Literal["pedido"] = "pedido"


class FactorAnswer(BaseModel):
    codigo: FactorCode = Field(description="Seis números do aplicativo ou, ao entrar, um código de emergência.")


class FactorPresented(FactorAnswer):
    perdi_o_aparelho: bool = Field(False, description="Com um código de emergência, exige cadastrar outro aparelho.")


class FactorView(BaseModel):
    ativo: bool
    obrigatorio: bool = Field(description="O perfil em alguma das empresas exige.")
    codigos_restantes: int
    codigos_guardados: bool = Field(description="A pessoa disse que guardou os códigos de emergência atuais.")


class QrCode(BaseModel):
    lado: int
    tracado: str = Field(description="Os quadrados escuros, como o atributo d de um path do SVG.")


class FactorKey(BaseModel):
    """Aparece só nesta resposta. A chave é o mesmo conteúdo do QR, para digitar."""

    chave: str
    qr: QrCode


class RecoveryCodes(BaseModel):
    codigos: list[str] = Field(description="Só aparecem nesta resposta.")


class CodesSaved(BaseModel):
    resultado: Literal["registrado"] = "registrado"


class FactorEnabled(Entered, RecoveryCodes):
    pass


class PreferencesView(BaseModel):
    """Como a própria pessoa prefere usar a página, em qualquer aparelho."""

    tema: Theme
    enter_envia: bool


class UnitChoice(BaseModel):
    id: UUID
    nome: str


class SalesScope(BaseModel):
    empresa_toda: bool
    unidades: list[UnitChoice] = Field(
        description="As que podem ser escolhidas. Vazia enquanto o Bling não separar os pedidos por unidade."
    )


class SessionView(BaseModel):
    """Antes de a pessoa provar quem é, só a etapa, o e-mail que ela digitou e a situação do envio."""

    etapa: StepName
    contexto: str = Field(description="A página o envia no cabeçalho Teseu-Contexto. Muda com a sessão e a empresa.")
    email: str
    expira_em: datetime
    envio: Delivery | None = Field(None, description="Do último link pedido, na etapa do e-mail.")
    nome: str | None = None
    empresa: CompanyLink | None = Field(None, description="A escolhida nesta sessão.")
    unidades: list[str] = Field([], description="Onde a pessoa atua. Vazia para quem alcança a empresa toda.")
    empresas: list[CompanyLink] = Field([], description="Todas as da própria pessoa.")
    fator: FactorView | None = Field(None, description="A verificação em duas etapas da própria pessoa.")
    preferencias: PreferencesView | None = Field(None, description="Só depois de a pessoa provar quem é.")
    recorte: SalesScope | None = Field(None, description="O que esta pessoa pode ver dos pedidos; null se nada.")
    pode: list[str] = Field([], description="O que a página deve oferecer. Cada rota confere a permissão de novo.")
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
def explained(refused_status: int) -> Iterator[None]:
    """As recusas de senha e de sessão, com a espera quando houver uma."""
    try:
        yield
    except (InvalidEmail, SameEmail) as exc:
        raise AccessRefused(422, Reason.REFUSED, str(exc)) from None
    except SignInRefused as exc:
        raise AccessRefused(refused_status, Reason.REFUSED, str(exc), wait=exc.seconds) from None
    except TooManyAttempts as exc:
        raise AccessRefused(429, Reason.WAIT, str(exc), wait=exc.seconds) from None
    except ProofLimit as exc:
        raise AccessRefused(429, Reason.WAIT, str(exc)) from None
    except ProofRefused as exc:
        raise AccessRefused(410 if exc.expired else 403, Reason.LINK, str(exc)) from None
    except ResetRefused as exc:
        raise AccessRefused(410 if exc.expired else 404, Reason.LINK, str(exc)) from None
    except PasswordRejected as exc:
        raise AccessRefused(422, Reason.WEAK, str(exc)) from None
    except FactorRequired as exc:
        raise AccessRefused(403, Reason.FACTOR, str(exc)) from None
    except FactorRefused as exc:
        raise AccessRefused(403, Reason.CODE, str(exc), wait=exc.seconds) from None
    except (FactorChange, EmailTaken) as exc:
        raise AccessRefused(409, Reason.CONFLICT, str(exc)) from None
    except ProofNeeded as exc:
        raise AccessRefused(403, Reason.PASSWORD, str(exc)) from None
    except FactorUnavailable as exc:
        raise AccessRefused(503, Reason.UNAVAILABLE, str(exc)) from None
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


def enter(response: Response, opened: OpenedSession) -> Entered:
    set_session_cookie(response, opened.token)
    return Entered(etapa=_step_name(opened.step))


def _step_name(step: Step) -> StepName:
    if step not in _STEPS:
        raise refuse_step(step)  # uma etapa de uma entrega futura: não há tela para ela
    return _STEPS[step]


def _token(request: Request) -> str:
    return request.cookies.get(SESSION_COOKIE, "")


@router.post("")
async def sign_in(answer: SignIn, request: Request, response: Response) -> Entered:
    """Abre uma sessão e encerra a que este navegador já tinha."""
    with explained(refused_status=401):
        database, settings = database_of(request), request.app.state.access
        async with watched(database, settings, request, f"email:{normalize_email(answer.email)}"):
            opened = await open_session(
                database, settings, answer.email, answer.senha.get_secret_value(), previous=_token(request)
            )
    return enter(response, opened)


async def _scope(request: Request, access: Access) -> SalesScope | None:
    if refusal(access, Permission.VIEW_ORDERS) is not None:
        return None
    try:
        units = await selectable_units(database_of(request), request.state.session.identity())
    except AccessDenied:
        raise refuse_step(Step.ENDED) from None
    return SalesScope(
        empresa_toda=access.allows(Permission.VIEW_ORDERS),
        unidades=[UnitChoice(id=unit.id, nome=unit.name) for unit in units],
    )


async def _places(request: Request, access: Access) -> list[str]:
    if access.reach(Permission.VIEW_STOCK) is not Reach.UNITS:
        return []
    try:
        return await own_units(database_of(request), request.state.session.identity())
    except AccessDenied:  # acabou entre as duas leituras
        raise refuse_step(Step.ENDED) from None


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
            etapa=_step_name(session.step),
            contexto=session.context,
            email=profile.email,
            expira_em=session.expires_at,
            envio=sent,
        )
    protection = await factor_state(database_of(request), session.user_id)
    companies = [CompanyLink(id=row.id, nome=row.name, perfil=row.role) for row in profile.companies]
    chosen = next((company for company in companies if company.id == session.company_id), None)
    if chosen is None and session.step is Step.READY:
        # O acesso acabou entre a conferência da sessão e esta leitura. O banco já a encerrou.
        raise refuse_step(Step.ENDED)
    chosen_ways = await read_preferences(database_of(request), request.app.state.access, _token(request))
    may, obstacle, places, scope = [], None, [], None
    if session.step is Step.READY:
        access = await company_use(request).access()
        may = capabilities(access)
        if request.app.state.assistant is not None and "chat" in may:
            may.append("conversas")
        if request.app.state.knowledge.enabled and "chat" in may:
            may.append("base")  # com a base desligada, a área não aparece
        obstacle = refusal(access, Permission.VIEW_ORDERS)
        places = await _places(request, access)
        scope = await _scope(request, access)
    return SessionView(
        etapa=_step_name(session.step),
        contexto=session.context,
        nome=profile.name,
        email=profile.email,
        empresa=chosen,
        unidades=places,
        empresas=companies,
        fator=FactorView(
            ativo=protection.enabled,
            obrigatorio=protection.required,
            codigos_restantes=protection.codes_left,
            codigos_guardados=protection.codes_saved,
        ),
        preferencias=PreferencesView(tema=chosen_ways.theme, enter_envia=chosen_ways.enter_sends),
        recorte=scope,
        pode=may,
        impedimento=obstacle,
        expira_em=session.expires_at,
    )


@router.post("/email/envio", status_code=202)
async def request_link(request: Request) -> ProofRequested:
    """Pede o link ao endereço da conta desta sessão. A resposta nunca traz o link."""
    with explained(refused_status=403):
        await request_proof(database_of(request), request.app.state.access, _token(request))
    return ProofRequested()


@router.post("/email/confirmacao")
async def confirm_email(answer: EmailCode, request: Request, response: Response) -> Entered:
    """O código vem no corpo, depois de um clique: abrir o link, sozinho, não confirma nada."""
    with explained(refused_status=403):
        opened = await prove(
            database_of(request),
            request.app.state.access,
            _token(request),
            answer.codigo.get_secret_value(),
        )
    return enter(response, opened)


@router.post("/fator")
async def present_factor(answer: FactorPresented, request: Request, response: Response) -> Entered:
    """O código do aplicativo, ou um de emergência."""
    with explained(refused_status=403):
        session: CurrentSession = request.state.session
        database, settings = database_of(request), request.app.state.access
        async with watched(database, settings, request, f"fator:{session.user_id}"):
            opened = await present(
                database, settings, _token(request), answer.codigo.get_secret_value(), lost=answer.perdi_o_aparelho
            )
    return enter(response, opened)


@router.post("/fator/cadastro")
async def start_factor(request: Request) -> FactorKey:
    """Uma chave nova, que só vale depois de confirmada. Recarregar a página pede outra."""
    session: CurrentSession = request.state.session
    with explained(refused_status=403):
        key = await start(database_of(request), request.app.state.access, _token(request), session.user_id)
    return FactorKey(chave=key.key, qr=QrCode(lado=key.qr_size, tracado=key.qr_path))


@router.post("/fator/ativacao")
async def activate_factor(answer: FactorAnswer, request: Request, response: Response) -> FactorEnabled:
    """Encerra as outras sessões da pessoa e devolve os códigos de emergência, uma única vez."""
    with explained(refused_status=403):
        done = await activate(
            database_of(request), request.app.state.access, _token(request), answer.codigo.get_secret_value()
        )
    entered = enter(response, done.opened)
    return FactorEnabled(etapa=entered.etapa, codigos=done.recovery_codes)


@router.post("/fator/codigos")
async def new_codes(request: Request) -> RecoveryCodes:
    with explained(refused_status=403):
        return RecoveryCodes(codigos=await renew_codes(database_of(request), request.app.state.access, _token(request)))


@router.post("/fator/codigos/guardados")
async def codes_saved(request: Request) -> CodesSaved:
    with explained(refused_status=403):
        await confirm_saved(database_of(request), request.app.state.access, _token(request))
    return CodesSaved()


@router.post("/fator/remocao")
async def remove_factor(request: Request, response: Response) -> Entered:
    with explained(refused_status=403):
        opened = await remove(database_of(request), request.app.state.access, _token(request))
    return enter(response, opened)


@router.post("/empresa")
async def choose(choice: CompanyChoice, request: Request, response: Response) -> Entered:
    """Entra em uma empresa ou troca de empresa. O código da sessão muda; o prazo total, não."""
    token = _token(request)
    with explained(refused_status=403):
        opened = await choose_company(database_of(request), request.app.state.access, token, choice.empresa)
    if opened is None:
        # A mesma resposta para uma empresa que não existe.
        raise AccessRefused(403, Reason.NOT_ALLOWED, "Você não tem acesso a esta empresa.")
    return enter(response, opened)


@router.post("/confirmacao")
async def confirm(answer: PasswordAgain, request: Request, response: Response) -> Entered:
    """A senha de novo: uma sessão nova no lugar desta. Só a pessoa desta sessão serve.

    Com o segundo fator errado, a senha já foi aceita: a sessão nova fica esperando por ele.
    """
    session: CurrentSession = request.state.session
    database, settings = database_of(request), request.app.state.access
    with explained(refused_status=403):
        opened = await confirm_identity(
            database,
            settings,
            _token(request),
            answer.senha.get_secret_value(),
            answer.empresa or session.company_id,
        )
    if opened.step is Step.SECOND_FACTOR and answer.codigo is not None:
        # A sessão anterior já terminou. Uma recusa aqui não pode impedir o navegador de receber a nova.
        with suppress(FactorRefused, FactorUnavailable, TooManyAttempts, SessionIncomplete):
            opened = await present(database, settings, opened.token, answer.codigo.get_secret_value())
    return enter(response, opened)


@router.post("/senha")
async def new_password(answer: NewPassword, request: Request, response: Response) -> PasswordChange:
    """Encerra as outras sessões da pessoa. Com o código errado, a senha não muda, e a sessão espera por ele."""
    with explained(refused_status=403):
        opened, changed = await change_password(
            database_of(request),
            request.app.state.access,
            _token(request),
            request.state.session,
            answer.senha.get_secret_value(),
            answer.nova_senha.get_secret_value(),
            answer.codigo.get_secret_value() if answer.codigo else "",
        )
    return PasswordChange(etapa=enter(response, opened).etapa, trocada=changed)


@router.post("/saida")
async def leave(request: Request, response: Response) -> Left:
    """Só apaga o cookie depois de o banco responder: sem isso, a página não poderia tentar de novo."""
    found = await close_session(database_of(request), request.app.state.access, _token(request))
    clear_session_cookie(response)
    return Left(resultado=_LEFT[found])


@router.post("/saida-geral")
async def leave_everywhere(request: Request, response: Response) -> LeftEverywhere:
    """Encerra as sessões da pessoa em todos os aparelhos. Sem o código atual, nada muda e a resposta diz."""
    with explained(refused_status=403):
        total = await close_all_sessions(database_of(request), request.app.state.access, _token(request))
    clear_session_cookie(response)
    return LeftEverywhere(encerradas=total)
