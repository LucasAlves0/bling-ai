"""O que a base prova sobre uma pergunta, e o que falta para provar. Só regras, sobre registros já lidos.

Uma peça só “serve” quando há um registro de compatibilidade para ela naquele aparelho, e tudo o que ele exige foi dito
pela pessoa: a etiqueta, a revisão e a tensão. O que falta vira pergunta. O que a base não tem fica sem resposta, e isso
nunca é dito como “não serve”: não ter prova não é prova do contrário.
"""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any
from uuid import UUID

from app.assistant.phrases import fold
from app.knowledge.contract import normalize
from app.knowledge.index import CATEGORIES, category, named, part_type
from app.knowledge.lookup import MOST, PART_CODES, Record, Shelf

SHOWN = 10


class About(StrEnum):
    FITS = "compatibilidade"
    SAME = "equivalencia"
    PART = "peca"
    MODEL = "modelo"
    ERROR = "erro"
    VOLTAGE = "tensao"


class Waits(StrEnum):
    """O que a aplicação perguntou. A próxima mensagem pode trazer só isso."""

    PART = "peca"
    PART_BRAND = "marca_da_peca"
    MODEL = "modelo"
    BRAND = "marca"
    KIND = "aparelho"
    LABEL = "etiqueta"  # a etiqueta, a revisão ou a tensão: uma pergunta pode pedir as três
    ERROR = "erro"


class State(StrEnum):
    CONFIRMED = "confirmada"
    CONDITIONAL = "com_condicao"
    FOUND = "encontrada"  # um fato publicado, sem uma pergunta de sim ou não
    MISSING = "falta_dado"  # a resposta é uma pergunta
    UNPROVEN = "sem_prova"


@dataclass(frozen=True)
class Asked:
    """O que a pessoa disse, já conferido com a mensagem dela."""

    about: About
    part: str | None = None
    other: str | None = None  # em “a peça substitui a outra?”, a que seria substituída
    model: str | None = None
    brand: str | None = None  # do aparelho, ou a única que foi dita
    part_brand: str | None = None  # dita junto da peça
    label: str | None = None  # o PNC, o SKU ou o código de engenharia da etiqueta
    revision: str | None = None
    voltage: str | None = None
    category: str | None = None
    error: str | None = None
    words: str | None = None
    other_brand: str | None = None  # dita junto da outra peça
    mutual: str | None = None  # “são equivalentes?” não diz qual entra no lugar de qual: um lado só não responde


@dataclass(frozen=True)
class Answer:
    state: State
    text: str
    table: dict[str, Any] | None = None
    evidence: tuple[tuple[str, str], ...] = ()  # cada afirmação, e de onde ela veio
    warnings: tuple[str, ...] = ()
    records: tuple[UUID, ...] = ()  # os que sustentam a resposta
    waits: Waits | None = None
    parts: tuple[str, ...] = ()  # os códigos que a resposta aponta, para quem também pergunta pelo estoque


_LABELS = {"pnc": "PNC", "whirlpool_sku": "SKU", "engineering_code": "código de engenharia", "serial_range": "série"}
_VOLTAGES = {"127V": "127 V", "220V": "220 V", "bivolt": "bivolt", "not_applicable": "não se aplica"}
_FIXED = ("127V", "220V")
_ORIGINS = {"oem": "original", "aftermarket": "de reposição", "generic": "genérica"}
_LIFECYCLE = {
    "superseded": "A base registra que ela foi substituída.",
    "discontinued": "A base a registra como fora de linha.",
}
_UNSAFE = re.compile(r"[\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2060-\u2069]+")


def said(value: object, most: int = 300) -> str:
    """Um texto da base, para mostrar. Ele é um dado: nenhum caractere invisível muda como a frase é lida."""
    text = " ".join(_UNSAFE.sub(" ", str(value or "")).split())
    return text if len(text) <= most else f"{text[: most - 1]}…"


def _voltage(value: str | None) -> str:
    return _VOLTAGES.get(value or "", "não informada")


def part_name(part: Record) -> str:
    body = part.body
    return f"{said(body['canonical_name_pt'])} ({named(part.brand)}, código {said(body['primary_code'], 60)})"


def model_name(model: Record) -> str:
    name = said(model.body.get("commercial_name"), 80)
    called = f" {name}" if name else ""
    return f"{category(model.category)} {named(model.brand)}{called} {said(model.body['commercial_code'], 60)}"


def sources(what: str, record: Record) -> list[tuple[str, str]]:
    """As provas de um registro, uma por afirmação. A referência interna da base não sai daqui."""
    found: dict[tuple[str, str], None] = {}
    for one in record.body["provenance"]:
        if not one["is_primary_evidence"]:
            continue
        where = [said(one["source_name"], 100)]
        if one.get("document_version"):
            where.append(f"versão {said(one['document_version'], 40)}")
        if one.get("page_number"):
            where.append(f"página {one['page_number']}")
        if one.get("section_ref"):
            where.append(f"seção {said(one['section_ref'], 60)}")
        where.append(f"lida em {one['captured_at'][8:10]}/{one['captured_at'][5:7]}/{one['captured_at'][:4]}")
        found[(f"Fonte: {what}", ", ".join(where))] = None
    return list(found)


def _missing(waits: Waits, question: str) -> Answer:
    return Answer(State.MISSING, question, waits=waits)


def _either(options: Iterable[str]) -> str:
    listed = sorted(set(options))
    return listed[0] if len(listed) == 1 else f"{', '.join(listed[:-1])} ou {listed[-1]}"


# --- achar a peça e o aparelho ------------------------------------------------------------------


async def _not_found(shelf: Shelf, what: str, code: str, kinds: Sequence[str]) -> Answer:
    text = f"A base técnica não tem {what} {code}. Isso não quer dizer que não exista: só não há registro verificado."
    if near := await shelf.near(code, kinds):
        text += f" Há códigos parecidos, que são de outros itens: {', '.join(near)}. Confira cada letra e cada zero."
    return Answer(State.UNPROVEN, text)


async def _the_part(shelf: Shelf, asked: Asked, *, owner: str | None = None) -> Record | Answer:
    """A peça do código exato. `owner` é a marca do aparelho: dizê-la não escolhe entre peças de marcas diferentes."""
    found = await shelf.by_code(asked.part, PART_CODES)
    if not found:
        return await _not_found(shelf, "a peça de código", asked.part, PART_CODES)
    wanted = asked.part_brand or (asked.brand if asked.brand != owner else None)
    brands = {named(one.brand) for one in found}
    if wanted:
        found = [one for one in found if one.brand == wanted]
        if not found:
            return Answer(
                State.UNPROVEN,
                f"A base não tem a peça {asked.part} da marca {named(wanted)}. O mesmo código existe na marca "
                f"{_either(brands)}, e pode ser outra peça.",
            )
    if len(found) == 1:
        return found[0]
    if len({one.brand for one in found}) > 1:
        question = f"O código {asked.part} existe em mais de uma marca. A peça é da {_either(brands)}?"
        return _missing(Waits.PART_BRAND, question)
    # Nenhuma pergunta separa duas peças da mesma marca com o mesmo código: a base precisa ser corrigida.
    return Answer(
        State.UNPROVEN,
        f"O código {asked.part} aparece em mais de uma peça da {named(found[0].brand)} na base. Confira o código "
        "completo gravado na peça.",
    )


async def _made_by(shelf: Shelf, brand: str, part: str | None) -> bool:
    """Uma marca que não é do aparelho pode ser da peça. Se não é de nenhum dos dois, a base não os conhece."""
    return part is not None and brand in {one.brand for one in await shelf.by_code(part, PART_CODES)}


async def _the_model(shelf: Shelf, asked: Asked) -> Record | Answer:
    found = await shelf.by_code(asked.model, ("model",))
    if not found:
        return await _not_found(shelf, "o modelo", asked.model, ("model",))
    known_brands = {one.brand for one in found}
    if asked.brand in known_brands:
        found = [one for one in found if one.brand == asked.brand]
    elif asked.brand and (asked.about is About.MODEL or not await _made_by(shelf, asked.brand, asked.part)):
        return Answer(
            State.UNPROVEN,
            f"A base não tem o modelo {asked.model} da marca {named(asked.brand)}. O mesmo código existe na marca "
            f"{_either(map(named, known_brands))}, e pode ser outro aparelho.",
        )
    if asked.category in {one.category for one in found}:
        found = [one for one in found if one.category == asked.category]
    if len(brands := {named(one.brand) for one in found}) > 1:
        question = f"O modelo {asked.model} existe em mais de uma marca. O aparelho é {_either(brands)}?"
        return _missing(Waits.BRAND, question)
    if len(kinds := {category(one.category) for one in found}) > 1:
        return _missing(Waits.KIND, f"O código {asked.model} é de mais de um aparelho. É {_either(kinds)}?")
    if len(found) > 1:
        question = f"O código {asked.model} é de mais de um aparelho. Qual é o modelo completo na etiqueta?"
        return _missing(Waits.MODEL, question)
    return found[0]


# --- compatibilidade ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Judged:
    row: Record
    needs: tuple[str, ...] = ()  # o que a pessoa ainda precisa dizer
    against: tuple[str, ...] = ()  # o que ela disse e este registro não cobre
    conditions: tuple[str, ...] = ()
    unknown: str | None = None  # o que nem a base sabe


def judge(row: Record, asked: Asked) -> Judged:
    """Um registro de compatibilidade contra o que foi dito."""
    body = row.body
    needs, against, conditions = [], [], []
    label, revision = body["technical_identifier"], body["engineering_version"]
    kind = _LABELS.get(body["identifier_type"] or "", "código da etiqueta")
    if label:
        if not asked.label:
            needs.append(f"o {kind} da etiqueta do aparelho")
        elif normalize(asked.label) != normalize(label):
            against.append(f"o {kind} {asked.label}")
    if revision:
        if not asked.revision:
            needs.append("a versão ou revisão que está na etiqueta")
        elif normalize(asked.revision).lstrip("0") != normalize(revision).lstrip("0"):
            against.append(f"a versão {asked.revision}")
    part, variant = body["part_voltage"], body["variant_voltage"]
    if asked.voltage and asked.voltage != "bivolt":
        for one in (variant, part):
            if one in _FIXED and one != asked.voltage:
                against.append(f"a tensão de {_voltage(asked.voltage)}")
                break
    elif asked.voltage and variant in _FIXED:
        against.append("um aparelho bivolt")
    elif part in _FIXED and variant not in _FIXED or variant in _FIXED and not label:
        # Sem isto, a peça de 127 V serviria em qualquer tomada. Só a etiqueta já diz a tensão da versão.
        needs.append("a tensão do aparelho (127 V ou 220 V)")
    unknown = "a tensão da peça" if part == "unknown" else None
    if note := said(body["conditions_note"]):
        conditions.append(note)
    if body["requires_variant_confirmation"] and not label:
        conditions.append("Confira na etiqueta se o aparelho é desta mesma versão.")
    if body["match_scope"] == "conditional" and not conditions:
        conditions.append("A base marca esta relação como condicional: confirme com quem conhece o aparelho.")
    return Judged(row, tuple(needs), tuple(dict.fromkeys(against)), tuple(conditions), unknown)


def _same_appliance(row: Record, model: Record) -> bool:
    return (row.brand, row.category) == (model.brand, model.category) and row.body["model_subtype"] in (
        model.body["subtype"],
        "unknown",
    )


async def fits(shelf: Shelf, asked: Asked) -> Answer:
    if asked.model is None:
        return await _where_it_fits(shelf, asked)
    model = await _the_model(shelf, asked)
    if isinstance(model, Answer):
        if asked.part and await shelf.by_code(asked.model, PART_CODES) and await shelf.by_code(asked.part, ("model",)):
            swapped = replace(asked, part=asked.model, model=asked.part)  # a mensagem trazia os dois, em outra ordem
            return await fits(shelf, swapped)
        return model
    rows = [one for one in await shelf.by_code(asked.model, ("fits",)) if _same_appliance(one, model)]
    if asked.part is None:
        if asked.brand and asked.brand != model.brand:
            return Answer(State.UNPROVEN, f"A base não tem o modelo {asked.model} da marca {named(asked.brand)}.")
        return await _what_fits(shelf, asked, model, rows)
    part = await _the_part(shelf, asked, owner=model.brand)
    if isinstance(part, Answer):
        # Com o mesmo código em duas marcas, um registro de uma delas não escolhe a peça que está na mão da pessoa.
        return part
    judged = [judge(one, asked) for one in rows if one.body["part_id"] == str(part.id)]
    return _verdict(part, model, judged, asked)


def _verdict(part: Record, model: Record, judged: Sequence[Judged], asked: Asked) -> Answer:
    pair = f"{part_name(part)} em {model_name(model)}"
    if not judged:
        return Answer(
            State.UNPROVEN,
            f"Não há prova de que a peça sirva: a base conhece as duas, mas não tem um registro de {pair}. Isso não "
            "quer dizer que não sirva. Compare com a peça antiga ou peça a um especialista para conferir.",
        )
    covered = [one for one in judged if not one.against]
    if not covered:
        given = _either(text for one in judged for text in one.against)
        return Answer(
            State.UNPROVEN,
            f"A base não confirma {pair} com {given}. Ela só tem prova para outra versão do aparelho: não use esta "
            "peça sem conferir com um especialista.",
        )
    ready = [one for one in covered if not one.needs and not one.unknown]
    if not ready:
        if asks := [one for one in covered if one.needs]:
            fewest = min(asks, key=lambda one: len(one.needs))
            return _missing(Waits.LABEL, f"Para dizer se a peça serve, preciso saber {' e '.join(fewest.needs)}.")
        return Answer(
            State.UNPROVEN,
            f"A base registra {pair}, mas não informa {covered[0].unknown}. Sem isso, não confirmo que serve.",
        )
    best = ready[0]
    # Todos os que valem, e não o mais folgado: a condição de um deles também é sobre este aparelho.
    conditions = tuple(dict.fromkeys(text for one in ready for text in one.conditions))
    proofs = dict.fromkeys(line for one in ready for line in sources("compatibilidade", one.row))
    evidence = (*proofs, *sources("peça", part), *sources("aparelho", model))
    records = (*(one.row.id for one in ready), part.id, model.id)
    warnings = _cautions(part)
    limits = [f"{_LABELS.get(best.row.body['identifier_type'] or '', 'etiqueta')} {asked.label}"] if asked.label else []
    limits += [f"versão {asked.revision}"] if asked.revision else []
    limits += [_voltage(asked.voltage)] if asked.voltage else []
    scope = f" Vale para {', '.join(limits)}." if limits else ""
    if conditions:
        listed = " ".join(conditions)
        return Answer(
            State.CONDITIONAL, f"Serve com condição: {pair}.{scope} Antes de vender: {listed}", None, evidence,
            warnings, records, parts=codes_of(part),
        )  # fmt: skip
    return Answer(
        State.CONFIRMED, f"Serve: {pair}.{scope}", None, evidence, warnings, records, parts=codes_of(part)
    )  # fmt: skip


def codes_of(*parts: Record) -> tuple[str, ...]:
    return tuple(dict.fromkeys(said(one.body["primary_code"], 60) for one in parts))


def _cautions(part: Record) -> tuple[str, ...]:
    found = []
    if part.body["is_critical_component"]:
        found.append("É uma peça ligada à segurança do aparelho. Confirme com um técnico antes de instalar.")
    if text := _LIFECYCLE.get(part.body["lifecycle_status"]):
        found.append(text)
    return tuple(found)


def _limits_of(row: dict[str, Any]) -> str:
    """O que um registro exige, para uma lista. A lista mostra o que a base cobre, e não responde se serve."""
    kind = _LABELS.get(row["identifier_type"] or "", "etiqueta")
    parts = [f"{kind} {said(row['technical_identifier'], 60)}" if row["technical_identifier"] else ""]
    parts.append(f"versão {said(row['engineering_version'], 30)}" if row["engineering_version"] else "")
    if (volts := row["variant_voltage"] or row["part_voltage"]) != "not_applicable":
        parts.append(_voltage(volts) if volts in _VOLTAGES else "tensão não informada")
    parts.append(said(row["conditions_note"], 120))
    return "; ".join(filter(None, parts)) or "Sem condição registrada"


async def _what_fits(shelf: Shelf, asked: Asked, model: Record, rows: list[Record]) -> Answer:
    parts = {one.id: one for one in await shelf.get({UUID(one.body["part_id"]) for one in rows})}
    listed = [(parts[UUID(one.body["part_id"])], one) for one in rows if UUID(one.body["part_id"]) in parts]
    if asked.words:
        wanted = fold(asked.words).split()
        listed = [
            (part, row)
            for part, row in listed
            if all(word.rstrip("s") in fold(_all_names(part)) for word in wanted if len(word) > 2)
        ]
    listed = [(part, row) for part, row in listed if not judge(row, asked).against]
    if not listed:
        which = f" de “{asked.words}”" if asked.words else ""
        return Answer(
            State.UNPROVEN,
            f"A base não tem peça verificada{which} para {model_name(model)}. Isso não quer dizer que não exista.",
        )
    table = {
        "titulo": f"Peças registradas para {model_name(model)}",
        "colunas": ["Código", "Peça", "Marca", "Vale para"],
        "linhas": [
            [said(part.body["primary_code"], 60), said(part.title), named(part.brand), _limits_of(row.body)]
            for part, row in listed[:SHOWN]
        ],
        "nota": f"Mais {len(listed) - SHOWN}. Veja em Base técnica." if len(listed) > SHOWN else None,
    }
    some = listed[:SHOWN]
    return Answer(
        State.FOUND,
        f"A base tem {len(listed)} {'registro' if len(listed) == 1 else 'registros'} de peças para "
        f"{model_name(model)}. Cada um vale só para a versão e a tensão indicadas: para confirmar uma peça, diga o "
        "código dela e o que está na etiqueta do aparelho.",
        table,
        tuple(line for part, row in some for line in sources(f"{said(part.body['primary_code'], 60)}", row)),
        records=tuple(row.id for _, row in some),
        parts=codes_of(*(part for part, _ in some)),
    )


async def _where_it_fits(shelf: Shelf, asked: Asked) -> Answer:
    if asked.part is None:
        return _missing(Waits.PART, "Diga o código da peça e o modelo do aparelho.")
    part = await _the_part(shelf, asked)
    if isinstance(part, Answer):
        return part
    rows = await shelf.about([part.id], ("compatibility",))
    if not rows:
        return Answer(State.UNPROVEN, f"A base não registra em quais aparelhos serve {part_name(part)}.")
    table = {
        "titulo": f"Aparelhos registrados para {said(part.body['primary_code'], 60)}",
        "colunas": ["Modelo", "Marca", "Aparelho", "Vale para"],
        "linhas": [
            [
                said(one.body["model_commercial_code"], 60),
                named(one.brand),
                category(one.category),
                _limits_of(one.body),
            ]
            for one in rows[:SHOWN]
        ],
        "nota": f"Mais {len(rows) - SHOWN}. Veja em Base técnica." if len(rows) > SHOWN else None,
    }
    more = " ou mais" if len(rows) == MOST else ""
    return Answer(
        State.FOUND,
        f"{part_name(part)}: a base tem {len(rows)}{more} {'registro' if len(rows) == 1 else 'registros'} de aparelho. "
        "Cada um vale só para a versão e a tensão indicadas.",
        table,
        tuple(line for one in rows[:SHOWN] for line in sources(said(one.title, 80), one)),
        _cautions(part),
        (part.id, *(one.id for one in rows[:SHOWN])),
    )


def _all_names(part: Record) -> str:
    codes = part.body["identifiers"]
    return " ".join([part.title, *(one["raw_value"] for one in codes if one["identifier_kind"] == "generic_term")])


# --- equivalência -------------------------------------------------------------------------------


def _takes_the_place(row: dict[str, Any]) -> tuple[str, str]:
    """(quem substitui, quem é substituída). A origem substitui o destino, menos em “foi substituída por”."""
    pair = row["source_part_id"], row["target_part_id"]
    return pair[::-1] if row["relation_type"] == "superseded_by" else pair


def _other_volts(asked: Asked, *parts: Record) -> Answer | None:
    """A tensão que a pessoa disse precisa ser a das peças: a troca certa na tensão errada queima o aparelho."""
    for part in parts if asked.voltage else ():
        volts = part.body["voltage"]
        if volts not in (asked.voltage, "bivolt", "not_applicable"):
            return Answer(
                State.UNPROVEN,
                f"Não confirmo esta troca em {_voltage(asked.voltage)}: a tensão de {part_name(part)} na base é "
                f"{_voltage(volts)}. Confira a etiqueta da peça e pergunte pelo código da tensão certa.",
                evidence=tuple(sources("tensão da peça", part)), records=(part.id,),
            )  # fmt: skip
    return None


async def same_as(shelf: Shelf, asked: Asked) -> Answer:
    if asked.part is None:
        return _missing(Waits.PART, "De qual peça? Diga o código dela.")
    part = await _the_part(shelf, asked)
    if isinstance(part, Answer):
        return part
    if wrong := _other_volts(asked, part):
        return wrong
    rows = await shelf.about([part.id], ("equivalence",))
    if asked.other:
        return await _one_for_the_other(shelf, asked, part, rows)
    others = {
        str(one.id): one for one in await shelf.get({UUID(x) for row in rows for x in _takes_the_place(row.body)})
    }
    listed, reverse = [], 0
    for row in rows:
        new, old = _takes_the_place(row.body)
        if old == str(part.id) or row.body["is_bidirectional"]:
            listed.append((others[new if old == str(part.id) else old], row))
        else:
            reverse += 1
    one_way = (
        " A base diz que esta peça substitui outra, mas não o contrário." if reverse and not listed
        else " Esta peça também substitui outras, sem prova do contrário." if reverse else ""
    )  # fmt: skip
    if not listed:
        return Answer(
            State.UNPROVEN,
            f"A base não registra uma substituta para {part_name(part)}.{one_way} Um nome ou um código parecido não "
            "prova que uma peça substitua a outra.",
        )
    wrong = _other_volts(asked, listed[0][0])
    listed = [one for one in listed if not _other_volts(asked, one[0])]
    if wrong and not listed:
        return wrong
    lines, evidence, conditional = [], [], False
    for other, row in listed[:SHOWN]:
        condition = said(row.body["condition_details"]) if row.body["is_conditional"] else ""
        conditional = conditional or bool(condition)
        volts = other.body["voltage"]
        lines.append([
            said(other.body["primary_code"], 60), said(other.title), named(other.brand),
            _voltage(volts), condition or "Nenhuma registrada",
        ])  # fmt: skip
        evidence += sources(f"equivalência com {said(other.body['primary_code'], 60)}", row)
    table = {
        "titulo": f"Substitutas registradas para {said(part.body['primary_code'], 60)}",
        "colunas": ["Código", "Peça", "Marca", "Tensão", "Condição"],
        "linhas": lines,
        "nota": f"Mais {len(listed) - SHOWN}. Veja em Base técnica." if len(listed) > SHOWN else None,
    }
    if len(listed) == 1:
        (other, _), condition = listed[0], lines[0][-1]
        text = f"{part_name(other)} substitui {part_name(part)}"
        text += f", com condição: {condition}" if conditional else "."
    else:
        text = f"A base tem {len(listed)} substitutas para {part_name(part)}."
    text += f"{one_way} Isso não diz em qual aparelho a peça serve."
    state = State.CONDITIONAL if conditional else State.CONFIRMED
    return Answer(
        state, text, table, tuple(evidence), _cautions(part), tuple(row.id for _, row in listed[:SHOWN]),
        parts=codes_of(*(other for other, _ in listed[:SHOWN])),
    )  # fmt: skip


async def _one_for_the_other(shelf: Shelf, asked: Asked, part: Record, rows: list[Record]) -> Answer:
    """Se a peça substitui a outra, nesse sentido. Uma troca registrada só ao contrário não prova a pergunta."""
    other = await _the_part(shelf, Asked(About.SAME, part=asked.other, part_brand=asked.other_brand))
    if isinstance(other, Answer):
        return replace(other, waits=None, state=State.UNPROVEN) if other.waits else other
    if wrong := _other_volts(asked, other):
        return wrong
    pair = f"{part_name(part)} e {part_name(other)}"
    found = [one for one in rows if set(_takes_the_place(one.body)) == {str(part.id), str(other.id)}]
    if not found:
        return Answer(
            State.UNPROVEN,
            f"Não há prova de que uma substitua a outra: a base não relaciona {pair}. Um nome ou um código parecido "
            "não basta.",
        )

    def proves(one: Record) -> bool:
        return one.body["is_bidirectional"] or _takes_the_place(one.body)[0] == str(part.id)

    if asked.mutual and not any(one.body["is_bidirectional"] for one in found):
        ways = [[one for one in found if proves(one) is way] for way in (True, False)]
        if all(ways):
            return _both_ways(part, other, *(max(way, key=lambda one: one.body["is_conditional"]) for way in ways))
    # O que responde à pergunta antes do que só diz o contrário, e a troca com condição antes da sem.
    row = min(found, key=lambda one: (not proves(one), not one.body["is_conditional"]))
    new, old = (part, other) if _takes_the_place(row.body)[0] == str(part.id) else (other, part)
    both, proved = row.body["is_bidirectional"], proves(row)
    one_way = asked.mutual and not both
    if one_way:
        proved = False
    if both:
        new, old = part, other
    condition = said(row.body["condition_details"]) if row.body["is_conditional"] else ""
    text = f"{part_name(new)} substitui {part_name(old)}"
    text += f", com condição: {condition}" if condition else "."
    if both:
        text += " O contrário também vale."
    elif one_way:
        text = f"A base não registra as duas como equivalentes. Há só um lado: {text} O contrário não consta. "
        text += "Para confirmar uma troca, escreva os dois códigos, como em “a peça X substitui a peça Y?”."
    elif proved:
        text += " A base não diz que o contrário também valha."
    else:
        text = f"A base não diz que {part_name(part)} substitua {part_name(other)}. Só o contrário está nela: {text}"
    state = State.UNPROVEN if not proved else State.CONDITIONAL if condition else State.CONFIRMED
    return Answer(
        state, f"{text} Isso não diz em qual aparelho a peça serve.",
        None, tuple(sources("equivalência", row)), tuple(dict.fromkeys((*_cautions(part), *_cautions(other)))),
        (row.id, part.id, other.id), parts=codes_of(new) if proved else (),
    )  # fmt: skip


def _both_ways(part: Record, other: Record, there: Record, back: Record) -> Answer:
    """Duas trocas de mão única, uma em cada sentido: as peças se substituem, cada lado com a sua condição."""
    texts, conditional = [], False
    for new, old, row in ((part, other, there), (other, part, back)):
        condition = said(row.body["condition_details"]) if row.body["is_conditional"] else ""
        conditional = conditional or bool(condition)
        ending = f", com condição: {condition}" if condition else "."
        texts.append(f"{part_name(new)} substitui {part_name(old)}{ending}")
    return Answer(
        State.CONDITIONAL if conditional else State.CONFIRMED,
        f"{' '.join(texts)} Isso não diz em qual aparelho a peça serve.", None,
        (*sources("equivalência", there), *sources("equivalência no outro sentido", back)),
        tuple(dict.fromkeys((*_cautions(part), *_cautions(other)))), (there.id, back.id, part.id, other.id),
        parts=codes_of(part, other),
    )  # fmt: skip


# --- peça, modelo e código de erro ----------------------------------------------------------------


async def _by_words(shelf: Shelf, words: str) -> Answer:
    found = await shelf.by_words(words, ("part", "model"), SHOWN + 1)
    if not found:
        return Answer(State.UNPROVEN, f"Não achei nada na base técnica para “{words}”. Tente o código exato.")
    table = {
        "titulo": f"Registros parecidos com “{words}”",
        "colunas": ["Código", "O que é", "Marca"],
        "linhas": [
            [
                said(one.body["primary_code" if one.kind == "part" else "commercial_code"], 60),
                said(one.title) if one.kind == "part" else category(one.category), named(one.brand),
            ]
            for one in found[:SHOWN]
        ],
        "nota": "Há mais. Escreva mais palavras ou veja em Base técnica." if len(found) > SHOWN else None,
    }  # fmt: skip
    text = "Achei estes registros pelas palavras. É só uma lista para achar o código: ela não diz o que serve em quê."
    return Answer(State.FOUND, text, table, records=tuple(one.id for one in found[:SHOWN]))


async def about_part(shelf: Shelf, asked: Asked) -> Answer:
    if asked.part is None:
        if asked.words:
            return await _by_words(shelf, asked.words)
        return _missing(Waits.PART, "Qual peça? Diga o código dela.")
    part = await _the_part(shelf, asked)
    if isinstance(part, Answer):
        return part
    body = part.body
    origin = _ORIGINS.get(body["part_origin_type"])
    codes = [
        said(one["raw_value"], 60) for one in body["identifiers"]
        if one["identifier_kind"] in PART_CODES and one["raw_value"] != body["primary_code"]
    ]  # fmt: skip
    text = f"{part_name(part)}{f', peça {origin}' if origin else ''}."
    if body["voltage"] != "not_applicable":
        text += f" Tensão: {_voltage(body['voltage'])}."
    if codes:
        text += f" Outros códigos: {', '.join(codes[:5])}."
    text += " Para saber se serve, diga o modelo do aparelho."
    return Answer(
        State.FOUND, text, None, tuple(sources("peça", part)), _cautions(part), (part.id,), parts=codes_of(part)
    )  # fmt: skip


async def about_model(shelf: Shelf, asked: Asked) -> Answer:
    if asked.model is None:
        if asked.words:
            return await _by_words(shelf, asked.words)
        return _missing(Waits.MODEL, "Qual modelo? Copie o da etiqueta.")
    model = await _the_model(shelf, asked)
    if isinstance(model, Answer):
        return model
    variants = await shelf.about([model.id], ("variant",))
    text = f"{model_name(model)}."
    if kilos := model.body["capacity_kg"]:
        text += f" Capacidade: {said(kilos, 10).rstrip('0').rstrip('.').replace('.', ',')} kg."
    table = {
        "titulo": f"Versões registradas de {said(model.body['commercial_code'], 60)}",
        "colunas": ["Etiqueta", "Versão", "Tensão"],
        "linhas": [
            [
                said(one.body["technical_identifier"], 60) or None, said(one.body["engineering_version"], 30) or None,
                _voltage(one.body["voltage"]),
            ]
            for one in variants[:SHOWN]
        ],
        "nota": None,
    }  # fmt: skip
    evidence = [*sources("modelo", model), *(line for one in variants[:SHOWN] for line in sources("versão", one))]
    return Answer(
        State.FOUND, text, table if variants else None, tuple(dict.fromkeys(evidence)), (),
        (model.id, *(one.id for one in variants[:SHOWN])),
    )  # fmt: skip


async def about_error(shelf: Shelf, asked: Asked) -> Answer:
    if asked.error is None:
        return _missing(Waits.ERROR, "Qual código aparece no painel?")
    found = await shelf.by_code(asked.error, ("error",))
    if asked.brand:
        found = [one for one in found if one.brand == asked.brand]
    if asked.category:
        found = [one for one in found if one.category == asked.category]
    if asked.model:
        wanted = normalize(asked.model)
        found = [one for one in found if normalize(one.body["model_commercial_code"] or asked.model) == wanted]
    if not found:
        return Answer(
            State.UNPROVEN,
            f"A base não tem o código de erro {asked.error} para o que você informou. O mesmo código muda de sentido "
            "entre marcas e aparelhos: consulte o manual.",
        )
    if len(brands := {named(one.brand) for one in found}) > 1 or not asked.brand:
        return _missing(Waits.BRAND, f"O sentido do código muda com a marca. O aparelho é {_either(brands)}?")
    if len(kinds := {category(one.category) for one in found}) > 1:
        return _missing(Waits.KIND, f"O código existe em mais de um aparelho. É {_either(kinds)}?")
    models = {one.body["model_commercial_code"] for one in found}
    if len(found) > 1 or (models != {None} and not asked.model):
        return _missing(Waits.MODEL, "Este código depende do modelo. Qual é o da etiqueta?")
    (one,) = found
    body = one.body
    parts = [name for one in body["likely_part_category_codes"] if (name := part_type(one))]
    text = (
        f"Código {said(body['code'], 30)}, {category(one.category)} {named(one.brand)}: {said(body['symptom_summary'])}"
    )
    if guidance := said(body["diagnostic_guidance"]):
        text += f" {guidance}"
    if parts:
        text += f" Costuma envolver: {', '.join(parts)}. O código não prova qual peça trocar."
    if series := said(body["platform_or_series"], 60):
        text += f" Vale para a série {series}."
    warnings = (said(body["safety_warning"]),) if body["safety_warning"] else ()
    return Answer(State.FOUND, text, None, tuple(sources("código de erro", one)), warnings, (one.id,))


async def by_voltage(shelf: Shelf, asked: Asked) -> Answer:
    """O que muda entre 127 V e 220 V, só pelo que está registrado. Uma tensão sem registro não diz nada da outra."""
    if asked.model is None:
        if asked.part is None:
            return _missing(Waits.MODEL, "De qual aparelho? Diga o modelo que está na etiqueta.")
        return await about_part(shelf, asked)
    model = await _the_model(shelf, asked)
    if isinstance(model, Answer):
        return model
    rows = [one for one in await shelf.by_code(asked.model, ("fits",)) if _same_appliance(one, model)]
    parts = {one.id: one for one in await shelf.get({UUID(one.body["part_id"]) for one in rows})}
    listed = []
    for row in rows:
        part = parts.get(UUID(row.body["part_id"]))
        volts = next((one for one in (row.body["variant_voltage"], row.body["part_voltage"]) if one in _FIXED), None)
        if part and volts:
            listed.append((volts, part, row))
    if not listed:
        return Answer(
            State.UNPROVEN,
            f"A base não registra o que muda com a tensão em {model_name(model)}. Isso não quer dizer que nada mude: "
            "confira a tensão na etiqueta do aparelho e na peça.",
        )
    listed.sort(key=lambda one: (one[0], one[1].title))
    known = {volts for volts, _, _ in listed}
    text = (
        f"{model_name(model)}: a base tem peças registradas para 127 V e para 220 V. Uma peça de uma tensão não vale "
        "na outra sem um registro que diga isso. Confira a tensão na etiqueta do aparelho antes de escolher."
        if len(known) == 2
        else f"{model_name(model)}: a base só tem peças registradas para {_voltage(*known)}. Ela não diz nada sobre a "
        "outra tensão: não use uma no lugar da outra."
    )
    table = {
        "titulo": f"O que muda com a tensão em {said(model.body['commercial_code'], 60)}",
        "colunas": ["Código", "Peça", "Tensão", "Vale para"],
        "linhas": [
            [said(part.body["primary_code"], 60), said(part.title), _voltage(volts), _limits_of(row.body)]
            for volts, part, row in listed[:SHOWN]
        ],
        "nota": f"Mais {len(listed) - SHOWN}. Veja em Base técnica." if len(listed) > SHOWN else None,
    }
    some = listed[:SHOWN]
    return Answer(
        State.FOUND, text, table,
        tuple(dict.fromkeys(line for _, part, row in some for line in sources(codes_of(part)[0], row))),
        records=tuple(row.id for _, _, row in some), parts=codes_of(*(part for _, part, _ in some)),
    )  # fmt: skip


_ANSWERS = {
    About.VOLTAGE: by_voltage,
    About.FITS: fits,
    About.SAME: same_as,
    About.PART: about_part,
    About.MODEL: about_model,
    About.ERROR: about_error,
}


async def answer(shelf: Shelf, asked: Asked) -> Answer:
    """Um código só, que nenhuma peça tem e um aparelho tem, é o do aparelho: quem consulta trocou os campos."""
    alone = asked.about in (About.FITS, About.VOLTAGE) and asked.part and asked.model is None
    if alone and not await shelf.by_code(asked.part, PART_CODES) and await shelf.by_code(asked.part, ("model",)):
        asked = replace(asked, part=None, model=asked.part)
    return await _ANSWERS[asked.about](shelf, asked)


# --- o que a própria aplicação lê na mensagem -----------------------------------------------------

_VOLTS = re.compile(r"(?<![\w.,/-])(110|115|120|127|220|230|240)\s*(?:v|volts?)\b|\b(bivolt)\b")
_BARE_VOLTS = re.compile(r"(?<![\w.,/-])(110|127|220)(?![\w/-]|[.,]\d)")
_APPLIANCES = {
    "air_conditioner": r"ar[ -]condicionado|split",
    "clothes_dryer": r"secadora",
    "cooking": r"fogao|fogoes|cooktop|forno(?! de micro)",
    "dishwasher": r"lava[ -]?loucas?",
    "fan": r"ventilador(?:es)?",
    "freezer": r"freezer|congelador",
    "microwave": r"micro[ -]?ondas",
    "refrigerator": r"geladeira|refrigerador(?:es)?",
    "washer_dryer": r"lava e seca",
    "washing_machine": r"lavadora|maquina de lavar|tanquinho",
    "water_heater": r"aquecedor(?:es)?",
}


@dataclass(frozen=True)
class Heard:
    voltage: str | None = None
    category: str | None = None
    brands: tuple[str, ...] = field(default=())
    doubtful: bool = False  # duas tensões na mesma mensagem


def hear(message: str, brands: Iterable[str] = (), *, only_volts: bool = False) -> Heard:
    """A tensão, o aparelho e as marcas que a pessoa escreveu. 110 V é como muita gente chama a rede de 127 V.

    `only_volts`: a mensagem responde à nossa pergunta sobre a tensão, e um número sozinho já a diz.
    """
    text = fold(message)
    spoken = {two or ("220V" if one[0] == "2" else "127V") for one, two in _VOLTS.findall(text)}
    if only_volts and not spoken:
        spoken = {"220V" if one[0] == "2" else "127V" for one in _BARE_VOLTS.findall(text)}
    kinds = [code for code, shape in _APPLIANCES.items() if re.search(rf"\b(?:{shape})\b", text)]
    if "washer_dryer" in kinds:
        kinds = ["washer_dryer"]
    plain = re.sub(r"[^a-z0-9]+", " ", text)
    found = tuple(sorted(one for one in brands if re.search(rf"\b{re.escape(one.replace('-', ' '))}\b", plain)))
    return Heard(
        spoken.pop() if len(spoken) == 1 else None, kinds[0] if len(kinds) == 1 else None, found, len(spoken) > 1
    )


assert set(_APPLIANCES) <= set(CATEGORIES)  # noqa: S101 (um aparelho sem nome não teria como ser mostrado)
