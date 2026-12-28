"""Um provedor de mentira, para a demonstração e os testes. Não usa a rede e recusa a produção.

Segue regras fixas em português: reconhece um pedido de total, de lista ou de produto e, no resto, devolve um texto
pronto. Não serve para julgar a qualidade de nenhum modelo.
"""

import asyncio
import re
from collections.abc import AsyncIterator, Sequence
from datetime import date
from typing import Any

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
from app.assistant.phrases import fold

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
    return HELLO if re.match(r"(oi|ola|bom dia|boa tarde|boa noite)\b", said) else GENERAL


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
