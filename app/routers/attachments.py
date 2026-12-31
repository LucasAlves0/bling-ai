"""Fotos e documentos da própria pessoa. Regras em docs/ATTACHMENTS.md."""

import asyncio
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime
from typing import Annotated, Any, Literal
from urllib.parse import quote, unquote
from uuid import UUID

from fastapi import APIRouter, Header, Request, Response
from pydantic import AfterValidator, BaseModel, Field
from starlette.requests import ClientDisconnect

from app.access.permissions import Permission
from app.attachments import files, store
from app.attachments.files import MEDIA, FileKind, TooLarge, TooSlow, kind_of, safe_name
from app.attachments.labels import MAX_VALUE, Certainty
from app.attachments.labels import Field as LabelField
from app.attachments.store import REFUSALS, Attachment, NotFound, Refused, State
from app.routers.guard import AccessRefused, Reason, company_use, database_of
from app.routers.team import Done, identity_of

router = APIRouter(tags=["anexos"])

MAX_AT_ONCE = 4  # por processo: cada um pode ocupar 10 MB de memória até ser gravado
STATES = {
    State.QUARANTINE: "em_analise",
    State.PROCESSING: "em_analise",
    State.READY: "pronto",
    State.REJECTED: "recusado",
}
# O que se diz de um arquivo recusado. Um código novo cai na frase geral, sem o texto de nenhuma biblioteca.
REASONS = {
    "protegido": "Este PDF tem senha. Salve uma cópia sem senha e envie de novo.",
    "conteudo_ativo": "Este PDF tem scripts, anexos ou ações automáticas, que não são aceitos.",
    "paginas": "Este PDF tem páginas demais.",
    "dimensoes": "Esta imagem é grande demais.",
    "animada": "Imagens animadas não são aceitas.",
    "invalido": "O arquivo está incompleto ou danificado.",
    "ameaca": "A análise encontrou algo perigoso neste arquivo.",
    "nao_conferido": "A análise não conseguiu ler este arquivo inteiro. Envie um arquivo menor ou mais simples.",
}
SLOW = "O envio demorou demais. Confira a conexão e tente de novo."
REJECTED = "Não foi possível analisar este arquivo com segurança."
_CONTENT_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; sandbox",
    "Cross-Origin-Resource-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
}


class FieldView(BaseModel):
    campo: LabelField
    certeza: Certainty
    lido: str | None
    opcoes: list[str] = Field(description="Quando o arquivo traz valores diferentes.")
    trecho: str | None = Field(description="A linha de onde o dado saiu.")
    pagina: int | None
    metodo: Literal["texto", "imagem", "simulado", "nenhum"]
    confirmado: str | None
    conferido: bool = Field(description="A pessoa já conferiu, mesmo que para dizer que não consta.")


class AttachmentView(BaseModel):
    id: UUID
    nome: str
    tipo: FileKind
    tamanho: int
    estado: str = Field(description="`em_analise`, `pronto` ou `recusado`.")
    motivo: str | None
    paginas: int | None
    pergunta: UUID | None = Field(description="A pergunta com que foi enviado; null se ainda não foi.")
    enviado_em: datetime
    versao: str = Field(description="O começo do SHA-256 do arquivo enviado.")
    dados: list[FieldView] = Field(description="Vazia até a análise terminar.")


class Attachments(BaseModel):
    anexos: list[AttachmentView]


def _one_line(value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    if not value.isprintable():
        raise ValueError("Use só letras, números e sinais comuns.")
    return " ".join(value.split())


Seen = Annotated[str | None, Field(max_length=MAX_VALUE), AfterValidator(_one_line)]


class Confirmation(BaseModel):
    """Os cinco dados, como a pessoa os vê no arquivo. Vazio diz que o dado não consta."""

    marca: Seen
    codigo: Seen
    modelo: Seen
    revisao: Seen
    tensao: Seen


@contextmanager
def attachment_refusals() -> Iterator[None]:
    try:
        yield
    except NotFound:
        raise AccessRefused(404, Reason.CONFLICT, "Este arquivo ou esta conversa não existe mais.") from None
    except Refused as exc:
        raise AccessRefused(409, Reason.CONFLICT, str(exc)) from None
    except TooLarge:
        raise AccessRefused(413, Reason.REJECTED, REFUSALS["size"]) from None
    except TooSlow:
        raise AccessRefused(408, Reason.REJECTED, SLOW) from None


def attachment_view(found: Attachment) -> AttachmentView:
    return AttachmentView(
        id=found.id,
        nome=found.name,
        tipo=found.kind,
        tamanho=found.size,
        estado=STATES[found.state],
        motivo=REASONS.get(found.reason, REJECTED) if found.reason else None,
        paginas=found.pages,
        pergunta=found.question,
        enviado_em=found.created_at,
        versao=found.version,
        dados=[
            FieldView(
                campo=one.field,
                certeza=one.certainty,
                lido=one.value,
                opcoes=list(one.candidates),
                trecho=one.snippet,
                pagina=one.page,
                metodo=one.method,
                confirmado=one.confirmed,
                conferido=one.answered,
            )
            for one in found.fields
        ],
    )


@asynccontextmanager
async def a_place(request: Request) -> AsyncIterator[None]:
    """Um limite de memória, e não de acesso. Cheio, a resposta é imediata: uma fila seguraria conexões à toa."""
    places: asyncio.Semaphore = request.app.state.uploads
    if places.locked():
        raise AccessRefused(503, Reason.UNAVAILABLE, "Há muitos envios ao mesmo tempo. Tente de novo em instantes.")
    async with places:
        yield


@router.post(
    "/conversas/{id_conversa}/anexos",
    openapi_extra={"requestBody": {"content": {"application/octet-stream": {}}, "required": True}},
)
async def add_attachment(
    id_conversa: UUID,
    request: Request,
    x_anexo_chave: Annotated[UUID, Header(description="Escolhida pela página. Repetir devolve o mesmo anexo.")],
    x_anexo_nome: Annotated[str, Header(max_length=2000, description="O nome, com codificação de URL.")] = "",
) -> AttachmentView:
    """Recebe um arquivo, sozinho no corpo. Ele fica em análise, e ninguém o abre antes de ela terminar."""
    if not request.app.state.attachments:
        raise AccessRefused(503, Reason.UNAVAILABLE, "O envio de arquivos ainda não está ativado.")
    with attachment_refusals():
        declared = request.headers.get("content-length", "")
        if declared.isdecimal() and int(declared) > files.MAX_BYTES:  # poupa a transferência; não prova nada
            raise TooLarge
        async with a_place(request):
            try:
                content = await files.receive(request.stream())
            except ClientDisconnect:
                raise AccessRefused(400, Reason.REJECTED, "O envio foi interrompido.") from None
            kind = kind_of(content)
            if kind is None:
                raise Refused("size" if not content else "kind")
            # O envio pode ter levado um minuto: a sessão é conferida de novo antes de gravar.
            await company_use(request).require(Permission.USE_CHAT)
            found = await store.add(
                database_of(request),
                identity_of(request),
                id_conversa,
                x_anexo_chave,
                safe_name(unquote(x_anexo_nome), kind),
                kind,
                content,
            )
    return attachment_view(found)


@router.get("/conversas/{id_conversa}/anexos")
async def list_attachments(id_conversa: UUID, request: Request) -> Attachments:
    """Os arquivos da conversa, com a situação de cada um. Vazia também se a conversa não for desta pessoa."""
    found = await store.of_conversation(database_of(request), identity_of(request), id_conversa)
    return Attachments(anexos=[attachment_view(one) for one in found])


@router.get("/anexos/{id_anexo}/conteudo", response_class=Response)
async def open_attachment(id_anexo: UUID, request: Request) -> Response:
    """O arquivo já analisado. Uma imagem aparece na página; um PDF só é baixado, e nunca aberto aqui dentro."""
    with attachment_refusals():
        found, content = await store.content(database_of(request), identity_of(request), id_anexo)
    place = "attachment" if found.kind is FileKind.PDF else "inline"
    disposition = f"{place}; filename*=UTF-8''{quote(found.name, safe='')}"
    headers: dict[str, Any] = {**_CONTENT_HEADERS, "Content-Disposition": disposition}
    return Response(content, media_type=MEDIA[found.kind], headers=headers)


@router.post("/anexos/{id_anexo}/dados")
async def confirm_fields(id_anexo: UUID, confirmed: Confirmation, request: Request) -> AttachmentView:
    """Guarda o que a pessoa conferiu. Só isto é usado na resposta: o que foi lido e não foi conferido, não."""
    values = {LabelField(name): value for name, value in confirmed.model_dump().items()}
    with attachment_refusals():
        found = await store.confirm(database_of(request), identity_of(request), id_anexo, values)
    return attachment_view(found)


@router.post("/anexos/{id_anexo}/exclusao")
async def erase_attachment(id_anexo: UUID, request: Request) -> Done:
    """Apaga o arquivo e o que foi lido dele. Não há como desfazer."""
    await store.erase(database_of(request), identity_of(request), id_anexo)
    return Done()
