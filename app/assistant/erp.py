"""O que uma pergunta sobre os outros módulos do Bling quer dizer, lido pela aplicação e sem o modelo.

A leitura é de mundo fechado, como em meaning.py: o assunto, a situação e o período saem da frase, e uma palavra que
sobrar vira pergunta. "Contas a pagar do fornecedor X" não vira "contas a pagar".
"""

import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum

from app.access.permissions import Access, Permission, Reach
from app.assistant import heard
from app.assistant.phrases import fold

P = Permission
ERP = "consultar_bling"


class Topic(StrEnum):
    # As contas entre módulos vêm antes: "contas a receber" dentro de uma delas não é a lista.
    ATTENTION = "fiscal_pede_atencao"
    COMPARED = "vendas_e_recebimentos"
    SUPPLIERS = "fornecedores_por_volume"
    BUY = "o_que_comprar"
    RUNNING_OUT = "vende_bem_e_acaba"
    PENDING = "compras_pendentes"
    RECEIVABLE = "contas_a_receber"
    PAYABLE = "contas_a_pagar"
    CONSUMER = "notas_ao_consumidor"
    SERVICES = "notas_de_servico"
    INVOICES = "notas_fiscais"
    PURCHASES = "pedidos_de_compra"
    PROPOSALS = "propostas"
    CONTACTS = "contatos"
    CATEGORIES = "categorias"
    GROUPS = "grupos_de_produtos"
    DEPOSITS = "depositos"
    LOGISTICS = "logisticas"
    SELLERS = "vendedores"
    CASH = "caixa"
    CONTRACTS = "contratos"
    SERVICE_ORDERS = "ordens_de_servico"
    PRODUCTION = "ordens_de_producao"
    CHANNELS = "canais_de_venda"
    PAYMENT = "formas_de_pagamento"
    PRICES = "listas_de_preco"


class Span(StrEnum):
    NONE = "nenhum"  # um cadastro: não tem período
    ASKED = "obrigatorio"


@dataclass(frozen=True)
class About:
    """O que cada assunto exige. `needs` vale sempre na empresa toda: o Bling não separa isto por unidade."""

    label: str
    shape: re.Pattern
    needs: tuple[Permission, ...]
    span: Span = Span.ASKED
    states: Mapping[str, re.Pattern] = field(default_factory=dict)


def _re(shape: str) -> re.Pattern:
    return re.compile(rf"\b(?:{shape})\b")


_DUE = _re(r"(?:ainda )?(?:a|por|vao|vai) vencer")
_OPEN = _re(r"em aberto|abert[oa]s?|pendentes?|(?:que )?(?:ainda )?nao (?:foram )?(?:pag|recebid)[oa]s")
_LATE = _re(r"vencid[oa]s?|atrasad[oa]s?|em atraso")
_CANCELLED = _re(r"cancelad[oa]s?")
_BACK = _re(r"devolvid[oa]s?")
_MONEY = {"vencidas": _LATE, "a_vencer": _DUE, "abertas": _OPEN, "canceladas": _CANCELLED, "devolvidas": _BACK}
_NOTES = {
    "autorizadas": _re(r"autorizad[oa]s?"),
    "rejeitadas": _re(r"rejeitad[oa]s?"),
    "denegadas": _re(r"denegad[oa]s?"),
    "pendentes": _re(r"pendentes?"),
    "canceladas": _CANCELLED,
}
_NOTE = r"notas? fisca(?:l|is)|nfs?[ -]?es?|notas?"
_SUPPLIER = r"fornecedor(?:es)?"
_NEEDS_CARE = (
    r"(?:que )?(?:pedem|pede|precisam de|precisa de|exigem|exige|merecem|merece|requerem|requer) (?:minha |a minha )?"
    r"atencao|com problemas?"
)
ABOUT: Mapping[Topic, About] = {
    Topic.ATTENTION: About(
        "Notas fiscais que pedem atenção",
        _re(rf"(?:(?:documentos fiscais|{_NOTE}) )(?:{_NEEDS_CARE})"),
        (P.VIEW_FISCAL,),
    ),
    Topic.COMPARED: About(
        "Vendas e recebimentos",
        _re(
            r"(?:panorama|resumo|comparacao|comparativo) (?:de |das |entre )?(?:as )?vendas (?:e|x|com|versus|vs) "
            r"(?:os |dos )?recebimentos|vendas (?:x|versus|vs|e) (?:os )?recebimentos|"
            r"quanto (?:vendemos|vendeu) e (?:quanto )?(?:recebemos|recebeu)|vendemos e (?:quanto )?recebemos"
        ),
        (P.VIEW_REVENUE, P.VIEW_FINANCE),
    ),
    Topic.SUPPLIERS: About(
        "Fornecedores por volume de compra",
        _re(
            rf"(?:{_SUPPLIER}) (?:com|de) (?:o )?maior(?:es)? (?:volumes?|valor(?:es)?)(?: de (?:compras?|pedidos))?|"
            rf"(?:maiores|principais) {_SUPPLIER}|(?:de )?(?:quais?|que) {_SUPPLIER} (?:mais compramos|compramos mais)|"
            r"de quem (?:mais compramos|compramos mais)"
        ),
        (P.VIEW_PURCHASES, P.VIEW_COSTS),
    ),
    Topic.BUY: About(
        "O que comprar",
        _re(
            r"(?:o )?que (?:(?:eu |nos )?(?:preciso|precisamos|devo|devemos|tenho que|temos que) )?(?:comprar|repor)|"
            r"sugestao de compras?|(?:quais|que) (?:produtos|pecas|itens) (?:preciso|precisamos|devo|devemos) "
            r"(?:comprar|repor)|quanto (?:comprar|repor)"
        ),
        (P.VIEW_REVENUE, P.VIEW_STOCK),
    ),
    Topic.RUNNING_OUT: About(
        "O que vende bem e está acabando",
        _re(
            r"(?:o )?(?:que )?(?:mais )?vend(?:e|em)(?: bem| mais)? e (?:que )?(?:esta(?:o)? )?(?:acabando|no fim)|"
            r"(?:esta(?:o)? |que esta(?:o)? )?(?:acabando|no fim do estoque|para acabar)"
        ),
        (P.VIEW_REVENUE, P.VIEW_STOCK),
    ),
    Topic.PENDING: About(
        "Pedidos de compra pendentes",
        _re(
            r"(?:pedidos? de compras?|compras?) (?:(?:que )?estao )?(?:pendentes?|em aberto|abert[oa]s?|"
            r"(?:que )?(?:ainda )?nao chegaram|atrasad[oa]s?|em atraso)|"
            r"(?:o )?que (?:falta|ainda nao) (?:chegar|chegou)(?: dos? fornecedor(?:es)?)?"
        ),
        (P.VIEW_PURCHASES, P.VIEW_COSTS),
        states={"atrasadas": _LATE},
    ),
    Topic.RECEIVABLE: About(
        "Contas a receber",
        _re(
            r"contas? (?:a|para|pra) receber|(?:o )?que (?:temos|tenho|falta) (?:a|para|pra) receber|recebiveis|"
            r"recebimentos?|contas? recebidas?|(?:quanto )?recebemos|titulos? a receber"
        ),
        (P.VIEW_FINANCE,),
        states=_MONEY | {"parciais": _re(r"parcia(?:l|is)(?:mente recebid[oa]s)?"), "quitadas": _re(r"recebid[oa]s?")},
    ),
    Topic.PAYABLE: About(
        "Contas a pagar",
        _re(
            r"contas? (?:a|para|pra) pagar|(?:o )?que (?:temos|tenho|falta) (?:a|para|pra) pagar|"
            r"titulos? a pagar|(?:quanto )?pagamos|pagamentos? a fornecedores|contas? pagas?|contas?(?= vencid)"
        ),
        (P.VIEW_FINANCE,),
        states=_MONEY | {"parciais": _re(r"parcia(?:l|is)(?:mente pag[oa]s)?"), "quitadas": _re(r"pag[oa]s?")},
    ),
    Topic.CONSUMER: About(
        "Notas ao consumidor (NFC-e)",
        _re(r"nfc[ -]?es?|notas? (?:fisca(?:l|is) )?(?:de |ao |do )consumidor|cupo(?:m|ns) fisca(?:l|is)"),
        (P.VIEW_FISCAL,),
        states=_NOTES,
    ),
    Topic.SERVICES: About(
        "Notas de serviço (NFS-e)",
        _re(r"nfs[ -]?es?|notas? (?:fisca(?:l|is) )?de servicos?"),
        (P.VIEW_FISCAL,),
    ),
    Topic.INVOICES: About(
        "Notas fiscais (NF-e)",
        _re(r"nf[ -]?es?|notas? fisca(?:l|is)|notas(?= (?:autorizad|rejeitad|denegad|de entrada|de saida))"),
        (P.VIEW_FISCAL,),
        states=_NOTES,
    ),
    Topic.PURCHASES: About(
        "Pedidos de compra",
        _re(r"pedidos? de compras?|compras (?:feitas|que fizemos)|(?:quanto )?compramos"),
        (P.VIEW_PURCHASES, P.VIEW_COSTS),
    ),
    Topic.PROPOSALS: About(
        "Propostas comerciais",
        _re(r"propostas?(?: comercia(?:l|is))?|orcamentos?"),
        (P.VIEW_ORDERS,),
        states={
            "nao_aprovadas": _re(r"nao aprovad[oa]s?|recusad[oa]s?"),
            "aprovadas": _re(r"aprovad[oa]s?"),
            "pendentes": _re(r"pendentes?"),
            "aguardando": _re(r"aguardando"),
            "concluidas": _re(r"concluid[oa]s?"),
            "rascunhos": _re(r"rascunhos?|em rascunho"),
        },
    ),
    Topic.CONTACTS: About(
        "Contatos", _re(r"(?:contatos?|clientes?|fornecedor(?:es)?)"), (P.VIEW_CUSTOMERS,), Span.NONE
    ),
    Topic.CATEGORIES: About(
        "Categorias de produtos",
        _re(r"categorias?(?: (?:de|dos|das) (?:produtos?|pecas))?"),
        (P.VIEW_STOCK,),
        Span.NONE,
    ),
    Topic.GROUPS: About("Grupos de produtos", _re(r"grupos? de (?:produtos|pecas)"), (P.VIEW_STOCK,), Span.NONE),
    Topic.DEPOSITS: About("Depósitos", _re(r"depositos"), (P.VIEW_STOCK,), Span.NONE),
    Topic.LOGISTICS: About(
        "Logísticas", _re(r"logisticas?|transportadoras?|formas? de (?:envio|entrega)"), (P.VIEW_ORDERS,), Span.NONE
    ),
    Topic.SELLERS: About("Vendedores", _re(r"vendedor(?:a|es|as)?"), (P.VIEW_COMMISSIONS, P.VIEW_CUSTOMERS), Span.NONE),
    Topic.CASH: About(
        "Caixa e bancos",
        _re(r"(?:lancamentos|movimentos?|movimentac(?:ao|oes)|extrato) (?:de|do|dos) (?:caixa|bancos?)"),
        (P.VIEW_FINANCE,),
    ),
    Topic.CONTRACTS: About("Contratos", _re(r"contratos?"), (P.VIEW_FINANCE,)),
    Topic.SERVICE_ORDERS: About("Ordens de serviço", _re(r"ordens? de servicos?"), (P.VIEW_ORDERS,)),
    Topic.PRODUCTION: About("Ordens de produção", _re(r"ordens? de producao"), (P.VIEW_ORDERS,), Span.NONE),
    Topic.CHANNELS: About("Canais de venda", _re(r"cana(?:l|is) de vendas?"), (P.VIEW_ORDERS,), Span.NONE),
    Topic.PAYMENT: About("Formas de pagamento", _re(r"formas? de pagamento"), (P.VIEW_ORDERS,), Span.NONE),
    Topic.PRICES: About("Listas de preços", _re(r"(?:listas?|tabelas?) de precos?"), (P.VIEW_STOCK,), Span.NONE),
}
_SIDES = {
    "entrada": _re(r"de entrada|de compras?|dos? fornecedor(?:es)?"),
    "saida": _re(r"de saida|de vendas?"),
}
# Sozinhas dizem o lado; ao lado de “de entrada”, “emitidas” é só outra palavra para a data.
_HINTS = {"entrada": _re(r"recebidas"), "saida": _re(r"emitidas")}
_BOTH_SIDES = _re(r"emitidas (?:e|ou) (?:as )?recebidas|recebidas (?:e|ou) (?:as )?emitidas")
_WHICH_SIDE = "Devo consultar as notas de entrada ou as de saída?"
_BY = r"(?:com |por |pel[oa] )?(?:a )?(?:data )?(?:d[eao] )?"
_FIELDS = {
    "vencimento": _re(rf"(?:que )?(?:vencem|vencendo|vence)|{_BY}vencimento"),
    "emissao": _re(rf"(?:que foram )?(?:emitid[oa]s|lancad[oa]s)|{_BY}emissao"),
    # “Pendentes de pagamento” não fala da data: a palavra sozinha não basta.
    "quitacao": _re(rf"{_BY}quitacao|(?:com |por |pel[oa] )?(?:a )?data d[eo] pagamento|por pagamento"),
}
_SAID_DATE = {"vencimento": "vencimento", "emissao": "emissão", "quitacao": "quitação"}
_ISSUED = _re(r"(?:emitid|lancad)[oa]s")
_QUOTED = re.compile(r"[“\"']([^”\"']{3,60})[”\"']")
_CALLED = re.compile(r"\b(?:chamad[oa]s?|com (?:o )?nome(?: de)?|de nome)\s+([^,.;:?!]{3,60})")
_AFTER_NAME = _re(r"(?:in)?ativ[oa]s?|sem movimento|d[eao]s? (?:mes|semana|ano)")
_HORIZON = re.compile(r"\b(?:para|por)\s+(?:(?:os|mais|proximos)\s+)*(\d{1,3})\s+(dias?|semanas?)\b")
_PACE = _re(r"(?:pel[oa]s?|com base n?[oa]s?|considerando as) (?:vendas?|ritmo(?: de vendas?)?)")
# O que o próprio nome do assunto já diz da situação: "quanto recebemos" são as contas recebidas.
_IMPLIED = {
    "atrasadas": _re(r"atrasad[oa]s?|em atraso"),
    "quitadas": _re(r"recebemos|recebimentos?|recebid[oa]s?|pagamos|pagamentos?|pag[oa]s?"),
    "abertas": _re(r"(?:temos|tenho|falta) (?:a|para|pra) (?:receber|pagar)"),
}
_ALL = _re(r"tod[oa]s")
ALL = "todas"  # a pessoa pediu todas: apaga a situação e o lado da consulta anterior
# “Quantos pedidos recebemos hoje?” fala das vendas, e não do dinheiro que entrou. Quem diz qual dos dois é a palavra
# colada: “recebemos este mês das vendas” é dinheiro, e “quanto recebemos” também.
_ORDERS_CAME = _re(
    r"(?<!dos )(?<!pelos )(?<!das )(?<!pelas )(?:pedidos?(?! de compras?)|vendas?)"
    r"(?: (?!quanto )\w+){0,3} (?<!quanto )recebemos|"
    r"(?<!quanto )recebemos (?:(?!(?:d[eoa]s?|pel[oa]s?|em|com) (?:pedidos?|vendas?)\b)\w+ ){0,3}"
    r"(?:pedidos?(?! de compras?)|vendas?)"
)
_HOW_MUCH_CAME = _re(r"quanto(?: (?!pedidos?|vendas?)\w+){0,3} recebemos|recebemos quanto")
_COURTESY = _re(r"por (?:favor|gentileza)")
# Só não mudam o que se pede onde são o próprio objeto da conta. Nos outros assuntos, viram pergunta.
_ABOUT_MONEY = heard.listed("total valor soma some somar")
_ABOUT_PRODUCTS = heard.listed("produto produtos item itens peca pecas")
_OWN = {
    **dict.fromkeys(
        (Topic.RECEIVABLE, Topic.PAYABLE, Topic.PURCHASES, Topic.PENDING, Topic.SUPPLIERS, Topic.COMPARED,
         Topic.PROPOSALS, Topic.SERVICES),
        _ABOUT_MONEY,
    ),
    **dict.fromkeys((Topic.BUY, Topic.RUNNING_OUT), _ABOUT_PRODUCTS),
}  # fmt: skip
_FILLER = heard.listed(
    """
    a o as os um uma e eu me nos no na nas em de do da dos das ao aos para pra que qual quais quanto quanta quantos
    quantas como foi foram sao era teve houve tem temos tenho ha estao esta quero queria preciso gostaria pode poderia
    ver veja mostre mostra mostrar diga dizer informe informar liste lista listar traga traz consulte consulta consultar
    saber sabe favor pf pfv obrigado obrigada oi ola bom boa agora entao tambem so somente apenas aqui la nossa nosso
    nossas nossos minhas meus loja empresa toda todo todos todas geral bling
    cadastrados cadastradas cadastrado cadastrada cadastro existem
    procure procurar busque buscar ache achar encontre encontrar isso se
    """
)


@dataclass(frozen=True)
class Reading:
    topic: Topic | None = None
    state: str | None = None
    side: str | None = None  # nota de entrada ou de saída
    dated: str | None = None  # por qual data: vencimento ou emissão
    text: str | None = None  # o nome procurado, como foi escrito
    horizon: int | None = None
    left: str = ""  # o que sobrou, com o período: quem o lê é heard.py
    unknown: tuple[str, ...] = ()
    several: bool = False  # mais de um assunto, ou mais de uma situação
    named: bool = False  # a própria mensagem disse o assunto: nenhum critério de antes vale para ela
    both: str | None = None  # dois critérios que não combinam, como uma pergunta para a pessoa
    hinted: bool = False  # “emitidas” e “recebidas” só sugerem o lado: podem falar da data

    @property
    def clear(self) -> bool:
        return self.topic is not None and not self.unknown and not self.several


def _cut(text: str, shape: re.Pattern) -> tuple[str, re.Match | None]:
    found = shape.search(text)
    return (f"{text[: found.start()]} , {text[found.end() :]}", found) if found else (text, None)


def _goes_on(name: str) -> bool:
    """Sem aspas, não se sabe onde o nome termina: “chamados Silva temos”, “chamado Maria de ontem”."""
    ended = not name.strip() or name.split()[-1] in _FILLER or _AFTER_NAME.search(name) is not None
    return ended or heard.read_when(name).time is not heard.Time.NONE


def read(message: str, before: Topic | None = None) -> Reading:
    """`before` é o assunto da consulta que esta continua: vale se a mensagem não disser outro."""
    text, name, unsure = heard.without_everywhere(message), None, None
    if found := (_QUOTED.search(text) or _CALLED.search(text)):
        name = found[1].strip()
        if not name or (found.re is _CALLED and _goes_on(fold(name))):
            name, unsure = None, name
        text = f"{text[: found.start()]} , {text[found.end() :]}"
    left = _COURTESY.sub(" ", heard.without_everywhere(fold(text)))
    if not _HOW_MUCH_CAME.search(left):
        left = _ORDERS_CAME.sub(lambda said: said[0].replace("recebemos", " "), left)
    topics: list[Topic] = []
    states: list[str] = []
    for topic, about in ABOUT.items():
        while (found := about.shape.search(left)) and not (topic is Topic.CONTACTS and topics):
            # "Clientes" ao lado de outro assunto diz de quem ele é, e isso a consulta não separa.
            if topic not in topics:
                topics.append(topic)
            if implied := next((one for one, shape in _IMPLIED.items() if shape.search(found[0])), None):
                states.append(implied)
            left = f"{left[: found.start()]} , {left[found.end() :]}"
    topic = topics[0] if topics else before
    if topic is None:
        return Reading(left=left)
    states = [one for one in dict.fromkeys(states) if one in ABOUT[topic].states]
    for state, shape in ABOUT[topic].states.items():
        left, found = _cut(left, shape)
        states += [state] if found and state not in states else []
    if "a_vencer" in states and "abertas" in states:  # “em aberto a vencer”: o que vai vencer está em aberto
        states.remove("abertas")
    side = dated = horizon = both = None
    hint = False
    if topic is Topic.INVOICES:
        said, hinted, linked = [], [], _BOTH_SIDES.search(left)
        for shapes, into in ((_SIDES, said), (_HINTS, hinted)):
            for one, shape in shapes.items():
                left, found = _cut(left, shape)
                into += [one] if found else []
        if (said == ["saida"] and "entrada" in hinted) or (not said and len(hinted) > 1 and not linked):
            both = _WHICH_SIDE  # “recebidas emitidas em novembro”: uma das duas fala da data
        sides, hint = said or hinted, not said and len(hinted) == 1
        side = ALL if len(sides) > 1 else sides[0] if sides else None
    if topic in (Topic.RECEIVABLE, Topic.PAYABLE):
        dates = []
        for one, shape in _FIELDS.items():
            left, found = _cut(left, shape)
            dates += [one] if found else []
        dated = dates[0] if dates else None
        if "quitadas" in states and dates == ["emissao"] and _ISSUED.search(fold(text)):
            dates.append("quitacao")  # “emitidas e pagas em novembro”: um período só, para duas datas
        if len(dates) > 1:
            both = f"Devo usar a data de {_SAID_DATE[dates[0]]} ou a de {_SAID_DATE[dates[1]]}?"
    if not states and ABOUT[topic].states and _ALL.search(left):
        states = [ALL]
        side = side or (ALL if topic is Topic.INVOICES else None)
    if topic in (Topic.BUY, Topic.RUNNING_OUT):
        left, _ = _cut(left, _PACE)
        left, found = _cut(left, _HORIZON)
        if found:
            horizon = int(found[1]) * (7 if found[2].startswith("semana") else 1)
    words = re.findall(r"\w[\w./-]*", heard.without_time(left))
    filler = _FILLER | _OWN.get(topic, frozenset())
    if heard.read_when(left).time is heard.Time.DATES:  # aqui só ligam as datas; sem elas, separam outra coisa
        words = [one for one in words if one not in ("entre", "ate")]
    unknown = tuple(dict.fromkeys(one for one in words if one not in filler))
    if (name or unsure) and topic is not Topic.CONTACTS:
        unknown = (*unknown, name or unsure)
    if heard.corrected(message):  # não se sabe qual critério foi corrigido
        unknown = ("a correção",)
    return Reading(
        topic, states[0] if states else None, side, dated, name, horizon, left, unknown,
        len(topics) > 1 or len(states) > 1, bool(topics), both, hint,
    )  # fmt: skip


def allowed(access: Access) -> tuple[Topic, ...]:
    """Os assuntos que a pessoa pode ver na empresa toda."""
    return tuple(one for one, about in ABOUT.items() if holds(access, about.needs))


def holds(access: Access, needs: Collection[Permission]) -> bool:
    return all(access.reach(one) is Reach.COMPANY for one in needs)


def merged(now: Reading, kept: Mapping[str, str]) -> tuple[Reading, bool]:
    """O que a mensagem não disse e a consulta anterior já sabia. O segundo valor diz se algo foi aproveitado."""
    if kept.get("assunto") != now.topic:
        return now, False
    if now.named:
        # Sem um período novo, vale o de antes, e ele é da data de antes: emissão não vira vencimento no caminho.
        if now.dated is None and "data" in kept and heard.read_when(now.left).time is heard.Time.NONE:
            return replace(now, dated=kept["data"]), True
        return now, False
    if now.hinted and kept.get("tipo") in _SIDES and kept["tipo"] != now.side:
        now = replace(now, both=_WHICH_SIDE)  # “e as emitidas em outubro?”, depois das de entrada
    more = {
        name: kept[key]
        for name, key in (("state", "situacao"), ("side", "tipo"), ("dated", "data"), ("text", "nome"))
        if getattr(now, name) is None and key in kept
    }
    if now.horizon is None and "prazo" in kept:
        more["horizon"] = int(kept["prazo"])
    return replace(now, **more), bool(more)


def everything(asked: Reading) -> Reading:
    """“Todas” já apagou o que veio de antes. Daqui em diante, é o mesmo que não separar."""
    return replace(
        asked, state=None if asked.state == ALL else asked.state, side=None if asked.side == ALL else asked.side
    )


def doubt(asked: Reading) -> str | None:
    """O que perguntar quando os critérios, os de agora com os de antes, não cabem em uma consulta só."""
    if asked.dated == "quitacao" and asked.state not in (None, ALL, "quitadas", "parciais"):
        return "Só o que foi pago ou recebido tem data de quitação. Que período de vencimento devo consultar?"
    if asked.state == "vencidas" and asked.dated == "emissao":
        return "As vencidas eu só separo pela data de vencimento. Que período de vencimento devo consultar?"
    if asked.state == "a_vencer" and asked.dated == "emissao":
        return "As que vão vencer eu só separo pela data de vencimento. Que período de vencimento devo consultar?"
    return asked.both


def valid(kept: Mapping[str, str]) -> bool:
    """Se critérios guardados são os desta versão. Em uma conversa temporária, eles voltam da página."""
    if kept.get("assunto") not in {*Topic}:
        return False
    states = {*ABOUT[Topic(kept["assunto"])].states, ALL}
    prazo = kept.get("prazo", "1")
    return (
        kept.get("situacao", ALL) in states
        and kept.get("tipo", ALL) in {*_SIDES, ALL}
        and kept.get("data", "emissao") in _FIELDS
        and prazo.isascii() and prazo.isdigit() and 1 <= len(prazo) <= 4
    )  # fmt: skip


def kept(asked: Reading) -> dict[str, str]:
    found = {
        "assunto": asked.topic, "situacao": asked.state, "tipo": asked.side, "data": asked.dated,
        "nome": asked.text, "prazo": asked.horizon and str(asked.horizon),
    }  # fmt: skip
    return {key: str(value) for key, value in found.items() if value is not None}
