"""Um provedor de mentira, para a demonstração e os testes. Não usa a rede e recusa a produção.

Segue regras fixas em português: reconhece um pedido de total, de lista ou de produto e, no resto, devolve um texto
pronto. Não serve para julgar a qualidade de nenhum modelo: em
uma análise de produtos ele usa a mesma leitura que confere a proposta, e por isso os dois nunca discordam. Quem prova a
discordância são os provedores hostis dos testes.
"""

import asyncio
import re
from collections.abc import AsyncIterator, Sequence
from datetime import date
from typing import Any

from app.assistant import erp, library, meaning, technical, web
from app.assistant.contracts import (
    Ended,
    Finish,
    Message,
    Prompt,
    ProviderEvent,
    Speaker,
    TextDelta,
    ToolProposed,
    Usage,
)
from app.assistant.heard import Time, When, read_when
from app.assistant.phrases import fold
from app.websearch.query import asks

_MONTHS = [
    *("janeiro", "fevereiro", "marco", "abril", "maio", "junho"),
    *("julho", "agosto", "setembro", "outubro", "novembro", "dezembro"),
]
_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_BR = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4}|\d{2})\b")
_WRITTEN = re.compile(
    rf"\b(\d{{1,2}})(?: de ({'|'.join(_MONTHS)}))? (?:a|e|ate) (\d{{1,2}}) de ({'|'.join(_MONTHS)}) de (\d{{4}})\b"
)
_CODE = re.compile(r"(?:c[oó]digo|pe[cç]a|refer[eê]ncia)\s+“?(?=\S*\d)([\w.-]+[\w])", re.IGNORECASE)
_ABOUT = re.compile(
    r"(?:estoque|pre[cç]o|produtos?|tem|temos)\s+(?:de |do |da )?"
    r"([a-zà-ú][\wà-ú ]{2,40}?)(?: em estoque)?(?=[^\wà-ú ]|$)",
    re.IGNORECASE,
)
_MADE = re.compile(r"\[A aplicação respondeu com a consulta (\w+)")
_WHERE = re.compile(r"\s*\b(?:na|da|no|em)\s+(?:(outra)(?: unidade| loja)?|(?:unidade\s+|loja\s+)?([A-ZÀ-Ú][\wà-ú]+))")

ANALYSIS = "analisar_produtos"
_NAMES = (
    ("hoje", "hoje"),
    ("esta semana", "semana"),
    ("este mes", "mes"),
    ("ontem", "ontem"),
    ("semana passada", "semana_passada"),
    ("mes passado", "mes_passado"),
)
GENERAL = (
    "Em geral, comece pelo mais simples: confira a tomada, as mangueiras e se há algo preso. Depois, veja o código "
    "gravado na peça antiga e compare as medidas antes de escolher outra."
)
HELLO = "Olá! Posso consultar pedidos e totais de um período, procurar produtos e responder dúvidas gerais sobre peças."


def _dates(message: str) -> tuple[str | None, str | None]:
    found = [f"{y}-{m}-{d}" for y, m, d in _ISO.findall(message)]
    found += [f"{y if len(y) == 4 else '20' + y}-{int(m):02d}-{int(d):02d}" for d, m, y in _BR.findall(message)]
    if match := _WRITTEN.search(fold(message)):
        first, month, last, end_month, year = match.groups()
        found = [
            f"{year}-{_MONTHS.index(month or end_month) + 1:02d}-{int(first):02d}",
            f"{year}-{_MONTHS.index(end_month) + 1:02d}-{int(last):02d}",
        ]
    valid = []
    for one in found:
        try:
            valid.append(date.fromisoformat(one).isoformat())
        except ValueError:
            valid.append(one)  # quem recusa uma data que não existe é a aplicação
    return (valid[0], valid[-1]) if valid else (None, None)


def _said(when: When | None, prefix: str) -> dict[str, Any]:
    start, end, named = {"": ("data_inicial", "data_final", "periodo")}.get(
        prefix, ("base_inicial", "base_final", "base_periodo")
    )
    found = when if when and when.time in (Time.NAMED, Time.DATES) else When(Time.NONE)
    return {
        start: found.start and found.start.isoformat(),
        end: found.end and found.end.isoformat(),
        named: found.named and found.named.value,
    }


def _analyse(message: str, names: Sequence[str], before: Sequence[Message], last: str | None) -> ToolProposed | None:
    """A análise que a frase pede ou continua. Nada, se ela é de outra consulta."""
    where = _WHERE.search(message)
    place = (where[1] or where[2]).strip() if where else None
    text = meaning.without_units(message, [place] if place and not where[1] else [])
    made = next((one.text for one in reversed(before) if _MADE.match(one.text)), "")
    dates = [date.fromisoformat("-".join(one)) for one in _ISO.findall(made)[:2]]
    asked_back = len(before) > 1 and not _MADE.match(before[-1].text)
    if asked_back and before[-1].text.startswith("Para quantos dias"):
        text = meaning.as_horizon(text)
    read = meaning.read(text, tuple(dates) if len(dates) == 2 else None)
    waiting = propose(before[-2].text, names, before[:-2]) if asked_back else None
    follows = last == ANALYSIS or (isinstance(waiting, ToolProposed) and waiting.name == ANALYSIS)
    said = read.when.time is not Time.NONE or read.metric or read.top or read.codes or read.refers or read.horizon
    agrees = follows and asked_back and re.fullmatch(r"\W*(?:sim|nao)\W*", fold(message)) is not None
    if not (
        meaning.is_an_analysis(text)
        or agrees
        or (read.operations and read.refers in (meaning.Refers.ITEM, meaning.Refers.LIST))
        or (follows and read.confirmed and ((said or place) and not read.operations or read.refers))
    ):
        return None
    written = {fold(one): one for one in re.findall(r"[\w][\w./-]*", message)}
    whole = read.operations and read.when.time is not Time.NONE and not read.refers
    needs_two = {*read.operations} & meaning.CHANGES and read.base is None
    return ToolProposed(
        ANALYSIS,
        {
            "continua": last is not None and (not whole or bool(needs_two)) or follows and not whole,
            "unidade": place,
            "operacoes": [one.value for one in read.operations],
            "medida": read.metric and read.metric.value,
            "quantos": read.top,
            **_said(read.when, ""),
            **_said(read.base, "base"),
            "codigos": [written.get(one, one) for one in read.codes],
            "referencia": read.refers and read.refers.value,
            "posicao": read.position,
            "prazo_dias": read.horizon,
        },
    )


_MODEL = re.compile(
    r"\b(?:n[oa]s?|em(?: um[a]?)?|d[oa]|com [oa]|para [oa]|modelo|lavadora|geladeira|secadora|fog[ãa]o)\s+"
    r"((?=[\w-]*[A-Za-z])(?=[\w-]*\d)[\w-]{4,})",
    re.IGNORECASE,
)
_ANY_CODE = re.compile(r"(?<![\w.,/-])(?=[\w-]*\d)[\w-]{5,}(?![\w-])")
_ERROR = re.compile(r"\b(?:erro|falha|c[oó]digo)\s+([A-Z]{0,2}\d{1,3})\b", re.IGNORECASE)


def _technical(message: str, before: Sequence[Message], last: str | None) -> ToolProposed | None:
    """Uma pergunta para a base técnica, ou a resposta ao que a aplicação perguntou sobre ela."""
    asked_back = len(before) > 1 and not _MADE.match(before[-1].text) and last != technical.TECHNICAL
    waiting = _technical(before[-2].text, before[:-2], None) if asked_back else None
    follows = waiting is not None or (last == technical.TECHNICAL and re.match(r"\W*(?:e|agora)\b", fold(message)))
    if not technical.asks(message) and (not follows or technical.beyond(message)):
        return None
    said = fold(message)
    error, model = _ERROR.search(message), _MODEL.search(message)
    codes = [one[0] for one in _ANY_CODE.finditer(message) if not (model and one[0] == model[1])]
    label = next((one for one in codes if re.search(rf"\b(?:pnc|etiqueta)\W+{re.escape(fold(one))}", said)), None)
    codes = [one for one in codes if one != label]
    same = re.search(r"equivalent|substitu|no lugar", said) is not None
    first, second = (codes[0] if codes else None), (codes[1] if len(codes) > 1 else None)
    return ToolProposed(
        technical.TECHNICAL,
        {
            "continua": bool(follows) or bool(last),
            "assunto": "erro" if error else "equivalencia" if same else "compatibilidade",  # a tensão, a aplicação lê
            "codigo": first,
            "outro_codigo": second if same else None,
            "modelo": model[1] if model else None if same else second,
            "marca": None,
            "etiqueta": label,
            "erro": error[1] if error else None,
            "descricao": None,
        },
    )


_COUNTER = re.compile(r"\b(?:prazos?|devolver|reembolso|laudo|desconto maximo)\b")  # sem dizer “procedimento”


def _of_the_library(message: str, last: str | None) -> bool:
    follows = last == library.LIBRARY and re.match(r"\W*(?:e|agora)\b", fold(message)) is not None
    counter = _COUNTER.search(fold(message)) is not None and not technical.beyond(message)
    return library.asks(message) or (library.may_ask(message) or follows or counter) and not technical.asks(message)


def _of_the_bling(
    message: str, names: Sequence[str], before: Sequence[Message], last: str | None, start: str | None, end: str | None
) -> ToolProposed | None:
    """O assunto da frase, o da consulta anterior ou o da pergunta que a aplicação devolveu."""
    made = next((one.text for one in reversed(before) if _MADE.match(one.text)), "") if last == erp.ERP else ""
    kept = next((one for one in erp.Topic if f"assunto {one.value}" in made), None)
    if kept is None and len(before) > 1 and not _MADE.match(before[-1].text):
        waiting = _of_the_bling(before[-2].text, names, before[:-2], None, None, None)
        kept = erp.Topic(waiting.arguments["assunto"]) if waiting else None
    read = erp.read(message, kept)
    topic = read.topic
    if topic is None:
        return None
    if start is None and (when := read_when(read.left)).time is Time.DATES:
        start, end = when.start.isoformat(), when.end.isoformat()
    named = next((name for word, name in _NAMES if word in fold(message)), None)
    return ToolProposed(
        erp.ERP,
        {
            "assunto": topic.value, "continua": topic is kept, "unidade": None, "data_inicial": start,
            "data_final": end, "periodo": None if start else named,
        },
    )  # fmt: skip


def propose(message: str, names: Sequence[str], before: Sequence[Message] = ()) -> ToolProposed | str:
    """A consulta que a frase pede, entre as oferecidas, ou um texto."""
    said = fold(message)
    start, end = _dates(message)
    asked_back = before[-1].text if before else ""
    if start and re.match(r"(entre|de|em|\d)", said) and "período" in asked_back:  # só o que tinha faltado
        waiting = propose(before[-2].text, names, before[:-2])
        if isinstance(waiting, ToolProposed) and "data_inicial" in waiting.arguments:
            dates = {"data_inicial": start, "data_final": end, "periodo": None}
            return ToolProposed(waiting.name, waiting.arguments | dates | {"continua": True})
    last = next((found[1] for one in reversed(before) if (found := _MADE.match(one.text))), None)
    if web.WEB in names and asks(message):
        return ToolProposed(web.WEB, {"continua": False})
    source = last == technical.TECHNICAL and technical.asks_source(message) and not _ANY_CODE.search(message)
    if library.LIBRARY in names and not source and _of_the_library(message, last):
        return ToolProposed(library.LIBRARY, {"continua": last == library.LIBRARY, "texto": None})
    if technical.TECHNICAL in names and source:
        return ToolProposed(technical.TECHNICAL, {"continua": True, "assunto": "compatibilidade"})
    if technical.TECHNICAL in names and (asked := _technical(message, before, last)):
        return asked
    if erp.ERP in names and (asked := _of_the_bling(message, names, before, last, start, end)):
        return asked
    if ANALYSIS in names and (analysis := _analyse(message, names, before, last)):
        return analysis
    follows = last in names and re.match(r"(e|agora|so|somente)\b", said) is not None
    where = _WHERE.search(message)
    place = (where[1] or where[2]).strip() if where else None
    message = _WHERE.sub("", message)
    named = next(
        (name for word, name in _NAMES if word in said),
        None,
    )
    common: dict[str, Any] = {"continua": follows, "unidade": place}
    when = common | {"data_inicial": start, "data_final": end, "periodo": None if start else named}

    def tool(name: str, **arguments: Any) -> ToolProposed | None:
        return ToolProposed(name, arguments) if name in names else None

    group = next((name for word, name in (("cancelad", "canceladas"), ("em aberto", "abertas")) if word in said), None)
    found = None
    if code := _CODE.search(message):
        found = tool("procurar_produto", **common, codigo=code[1], descricao=None)
    elif re.search(r"\b(total|quanto vend|vendemos|faturamento)", said) and not group:
        found = tool("calcular_total_de_vendas", **when)
    elif re.search(r"\bpedidos?\b|\bvendas?\b", said) or group:
        found = tool("consultar_pedidos_de_venda", **when, grupo=group, pagina=None, limite=None)
    elif about := _ABOUT.search(message):
        found = tool("procurar_produto", **common, codigo=None, descricao=about[1].strip())
    elif follows and last == "procurar_produto":
        found = tool(last, **common, codigo=None, descricao=None)
    elif follows:
        paging = {"grupo": None, "pagina": None, "limite": None} if last == "consultar_pedidos_de_venda" else {}
        found = tool(last, **when, **paging)
    elif re.search(r"\bestoque\b", said):
        found = tool("pedir_informacao", falta="produto")
    if found:
        return found
    if re.search(r"\b(pedidos?|vendas?|vendemos|total|estoque)\b", said):
        return "Ainda não consigo consultar isso para você."
    if re.match(r"(oi|ola|bom dia|boa tarde|boa noite)\b", said):
        return HELLO
    if web.WEB in names and re.match(r"(o que|qual|quais|como)\b", said):
        return ToolProposed(web.WEB, {"continua": False})
    return GENERAL


def tokens(characters: int) -> int:
    """Uma conta de mentira, só para haver o que somar: quatro caracteres por token."""
    return max(1, -(-characters // 4))


class SimulatedProvider:
    simulated = True

    def __init__(self, name: str = "simulado", pause: float = 0.0) -> None:
        self.name, self._pause = name, pause

    async def stream(self, model: str, prompt: Prompt, *, seconds: float) -> AsyncIterator[ProviderEvent]:
        *before, last = prompt.messages
        assert last.speaker is Speaker.PERSON  # noqa: S101 (só na simulação)
        found = propose(last.text, [tool.name for tool in prompt.tools], before)
        usage = Usage(tokens(prompt.size), 0, 0)
        if isinstance(found, ToolProposed):
            await asyncio.sleep(self._pause)
            yield found
            yield Ended(Finish.TOOL, Usage(usage.input_tokens, tokens(len(str(found.arguments))), 0))
            return
        for word in re.findall(r"\S+\s*", found):
            await asyncio.sleep(self._pause)
            yield TextDelta(word)
        yield Ended(Finish.COMPLETE, Usage(usage.input_tokens, tokens(len(found)), 0))
