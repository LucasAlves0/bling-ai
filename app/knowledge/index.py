"""De uma publicação conferida para as linhas do índice. Só regras: nada daqui lê arquivo nem banco."""

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from uuid import UUID

from pydantic import BaseModel

from app.assistant.phrases import fold
from app.knowledge.contract import Candidate, Exploratory, Snapshot, normalize

CATEGORIES = {
    "air_conditioner": "ar-condicionado",
    "air_purifier": "purificador de ar",
    "blender": "liquidificador",
    "clothes_dryer": "secadora",
    "cooking": "fogão, forno ou cooktop",
    "dehumidifier": "desumidificador",
    "dishwasher": "lava-louças",
    "fan": "ventilador",
    "freezer": "freezer",
    "microwave": "micro-ondas",
    "refrigerator": "geladeira",
    "vacuum_cleaner": "aspirador",
    "washer_dryer": "lava e seca",
    "washing_machine": "lavadora",
    "water_heater": "aquecedor de água",
}


# Os tipos de peça da base, sem o prefixo do aparelho ("rf_compressor" é "compressor").
PART_TYPES = {
    "agitator_and_impeller": "agitador", "anode": "ânodo de sacrifício", "basket": "cesto", "battery": "bateria",
    "bearing_and_seal": "retentor ou rolamento", "belt": "correia", "belt_and_pulley": "correia ou polia",
    "blade": "hélice ou lâmina", "brake_clutch_actuator": "atuador do freio", "brush": "escova",
    "burner": "queimador", "capacitor": "capacitor", "carbon_brush": "escova de carvão", "charger": "carregador",
    "compressor": "compressor", "control_board": "placa de controle", "coupling": "acoplamento",
    "defrost_heater": "resistência de degelo", "door_gasket": "borracha da porta",
    "door_gasket_bellows": "borracha da porta", "door_seal": "borracha da porta",
    "door_switch": "interruptor da porta", "drain_pump": "bomba de drenagem",
    "drive_motor_and_capacitor": "motor ou capacitor", "dryer_fan_motor": "motor do ventilador",
    "electromechanical_timer": "timer", "fan_motor": "motor do ventilador", "filter": "filtro", "fuse": "fusível",
    "gas_valve": "registro de gás", "guard": "grade", "heating_element": "resistência", "hose": "mangueira",
    "hose_and_filter": "mangueira ou filtro", "hv_capacitor": "capacitor de alta tensão",
    "hv_transformer": "transformador de alta tensão", "igniter": "acendedor", "injector": "injetor de gás",
    "inlet_valve": "válvula de entrada", "interface_board": "placa de interface", "inverter_board": "placa inverter",
    "jar": "copo", "lid_door_lock": "trava da tampa ou da porta", "lint_filter": "filtro de fiapos",
    "louver": "aleta", "magnetron": "magnetron", "membrane": "membrana do teclado", "motor": "motor",
    "oven_glass": "vidro do forno", "oven_heater": "resistência do forno", "power_board": "placa de potência",
    "pressure_switch": "pressostato", "rack": "cesto", "remote_control": "controle remoto",
    "sensor": "sensor de temperatura", "shelf": "prateleira", "shock_absorber": "amortecedor",
    "speed_switch": "chave de velocidade", "spray_arm": "braço aspersor", "start_relay": "relé de partida",
    "suspension_and_damping": "suspensão", "switch": "chave seletora", "tank": "reservatório",
    "temperature_sensor_ntc": "sensor de temperatura", "thermostat": "termostato",
    "transmission_gearbox": "transmissão", "turntable": "prato giratório", "wash_pump": "bomba de lavagem",
    "water_inlet_valve": "válvula de entrada",
}  # fmt: skip


@dataclass(frozen=True)
class Entry:
    record_id: UUID
    kind: str
    brand: str
    category: str
    title: str
    refs: tuple[UUID, ...]
    body: dict
    words: str


@dataclass(frozen=True)
class Code:
    record_id: UUID
    code: str
    kind: str
    issuer: str


def named(slug: str) -> str:
    """Uma marca como a pessoa a lê. A base guarda só a forma curta."""
    return " ".join(word.capitalize() for word in slug.replace("_", "-").split("-"))


def category(code: str) -> str:
    return CATEGORIES.get(code, code.replace("_", " "))


def part_type(code: str) -> str | None:
    """Nada, para um tipo que não conhecemos: um código em inglês não ajuda ninguém."""
    return PART_TYPES.get(code) or PART_TYPES.get(re.sub(r"^[a-z]{2}_", "", code))


def _words(*parts: str | None) -> str:
    return " ".join(fold(one) for one in parts if one)


def _entry(record: BaseModel, key: UUID, kind: str, about: str, refs: Iterable[UUID] = (), *more: str | None) -> Entry:
    brand, group = getattr(record, "brand_slug", ""), getattr(record, "appliance_category_code", "")
    return Entry(
        key, kind, brand, group, about, tuple(refs), record.model_dump(mode="json"),
        _words(about, named(brand), category(group) if group else None, *more),
    )  # fmt: skip


def entries(snapshot: Snapshot) -> Iterator[tuple[Entry, tuple[Code, ...]]]:
    """Cada registro com os códigos que o acham.

    Um código só acha o registro de que ele é o nome. O modelo e a etiqueta de uma compatibilidade também a acham,
    porque é por eles que alguém pergunta o que serve em um aparelho.
    """
    catalog = snapshot.catalog
    models = {one.model_id: one for one in snapshot.appliance_models}
    for model in models.values():
        found = _entry(model, model.model_id, "model", model.commercial_code, (), model.commercial_name)
        yield found, _codes(model.model_id, ("model", model.commercial_code, model.brand_slug))
    for variant in snapshot.technical_variants:
        model = models[variant.model_id]
        label = " ".join(filter(None, (model.commercial_code, variant.technical_identifier)))
        entry = Entry(
            variant.variant_id, "variant", model.brand_slug, model.appliance_category_code, label, (model.model_id,),
            variant.model_dump(mode="json"), _words(label, named(model.brand_slug)),
        )  # fmt: skip
        yield entry, _codes(variant.variant_id, ("label", variant.technical_identifier, model.brand_slug))
    for part in catalog.parts:
        said = [one.raw_value for one in part.identifiers if one.identifier_kind == "generic_term"]
        found = _entry(part, part.part_id, "part", part.canonical_name_pt, (), part.primary_code, *said)
        yield (
            found,
            _codes(
                part.part_id,
                *(
                    (one.identifier_kind, one.raw_value, one.issuer_brand_slug or part.brand_slug)
                    for one in part.identifiers
                    if one.identifier_kind not in ("generic_term", "ncm")  # não são o nome de uma peça só
                ),
                (part.primary_code_kind, part.primary_code, part.brand_slug),
            ),
        )
    for one in catalog.compatibilities:
        label = f"{one.part_primary_code} em {one.model_commercial_code}"
        yield (
            _entry(one, one.compatibility_id, "compatibility", label, (one.part_id,)),
            _codes(one.compatibility_id, ("fits", one.model_commercial_code, one.brand_slug)),
        )
    parts = {one.part_id: one for one in catalog.parts}
    for one in catalog.equivalences:
        source, target = parts[one.source_part_id], parts[one.target_part_id]
        yield (
            Entry(
                one.equivalence_id, "equivalence", source.brand_slug, "",
                f"{source.primary_code} e {target.primary_code}", (one.source_part_id, one.target_part_id),
                one.model_dump(mode="json"), "",
            ),
            (),
        )  # fmt: skip
    for one in catalog.error_codes:
        found = _entry(one, one.error_code_id, "error_code", one.code, (), one.symptom_summary)
        shown = [("error", one.code, one.brand_slug), ("error", one.display_pattern, one.brand_slug)]
        yield found, _codes(one.error_code_id, *shown)


def _codes(record: UUID, *named_by: tuple[str, str | None, str]) -> tuple[Code, ...]:
    found = {
        Code(record, code, kind, issuer): None for kind, raw, issuer in named_by if raw and (code := normalize(raw))
    }
    return tuple(found)


def candidates(exploratory: Exploratory) -> Iterator[dict[str, object]]:
    for one in exploratory.records:
        yield _candidate(one)


def _candidate(one: Candidate) -> dict[str, object]:
    codes = {normalize(part) for part in (one.label, *one.label.split())}
    return {
        "record_id": one.record_id,
        "kind": one.record_type,
        "confidence": one.confidence,
        "label": one.label[:300],
        "brand": one.brand_slug,
        "category": one.appliance_category_code,
        "voltage": one.voltage,
        "markets": one.markets,
        "divergences": one.divergences,
        "sources": one.source_codes,
        "codes": sorted(code for code in codes if any(char.isdigit() for char in code)),
        "words": _words(one.label, named(one.brand_slug or ""), category(one.appliance_category_code or "")),
    }
