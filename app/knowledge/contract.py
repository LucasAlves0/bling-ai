"""A cópia mínima do contrato de publicação 2.0.0, e a porta por onde uma publicação entra.

Os modelos têm os mesmos campos do contrato, e um campo a mais é recusado: `tests/test_knowledge_contract.py` os compara
com os esquemas que vêm com as publicações fictícias. Quem assina já conferiu a prova de cada afirmação; aqui se confere
de novo o que decide se um registro pode ser usado: assinatura, validade, situação, origem, revogação e referências.
"""

import base64
import binascii
import hashlib
import json
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import AwareDatetime, BaseModel, ConfigDict, ValidationError

VERSION = "2.0.0"
EXPLORATORY_VERSION = "exploratory-1.0.0"
PURPOSE: Literal["rag_consumption"] = "rag_consumption"
MAX_BYTES = 128 * 1024 * 1024  # o contrato aceita mais; daqui para cima a leitura não caberia em um servidor pequeno
MAX_MANIFEST_BYTES = 16 * 1024 * 1024  # a lista de revogados vem nele
CLOCK_SKEW = timedelta(minutes=5)
_LONGEST = {"verified": timedelta(days=90), "exploratory": timedelta(days=30)}
_SNAPSHOT_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


class Channel(StrEnum):
    VERIFIED = "verified"
    EXPLORATORY = "exploratory"  # candidatos: outra pasta, outro esquema, outra tabela e outra permissão


FILES = {Channel.VERIFIED: "snapshot.json", Channel.EXPLORATORY: "exploratory.json"}


class Refused(Exception):
    """A publicação não pode ser usada. O código é fixo e pode ir para o log; o conteúdo, não."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


Voltage = Literal["127V", "220V", "bivolt", "not_applicable", "unknown"]
Frequency = Literal["60Hz", "50Hz", "50/60Hz", "not_applicable", "unknown"]
IdentifierType = Literal["pnc", "whirlpool_sku", "engineering_code", "serial_range", "unknown"]
Lifecycle = Literal["active", "superseded", "discontinued", "unknown"]
Subtype = Literal[
    "top_load", "front_load", "washer_dryer", "semi_auto", "refrigerator_duplex", "refrigerator_inverse", "other",
    "unknown",
]  # fmt: skip
CodeKind = Literal["oem_code", "aftermarket_code", "commercial_code", "gtin", "ncm", "generic_term"]
Origin = Literal["synthetic", "collected", "curated"]
Validation = Literal["pending", "verified", "rejected", "needs_info"]
SourceType = Literal[
    "government", "oem_public", "oem_b2b", "component_maker", "distributor", "marketplace", "third_party_repo",
    "authored_internal", "synthetic_test",
]  # fmt: skip
Tier = Literal["tier_1", "tier_2", "tier_3", "tier_4"]
DocumentType = Literal[
    "service_manual", "user_manual", "parts_catalog", "exploded_view", "component_datasheet", "error_table",
    "authored_guide", "regulatory_table",
]  # fmt: skip
Purpose = Literal["rag_consumption", "internal_audit", "external_redistribution"]


class Provenance(_Strict):
    source_code: str
    source_name: str
    source_type: SourceType
    reliability_tier: Tier
    claim_field: str | None
    is_primary_evidence: bool
    evidence_ref: str
    document_version: str | None = None
    page_number: int | None = None
    section_ref: str | None = None
    captured_at: datetime


class PublishedProvenance(Provenance):
    document_id: UUID | None
    claim_value: str | None


class ApplianceModel(_Strict):
    model_id: UUID
    brand_slug: str
    appliance_category_code: str
    commercial_code: str
    commercial_name: str | None
    subtype: Subtype
    capacity_kg: str | None
    specs: dict[str, Any]
    lifecycle_status: Lifecycle
    record_origin: Origin
    validation_status: Validation
    version: int
    provenance: list[PublishedProvenance]


class Variant(_Strict):
    variant_id: UUID
    model_id: UUID
    identifier_type: IdentifierType
    technical_identifier: str | None
    engineering_version: str | None
    voltage: Voltage
    frequency: Frequency
    record_origin: Origin
    validation_status: Validation
    version: int
    provenance: list[PublishedProvenance]


class Identifier(_Strict):
    identifier_kind: CodeKind
    issuer_brand_slug: str | None = None
    raw_value: str
    normalized_value: str
    is_primary: bool


class Part(_Strict):
    part_id: UUID
    brand_slug: str
    category_code: str
    canonical_name_pt: str
    primary_code: str
    primary_code_kind: CodeKind
    part_origin_type: Literal["oem", "aftermarket", "generic", "unknown"]
    voltage: Voltage
    frequency: Frequency
    is_critical_component: bool
    lifecycle_status: Lifecycle
    specs: dict[str, Any]
    identifiers: list[Identifier]
    record_origin: Origin
    validation_status: Validation
    provenance: list[Provenance]


class Compatibility(_Strict):
    compatibility_id: UUID
    part_id: UUID
    part_primary_code: str
    part_voltage: Voltage
    part_frequency: Frequency
    brand_slug: str
    appliance_category_code: str
    model_commercial_code: str
    model_subtype: Subtype
    identifier_type: IdentifierType | None
    technical_identifier: str | None
    engineering_version: str | None
    variant_voltage: Voltage | None
    variant_frequency: Frequency | None
    match_scope: Literal["variant_exact", "model_general", "conditional"]
    requires_variant_confirmation: bool
    conditions_note: str | None
    record_origin: Origin
    validation_status: Validation
    provenance: list[Provenance]


class Equivalence(_Strict):
    equivalence_id: UUID
    source_part_id: UUID
    target_part_id: UUID
    relation_type: Literal[
        "supersedes", "superseded_by", "aftermarket_equivalent", "oem_cross_reference", "conditional_substitute"
    ]
    is_bidirectional: bool
    is_conditional: bool
    condition_details: str | None
    record_origin: Origin
    validation_status: Validation
    provenance: list[Provenance]


class ErrorCode(_Strict):
    error_code_id: UUID
    brand_slug: str
    appliance_category_code: str
    model_commercial_code: str | None
    platform_or_series: str | None
    code: str
    display_pattern: str | None
    symptom_summary: str
    likely_part_category_codes: list[str]
    diagnostic_guidance: str | None
    safety_warning: str | None
    record_origin: Origin
    validation_status: Validation
    provenance: list[Provenance]


class DocumentRef(_Strict):
    document_id: UUID
    source_code: str
    title: str
    document_type: DocumentType
    reference_url: str | None
    document_version: str | None = None
    acquired_at: datetime | None = None
    storage_policy: Literal["reference_link_only", "metadata_only", "authorized_full_text"]
    language: str
    record_origin: Origin
    validation_status: Validation


class Bundle(_Strict):
    """O `ExportBundleV1` da base."""

    schema_version: Literal["1.0.0", "1.1.0"] = "1.1.0"
    exported_at_utc: datetime
    export_purpose: Purpose = PURPOSE
    contains_synthetic_data: bool = False
    filter_policy: str
    parts: list[Part] = []
    compatibilities: list[Compatibility] = []
    equivalences: list[Equivalence] = []
    error_codes: list[ErrorCode] = []
    document_references: list[DocumentRef] = []


class Revocations(_Strict):
    source_codes: list[str] = []
    document_ids: list[UUID] = []
    entity_ids: list[UUID] = []


class Snapshot(_Strict):
    """Uma publicação inteira: troca tudo o que havia, e nunca completa a anterior."""

    schema_version: str
    snapshot_id: UUID
    previous_snapshot_id: UUID | None
    export_purpose: Purpose
    published_at_utc: AwareDatetime
    valid_until_utc: AwareDatetime
    contains_synthetic_data: bool
    appliance_models: list[ApplianceModel]
    technical_variants: list[Variant]
    catalog: Bundle
    revocations: Revocations

    def counts(self) -> dict[str, int]:
        return {
            "appliance_models": len(self.appliance_models),
            "technical_variants": len(self.technical_variants),
            "parts": len(self.catalog.parts),
            "compatibilities": len(self.catalog.compatibilities),
            "equivalences": len(self.catalog.equivalences),
            "error_codes": len(self.catalog.error_codes),
        }


class Manifest(_Strict):
    schema_version: str
    snapshot_id: UUID
    previous_snapshot_id: UUID | None
    export_purpose: Purpose
    published_at_utc: AwareDatetime
    valid_until_utc: AwareDatetime
    artifact_sha256: str
    artifact_bytes: int
    record_counts: dict[str, int]
    revocations: Revocations
    signature_algorithm: str
    key_id: str | None = None
    signature: str


class Candidate(_Strict):
    """Um registro que ninguém verificou."""

    record_id: UUID
    record_type: str
    confidence: Literal["candidate", "incomplete", "conflicting"]
    label: str
    brand_slug: str | None
    appliance_category_code: str | None
    voltage: str | None
    markets: list[str]
    divergences: dict[str, list[str]]
    source_codes: list[str]


class Exploratory(_Strict):
    schema_version: Literal["exploratory-1.0.0"]
    channel: Literal["exploratory"]
    snapshot_id: UUID
    published_at_utc: AwareDatetime
    valid_until_utc: AwareDatetime
    contains_synthetic_data: bool
    records: list[Candidate]

    def counts(self) -> dict[str, int]:
        found: dict[str, int] = {}
        for one in self.records:
            found[one.confidence] = found.get(one.confidence, 0) + 1
        return dict(sorted(found.items()))


@dataclass(frozen=True)
class Received:
    """Uma publicação conferida, e com que chave."""

    channel: Channel
    content: Snapshot | Exploratory
    key_id: str
    sha256: str


# --- chaves ------------------------------------------------------------------------------------


def key_id(public: bytes) -> str:
    """O nome sai da própria chave: um nome nunca aponta para outra."""
    return hashlib.sha256(public).hexdigest()[:16]


def read_public_keys(text: str) -> dict[str, bytes]:
    """As chaves públicas aceitas, em base64 e separadas por vírgula. Mais de uma durante uma troca. ValueError."""
    found = {}
    for one in filter(None, (part.strip() for part in text.split(","))):
        try:
            raw = base64.b64decode(one, validate=True)
        except binascii.Error:
            raise ValueError("não é base64") from None
        if len(raw) != 32:
            raise ValueError("uma chave pública tem 32 bytes")
        found[key_id(raw)] = raw
    return found


def canonical(payload: Mapping[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def _verify(manifest: Mapping[str, Any], trusted: Mapping[str, bytes]) -> str:
    """Quem diz que algoritmo e que chaves valem é o Teseu, e nunca o manifesto."""
    name, signature = manifest.get("key_id"), manifest.get("signature")
    if manifest.get("signature_algorithm") != "Ed25519" or not isinstance(name, str) or not isinstance(signature, str):
        raise Refused("BAD_SIGNATURE")
    if (public := trusted.get(name)) is None:
        raise Refused("UNTRUSTED_KEY")
    unsigned = {key: value for key, value in manifest.items() if key != "signature"}
    try:
        Ed25519PublicKey.from_public_bytes(public).verify(
            base64.b64decode(signature, validate=True), canonical(unsigned)
        )
    except (InvalidSignature, ValueError):  # binascii.Error também é um ValueError
        raise Refused("BAD_SIGNATURE") from None
    return name


# --- leitura -----------------------------------------------------------------------------------


def current_id(root: Path) -> str | None:
    """O que a pasta diz estar em vigor. None: nada foi publicado, ou a pasta não está lá."""
    try:
        with (root / "CURRENT").open("rb") as file:
            found = file.read(100).decode("ascii").strip()
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError):
        raise Refused("INVALID_POINTER") from None
    if not _SNAPSHOT_ID.fullmatch(found):  # também impede que o nome saia da pasta
        raise Refused("INVALID_POINTER")
    return found


def _bytes(path: Path, most: int) -> bytes:
    try:
        with path.open("rb") as file:
            found = file.read(most + 1)
    except OSError:
        raise Refused("UNREADABLE_PUBLICATION") from None
    if len(found) > most:
        raise Refused("ARTIFACT_TOO_LARGE")
    return found


def receive(
    root: Path,
    channel: Channel,
    trusted: Mapping[str, bytes],
    now: datetime,
    *,
    synthetic: bool = False,
    since: datetime | None = None,
) -> Received | None:
    """A publicação em vigor na pasta, conferida. None: não há nenhuma. Refused: há, e não pode ser usada.

    `since` é a data da mais nova já aceita: uma anterior, mesmo bem assinada, é recusada.
    """
    if (name := current_id(root)) is None:
        return None
    folder = root / "snapshots" / name
    try:
        manifest = json.loads(_bytes(folder / "manifest.json", MAX_MANIFEST_BYTES))
    except (ValueError, RecursionError):
        raise Refused("UNREADABLE_PUBLICATION") from None
    if not isinstance(manifest, dict):
        raise Refused("UNREADABLE_PUBLICATION")
    signed_by = _verify(manifest, trusted)  # antes de acreditar em qualquer outra coisa que ele diga
    expected = VERSION if channel is Channel.VERIFIED else EXPLORATORY_VERSION
    if manifest.get("schema_version") != expected:
        raise Refused("UNSUPPORTED_VERSION")
    if manifest.get("snapshot_id") != name:
        raise Refused("SNAPSHOT_ID_MISMATCH")
    size = manifest.get("artifact_bytes")
    if type(size) is not int or size > MAX_BYTES:
        raise Refused("ARTIFACT_TOO_LARGE")
    artifact = _bytes(folder / FILES[channel], MAX_BYTES)
    digest = hashlib.sha256(artifact).hexdigest()
    if len(artifact) != size or digest != manifest.get("artifact_sha256"):
        raise Refused("HASH_MISMATCH")
    try:
        if channel is Channel.VERIFIED:
            header: BaseModel | dict[str, Any] = Manifest.model_validate(manifest)
            content: Snapshot | Exploratory = Snapshot.model_validate_json(artifact)
        else:
            header, content = manifest, Exploratory.model_validate_json(artifact)
    except ValidationError:
        raise Refused("SCHEMA_VIOLATION") from None
    if not _same_header(header, content):
        raise Refused("HEADER_MISMATCH")
    start, end = content.published_at_utc, content.valid_until_utc
    if now >= end:
        raise Refused("EXPIRED")
    if start > now + CLOCK_SKEW:
        raise Refused("PUBLISHED_IN_THE_FUTURE")
    if not timedelta(0) < end - start <= _LONGEST[channel.value]:
        raise Refused("INVALID_VALIDITY")
    if since is not None and start < since:
        raise Refused("ROLLBACK")
    if isinstance(content, Snapshot) and content.export_purpose != PURPOSE:
        raise Refused("PURPOSE_MISMATCH")
    if content.contains_synthetic_data and not synthetic:
        raise Refused("SYNTHETIC_FORBIDDEN")
    if isinstance(content, Snapshot) and next(violations(content), None):
        raise Refused("SEMANTIC_VIOLATION")
    return Received(channel, content, signed_by, digest)


_HEADER = (
    "schema_version", "snapshot_id", "previous_snapshot_id", "export_purpose", "published_at_utc", "valid_until_utc",
    "revocations",
)  # fmt: skip


def _same_header(header: BaseModel | dict[str, Any], content: Snapshot | Exploratory) -> bool:
    if isinstance(content, Snapshot):
        assert isinstance(header, Manifest)  # noqa: S101 (quem chama escolhe os dois juntos)
        same = all(getattr(header, name) == getattr(content, name) for name in _HEADER)
        return same and header.record_counts == content.counts()
    said = content.model_dump(mode="json", exclude={"records"})
    assert isinstance(header, dict)  # noqa: S101
    return all(header.get(name) == value for name, value in said.items()) and (
        header.get("record_counts") == content.counts()
    )


# --- o que impede o uso -----------------------------------------------------------------------


def _clash(one: str | None, other: str | None, fixed: frozenset[str]) -> bool:
    return one in fixed and other in fixed and one != other


_VOLTAGES, _FREQUENCIES = frozenset({"127V", "220V"}), frozenset({"50Hz", "60Hz"})


def violations(snapshot: Snapshot) -> Iterator[str]:
    """O que nenhuma publicação pode ter. Quem assina também confere; uma delas já basta para recusar tudo."""
    catalog, revoked = snapshot.catalog, snapshot.revocations
    gone, sources, documents = set(revoked.entity_ids), set(revoked.source_codes), set(revoked.document_ids)
    records: list[tuple[UUID, Any]] = [
        *((one.model_id, one) for one in snapshot.appliance_models),
        *((one.variant_id, one) for one in snapshot.technical_variants),
        *((one.part_id, one) for one in catalog.parts),
        *((one.compatibility_id, one) for one in catalog.compatibilities),
        *((one.equivalence_id, one) for one in catalog.equivalences),
        *((one.error_code_id, one) for one in catalog.error_codes),
    ]
    if len({key for key, _ in records}) != len(records):
        yield "DUPLICATE_ID"
    if catalog.export_purpose != snapshot.export_purpose:
        yield "PURPOSE_MISMATCH"
    if catalog.contains_synthetic_data != snapshot.contains_synthetic_data:
        yield "UNDECLARED_SYNTHETIC"
    for key, record in records:
        if record.validation_status != "verified":
            yield f"UNVERIFIED_RECORD:{key}"
        if record.record_origin == "synthetic" and not snapshot.contains_synthetic_data:
            yield f"UNDECLARED_SYNTHETIC:{key}"
        if key in gone:
            yield f"REVOKED_ENTITY:{key}"
        if not any(one.is_primary_evidence for one in record.provenance):
            yield f"MISSING_PROVENANCE:{key}"
        if any(
            one.source_code in sources or getattr(one, "document_id", None) in documents for one in record.provenance
        ):
            yield f"REVOKED_EVIDENCE:{key}"
    for one in catalog.document_references:
        if one.document_id in documents or one.source_code in sources:
            yield f"REVOKED_DOCUMENT:{one.document_id}"
    yield from _broken_links(snapshot)


def _broken_links(snapshot: Snapshot) -> Iterator[str]:
    catalog = snapshot.catalog
    models, parts = {one.model_id for one in snapshot.appliance_models}, {one.part_id: one for one in catalog.parts}
    for variant in snapshot.technical_variants:
        if variant.model_id not in models:
            yield f"ORPHAN:{variant.variant_id}"
    for one in catalog.compatibilities:
        part = parts.get(one.part_id)
        if part is None or part.primary_code != one.part_primary_code or part.voltage != one.part_voltage:
            yield f"ORPHAN:{one.compatibility_id}"
        if _clash(one.part_voltage, one.variant_voltage, _VOLTAGES) or _clash(
            one.part_frequency, one.variant_frequency, _FREQUENCIES
        ):
            yield f"ELECTRICAL_MISMATCH:{one.compatibility_id}"
        if one.match_scope == "conditional" and not (one.conditions_note or "").strip():
            yield f"MISSING_CONDITION:{one.compatibility_id}"
    for one in catalog.equivalences:
        source, target = parts.get(one.source_part_id), parts.get(one.target_part_id)
        if source is None or target is None or source is target:
            yield f"ORPHAN:{one.equivalence_id}"
        elif _clash(source.voltage, target.voltage, _VOLTAGES):
            yield f"ELECTRICAL_MISMATCH:{one.equivalence_id}"
        if one.is_conditional and not (one.condition_details or "").strip():
            yield f"MISSING_CONDITION:{one.equivalence_id}"


def normalize(code: str) -> str:
    """A mesma forma da base: só letras e números, em maiúsculas. Os zeros à esquerda são parte do código."""
    return re.sub(r"[^A-Z0-9]", "", code.upper())
