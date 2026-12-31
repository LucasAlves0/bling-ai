"""A biblioteca da loja na tela Base técnica: os documentos, a busca por trecho e o que a curadoria faz com eles.

Desenho em docs/KNOWLEDGE_BASE.md. Um arquivo vem sozinho no corpo, e o que se sabe dele vem no cabeçalho
`X-Documento`, em JSON com codificação de URL. No endereço, um título ficaria nos registros de acesso.
"""

from datetime import date, datetime
from typing import Annotated
from urllib.parse import unquote
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from starlette.requests import ClientDisconnect

from app.access.context import company_transaction
from app.access.permissions import Permission
from app.attachments import files
from app.attachments.files import FileKind, TooLarge, TooSlow, kind_of, safe_name
from app.knowledge import library
from app.knowledge.answers import hear, said
from app.knowledge.embeddings import Embedder
from app.knowledge.index import CATEGORIES, category, named
from app.knowledge.library import About, Audience, Kind, Only, Opened, Rights, Shelved
from app.knowledge.passages import excerpt, wanted
from app.routers.attachments import a_place
from app.routers.guard import AccessRefused, Reason, company_use, database_of
from app.routers.knowledge import APPLIANCES, OptionView, PageNumber, Search, Seen, only_on
from app.routers.team import Done, identity_of, team_refusals

router = APIRouter(prefix="/base-tecnica/biblioteca", tags=["base técnica"])

FOUND = 10
NO_PDF = (
    "O envio de PDF ainda não está ativado: falta quem procure ameaças no arquivo. Copie o texto para um arquivo .txt "
    "ou .md e envie-o."
)

Line = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]


class DocumentHeader(BaseModel):
    """O que quem envia sabe do documento."""

    model_config = ConfigDict(extra="forbid")

    tipo: Kind
    titulo: Line
    origem: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
    direito: Rights
    publico: Audience = Audience.TEAM
    aparelho: Annotated[str, StringConstraints(max_length=60)] | None = None
    marca: Annotated[str, StringConstraints(strip_whitespace=True, max_length=60)] | None = None
    modelos: list[Annotated[str, StringConstraints(strip_whitespace=True, max_length=60)]] = Field([], max_length=100)
    unidade: UUID | None = None
    edicao: Annotated[str, StringConstraints(strip_whitespace=True, max_length=60)] | None = None
    valido_ate: date | None = None
    arquivo: Annotated[str, StringConstraints(max_length=500)] = ""
    todas: bool = Field(False, description="Ao trocar, confirma que um documento de uma unidade passa a ser de todas.")
    vista: int | None = Field(None, ge=1, description="Ao trocar, a última versão que a tela mostrava.")


class VersionView(BaseModel):
    versao: int
    titulo: str
    edicao: str | None
    situacao: str
    motivo: str | None
    enviada_em: datetime
    por: str | None


class DocumentView(BaseModel):
    id: UUID
    titulo: str
    tipo: Kind
    aparelho: str | None
    marca: str | None
    modelos: list[str]
    unidade: str | None
    id_unidade: UUID | None
    publico: Audience
    origem: str
    direito: Rights
    edicao: str | None
    valido_ate: date | None
    versao: int = Field(description="A última que chegou. É a que vale, a menos que `situacao` diga outra coisa.")
    vale: int | None = Field(description="A versão que responde agora; null se nenhuma.")
    situacao: str
    motivo: str | None
    no_chat: bool = Field(description="Se a versão que vale pode responder no chat.")
    atualizado_em: datetime


class DocumentsView(BaseModel):
    documentos: list[DocumentView]
    tem_mais: bool
    pdf: bool = Field(description="Se este servidor analisa um PDF.")
    por_significado: bool
    curadoria: bool
    tipos: list[OptionView]
    direitos: list[OptionView]
    aparelhos: list[OptionView]
    unidades: list[OptionView] = Field(description="As que podem ser donas de um documento, para quem o envia.")


class PassageView(BaseModel):
    pagina: int | None
    secao: str | None
    texto: str


class OpenedView(BaseModel):
    documento: DocumentView
    versoes: list[VersionView]
    trechos: list[PassageView]
    tem_mais: bool
    paginas_sem_texto: list[int]


class FoundView(BaseModel):
    documento: UUID
    referencia: str
    texto: str
    exato: bool
    parecido: bool = Field(description="Achado só pelo significado.")


class LibrarySearchView(BaseModel):
    trechos: list[FoundView]


class KeptView(BaseModel):
    id: UUID
    versao: int
    em_analise: bool


def _embedder(request: Request) -> Embedder | None:
    return request.app.state.embedder


def _situation(found: Shelved) -> str:
    if found.row.withdrawn_at is not None:
        return "retirado"
    if found.last.state != "ready":
        return "em_analise" if found.last.state == "waiting" else "recusado"
    return "vencido" if _late(found) else "valendo"


def _late(found: Shelved) -> bool:
    return found.now is not None and found.now.valid_until is not None and found.now.valid_until < library.today()


def _document(found: Shelved) -> DocumentView:
    row, last, now = found.row, found.last, found.now
    answers = now is not None and now.audience == Audience.TEAM and now.rights != Rights.UNKNOWN and not _late(found)
    return DocumentView(
        id=row.id,
        titulo=said(last.title),
        tipo=Kind(last.kind),
        aparelho=category(last.category) if last.category else None,
        marca=named(last.brand) if last.brand else None,
        modelos=last.models,
        unidade=found.unit,
        id_unidade=last.unit_id,
        publico=Audience(last.audience),
        origem=said(last.origin),
        direito=Rights(last.rights),
        edicao=last.edition and said(last.edition),
        valido_ate=last.valid_until,
        versao=last.number,
        vale=row.current,
        situacao=_situation(found),
        motivo=library.REFUSALS.get(last.refusal) if last.refusal else None,
        no_chat=answers,
        atualizado_em=row.updated_at,
    )


def _opened(found: Opened) -> OpenedView:
    return OpenedView(
        documento=_document(found.shelved),
        versoes=[
            VersionView(
                versao=one.number,
                titulo=said(one.title),
                edicao=one.edition and said(one.edition),
                situacao=one.state,
                motivo=library.REFUSALS.get(one.refusal) if one.refusal else None,
                enviada_em=one.created_at,
                por=who,
            )
            for one, who in found.versions
        ],
        trechos=[PassageView(pagina=one.page, secao=one.section, texto=one.body) for one in found.passages],
        tem_mais=found.more,
        paginas_sem_texto=list(found.silent),
    )


@router.get("")
async def list_documents(request: Request, retirados: bool = False, pagina: PageNumber = 1) -> DocumentsView:
    only_on(request)
    shelf = await library.listing(database_of(request), identity_of(request), withdrawn=retirados, page=pagina)
    return DocumentsView(
        documentos=[_document(one) for one in shelf.documents],
        tem_mais=shelf.more,
        pdf=request.app.state.attachments,
        por_significado=_embedder(request) is not None,
        curadoria=shelf.curates,
        tipos=[OptionView(valor=value, rotulo=label) for value, label in library.KINDS.items()],
        direitos=[OptionView(valor=value, rotulo=label) for value, label in library.RIGHTS.items()],
        aparelhos=APPLIANCES,
        unidades=[OptionView(valor=str(value), rotulo=said(name)) for value, name in shelf.units],
    )


@router.get("/busca")
async def search(
    request: Request, texto: Search, tipo: Kind | None = None, aparelho: Annotated[str | None, Query()] = None
) -> LibrarySearchView:
    """A mesma busca do chat. Um trecho parecido ajuda a ler, e não prova que uma peça serve."""
    only_on(request)
    if aparelho is not None and aparelho not in CATEGORIES:
        raise HTTPException(422, "Escolha o aparelho na lista.")
    asked, embedder = wanted(texto), _embedder(request)
    vector = await library.meaning_of(asked, embedder)
    who = identity_of(request)
    async with company_transaction(database_of(request), who) as operation:
        hits = await library.find(
            operation.session, who.company_id, asked, Only(tipo, aparelho or hear(texto).category), most=FOUND,
            embedder=embedder, vector=vector,
        )  # fmt: skip
    return LibrarySearchView(
        trechos=[
            FoundView(
                documento=one.document,
                referencia=said(one.where, 400),
                texto=said(excerpt(one.body, asked).text, 600),
                exato=one.exact,
                parecido=one.similar,
            )
            for one in hits
        ]
    )


@router.get("/{id_documento}")
async def open_document(id_documento: UUID, request: Request, pagina: PageNumber = 1) -> OpenedView:
    only_on(request)
    found = await library.opened(database_of(request), identity_of(request), id_documento, pagina)
    if found is None:
        raise HTTPException(404, "Este documento não existe mais.")
    return _opened(found)


def _described(header: str) -> DocumentHeader:
    try:
        return DocumentHeader.model_validate_json(unquote(header, errors="strict"))
    except (ValidationError, UnicodeDecodeError):
        raise AccessRefused(422, Reason.REJECTED, "Confira os dados do documento.") from None


async def _receive(request: Request) -> bytes:
    declared = request.headers.get("content-length", "")
    try:
        if declared.isdecimal() and int(declared) > files.MAX_BYTES:
            raise TooLarge
        return await files.receive(request.stream())
    except TooLarge:
        raise AccessRefused(413, Reason.REJECTED, "O arquivo passa de 10 MB.") from None
    except TooSlow:
        raise AccessRefused(408, Reason.REJECTED, "O envio demorou demais.") from None
    except ClientDisconnect:
        raise AccessRefused(400, Reason.REJECTED, "O envio foi interrompido.") from None


async def _keep(request: Request, header: str, document: UUID | None = None) -> KeptView:
    only_on(request)
    about = _described(header)
    if document is not None and about.vista is None:
        raise AccessRefused(422, Reason.REJECTED, "Confira os dados do documento.")
    async with a_place(request):
        content = await _receive(request)
        pdf = kind_of(content) is FileKind.PDF
        if pdf and not request.app.state.attachments:
            raise AccessRefused(409, Reason.CONFLICT, NO_PDF)
        # O envio pode ter levado um minuto: a sessão é conferida de novo antes de gravar.
        await company_use(request).require(Permission.CURATE)
        name = safe_name(unquote(about.arquivo), FileKind.PDF) if about.arquivo else None
        if name and not pdf:
            name = f"{name.removesuffix('.pdf')}.txt"
        with team_refusals():
            kept = await library.keep(
                database_of(request),
                identity_of(request),
                About(
                    about.tipo, about.titulo, about.origem, about.direito, about.publico, about.aparelho or None,
                    about.marca or None, tuple(about.modelos), about.unidade, about.edicao or None, about.valido_ate,
                    name,
                ),
                content,
                pdf=pdf,
                replaces=(document, about.vista) if document else None,
                everyone=about.todas,
            )  # fmt: skip
    return KeptView(id=kept.id, versao=kept.number, em_analise=kept.waiting)


_BODY = {"requestBody": {"content": {"application/octet-stream": {}}, "required": True}}
Described = Annotated[str, Header(max_length=8000, description="Os dados do documento: JSON, com codificação de URL.")]


@router.post("", openapi_extra=_BODY)
async def add_document(request: Request, x_documento: Described) -> KeptView:
    """Um texto passa a valer na hora. Um PDF espera a análise, e ninguém o lê antes dela."""
    return await _keep(request, x_documento)


@router.post("/{id_documento}/versao", openapi_extra=_BODY)
async def replace_document(id_documento: UUID, request: Request, x_documento: Described) -> KeptView:
    """A anterior vale até a nova ficar pronta. Então os trechos e os vetores dela são apagados."""
    return await _keep(request, x_documento, id_documento)


@router.post("/{id_documento}/retirada")
async def withdraw_document(id_documento: UUID, wanted_: Seen, request: Request) -> Done:
    only_on(request)
    with team_refusals():
        await library.withdraw(database_of(request), identity_of(request), id_documento, wanted_.vista)
    return Done()
