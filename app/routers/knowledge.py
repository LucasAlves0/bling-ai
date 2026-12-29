"""A base técnica fora do chat: a busca, a consulta sem IA, as contribuições da equipe e a curadoria.

Desenho em docs/KNOWLEDGE_BASE.md. Os candidatos têm a própria rota, só para quem cuida da curadoria, e nunca se
misturam com o que foi verificado.
"""

from dataclasses import replace
from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field, StringConstraints

from app.access.context import Operation, company_transaction
from app.access.permissions import Permission
from app.assistant import technical
from app.database.models import KnowledgePublication
from app.knowledge import answers, contributions
from app.knowledge.answers import About, Asked
from app.knowledge.contract import Channel, normalize
from app.knowledge.contributions import FORMS, Kind, State
from app.knowledge.index import CATEGORIES, category, named
from app.knowledge.lookup import PART_CODES, Published, Record, candidates
from app.knowledge.published import current
from app.routers.guard import database_of
from app.routers.team import Done, identity_of, team_refusals

router = APIRouter(prefix="/base-tecnica", tags=["base técnica"])

OFF = "A base técnica está desligada neste servidor."
PAGE = 20
_KINDS = ("part", "model", "error_code")
_OURS = {theirs: ours for ours, theirs in contributions.TARGETS.items()}  # os nomes da base, como a tela os conhece
_CODE_KINDS = (*PART_CODES, "model", "label", "error")

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60, pattern=r"^[^\x00-\x1f]*$")]
Search = Annotated[str, Query(max_length=100, pattern=r"^[^\x00-\x1f]*$")]
PageNumber = Annotated[int, Query(ge=1, le=500)]


class PublicationView(BaseModel):
    publicada_em: datetime
    valida_ate: datetime
    recebida_em: datetime
    simulada: bool
    contagens: dict[str, int]


class OptionView(BaseModel):
    valor: str
    rotulo: str


class FieldView(BaseModel):
    nome: str
    rotulo: str
    obrigatorio: bool
    opcoes: list[OptionView]
    longo: bool
    sim_ou_nao: bool


class FormView(BaseModel):
    tipo: Kind
    rotulo: str
    campos: list[FieldView]


class StatusView(BaseModel):
    ligada: bool
    publicacao: PublicationView | None = Field(description="null: nada em vigor, e nenhuma pergunta é respondida.")
    curadoria: bool = Field(description="Se a pessoa decide sobre as contribuições da empresa.")
    esperando: int = Field(description="Contribuições sem decisão. Zero para quem não decide.")
    a_exportar: bool
    candidatos: PublicationView | None = Field(description="Só para a curadoria, com o modo exploratório ligado.")
    exploratorio: bool
    aparelhos: list[OptionView]
    formularios: list[FormView]


class RecordView(BaseModel):
    id: UUID
    tipo: str
    codigo: str
    titulo: str
    marca: str
    aparelho: str | None
    exato: bool = Field(description="O código é exatamente o que foi procurado.")
    fontes: list[str]


class SearchView(BaseModel):
    registros: list[RecordView]
    tem_mais: bool
    parecidos: list[str] = Field(description="Códigos de outros itens, para conferir a digitação.")


class Question(BaseModel):
    assunto: About
    codigo: Text | None = None
    outro_codigo: Text | None = None
    modelo: Text | None = None
    marca: Text | None = None
    marca_da_peca: Text | None = None
    etiqueta: Text | None = None
    revisao: Annotated[str, StringConstraints(strip_whitespace=True, max_length=10)] | None = None
    tensao: Annotated[str, StringConstraints(pattern=r"^(127V|220V|bivolt)$")] | None = None
    aparelho: Text | None = None
    erro: Text | None = None


class AnswerView(BaseModel):
    resultado: answers.State
    falta: answers.Waits | None
    texto: str
    tabela: dict[str, Any] | None
    fontes: list[tuple[str, str]]
    avisos: list[str]


class CandidateView(BaseModel):
    id: UUID
    tipo: str
    situacao: str
    rotulo: str
    marca: str | None
    aparelho: str | None
    tensao: str | None
    mercados: list[str]
    divergencias: dict[str, Any]
    fontes: list[str]


class CandidatesView(BaseModel):
    candidatos: list[CandidateView]
    tem_mais: bool


class StepView(BaseModel):
    em: datetime
    por: str | None
    versao: int
    decisao: State | None
    motivo: str | None


class ContributionView(BaseModel):
    id: UUID
    tipo: Kind
    rotulo: str
    aparelho: str
    situacao: State
    versao: int
    conteudo: dict[str, str | bool]
    registro: str | None = Field(description="O registro contestado, se ele ainda está na base.")
    evidencia: str
    autor: str | None
    minha: bool
    enviada_em: datetime
    exportada_em: datetime | None
    historico: list[StepView]


class ContributionsView(BaseModel):
    contribuicoes: list[ContributionView]
    tem_mais: bool


class NewContribution(BaseModel):
    tipo: Kind
    aparelho: Text
    conteudo: dict[Annotated[str, StringConstraints(max_length=40)], str | bool] = Field(max_length=30)
    evidencia: Annotated[str, StringConstraints(max_length=1000)]


class Correction(NewContribution):
    vista: int = Field(ge=1, description="A versão que a tela mostrava.")


class Seen(BaseModel):
    vista: int = Field(ge=1)


class Decision(Seen):
    decisao: State
    motivo: Annotated[str, StringConstraints(max_length=500)] | None = None


class Exporting(BaseModel):
    novamente: bool = Field(False, description="Repete também as que já saíram: a base reconhece cada uma.")


def _only_on(request: Request) -> None:
    if not request.app.state.knowledge.enabled:
        raise HTTPException(409, OFF)


def _publication(row: KnowledgePublication | None) -> PublicationView | None:
    return row and PublicationView(
        publicada_em=row.published_at,
        valida_ate=row.expires_at,
        recebida_em=row.received_at,
        simulada=row.synthetic,
        contagens=row.counts,
    )


_FORMS = [
    FormView(
        tipo=kind,
        rotulo=form.label,
        campos=[
            FieldView(
                nome=one.name,
                rotulo=one.label,
                obrigatorio=one.required,
                opcoes=[OptionView(valor=value, rotulo=label) for value, label in one.options],
                longo=one.long,
                sim_ou_nao=one.yes_no,
            )
            for one in form.fields
        ],
    )
    for kind, form in FORMS.items()
]
_APPLIANCES = [OptionView(valor=code, rotulo=label) for code, label in CATEGORIES.items()]


@router.get("")
async def read(request: Request) -> StatusView:
    settings, database, who = request.app.state.knowledge, database_of(request), identity_of(request)
    publication = exploratory = None
    async with company_transaction(database, who) as operation:
        curates = operation.access.allows(Permission.CURATE)
        if settings.enabled:
            publication = await current(operation.session, Channel.VERIFIED)
        if settings.exploratory and curates:
            exploratory = await current(operation.session, Channel.EXPLORATORY)
        view = StatusView(
            ligada=settings.enabled,
            publicacao=_publication(publication),
            curadoria=curates,
            esperando=0,
            a_exportar=False,
            candidatos=_publication(exploratory),
            exploratorio=settings.exploratory and curates,
            aparelhos=_APPLIANCES,
            formularios=_FORMS,
        )
    if settings.enabled and curates:
        view.esperando = await contributions.waiting_count(database, who)
        view.a_exportar = await contributions.pending_export(database, who)
    return view


async def _shelf(operation: Operation) -> Published:
    publication = await current(operation.session, Channel.VERIFIED)
    if publication is None:
        raise HTTPException(409, technical.OUT_OF_USE)
    return Published(operation.session, publication)


async def _still(operation: Operation, shelf: Published) -> None:
    """Uma troca no meio da leitura deixaria a resposta pela metade, ou com um registro que acabou de ser revogado."""
    now = await current(operation.session, Channel.VERIFIED)
    if now is None or now.id != shelf.publication.id:
        raise HTTPException(409, "A base técnica mudou durante a consulta. Tente de novo.")


def _record(found: Record, exact: bool) -> RecordView:
    body = found.body
    code = {"part": "primary_code", "model": "commercial_code", "error_code": "code"}.get(found.kind)
    title = body.get("symptom_summary") or body.get("commercial_name") or found.title
    return RecordView(
        id=found.id,
        tipo=found.kind,
        codigo=answers.said(body[code], 60) if code else answers.said(found.title, 60),
        titulo=answers.said(title),
        marca=named(found.brand),
        aparelho=category(found.category) if found.category else None,
        exato=exact,
        fontes=[where for _, where in answers.sources("", found)][:3],
    )


@router.get("/busca")
async def search(request: Request, texto: Search, pagina: PageNumber = 1) -> SearchView:
    """O código exato vem antes. As palavras só ajudam a achar: estar na lista não diz que uma peça serve."""
    _only_on(request)
    if not (wanted := texto.strip()):
        return SearchView(registros=[], tem_mais=False, parecidos=[])
    async with company_transaction(database_of(request), identity_of(request)) as operation:
        shelf = await _shelf(operation)
        exact = await shelf.by_code(wanted, _CODE_KINDS) if normalize(wanted) else []
        near = await shelf.near(wanted, _CODE_KINDS) if not exact and any(char.isdigit() for char in wanted) else []
        found = await shelf.by_words(wanted, _KINDS, PAGE + 1, (pagina - 1) * PAGE)
        await _still(operation, shelf)
    known = {one.id for one in exact}
    first = [_record(one, True) for one in exact[:PAGE]] if pagina == 1 else []
    return SearchView(
        registros=[*first, *(_record(one, False) for one in found[:PAGE] if one.id not in known)],
        tem_mais=len(found) > PAGE,
        parecidos=near,
    )


def _slug(brand: str | None) -> str | None:
    return "-".join(technical.fold(brand).replace("-", " ").split()) if brand else None


@router.post("/consulta")
async def ask(asked: Question, request: Request) -> AnswerView:
    """A mesma resposta do chat, com os campos preenchidos pela própria pessoa. Nenhum modelo de IA participa."""
    _only_on(request)
    owner = _slug(asked.marca_da_peca)
    wanted = Asked(
        asked.assunto, asked.codigo, None, asked.modelo, _slug(asked.marca), owner, asked.etiqueta,
        asked.revisao or None, asked.tensao, asked.aparelho, asked.erro,
    )  # fmt: skip
    if asked.assunto is About.SAME and asked.outro_codigo:  # no formulário, a outra é a que entraria no lugar
        wanted = replace(wanted, part=asked.outro_codigo, other=asked.codigo, part_brand=None, other_brand=owner)
    async with company_transaction(database_of(request), identity_of(request)) as operation:
        shelf = await _shelf(operation)
        found = await answers.answer(shelf, wanted)
        await _still(operation, shelf)
    return AnswerView(
        resultado=found.state,
        falta=found.waits,
        texto=found.text,
        tabela=found.table,
        fontes=list(found.evidence),
        avisos=list(found.warnings),
    )


@router.get("/candidatos")
async def explore(request: Request, texto: Search = "", pagina: PageNumber = 1) -> CandidatesView:
    """O que foi coletado e ninguém verificou. Ajuda a decidir o que conferir, e nunca responde a um cliente."""
    if not request.app.state.knowledge.exploratory:
        raise HTTPException(409, "O modo exploratório está desligado neste servidor.")
    async with company_transaction(database_of(request), identity_of(request)) as operation:
        operation.access.require(Permission.CURATE)
        publication = await current(operation.session, Channel.EXPLORATORY)
        if publication is None:
            raise HTTPException(409, "Não há candidatos publicados.")
        found = await candidates(operation.session, publication, texto, PAGE + 1, (pagina - 1) * PAGE)
        rows = [
            CandidateView(
                id=one.record_id,
                tipo=_OURS.get(one.kind, one.kind),
                situacao=one.confidence,
                rotulo=answers.said(one.label),
                marca=named(one.brand) if one.brand else None,
                aparelho=category(one.category) if one.category else None,
                tensao=one.voltage,
                mercados=one.markets,
                divergencias=one.divergences,
                fontes=one.sources,
            )
            for one in found[:PAGE]
        ]
    return CandidatesView(candidatos=rows, tem_mais=len(found) > PAGE)


# --- contribuições ---------------------------------------------------------------------------------


def _contribution(found: contributions.Known) -> ContributionView:
    row = found.row
    return ContributionView(
        id=row.id,
        tipo=row.kind,
        rotulo=FORMS[Kind(row.kind)].label,
        aparelho=row.category,
        situacao=row.state,
        versao=row.version,
        conteudo=found.now.content,
        registro=found.contested,
        evidencia=found.now.evidence,
        autor=found.author,
        minha=found.mine,
        enviada_em=row.created_at,
        exportada_em=row.exported_at,
        historico=[
            StepView(em=one.at, por=one.by, versao=one.version, decisao=one.decision, motivo=one.reason)
            for one in found.history
        ],
    )


@router.get("/contribuicoes")
async def list_contributions(
    request: Request, situacao: State | None = None, todas: bool = False, antes: UUID | None = None
) -> ContributionsView:
    _only_on(request)
    with team_refusals():
        found, more = await contributions.listing(
            database_of(request), identity_of(request), state=situacao, everyone=todas, before=antes
        )
    return ContributionsView(contribuicoes=[_contribution(one) for one in found], tem_mais=more)


class Made(BaseModel):
    id: UUID


@router.post("/contribuicoes")
async def contribute(wanted: NewContribution, request: Request) -> Made:
    """Fica à espera de quem cuida da curadoria. Nada muda nas respostas do Teseu."""
    _only_on(request)
    with team_refusals():
        new = contributions.written(wanted.tipo, wanted.aparelho, wanted.conteudo, wanted.evidencia)
        return Made(id=await contributions.submit(database_of(request), identity_of(request), new))


@router.post("/contribuicoes/exportacao")
async def export(wanted: Exporting, request: Request) -> Response:
    """O arquivo é privado e segue para a base por fora do Teseu. Quem escreveu vai como um código, sem o nome."""
    _only_on(request)
    with team_refusals():
        content, _ = await contributions.export(database_of(request), identity_of(request), again=wanted.novamente)
    headers = {"Content-Disposition": 'attachment; filename="contribuicoes.json"', "Cache-Control": "no-store"}
    return Response(content, media_type="application/json", headers=headers)


@router.post("/contribuicoes/{id_contribuicao}/correcao")
async def correct(id_contribuicao: UUID, wanted: Correction, request: Request) -> Done:
    _only_on(request)
    with team_refusals():
        new = contributions.written(wanted.tipo, wanted.aparelho, wanted.conteudo, wanted.evidencia)
        await contributions.correct(database_of(request), identity_of(request), id_contribuicao, wanted.vista, new)
    return Done()


@router.post("/contribuicoes/{id_contribuicao}/retirada")
async def withdraw(id_contribuicao: UUID, wanted: Seen, request: Request) -> Done:
    _only_on(request)
    with team_refusals():
        await contributions.withdraw(database_of(request), identity_of(request), id_contribuicao, wanted.vista)
    return Done()


@router.post("/contribuicoes/{id_contribuicao}/decisao")
async def decide(id_contribuicao: UUID, wanted: Decision, request: Request) -> Done:
    """Uma de cada vez. Aceitar só autoriza a exportar: quem verifica é a base."""
    _only_on(request)
    with team_refusals():
        await contributions.review(
            database_of(request), identity_of(request), id_contribuicao, wanted.vista, wanted.decisao, wanted.motivo
        )
    return Done()
