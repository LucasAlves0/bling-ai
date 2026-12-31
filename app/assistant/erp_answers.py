"""As respostas sobre os outros módulos do Bling: lidas, somadas e escritas pela aplicação.

Uma lista que não veio inteira nunca vira um total. Os nomes de clientes e fornecedores só saem na tabela, que não fica
guardada na conversa, e só para quem tem essa permissão.
"""

import asyncio
import math
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from typing import Any
from zoneinfo import ZoneInfo

from app.access.permissions import Permission
from app.assistant.analysis import MAX_READS, SECONDS
from app.assistant.erp import ABOUT, Reading, Topic
from app.assistant.phrases import br, brl, fold, period
from app.assistant.proof import Witness
from app.bling_mcp import BlingReading
from app.business_rules.versions import RulesVersion
from app.erp.coverage import operations
from app.erp.reader import ErpReader, Listed, NotAvailable, Row
from app.products.analysis import shown
from app.products.service import Stocked, stock_of
from app.products.sold import Period, Sold, SoldSource, sold_of
from app.products.source import ProductSource
from app.sales_service import Failure, QueryFailed, bling_errors, total_of
from app.tool_response import UnexpectedToolResponse, read_amount

P = Permission
SHOWN = 20
MOST_PRODUCTS = 300  # os mais vendidos cujo saldo é procurado: cada cem são uma leitura por depósito
BEST = 50  # “vende bem”: os primeiros em quantidade
YEAR = 365  # até onde procuro contas vencidas, se ninguém disser o período: é o mais que o Bling aceita
WITH_NAMES = frozenset(
    {
        Topic.RECEIVABLE, Topic.INVOICES, Topic.CONSUMER, Topic.PURCHASES, Topic.PENDING, Topic.SUPPLIERS,
    }
)  # fmt: skip
LOCAL = ZoneInfo("America/Sao_Paulo")

OPEN, SETTLED, PARTIAL, RETURNED, CANCELLED = 1, 2, 3, 4, 5
_RECEIVED = {1: "Em aberto", 2: "Recebida", 3: "Recebida em parte", 4: "Devolvida", 5: "Cancelada"}
_PAID = {1: "Em aberto", 2: "Paga", 3: "Paga em parte", 4: "Devolvida", 5: "Cancelada"}
_MONEY = {
    "abertas": (OPEN, PARTIAL), "vencidas": (OPEN, PARTIAL), "a_vencer": (OPEN, PARTIAL), "quitadas": (SETTLED,),
    "parciais": (PARTIAL,),
    "devolvidas": (RETURNED,), "canceladas": (CANCELLED,),
}  # fmt: skip
_MONEY_SAID = {
    "abertas": "em aberto, inteiras ou em parte", "vencidas": "vencidas e ainda em aberto",
    "a_vencer": "a vencer, inteiras ou em parte",
    "parciais": "pagas em parte", "devolvidas": "devolvidas", "canceladas": "canceladas",
}  # fmt: skip
NOTE = {
    1: "Pendente", 2: "Cancelada", 3: "Aguardando recibo", 4: "Rejeitada", 5: "Autorizada", 6: "DANFE emitido",
    7: "Registrada", 8: "Aguardando protocolo", 9: "Denegada", 10: "Consulta da situação", 11: "Bloqueada",
}  # fmt: skip
_NOTES = {"autorizadas": (5, 6), "rejeitadas": (4,), "denegadas": (9,), "pendentes": (1,), "canceladas": (2,)}
CARE = (1, 3, 4, 8, 9, 11)
_SERVICE = {0: "Pendente", 1: "Emitida", 2: "Disponível para consulta", 3: "Cancelada"}
_PROPOSALS = {
    "aprovadas": "Aprovado", "nao_aprovadas": "Não aprovado", "pendentes": "Pendente", "aguardando": "Aguardando",
    "concluidas": "Concluído", "rascunhos": "Rascunho",
}  # fmt: skip
# O nome da situação de uma compra vem da conta: o contrato público não os lista. Um que não esteja aqui é dito, e não
# adivinhado.
_WAITING = frozenset({"em aberto", "aberto", "em andamento", "pendente", "parcial", "parcialmente atendido"})
_ENDED = frozenset({"atendido", "concluido", "finalizado", "recebido"})
_UNDONE = frozenset({"cancelado", "cancelada"})
_PURCHASE_MODULE = frozenset({"pedidos de compra", "pedido de compra", "pedidos de compras", "compras"})


@dataclass
class Answer:
    text: str
    criteria: list[tuple[str, str]]
    table: dict[str, Any] | None = None
    warnings: list[str] = field(default_factory=list)
    sources: tuple[Any, ...] = ()  # as fontes além do Bling, para dizer se alguma é simulada
    stock: Stocked | None = None
    rules: int | None = None


@dataclass(frozen=True)
class Question:
    asked: Reading
    span: tuple[date, date] | None
    needs: tuple[Permission, ...]  # o que a resposta exige: o leitor só deixa sair o que elas permitem
    rules: RulesVersion
    now: datetime
    products: ProductSource | None = None
    sold: SoldSource | None = None
    scope: Callable[[], Awaitable[Any]] | None = None
    recent: bool = False  # o período foi escolhido pela aplicação, e não pela pessoa

    @property
    def today(self) -> date:
        return self.now.astimezone(LOCAL).date()

    @property
    def named(self) -> bool:
        return P.VIEW_CUSTOMERS in self.needs


async def answer(question: Question, seen: Witness) -> Answer:
    try:
        async with asyncio.timeout(SECONDS):
            return await _ANSWERS[question.asked.topic](question, seen)
    except TimeoutError:
        raise QueryFailed(
            Failure.UNAVAILABLE, "A consulta demorou demais e foi interrompida. Escolha um período menor."
        ) from None


async def _read[T](question: Question, seen: Witness, call: Callable[[BlingReading, ErpReader], Awaitable[T]]) -> T:
    async def read(bling: BlingReading) -> T:
        with bling_errors(ABOUT[question.asked.topic].label):
            return await call(bling, ErpReader(question.needs))

    return await seen.run(question.needs[0], read)


# --- somas e tabelas ---------------------------------------------------------------------------


def _sum(rows: Iterable[Row], name: str) -> tuple[Decimal, int]:
    """A soma e quantos registros vieram sem valor."""
    amounts = [read_amount(row.get(name), name) for row in rows]
    return sum((one for one in amounts if one is not None), Decimal(0)), amounts.count(None)


def _count(number: int, one: str, many: str) -> str:
    return f"{number} {one if number == 1 else many}"


def _day(value: Any) -> str | None:
    try:
        return f"{date.fromisoformat(str(value)[:10]):%d/%m/%Y}"
    except ValueError:
        return None


def _of(row: Mapping[str, Any], path: str) -> Any:
    found: Any = row
    for step in path.split("."):
        found = found.get(step) if isinstance(found, Mapping) else None
    return found


def _table(title: str, columns: Sequence[tuple[str, Callable[[Row], Any]]], rows: Sequence[Row]) -> dict | None:
    if not rows:
        return None
    left = len(rows) - SHOWN
    return {
        "titulo": title,
        "colunas": [name for name, _ in columns],
        "linhas": [[_shown(read(row)) for _, read in columns] for row in rows[:SHOWN]],
        "nota": f"Mais {left} que não estão nesta tabela. Veja todos no Bling." if left > 0 else None,
    }


def _shown(value: Any) -> str | None:
    if isinstance(value, bool):
        return "Sim" if value else "Não"
    return None if value is None or value == "" else str(value)


def _money(name: str) -> Callable[[Row], str | None]:
    def read(row: Row) -> str | None:
        amount = read_amount(_of(row, name), name)
        return None if amount is None else brl(amount)

    return read


def _at(name: str) -> Callable[[Row], Any]:
    return lambda row: _of(row, name)


def _on(name: str) -> Callable[[Row], str | None]:
    return lambda row: _day(_of(row, name))


def _named(names: Mapping[int, str], path: str = "situacao") -> Callable[[Row], str]:
    return lambda row: names.get(_of(row, path), "Outra situação")


def _together(*found: Listed) -> Listed:
    """Várias listas em uma. Uma que falte faz faltar o todo, e o mesmo registro em duas é uma lista que andou."""
    rows = [row for one in found for row in one.rows]
    ids = [row.get("id") for row in rows if row.get("id") is not None]
    gap = next((one.gap for one in found if one.gap), None)
    if len(set(ids)) != len(ids):
        gap = gap or "Um registro mudou de situação durante a leitura."
    return Listed(tuple(rows), gap, any(one.unproven for one in found))


def _apart(rows: Iterable[Row], name: Callable[[Row], Any], amount: str) -> str:
    """Quantidade e soma de cada situação. Um total só juntaria o que vale com o que foi cancelado ou recusado."""
    groups: dict[str, list[Row]] = defaultdict(list)
    for row in rows:
        groups[str(name(row) or "Sem situação")].append(row)
    each = sorted(groups.items(), key=lambda one: -len(one[1]))
    return "; ".join(f"{said}: {len(mine)}, {brl(_sum(mine, amount)[0])}" for said, mine in each) + "."


def _partial(found: Listed, warnings: list[str]) -> str:
    if found.unproven:
        warnings.append("O Bling filtrou por esta data e não a repete em cada registro: não pude conferir o período.")
    if not found.gap:
        return ""
    warnings.append(f"Lista incompleta: {found.gap} Não use como total.")
    return "Leitura incompleta: ao menos "


# --- financeiro --------------------------------------------------------------------------------


async def _money_list(question: Question, seen: Witness) -> Answer:
    asked, receives = question.asked, question.asked.topic is Topic.RECEIVABLE
    settled = asked.state == "quitadas"
    # Com as quitadas vêm as quitadas em parte: também entrou dinheiro nelas, e isso é dito à parte.
    states = (SETTLED, PARTIAL) if settled else _MONEY.get(asked.state or "", ())
    dated = asked.dated or ("quitacao" if settled else "vencimento")
    start, end = question.span
    if asked.state == "vencidas":  # com a data de emissão, a pergunta voltou antes de chegar aqui
        dated, end = "vencimento", min(end, question.today - timedelta(days=1))
        if end < start:
            raise QueryFailed(Failure.INVALID, "Nesse período, nada pode ter vencido ainda.")
    if asked.state == "a_vencer":  # o que vence hoje ainda não venceu
        start = max(start, question.today)
        if end < start:
            raise QueryFailed(Failure.INVALID, "Esse período já passou: nada nele está por vencer.")

    async def read(bling: BlingReading, reader: ErpReader) -> Listed:
        if receives:
            by = {"emissao": "E", "vencimento": "V", "quitacao": "R"}[dated]
            filters: dict[str, Any] = {"tipoFiltroData": by, "dataInicial": start, "dataFinal": end}
            return await reader.every(
                bling, "/contas/receber", **filters, **({"situacoes": list(states)} if states else {})
            )
        stem = {"emissao": "dataEmissao", "vencimento": "dataVencimento", "quitacao": "dataPagamento"}[dated]
        filters = {f"{stem}Inicial": start, f"{stem}Final": end}
        found = [
            await reader.every(bling, "/contas/pagar", **filters, **({"situacao": one} if one else {}))
            for one in states or (None,)
        ]
        return _together(*found)

    found = await _read(question, seen, read)
    names, label = (_RECEIVED, "receber") if receives else (_PAID, "pagar")
    warnings: list[str] = []
    said = _MONEY_SAID.get(asked.state or "", "")
    if settled:
        said = "recebidas" if receives else "pagas"
    elif asked.state == "parciais" and receives:
        said = "recebidas em parte"
    counted = [row for row in found.rows if row.get("situacao") == SETTLED] if settled else found.rows
    part = [row for row in found.rows if row.get("situacao") == PARTIAL]
    alone = len(counted) == 1
    if settled:
        what = f"conta {said.removesuffix('s')}" if alone else f"contas {said}"
    else:
        what = f"{'conta' if alone else 'contas'} a {label}{f', {said}' if said else ''}"
    amount, _ = _sum(counted, "valor")
    _, missing = _sum(found.rows, "valor")
    text = f"{_partial(found, warnings)}{len(counted)} {what}"
    text += f", somando {brl(amount)}." if counted and states else "."
    if settled and part:
        promised, _ = _sum(part, "valor")
        text += (
            f" Outras {said} em parte: {_count(len(part), 'conta', 'contas')} de {brl(promised)} no valor inteiro. O "
            "Bling não diz quanto já foi pago delas."
        )
    if missing:
        warnings.append(f"{_count(missing, 'conta veio', 'contas vieram')} sem valor e ficaram fora da soma.")
    if part and not settled:
        warnings.append("Nas contas quitadas em parte, a soma usa o valor inteiro: o Bling não diz quanto falta.")
    if question.recent and asked.state == "vencidas":
        warnings.append(f"Procurei só as que venceram desde {br(start)}: pode haver mais antigas.")
    if not states and found.rows:
        text += f" {_apart(found.rows, _named(names), 'valor')}"
    columns = [("Vencimento", _on("vencimento")), ("Situação", _named(names)), ("Valor", _money("valor"))]
    if receives and question.named:
        columns.insert(1, ("Contato", _at("contato.nome")))
    day = {"emissao": "Data de emissão", "vencimento": "Data de vencimento", "quitacao": "Data da quitação"}[dated]
    criteria = [("Período", period(start, end)), ("Data", day), ("Situações", said or "Todas"), _WHOLE]
    return Answer(text, criteria, _table(ABOUT[asked.topic].label, columns, _soonest(found.rows)), warnings)


_WHOLE = ("Lojas", "A empresa toda")


def _soonest(rows: Sequence[Row]) -> list[Row]:
    return sorted(rows, key=lambda row: str(row.get("vencimento") or "9999"))


async def _sales_and_receipts(question: Question, seen: Witness) -> Answer:
    start, end = question.span
    total = await total_of(seen, start, end, planned=question.rules)

    async def read(bling: BlingReading, reader: ErpReader) -> Listed:
        return await reader.every(
            bling, "/contas/receber", tipoFiltroData="R", dataInicial=start, dataFinal=end,
            situacoes=[SETTLED, PARTIAL],
        )  # fmt: skip

    async def finance(bling: BlingReading) -> Listed:
        with bling_errors(ABOUT[question.asked.topic].label):
            return await read(bling, ErpReader(question.needs))

    found = await seen.run(P.VIEW_FINANCE, finance)
    warnings = [
        "Uma conta recebida pode ser de uma venda de outro período: a diferença entre os dois valores não é o que "
        "falta receber.",
        "Nem toda venda gera uma conta a receber no Bling.",
    ]
    if not total.completo:
        warnings.insert(0, "Vendas incompletas: não use como total do período.")
    whole = [row for row in found.rows if row.get("situacao") == SETTLED]
    part = [row for row in found.rows if row.get("situacao") == PARTIAL]
    received, missing = _sum(whole, "valor")
    promised, unknown = _sum(part, "valor")
    missing += unknown
    if total.regra.substituida:
        warnings.append("A empresa publicou outra regra durante este cálculo. Refaça a pergunta para usá-la.")
    if total.situacoes_desconhecidas:
        warnings.append(
            f"{total.situacoes_desconhecidas} pedidos têm uma situação que a conta não lista e ficaram fora."
        )
    if missing:
        warnings.append(f"{_count(missing, 'conta recebida veio', 'contas recebidas vieram')} sem valor.")
    text = (
        f"{'Vendas, em parte' if not total.completo else 'Vendas'}: "
        f"{_count(total.quantidade, 'pedido', 'pedidos')}, {brl(total.valor)}. "
        f"Recebidas por inteiro: {_partial(found, warnings).lower()}{_count(len(whole), 'conta', 'contas')}, "
        f"{brl(received)}."
    )
    if part:
        text += (
            f" Recebidas em parte: {_count(len(part), 'conta', 'contas')} de {brl(promised)} no valor inteiro. O Bling "
            "não diz quanto já entrou delas."
        )
    criteria = [
        ("Período", period(start, end)),
        ("Vendas", f"Data do pedido; {', '.join(total.criterios.situacoes)}"),
        ("Recebimentos", "Data da quitação; contas recebidas por inteiro ou em parte"),
        _WHOLE,
    ]
    return Answer(text, criteria, None, warnings, rules=total.regra.versao)


# --- fiscal ------------------------------------------------------------------------------------


async def _notes(question: Question, seen: Witness) -> Answer:
    asked, (start, end) = question.asked, question.span
    consumer = asked.topic is Topic.CONSUMER
    path = "/nfce" if consumer else "/nfe"
    kinds = [None] if consumer else {"entrada": ["0"], "saida": ["1"]}.get(asked.side or "", ["1", "0"])
    states = _NOTES.get(asked.state or "", (None,))

    async def read(bling: BlingReading, reader: ErpReader) -> Listed:
        found = []
        for kind in kinds:
            for state in states:
                filters: dict[str, Any] = {"dataEmissaoInicial": start, "dataEmissaoFinal": end}
                filters |= ({"tipo": kind} if kind else {}) | ({"situacao": state} if state else {})
                found.append(await reader.every(bling, path, **filters))
        return _together(*found)

    found = await _read(question, seen, read)
    warnings: list[str] = []
    alone = len(found.rows) == 1
    text = f"{_partial(found, warnings)}{len(found.rows)} {'NFC-e' if consumer else 'NF-e'}"
    text += f" {asked.state.removesuffix('s') if alone else asked.state}." if asked.state else "."
    if not asked.state and found.rows:
        text += f" {_tally(found.rows)}."
    if not asked.state:
        warnings.append("Sem pedir as canceladas, o Bling as deixa fora desta lista.")
    if not consumer:
        warnings.append("São só as NF-e. As do consumidor (NFC-e) e as de serviço (NFS-e) são consultas à parte.")
    warnings.append("A lista do Bling não traz o valor de cada nota.")
    criteria = [("Período", period(start, end)), ("Data", "Data de emissão"), _WHOLE]
    if not consumer:
        both = {"entrada": "De entrada", "saida": "De saída"}.get(asked.side or "", "De entrada e de saída")
        criteria.insert(2, ("Notas", both))
    return Answer(text, criteria, _notes_table(question, ABOUT[asked.topic].label, found.rows), warnings)


def _tally(rows: Iterable[Row]) -> str:
    tally = Counter(NOTE.get(row.get("situacao"), "Outra situação") for row in rows)
    return "; ".join(f"{name}: {number}" for name, number in tally.most_common())


def _notes_table(question: Question, title: str, rows: Sequence[Row]) -> dict | None:
    columns = [("Número", _at("numero")), ("Emissão", _on("dataEmissao")), ("Situação", _named(NOTE))]
    if question.named:
        columns.insert(2, ("Contato", _at("contato.nome")))
    return _table(title, columns, rows)


async def _attention(question: Question, seen: Witness) -> Answer:
    start, end = question.span
    filters = {"dataEmissaoInicial": start, "dataEmissaoFinal": end}

    async def read(bling: BlingReading, reader: ErpReader) -> list[tuple[str, Listed]]:
        return [
            ("de saída", await reader.every(bling, "/nfe", tipo="1", **filters)),
            ("de entrada", await reader.every(bling, "/nfe", tipo="0", **filters)),
            ("ao consumidor", await reader.every(bling, "/nfce", **filters)),
        ]

    lists = await _read(question, seen, read)
    warnings: list[str] = []
    rows = [row | {"_": kind} for kind, found in lists for row in found.rows if row.get("situacao") in CARE]
    odd = sum(row.get("situacao") not in NOTE for _, found in lists for row in found.rows)
    for kind, found in lists:
        if found.gap:
            warnings.append(f"Notas {kind}: lista incompleta. {found.gap}")
    if odd:
        warnings.append(
            f"{_count(odd, 'nota está', 'notas estão')} em uma situação que o contrato do Bling não descreve."
        )
    if rows:
        parts = []
        for kind, _ in lists:
            if mine := [row for row in rows if row["_"] == kind]:
                parts.append(f"{kind}, {len(mine)} ({_tally(mine)})")
        text = "Leitura incompleta: ao menos " if any(found.gap for _, found in lists) else ""
        text += f"{_count(len(rows), 'nota pede', 'notas pedem')} atenção: {'; '.join(parts)}."
    elif any(found.gap for _, found in lists):
        text = "Nas notas que consegui ler, nenhuma pede atenção. A leitura não foi completa."
    else:
        text = "Nenhuma nota do período está nessas situações."
    warnings.append("As notas de serviço (NFS-e) não entram nesta consulta.")
    warnings.append("Vejo só a situação de cada nota. Se há imposto ou cadastro errado, a lista do Bling não diz.")
    columns = [
        ("Nota", _at("_")), ("Número", _at("numero")), ("Emissão", _on("dataEmissao")), ("Situação", _named(NOTE)),
    ]  # fmt: skip
    criteria = [
        ("Período", period(start, end)),
        ("Data", "Data de emissão"),
        ("Pede atenção", ", ".join(NOTE[one] for one in CARE)),
        _WHOLE,
    ]
    return Answer(text, criteria, _table("Notas que pedem atenção", columns, rows), warnings)


# --- compras -----------------------------------------------------------------------------------


async def _purchase_states(bling: BlingReading, reader: ErpReader) -> dict[int, str]:
    """As situações do módulo de compras desta conta, pelo nome. Vazio se ela não deixa reconhecê-lo."""
    modules = await reader.every(bling, "/situacoes/modulos")
    ids = {
        row["id"]
        for row in modules.rows
        if isinstance(row.get("id"), int)
        and _PURCHASE_MODULE & {fold(str(row.get(name) or "")).strip() for name in ("nome", "descricao")}
    }
    if len(ids) != 1:
        return {}
    steps = await reader.every(bling, "/situacoes/modulos/{idModuloSistema}/transicoes", idModuloSistema=ids.pop())
    ends = [row.get(side) for row in steps.rows for side in ("situacaoOrigem", "situacaoDestino")]
    return {one["id"]: str(one["nome"]) for one in ends if isinstance(one, dict) and one.get("id") and one.get("nome")}


@dataclass(frozen=True)
class _Bought:
    orders: Listed
    states: dict[int, str]
    names: dict[int, str]
    nameless: bool = False  # a leitura de contatos não está ligada

    def state(self, row: Row) -> str | None:
        return self.states.get(_of(row, "situacao.id"))

    def of(self, row: Row, kinds: frozenset[str]) -> bool:
        return fold(self.state(row) or "").strip() in kinds

    def supplier(self, row: Row) -> str | None:
        one = _of(row, "fornecedor.id")
        return self.names.get(one) or (f"Fornecedor {one}" if one else None)

    def warn(self, warnings: list[str]) -> None:
        if self.nameless:
            warnings.append("A leitura de contatos não está ligada: a tabela traz só o número de cada fornecedor.")


async def _bought(question: Question, seen: Witness) -> _Bought:
    start, end = question.span

    async def read(bling: BlingReading, reader: ErpReader) -> _Bought:
        orders = await reader.every(bling, "/pedidos/compras", dataInicial=start, dataFinal=end)
        try:
            states = await _purchase_states(bling, reader) if orders.rows else {}
        except NotAvailable:
            states = {}
        names: dict[int, str] = {}
        nameless = False
        ids = sorted({one for row in orders.rows if isinstance(one := _of(row, "fornecedor.id"), int) and one})
        for first in range(0, len(ids) if question.named else 0, 100):
            some = ids[first : first + 100]
            try:
                people = await reader.every(bling, "/contatos", criterio=1, idsContatos=some)
            except NotAvailable:  # os pedidos já foram lidos, e respondem sem os nomes
                nameless = True
                break
            if {row.get("id") for row in people.rows} - set(some):
                raise UnexpectedToolResponse("contato que não foi pedido")
            names |= {row["id"]: row["nome"] for row in people.rows if row.get("nome")}
        return _Bought(orders, states, names, nameless)

    return await _read(question, seen, read)


_NO_STATES = "Não consegui reconhecer as situações de compra desta conta do Bling"


def _purchase_columns(question: Question, bought: _Bought) -> list:
    columns = [
        ("Pedido", _at("numero")), ("Data", _on("data")), ("Previsto", _on("dataPrevista")),
        ("Situação", lambda row: bought.state(row) or "Não reconhecida"), ("Total", _money("total")),
    ]  # fmt: skip
    if question.named:
        columns.insert(1, ("Fornecedor", bought.supplier))
    return columns


async def _purchases(question: Question, seen: Witness) -> Answer:
    bought = await _bought(question, seen)
    rows, warnings = bought.orders.rows, []
    bought.warn(warnings)
    amount, missing = _sum(rows, "total")
    text = f"{_partial(bought.orders, warnings)}{_count(len(rows), 'pedido de compra', 'pedidos de compra')}"
    text += f", somando {brl(amount)}." if rows else "."
    if missing:
        warnings.append(f"{_count(missing, 'pedido veio', 'pedidos vieram')} sem total.")
    if rows and bought.states:
        tally = Counter(bought.state(row) or "Não reconhecida" for row in rows)
        text += " " + "; ".join(f"{name}: {number}" for name, number in tally.most_common()) + "."
    if any(bought.of(row, _UNDONE) for row in rows):
        warnings.append("A soma inclui os pedidos cancelados.")
    elif rows and not bought.states:
        warnings.append(f"{_NO_STATES}: a soma pode incluir pedidos cancelados.")
    criteria = [("Período", period(*question.span)), ("Data", "Data do pedido"), _WHOLE]
    return Answer(text, criteria, _table("Pedidos de compra", _purchase_columns(question, bought), rows), warnings)


async def _pending(question: Question, seen: Witness) -> Answer:
    bought = await _bought(question, seen)
    if bought.orders.rows and not bought.states:
        raise QueryFailed(Failure.INVALID, f"{_NO_STATES}, então não sei dizer quais pedidos estão pendentes.")
    warnings: list[str] = []
    rows = [row for row in bought.orders.rows if bought.of(row, _WAITING)]
    odd = {
        bought.state(row) or "sem nome" for row in bought.orders.rows if not bought.of(row, _WAITING | _ENDED | _UNDONE)
    }
    today = question.today.isoformat()
    late = [row for row in rows if (day := str(row.get("dataPrevista") or "")[:10]) and day < today]
    undated = sum(not row.get("dataPrevista") for row in rows)
    only_late = question.asked.state == "atrasadas"
    rows = late if only_late else rows
    bought.warn(warnings)
    amount, missing = _sum(rows, "total")
    text = f"{_partial(bought.orders, warnings)}{_count(len(rows), 'pedido', 'pedidos')} de compra "
    word = "atrasado" if only_late else "pendente"
    text += f"{word if len(rows) == 1 else f'{word}s'}"
    text += f", somando {brl(amount)}." if rows else "."
    if late and not only_late:
        text += f" {_count(len(late), 'passou', 'passaram')} da data prevista."
    if missing:
        warnings.append(f"{_count(missing, 'pedido veio', 'pedidos vieram')} sem total.")
    if odd:
        warnings.append(f"Não sei se estas situações contam como pendentes e deixei de fora: {', '.join(sorted(odd))}.")
    if undated:
        warnings.append(f"{_count(undated, 'pedido pendente não tem', 'pedidos pendentes não têm')} data prevista.")
    warnings.append("Só entram os pedidos feitos no período.")
    criteria = [("Período", period(*question.span)), ("Data", "Data do pedido"), _WHOLE]
    rows.sort(key=lambda row: str(row.get("dataPrevista") or "9999"))
    title = "Compras atrasadas" if only_late else "Compras pendentes"
    return Answer(text, criteria, _table(title, _purchase_columns(question, bought), rows), warnings)


async def _suppliers(question: Question, seen: Witness) -> Answer:
    bought = await _bought(question, seen)
    warnings: list[str] = []
    counted = [row for row in bought.orders.rows if not bought.of(row, _UNDONE)]
    if counted and not bought.states:
        warnings.append(f"{_NO_STATES}: a conta pode incluir pedidos cancelados.")
    elif strange := sum(bought.state(row) is None for row in counted):
        warnings.append(
            f"{_count(strange, 'pedido tem', 'pedidos têm')} uma situação que não reconheci e podem estar cancelados."
        )
    bought.warn(warnings)
    groups: dict[int, list[Row]] = defaultdict(list)
    for row in counted:
        if isinstance(one := _of(row, "fornecedor.id"), int) and one:
            groups[one].append(row)
    if alone := len(counted) - sum(map(len, groups.values())):
        warnings.append(f"{_count(alone, 'pedido não tem', 'pedidos não têm')} fornecedor e ficaram de fora.")
    totals = {one: _sum(rows, "total") for one, rows in groups.items()}
    if any(missing for _, missing in totals.values()):
        warnings.append("Há pedidos sem total: a ordem pode mudar.")
    order = sorted(groups, key=lambda one: (-totals[one][0], one))
    ranked = [
        {
            "lugar": place, "nome": bought.names.get(one) or f"Fornecedor {one}",
            "pedidos": len(groups[one]), "total": str(totals[one][0]),
        }
        for place, one in enumerate(order, 1)
    ]  # fmt: skip
    _partial(bought.orders, warnings)
    if not bought.orders.rows:
        text = "Não encontrei compras nesse período."
        if bought.orders.gap:
            text = "Não consegui ler as compras do período por inteiro, e nenhuma veio."
    elif not ranked:
        text = f"Li {_count(len(bought.orders.rows), 'pedido', 'pedidos')} de compra, e nenhum serve para comparar "
        text += "fornecedores."
    else:
        whole = sum((amount for amount, _ in totals.values()), Decimal(0))
        first = totals[order[0]][0]
        share = f", {first / whole * 100:.0f}% das compras lidas" if whole > 0 else ""
        text = (
            f"{'Lista parcial. ' if bought.orders.gap else ''}Comprei de "
            f"{_count(len(ranked), 'fornecedor', 'fornecedores')}, somando {brl(whole)}. O maior soma "
            f"{brl(first)}{share}."
        ).replace("Comprei", "A empresa comprou")
    if ranked and not question.named:
        warnings.append("Seu perfil não mostra o nome dos fornecedores: a tabela traz só o número de cada um.")
    columns = [
        ("Nº", _at("lugar")),
        ("Fornecedor", _at("nome")),
        ("Pedidos", _at("pedidos")),
        ("Total", _money("total")),
    ]
    criteria = [
        ("Período", period(*question.span)),
        ("Volume", "Valor dos pedidos de compra, sem os cancelados"),
        _WHOLE,
    ]
    return Answer(text, criteria, _table("Fornecedores por volume", columns, ranked), warnings)


# --- vendas com estoque ------------------------------------------------------------------------


@dataclass(frozen=True)
class _Need:
    product: Sold
    available: Decimal | None
    days: int
    horizon: int

    @property
    def daily(self) -> Decimal:
        return self.product.quantity / self.days

    @property
    def lasts(self) -> Decimal | None:
        if self.available is None:
            return None
        return max(self.available, Decimal(0)) / self.daily

    @property
    def missing(self) -> int | None:
        if self.available is None:
            return None
        # Uma só divisão, exata: a dízima do ritmo pediria uma peça a mais.
        short = Fraction(self.product.quantity * self.horizon - self.available * self.days) / self.days
        return max(0, math.ceil(short))


async def _needs(
    question: Question, span: tuple[date, date], seen: Witness, most: int
) -> tuple[Period, list[_Need], Stocked | None, bool]:
    left = MAX_READS

    async def spend() -> None:
        nonlocal left
        left -= 1
        if left < 0:
            raise QueryFailed(Failure.UNAVAILABLE, "A conta leria páginas demais. Escolha um período menor.")

    (sales,), _ = await sold_of(seen, question.sold, (span,), spend, question.rules)
    sold = [one for one in sales.products.values() if one.quantity > 0]
    best = sorted(sold, key=lambda one: (-one.quantity, one.product_id))
    chosen = best[:most]
    if not chosen:
        return sales, [], None, False

    async def read(bling: BlingReading) -> Stocked:
        return await stock_of(bling, question.products, question.scope, tuple(one.product_id for one in chosen), None)

    stock = await seen.run(P.VIEW_STOCK, read)
    found = [_Need(one, stock.stock[one.product_id].disponivel, sales.days, question.asked.horizon) for one in chosen]
    return sales, found, stock, len(best) > most


def _number(value: Decimal | int | None) -> str | None:
    if value is None:
        return None
    return "menos de 0,01" if 0 < value < Decimal("0.01") else shown(Decimal(value))


async def _to_buy(question: Question, seen: Witness) -> Answer:
    buying = question.asked.topic is Topic.BUY
    # Os dias que ainda não chegaram não venderam nada: entrar na conta só faria o ritmo parecer menor.
    start, end = question.span[0], min(question.span[1], question.today)
    if end < start:
        raise QueryFailed(Failure.INVALID, "Esse período ainda não começou. Diga um que já tenha vendas.")
    sales, found, stock, cut = await _needs(question, (start, end), seen, MOST_PRODUCTS if buying else BEST)
    horizon, warnings = question.asked.horizon, []
    if sales.gap:
        warnings.append(f"Vendas incompletas: {sales.gap} O que falta comprar pode ser mais do que isto.")
    short = [one for one in found if one.missing]
    short.sort(key=lambda one: (one.lasts, one.product.product_id))
    if unknown := sum(one.available is None for one in found):
        warnings.append(f"{_count(unknown, 'produto vendido não tem', 'produtos vendidos não têm')} saldo conhecido.")
    if cut and buying:
        warnings.append(f"Só conferi o estoque dos {MOST_PRODUCTS} mais vendidos.")
    if buying:
        warnings.append("A conta não desconta as compras que já foram pedidas. Veja também as compras pendentes.")
    warnings.append("É uma conta simples pelo ritmo do período: não considera época do ano, prazo de entrega ou lote.")
    if stock and stock.stale:
        warnings.append("Os saldos têm mais de 15 minutos.")
    if end < question.span[1]:
        warnings.append(f"O período vai além de hoje: usei as vendas até {br(end)}.")
    when = period(start, end)
    if not found and sales.gap:
        text = f"Não consegui ler por inteiro as vendas {when}, e nenhum item veio."
    elif not found:
        text = f"Não encontrei itens vendidos {when}."
    elif unknown == len(found):
        text = "Não consegui o saldo de nenhum dos produtos vendidos, então não sei dizer o que falta."
    elif not short and sales.gap:
        text = "As vendas não vieram inteiras, então não dá para dizer que o estoque dura."
    elif not short:
        text = f"Pelo ritmo {when}, nenhum dos {len(found) - unknown} produtos com saldo conhecido dura menos de "
        text += f"{horizon} dias."
    else:
        least = "ao menos " if sales.gap else ""
        text = f"Pelo ritmo {when}, {least}{_count(len(short), 'produto dura', 'produtos duram')} menos de "
        text += f"{horizon} dias."
        first = [f"{one.product.description}, {_number(one.lasts)} dias" for one in short[:3]]
        text += f" {'No máximo' if sales.gap else 'Os que acabam antes'}: {'; '.join(first)}."
    rows = [
        {
            "codigo": one.product.code, "nome": one.product.description, "dia": _number(one.daily),
            "tem": _number(one.available), "dura": _number(one.lasts), "falta": one.missing,
        }
        for one in short
    ]  # fmt: skip
    columns = [
        ("Código", _at("codigo")), ("Produto", _at("nome")),
        ("Vende por dia, ao menos" if sales.gap else "Vende por dia", _at("dia")), ("Disponível", _at("tem")),
        ("Dura no máximo (dias)" if sales.gap else "Dura (dias)", _at("dura")),
    ]  # fmt: skip
    if buying:
        columns.append((f"Falta{', ao menos,' if sales.gap else ''} para {horizon} dias", _at("falta")))
    criteria = [
        ("Vendas", when),
        ("Ritmo", "Quantidade vendida dividida por todos os dias do período"),
        ("Estoque precisa durar", _count(horizon, "dia", "dias")),
        *([("Vende bem", f"Os {BEST} primeiros em quantidade")] if not buying else []),
        _WHOLE,
    ]
    used = (question.sold, question.products) if stock else (question.sold,)
    title = "O que comprar" if buying else "Vende bem e está acabando"
    return Answer(text, criteria, _table(title, columns, rows), warnings, used, stock, question.rules.number)


# --- cadastros e o que só a REST faz -----------------------------------------------------------


@dataclass(frozen=True)
class _Plain:
    """Uma lista sem conta nenhuma além de contar."""

    path: str
    one: str
    many: str
    columns: tuple[tuple[str, Callable[[Row], Any]], ...]
    dates: tuple[str, str] | None = None
    dated: str | None = None  # como a pessoa chama a data que filtra
    amount: tuple[str, Callable[[Row], Any]] | None = None  # o valor, e a situação que o separa


_SITUATION = ("Situação", _at("situacao"))
_PLAIN = {
    Topic.CATEGORIES: _Plain("/categorias/produtos", "categoria", "categorias", (("Categoria", _at("descricao")),)),
    Topic.GROUPS: _Plain(
        "/grupos-produtos", "grupo de produtos", "grupos de produtos",
        (("Grupo", _at("nome")), ("Dentro de", _at("grupoProdutoPai.nome"))),
    ),
    Topic.DEPOSITS: _Plain(
        "/depositos", "depósito", "depósitos",
        (("Depósito", _at("descricao")), ("Padrão", _at("padrao")), ("Fora do saldo", _at("desconsiderarSaldo"))),
    ),
    Topic.LOGISTICS: _Plain(
        "/logisticas", "logística", "logísticas",
        (("Logística", _at("descricao")), ("Integração", _at("tipoIntegracao")), _SITUATION),
    ),
    Topic.SERVICES: _Plain(
        "/nfse", "nota de serviço", "notas de serviço",
        (("Número", _at("numero")), ("Emissão", _on("dataEmissao")), ("Situação", _named(_SERVICE)),
         ("Valor", _money("valor"))),
        ("dataEmissaoInicial", "dataEmissaoFinal"), "Data de emissão", ("valor", _named(_SERVICE)),
    ),
    Topic.SELLERS: _Plain(
        "/vendedores", "vendedor", "vendedores",
        (("Vendedor", _at("contato.nome")), ("Limite de desconto (%)", _at("descontoLimite"))),
    ),
    Topic.CASH: _Plain(
        "/caixas", "lançamento", "lançamentos",
        (("Data", _on("data")), ("Descrição", _at("descricao")), ("Tipo", _at("debCred")), ("Valor", _money("valor"))),
        ("dataInicial", "dataFinal"), "Data do lançamento",
    ),
    Topic.CONTRACTS: _Plain(
        "/contratos", "contrato", "contratos",
        (("Número", _at("numero")), ("Data", _on("data")), ("Descrição", _at("descricao")), ("Valor", _money("valor"))),
        ("dataCriacaoInicio", "dataCriacaoFinal"), "Data em que o contrato foi criado no Bling",
    ),
    Topic.SERVICE_ORDERS: _Plain(
        "/ordens/servico", "ordem de serviço", "ordens de serviço",
        (("Número", _at("numero")), ("Data", _on("data")), ("Prevista", _on("dataPrevista")),
         ("Total", _money("total"))),
        ("dataInicial", "dataFinal"), "Data da ordem",
    ),
    Topic.PRODUCTION: _Plain(
        "/ordens-producao", "ordem de produção", "ordens de produção",
        (("Número", _at("numero")), ("Previsão", _on("dataPrevisaoFinal")), ("Situação", _at("situacao.nome"))),
    ),
    Topic.CHANNELS: _Plain(
        "/canais-venda", "canal de venda", "canais de venda", (("Canal", _at("descricao")), ("Tipo", _at("tipo"))),
    ),
    Topic.PAYMENT: _Plain(
        "/formas-pagamentos", "forma de pagamento", "formas de pagamento", (("Forma", _at("descricao")), _SITUATION),
    ),
    Topic.PRICES: _Plain(
        "/listas-precos", "lista de preços", "listas de preços",
        (("Lista", _at("nome")), ("Começa", _on("dataInicio")), ("Termina", _on("dataFim"))),
    ),
}  # fmt: skip


def only_rest(topic: Topic) -> bool:
    """O assunto depende de um caminho que o MCP não tem: sem um aplicativo do Bling, a consulta é recusada."""
    return topic in _PLAIN and operations()[_PLAIN[topic].path].tool is None


async def _plain(question: Question, seen: Witness) -> Answer:
    about = _PLAIN[question.asked.topic]
    filters = dict(zip(about.dates, question.span, strict=True)) if about.dates else {}

    async def read(bling: BlingReading, reader: ErpReader) -> Listed:
        return await reader.every(bling, about.path, **filters)

    found = await _read(question, seen, read)
    warnings: list[str] = []
    text = f"{_partial(found, warnings)}{_count(len(found.rows), about.one, about.many)}."
    if about.amount and found.rows:
        amount, situation = about.amount
        text += f" {_apart(found.rows, situation, amount)}"
        if missing := _sum(found.rows, amount)[1]:
            warnings.append(f"{_count(missing, 'registro veio', 'registros vieram')} sem valor.")
    criteria = [*([("Período", period(*question.span)), ("Data", about.dated)] if about.dates else []), _WHOLE]
    return Answer(text, criteria, _table(ABOUT[question.asked.topic].label, about.columns, found.rows), warnings)


async def _proposals(question: Question, seen: Witness) -> Answer:
    start, end = question.span
    state = _PROPOSALS.get(question.asked.state or "")

    async def read(bling: BlingReading, reader: ErpReader) -> Listed:
        filters = {"dataInicial": start, "dataFinal": end} | ({"situacao": state} if state else {})
        return await reader.every(bling, "/propostas-comerciais", **filters)

    found = await _read(question, seen, read)
    warnings: list[str] = []
    amount, missing = _sum(found.rows, "total")
    if missing:
        warnings.append(f"{_count(missing, 'proposta veio', 'propostas vieram')} sem total.")
    text = f"{_partial(found, warnings)}{_count(len(found.rows), 'proposta', 'propostas')}"
    text += f" na situação “{state}”" if state else ""
    if state:
        text += f", somando {brl(amount)}." if found.rows else "."
    else:
        text += f". {_apart(found.rows, _at('situacao'), 'total')}" if found.rows else "."
    columns = [("Número", _at("numero")), ("Data", _on("data")), _SITUATION, ("Total", _money("total"))]
    criteria = [("Período", period(start, end)), ("Data", "Data da proposta"), ("Situação", state or "Todas"), _WHOLE]
    return Answer(text, criteria, _table("Propostas comerciais", columns, found.rows), warnings)


_CONTACT = {"A": "Ativo", "I": "Inativo", "S": "Sem movimento"}


async def _contacts(question: Question, seen: Witness) -> Answer:
    async def read(bling: BlingReading, reader: ErpReader) -> Listed:
        return await reader.every(bling, "/contatos", most=2, criterio=1, pesquisa=question.asked.text)

    found = await _read(question, seen, read)
    warnings = [
        "O telefone, o endereço e o documento não aparecem aqui. Veja no Bling.",
        "A busca é em todos os contatos: não separa clientes de fornecedores.",
    ]
    rows = [row for row in found.rows if row.get("situacao") != "E"]
    text = f"{_partial(found, warnings)}{_count(len(rows), 'contato encontrado', 'contatos encontrados')}."
    columns = [
        ("Nome", _at("nome")), ("Código", _at("codigo")),
        ("Situação", lambda row: _CONTACT.get(row.get("situacao"), "Outra situação")),
    ]  # fmt: skip
    # O nome procurado não vai para os critérios: eles ficam guardados, e a pergunta já o diz.
    return Answer(
        text, [("Busca", "Pelo nome escrito na pergunta"), _WHOLE], _table("Contatos", columns, rows), warnings
    )


_ANSWERS: Mapping[Topic, Callable[[Question, Witness], Awaitable[Answer]]] = {
    **dict.fromkeys(_PLAIN, _plain),
    Topic.ATTENTION: _attention,
    Topic.COMPARED: _sales_and_receipts,
    Topic.SUPPLIERS: _suppliers,
    Topic.BUY: _to_buy,
    Topic.RUNNING_OUT: _to_buy,
    Topic.PENDING: _pending,
    Topic.RECEIVABLE: _money_list,
    Topic.PAYABLE: _money_list,
    Topic.CONSUMER: _notes,
    Topic.INVOICES: _notes,
    Topic.PURCHASES: _purchases,
    Topic.PROPOSALS: _proposals,
    Topic.CONTACTS: _contacts,
}
