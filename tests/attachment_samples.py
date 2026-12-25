"""Fotos e documentos inventados, montados na hora. Nenhum arquivo de verdade entra no repositório."""

import io
from enum import Enum

from PIL import Image, PngImagePlugin
from pypdf import PdfWriter
from pypdf.generic import ArrayObject, DictionaryObject, NameObject, NumberObject, StreamObject, TextStringObject

from app.attachments.files import FileKind
from app.attachments.processing import ScannerUnavailable, Verdict

SECRET = "segredo do celular"
THREAT = b"AMEACA-INVENTADA-PARA-TESTES"  # inofensivo: só o analisador de mentira o reconhece


class Scan(Enum):
    WORKING = 1
    DOWN = 2


class PretendScanner:
    """Só reconhece `THREAT`. Existe para testar o caminho, e não diz nada sobre um arquivo de verdade."""

    def __init__(self) -> None:
        self.state, self.seen = Scan.WORKING, 0

    async def scan(self, content: bytes) -> Verdict:
        self.seen += 1
        if self.state is Scan.DOWN:
            raise ScannerUnavailable
        return Verdict.THREAT if THREAT in content else Verdict.CLEAN


def _saved(image: Image.Image, kind: str, **options) -> bytes:
    out = io.BytesIO()
    image.save(out, kind, **options)
    return out.getvalue()


def png(size: tuple[int, int] = (300, 200), mode: str = "RGB") -> bytes:
    about = PngImagePlugin.PngInfo()
    about.add_text("Comment", SECRET)
    return _saved(Image.new(mode, size, 1 if mode in ("1", "L", "P") else "red"), "PNG", pnginfo=about)


def jpeg(size: tuple[int, int] = (300, 200)) -> bytes:
    """Deitada, com a orientação e a localização nos metadados, como uma foto de celular."""
    about = Image.Exif()
    about[0x010F], about[0x0112] = SECRET, 6
    about.get_ifd(0x8825)[1] = "S"
    return _saved(Image.new("RGB", size, "red"), "JPEG", exif=about, comment=SECRET.encode())


def animation() -> bytes:
    first, second = (Image.new("RGB", (20, 20), color) for color in ("red", "blue"))
    return _saved(first, "PNG", save_all=True, append_images=[second])


def _name(value: str) -> NameObject:
    return NameObject(value)


def action(kind: str, **more) -> DictionaryObject:
    return DictionaryObject({_name("/S"): _name(kind), **{_name(f"/{key}"): value for key, value in more.items()}})


def pdf(pages: int = 1, *, password: str = "", root: dict | None = None, page: dict | None = None) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(200, 200)
    writer.add_metadata({"/Author": SECRET})
    for place, entries in ((writer.root_object, root), (writer.pages[0] if pages else {}, page)):
        for key, value in (entries or {}).items():
            place[_name(key)] = value
    if password:
        writer.encrypt(password)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _elsewhere() -> StreamObject:
    stream = StreamObject()
    stream[_name("/F")] = TextStringObject("C:/outro/arquivo.txt")
    return stream


def _deep(value) -> DictionaryObject:
    """A mesma ação, escondida dentro de várias listas."""
    for _ in range(50):
        value = ArrayObject([value])
    return DictionaryObject({_name("/Qualquer"): value})


SCRIPT = {"JS": TextStringObject("app.alert(1)")}
ACTIVE = {
    "abre com um script": pdf(root={"/OpenAction": action("/JavaScript", **SCRIPT)}),
    "script escondido": pdf(root={"/Extensions": _deep(action("/JavaScript", **SCRIPT))}),
    "abre um programa": pdf(page={"/AA": DictionaryObject({_name("/O"): action("/Launch")})}),
    "envia um formulário": pdf(page={"/Annots": ArrayObject([DictionaryObject({_name("/A"): action("/SubmitForm")})])}),
    "abre outro arquivo": pdf(root={"/OpenAction": action("/GoToR", F=TextStringObject("outro.pdf"))}),
    "carrega um arquivo": pdf(root={"/Names": DictionaryObject({_name("/EmbeddedFiles"): DictionaryObject()})}),
    "formulário XFA": pdf(root={"/AcroForm": DictionaryObject({_name("/XFA"): ArrayObject()})}),
    "conteúdo em outro lugar": pdf(page={"/Contents": _elsewhere()}),
    "mídia": pdf(page={"/Annots": ArrayObject([DictionaryObject({_name("/Subtype"): _name("/RichMedia")})])}),
}
HARMLESS = pdf(
    2,
    root={"/OpenAction": ArrayObject([NumberObject(0), _name("/Fit")])},
    page={
        "/Annots": ArrayObject([DictionaryObject({_name("/A"): action("/URI", URI=TextStringObject(SECRET))})]),
        "/Metadata": TextStringObject(SECRET),
    },
)
GOOD = {FileKind.PNG: png(), FileKind.JPEG: jpeg(), FileKind.PDF: pdf(2)}
