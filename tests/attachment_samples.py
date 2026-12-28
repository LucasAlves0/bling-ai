"""Fotos e documentos inventados, montados na hora. Nenhum arquivo de verdade entra no repositório."""

import io
from enum import Enum

from PIL import Image, ImageDraw, ImageFont, PngImagePlugin
from pypdf import PdfWriter
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
    NumberObject,
    StreamObject,
    TextStringObject,
)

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


LABEL = "MARCA: INVENTADA\nMOD.: LX-0012A  REV.: 02\nCÓD.: RET-1\nTENSÃO: 127 V"
_BLOCK, _ROW = 8, 64  # um quadrado do tamanho do bloco do JPEG sobrevive à cópia limpa


def label(text: str = LABEL) -> bytes:
    """Uma etiqueta inventada: o texto desenhado, para a pessoa, e em uma faixa de quadrados, para `PretendReader`."""
    code = text.encode()
    bits = "".join(f"{byte:08b}" for byte in len(code).to_bytes(2) + code)
    rows = -(-len(bits) // _ROW)
    image = Image.new("L", (_ROW * _BLOCK, 260 + rows * _BLOCK), 255)
    drawing = ImageDraw.Draw(image)
    drawing.multiline_text((24, 24), text, fill=0, font=ImageFont.load_default(28), spacing=16)
    for number, bit in enumerate(bits):
        if bit == "1":
            left, top = number % _ROW * _BLOCK, 260 + number // _ROW * _BLOCK
            drawing.rectangle((left, top, left + _BLOCK - 1, top + _BLOCK - 1), fill=0)
    return _saved(image.convert("RGB"), "PNG")


class PretendReader:
    """Lê só a faixa de quadrados de `label`. Não reconhece letras: uma foto de verdade não diz nada a ele."""

    method = "simulado"

    async def read(self, content: bytes) -> str:
        with Image.open(io.BytesIO(content)) as opened:
            image = opened.convert("L")
        if image.width != _ROW * _BLOCK or image.height <= 260:
            return ""
        half = _BLOCK // 2
        bits = "".join(
            "1" if image.getpixel((column * _BLOCK + half, top + half)) < 128 else "0"
            for top in range(260, image.height, _BLOCK)
            for column in range(_ROW)
        )
        found = int(bits, 2).to_bytes(len(bits) // 8)
        size = int.from_bytes(found[:2])
        return found[2 : 2 + size].decode(errors="replace") if size <= len(found) - 2 else ""


def manual(*pages: str) -> bytes:
    """Um PDF com estas páginas escritas."""
    writer = PdfWriter()
    font = {"/Type": "/Font", "/Subtype": "/Type1", "/BaseFont": "/Helvetica", "/Encoding": "/WinAnsiEncoding"}
    fonts = DictionaryObject({_name("/F1"): DictionaryObject({_name(k): _name(v) for k, v in font.items()})})
    for text in pages:
        page = writer.add_blank_page(400, 400)
        lines = "".join(f"({line.translate(_ESCAPED)}) Tj T* " for line in text.splitlines())
        words = DecodedStreamObject()
        words.set_data(f"BT /F1 12 Tf 16 TL 20 360 Td {lines}ET".encode("cp1252"))
        page[_name("/Resources")] = DictionaryObject({_name("/Font"): fonts})
        page[_name("/Contents")] = words
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


_ESCAPED = str.maketrans({"(": r"\(", ")": r"\)", "\\": r"\\"})
