"""Abre um arquivo desconhecido e devolve uma cópia limpa, ou o motivo da recusa.

É executado sozinho, por `app/attachments/sandbox.py`, em outro processo: sem o ambiente da aplicação, sem banco, sem
rede e sem outros arquivos. Por isso **não importa nada de `app`**. Uma falha aqui, por pior que seja, só recusa um
anexo.

Entrada: o arquivo. Saída: uma linha JSON e, se aprovado, a cópia limpa.
"""

import codecs
import io
import json
import sys
import warnings
from collections.abc import Iterator

MAX_PIXELS = 24_000_000  # uma foto de celular comum
MAX_SIDE = 12_000
MAX_PAGES = 50
MAX_OBJECTS = 50_000
MAX_RESULT = 10 * 1024 * 1024
MAX_TEXT = 100_000  # caracteres, somando as páginas

# As escritas que um PDF pode usar. O Python só carrega cada uma quando aparece, e aí o disco já está fechado.
_WRITINGS = (
    "ascii", "latin-1", "utf-8", "utf-16", "utf-16-le", "utf-16-be", "charmap", "mac_roman", "cp1250", "cp1252",
    "cp1254", "cp1257", "iso8859_15", "gb2312", "gbk", "gb18030", "big5", "cp950", "cp932", "shift_jis", "euc_jp",
    "euc_kr", "cp949",
)  # fmt: skip
_asked: list[str] = []  # o que se tentou depois de fechar as portas

# O que faz um PDF agir ao ser aberto ou carregar outra coisa consigo.
_ACTIONS = {
    "/JavaScript", "/Launch", "/GoToR", "/GoToE", "/SubmitForm", "/ImportData", "/Rendition", "/Movie", "/Sound",
    "/RichMediaExecute",
}  # fmt: skip
_KEYS = {"/JS", "/JavaScript", "/EmbeddedFiles", "/XFA", "/EF", "/RichMediaContent", "/3DD"}
_KINDS = {"/EmbeddedFile", "/FileAttachment", "/RichMedia", "/Movie", "/Screen", "/3D", "/Sound"}


class Rejected(Exception):
    """O motivo é um código fixo. O texto de um erro do leitor poderia trazer um pedaço do arquivo."""


def _image(kind: str, content: bytes) -> tuple[dict, bytes]:
    """Os pixels são desenhados em uma imagem nova: nenhum metadado, perfil ou sobra do original vai junto."""
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(content), formats=[kind.upper()]) as opened:
        if opened.width * opened.height > MAX_PIXELS or max(opened.size) > MAX_SIDE:
            raise Rejected("dimensoes")
        # Muitos celulares guardam uma miniatura como segundo quadro do JPEG; dela só fica a primeira imagem.
        if kind == "png" and getattr(opened, "n_frames", 1) > 1:
            raise Rejected("animada")
        opened.load()
        upright = ImageOps.exif_transpose(opened)  # a orientação só existe nos metadados que vão sumir
        see_through = kind == "png" and upright.has_transparency_data
        pixels = upright.convert("RGBA" if see_through else "RGB")
    clean = Image.new(pixels.mode, pixels.size)
    clean.paste(pixels)
    out = io.BytesIO()
    if kind == "jpeg":
        clean.save(out, "JPEG", quality=90)
    else:
        clean.save(out, "PNG", optimize=False)
    return {"width": clean.width, "height": clean.height}, out.getvalue()


def _everything(reader) -> Iterator[object]:
    """Todos os objetos do arquivo, até os que nenhuma página usa. Sem recursão: o arquivo escolheria a altura."""
    from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject

    numbers = {(number, generation) for generation, table in reader.xref.items() for number in table}
    numbers |= {(number, 0) for number in reader.xref_objStm}
    waiting: list[object] = [reader.trailer]
    waiting += [reader.get_object(IndirectObject(number, generation, reader)) for number, generation in numbers]
    seen = 0
    while waiting:
        seen += 1
        if seen > MAX_OBJECTS:
            raise Rejected("invalido")
        found = waiting.pop()
        yield found
        inside = found.values() if isinstance(found, DictionaryObject) else found
        if isinstance(found, DictionaryObject | ArrayObject):
            # As referências já estão na lista: seguir cada uma daria voltas.
            waiting += [one for one in inside if isinstance(one, DictionaryObject | ArrayObject)]


def _acts(found: object) -> bool:
    from pypdf.generic import DictionaryObject, StreamObject

    if not isinstance(found, DictionaryObject):
        return False
    if _KEYS & set(found) or found.get("/S") in _ACTIONS:
        return True
    if {found.get("/Type"), found.get("/Subtype")} & _KINDS:
        return True
    return isinstance(found, StreamObject) and "/F" in found  # o conteúdo estaria em outro arquivo


def _pdf(content: bytes) -> tuple[dict, bytes]:
    """Um PDF que age é recusado. Dos outros, só as páginas passam para um arquivo novo."""
    from pypdf import PdfReader, PdfWriter
    from pypdf.errors import DependencyError

    try:
        reader = PdfReader(io.BytesIO(content), strict=False)
    except DependencyError:  # uma cifra que só outra biblioteca abre
        raise Rejected("protegido") from None
    if reader.is_encrypted:
        raise Rejected("protegido")
    if any(map(_acts, _everything(reader))):
        raise Rejected("conteudo_ativo")
    if not 1 <= len(reader.pages) <= MAX_PAGES:
        raise Rejected("paginas" if len(reader.pages) else "invalido")
    writer = PdfWriter()
    for page in reader.pages:
        for extra in ("/Annots", "/AA", "/Metadata", "/PieceInfo", "/B"):  # links, comentários e metadados
            page.pop(extra, None)
        writer.add_page(page)
    out = io.BytesIO()
    writer.write(out)
    clean = out.getvalue()
    # A cópia é lida de novo: se algo que age sobrou, ela não serve.
    copy = PdfReader(io.BytesIO(clean), strict=False)
    if any(map(_acts, _everything(copy))):
        raise Rejected("conteudo_ativo")
    texts, missing = _texts(copy)
    return {"pages": len(copy.pages), "texts": texts, "missing": missing}, clean


def _texts(reader) -> tuple[list[str], str | None]:
    """O que está escrito em cada página, até o limite, e por que falta uma parte, se faltar.

    Uma página que não pode ser lida fica vazia. Quem só procura uma etiqueta usa o que veio; quem guarda o texto não
    pode mostrar um pedaço como se fosse o documento.
    """
    texts, room, missing = [], MAX_TEXT, None
    for page in reader.pages:
        try:
            text = "" if missing == "longo" else page.extract_text()
        except Exception:  # noqa: BLE001 (o documento já foi aprovado; só não dá para ler esta página)
            text, missing = "", "ilegivel"
        if len(text) > room:
            text, missing = text[:room], missing or "longo"
        room -= len(text)
        texts.append(text)
    return texts, missing


def inspect(kind: str, content: bytes) -> tuple[dict, bytes]:
    found, clean = _pdf(content) if kind == "pdf" else _image(kind, content)
    if not 0 < len(clean) <= MAX_RESULT:
        raise Rejected("dimensoes")
    return found, clean


def _named(entries: dict[str, str]) -> dict:
    from pypdf.generic import NameObject

    return {NameObject(key): NameObject(value) for key, value in entries.items()}


def _rehearse(kind: str) -> None:
    """Trata um arquivo feito aqui mesmo, para carregar tudo o que o leitor importa só quando precisa."""
    # Um aviso procura no disco a linha de código que o deu, e isso recusaria uma foto comum.
    warnings.simplefilter("ignore")
    out = io.BytesIO()
    if kind == "pdf":
        import pypdf._crypt_providers._fallback
        import pypdf.generic._image_inline  # noqa: F401 (a cifra antiga, e a imagem escrita no meio do texto)
        from pypdf import PdfWriter
        from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

        for name in _WRITINGS:
            codecs.lookup(name)
        font = {"/Type": "/Font", "/Subtype": "/Type1", "/BaseFont": "/Helvetica", "/Encoding": "/WinAnsiEncoding"}
        fonts = DictionaryObject({NameObject("/F1"): DictionaryObject(_named(font))})
        words = DecodedStreamObject()
        words.set_data(b"BT /F1 9 Tf 1 1 Td (ensaio) Tj ET")
        writer = PdfWriter()
        page = writer.add_blank_page(10, 10)
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): fonts})
        page[NameObject("/Contents")] = words.flate_encode()
        writer.write(out)
    else:
        import PIL.MpoImagePlugin  # noqa: F401 (o JPEG de muitos celulares)
        from PIL import Image

        about = Image.Exif()
        about[0x112] = 6
        Image.new("RGB", (2, 2)).save(out, kind.upper(), exif=about)
    inspect(kind, out.getvalue())


# Tudo o que calcular, ler a entrada e escrever a resposta ainda pedem ao Linux. O resto o kernel recusa, inclusive a um
# código nativo: abrir, criar ou listar arquivos, usar a rede, criar processos e olhar os outros.
_CALLS = {
    "x86_64": (
        0xC000003E,
        "read 0, write 1, close 3, fstat 5, lseek 8, mmap 9, mprotect 10, munmap 11, brk 12, rt_sigaction 13, "
        "rt_sigprocmask 14, rt_sigreturn 15, sched_yield 24, mremap 25, madvise 28, getpid 39, exit 60, "
        "sigaltstack 131, gettid 186, futex 202, clock_gettime 228, clock_nanosleep 230, exit_group 231, getrandom 318",
    ),
    "aarch64": (
        0xC00000B7,
        "close 57, lseek 62, read 63, write 64, fstat 80, exit 93, exit_group 94, futex 98, clock_gettime 113, "
        "clock_nanosleep 115, sched_yield 124, sigaltstack 132, rt_sigaction 134, rt_sigprocmask 135, "
        "rt_sigreturn 139, getpid 172, gettid 178, brk 214, munmap 215, mremap 216, mmap 222, mprotect 226, "
        "madvise 233, getrandom 278",
    ),
}


def _ask_the_kernel() -> None:
    """O filtro de chamadas do Linux (seccomp). Vale até o processo acabar, e falhar em ligá-lo encerra o processo."""
    if sys.platform != "linux":
        return
    import ctypes
    import os
    import struct

    architecture, listed = _CALLS[os.uname().machine]
    allowed = [int(call.split()[1]) for call in listed.split(",")]
    load, equal, answer = 0x20, 0x15, 0x06
    kill, refuse, allow = 0x80000000, 0x00050001, 0x7FFF0000  # recusar é responder EPERM
    # Cada passo: a instrução, quantos pular se for igual, quantos se não for, e o valor.
    steps = [(load, 0, 0, 4), (equal, 1, 0, architecture), (answer, 0, 0, kill), (load, 0, 0, 0)]
    steps += [(equal, len(allowed) - place, 0, call) for place, call in enumerate(allowed)]
    steps += [(answer, 0, 0, refuse), (answer, 0, 0, allow)]
    code = ctypes.create_string_buffer(b"".join(struct.pack("HBBI", *step) for step in steps))

    class Program(ctypes.Structure):
        _fields_ = (("length", ctypes.c_ushort), ("steps", ctypes.c_void_p))

    program = Program(len(steps), ctypes.addressof(code))
    kernel, number = ctypes.CDLL(None, use_errno=True), ctypes.c_ulong
    no_new_privileges, set_filter = 38, 22
    if kernel.prctl(no_new_privileges, number(1), number(0), number(0), number(0)) or kernel.prctl(
        set_filter, number(2), ctypes.byref(program), number(0), number(0)
    ):
        raise OSError(ctypes.get_errno(), "seccomp")


def _close_the_doors() -> None:
    """Depois daqui, este processo só calcula. Primeiro o sistema, que segura até código nativo; depois, o Python."""
    _ask_the_kernel()
    forbidden = (
        "import", "open", "socket.", "subprocess.", "os.", "ctypes.", "winreg.", "_winapi.", "shutil.", "tempfile."
    )  # fmt: skip

    def refuse(event: str, _arguments: object) -> None:
        if event.startswith(forbidden):
            _asked.append(event)
            raise PermissionError(event)

    sys.addaudithook(refuse)


def _limit(seconds: int, memory: int) -> None:
    """No Linux o próprio processo se limita, antes de ler o arquivo. No Windows quem limita é o `sandbox.py`."""
    if sys.platform == "win32":
        return
    import resource

    for what, value in (
        (resource.RLIMIT_AS, memory),
        (resource.RLIMIT_CPU, seconds),
        (resource.RLIMIT_FSIZE, 0),
        (resource.RLIMIT_CORE, 0),
        (resource.RLIMIT_NPROC, 0),
    ):
        resource.setrlimit(what, (value, value))


def main(kind: str, libraries: str, seconds: str, memory: str) -> None:
    sys.path.append(libraries)
    _limit(int(seconds), int(memory))
    _rehearse(kind)
    _close_the_doors()
    content = sys.stdin.buffer.read()
    try:
        found, clean = inspect(kind, content)
        # Uma biblioteca engole a recusa e segue com o que tem: um PDF com senha chegou a passar por um sem senha.
        if _asked:
            raise Rejected("invalido")
        answer = {"ok": True, **found}
    except Rejected as exc:
        answer, clean = {"ok": False, "reason": str(exc)}, b""
    except MemoryError:
        answer, clean = {"ok": False, "reason": "dimensoes"}, b""
    except Exception:  # noqa: BLE001 (qualquer defeito do arquivo é uma recusa, sem o texto do erro)
        answer, clean = {"ok": False, "reason": "invalido"}, b""
    sys.stdout.buffer.write(json.dumps(answer).encode() + b"\n" + clean)
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    main(*sys.argv[1:])
