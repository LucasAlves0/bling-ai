"""O que a equipe sabe e a base ainda não: propor com evidência, corrigir, conferir e exportar.

Nada daqui vira resposta. Uma contribuição aceita sai em um arquivo privado, e quem a verifica é a base, com um
especialista que não pode ser quem a escreveu. O formato do arquivo é o que a base lê: `teseu-kb/contributions@1`.
"""

import json
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import and_, exists, func, select, text
from sqlalchemy.orm import aliased

from app.access.actions import Action
from app.access.audit import Subject
from app.access.context import Identity, company_transaction
from app.access.permissions import Access, Permission
from app.access.team import TeamChanged, TeamRefused, administering
from app.database.engine import Database
from app.database.models import (
    KnowledgeContribution,
    KnowledgeContributionReview,
    KnowledgeContributionVersion,
    KnowledgeEntry,
    KnowledgePublication,
    User,
)
from app.knowledge.contract import Channel, normalize
from app.knowledge.index import CATEGORIES, named

SCHEMA = "teseu-kb/contributions@1"
MOST = 500  # em um arquivo
PAGE = 20
LONGEST = 600  # o limite de texto da base
CHANGED = "A contribuição mudou depois que a página a carregou. Confira a situação atual e tente de novo."


class Kind(StrEnum):
    COMPATIBILITY = "compatibility"
    PART = "part"
    MODEL = "model"
    EQUIVALENCE = "equivalence"
    ERROR = "error_code"
    REPORT = "field_report"
    CORRECTION = "correction"


class State(StrEnum):
    WAITING = "waiting"
    RETURNED = "returned"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    WITHDRAWN = "withdrawn"


@dataclass(frozen=True)
class Field:
    """`name` é o do arquivo da base; `label`, o da tela."""

    name: str
    label: str
    required: bool = False
    options: tuple[tuple[str, str], ...] = ()
    long: bool = False
    yes_no: bool = False
    code: bool = False


@dataclass(frozen=True)
class Form:
    label: str
    fields: tuple[Field, ...]
    one_of: tuple[tuple[str, ...], ...] = ()  # de cada grupo, ao menos um


_VOLTAGES = (("127V", "127 V"), ("220V", "220 V"), ("bivolt", "Bivolt"), ("not_applicable", "Não se aplica"))
_PART = (
    Field("part_name", "Nome da peça", required=True),
    Field("part_brand", "Marca da peça", required=True),
    Field("oem_code", "Código original do fabricante", code=True),
    Field("aftermarket_code", "Código da peça de reposição", code=True),
    Field("part_code", "Outro código gravado na peça", code=True),
    Field("part_voltage", "Tensão da peça", options=_VOLTAGES),
)
_MODEL = (
    Field("brand", "Marca do aparelho", required=True),
    Field("model_code", "Modelo na etiqueta", required=True, code=True),
    Field("pnc", "PNC", code=True),
    Field("whirlpool_sku", "SKU da etiqueta", code=True),
    Field("engineering_version", "Versão ou revisão", code=True),
    Field("variant_voltage", "Tensão do aparelho", options=_VOLTAGES[:3]),
)
_PART_CODES = ("oem_code", "aftermarket_code", "part_code")
_RELATIONS = (
    ("supersedes", "O fabricante trocou um código pelo outro"),
    ("oem_cross_reference", "É a mesma peça original, com outro código"),
    ("aftermarket_equivalent", "É uma peça de reposição no lugar da original"),
    ("conditional_substitute", "Serve no lugar da outra em alguns casos"),
)


def _of(side: str, who: str) -> tuple[Field, ...]:
    return (
        Field(f"{side}_part_brand", f"Marca da peça {who}", required=True),
        Field(f"{side}_oem_code", f"Código original da peça {who}", code=True),
        Field(f"{side}_aftermarket_code", f"Código de reposição da peça {who}", code=True),
        Field(f"{side}_part_code", f"Outro código da peça {who}", code=True),
    )


FORMS: Mapping[Kind, Form] = {
    Kind.COMPATIBILITY: Form(
        "Uma peça serve em um aparelho",
        (*_MODEL, *_PART, Field("conditions_note", "Em que condição ela serve", required=True, long=True)),
        (_PART_CODES,),
    ),
    Kind.PART: Form("Uma peça", _PART, (_PART_CODES,)),
    Kind.MODEL: Form("Um modelo de aparelho", (*_MODEL, Field("commercial_name", "Nome comercial"))),
    Kind.EQUIVALENCE: Form(
        "Uma peça substitui outra",
        (
            *_of("source", "que substitui"),
            *_of("target", "substituída"),
            Field("relation_type", "Como elas se relacionam", required=True, options=_RELATIONS),
            Field("condition_details", "Em que condição a troca vale", required=True, long=True),
            Field("is_conditional", "A troca só vale nessa condição", yes_no=True),
            Field("is_bidirectional", "A troca também vale ao contrário", yes_no=True),
        ),
        tuple(tuple(f"{side}_{code}" for code in _PART_CODES) for side in ("source", "target")),
    ),
    Kind.ERROR: Form(
        "Um código de erro",
        (
            Field("brand", "Marca do aparelho", required=True),
            Field("error_code", "Código no painel", required=True, code=True),
            Field("symptom_summary", "O que ele quer dizer", required=True, long=True),
            Field("model_code", "Modelo na etiqueta", code=True),
            Field("diagnostic_guidance", "O que conferir", long=True),
            Field("platform_or_series", "Série do aparelho"),
        ),
    ),
    Kind.REPORT: Form(
        "O que aconteceu em um conserto",
        (
            Field("symptom", "O defeito", required=True, long=True),
            Field("result", "O que resolveu, ou não", required=True, long=True),
            Field("brand", "Marca do aparelho"),
            Field("model_code", "Modelo na etiqueta", code=True),
            Field("part_code", "Código da peça", code=True),
            Field("part_tested", "Peça testada"),
            Field("limitations", "O que não foi conferido", long=True),
        ),
    ),
    # Só a partir de um registro na tela: ninguém digita o identificador dele.
    Kind.CORRECTION: Form(
        "Um erro em um registro da base", (Field("problem", "O que está errado", required=True, long=True),)
    ),
}
# Como a base chama cada tipo de registro que se pode contestar.
TARGETS = {
    "model": "appliance_model", "variant": "technical_variant", "part": "part", "compatibility": "compatibility",
    "equivalence": "part_equivalence", "error_code": "error_code",
}  # fmt: skip

# A base também recusa dados pessoais, mas aí o texto já teria saído da empresa.
PERSONAL = re.compile(
    r"\S@\S|\b\d{3}\.\d{3}\.\d{3}-\d{2}\b|\b\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}\b|\b(?:cpf|cnpj|rg)\W{0,3}\d|"
    r"\(\d{2}\)\s*9?\d{4}[- ]?\d{4}\b|\b\d{2}[ -]9\d{4}[ -]\d{4}\b|"
    r"\b(?:telefone|celular|whats\w*|fone|endere[cç]o|cliente)\s*:",
    re.IGNORECASE,
)
CONTROL = re.compile(r"[\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2060-\u2069]+")
NO_PERSONAL = "Retire nomes, telefones, e-mails, endereços e documentos de pessoas. A base só guarda dados técnicos."


@dataclass(frozen=True)
class Written:
    kind: Kind
    category: str
    content: dict[str, Any]
    evidence: str


def clean(value: str) -> str:
    return " ".join(CONTROL.sub(" ", value).split())


def written(kind: Kind, category: str, values: Mapping[str, Any], evidence: str) -> Written:
    """Confere o que foi escrito. Uma recusa diz o que falta, com o nome que está na tela."""
    form = FORMS[kind]
    fields = {one.name: one for one in form.fields}
    if category not in CATEGORIES:
        raise TeamRefused("Escolha o tipo de aparelho.")
    if unknown := set(values) - set(fields) - ({"target_type", "target_id"} if kind is Kind.CORRECTION else set()):
        raise TeamRefused(f"Este formulário não tem {len(unknown)} dos campos enviados. Recarregue a página.")
    content: dict[str, Any] = {}
    for name, value in values.items():
        if isinstance(value, str):
            value = clean(value)
        elif not isinstance(value, bool):
            raise TeamRefused("Todos os campos são de texto. Um código escrito como número perderia os zeros.")
        if value in ("", False):
            continue
        field = fields.get(name)
        if field is not None:
            if isinstance(value, bool) is not field.yes_no:
                raise TeamRefused(f"Confira o campo “{field.label}”.")
            if field.options and value not in dict(field.options):
                raise TeamRefused(f"Escolha uma das opções de “{field.label}”.")
            if field.code and not normalize(value):
                raise TeamRefused(f"O campo “{field.label}” precisa de letras ou números.")
        if isinstance(value, str) and len(value) > (120 if field is not None and field.code else LONGEST):
            raise TeamRefused("Um dos textos está longo demais. O limite é de 600 letras, e de 120 em um código.")
        content[name] = value
    evidence = clean(evidence)
    for field in form.fields:
        if field.required and field.name not in content:
            raise TeamRefused(f"Preencha “{field.label}”.")
    for group in form.one_of:
        if not any(name in content for name in group):
            raise TeamRefused(f"Preencha ao menos um código: {', '.join(f'“{fields[name].label}”' for name in group)}.")
    if not evidence:
        raise TeamRefused("Diga como você sabe disso: a etiqueta, o manual ou o teste que fez.")
    if len(evidence) > LONGEST:
        raise TeamRefused("A evidência pode ter até 600 letras.")
    if any(PERSONAL.search(one) for one in (*content.values(), evidence) if isinstance(one, str)):
        raise TeamRefused(NO_PERSONAL)
    return Written(kind, category, content, evidence)


# --- escrever ----------------------------------------------------------------------------------


async def _check_target(operation: Any, content: dict[str, Any]) -> None:
    """O registro contestado existe na base em vigor, e é do tipo que a pessoa disse."""
    try:
        wanted = uuid.UUID(content.get("target_id", ""))
    except ValueError:
        raise TeamRefused("Escolha na busca o registro que está errado.") from None
    kind = await operation.session.scalar(
        select(KnowledgeEntry.kind)
        .join(KnowledgePublication, KnowledgePublication.id == KnowledgeEntry.publication_id)
        .where(
            KnowledgeEntry.record_id == wanted,
            KnowledgePublication.channel == Channel.VERIFIED.value,
            KnowledgePublication.ended_at.is_(None),
        )
    )
    if kind is None or TARGETS[kind] != content.get("target_type"):
        raise TeamRefused("Este registro não está mais na base. Procure de novo.")


async def submit(database: Database, who: Identity, new: Written) -> uuid.UUID:
    subject = Subject()
    async with administering(
        database, who, Action.CONTRIBUTION_SUBMITTED, subject, Permission.USE_CHAT
    ) as operation:  # fmt: skip
        if new.kind is Kind.CORRECTION:
            await _check_target(operation, new.content)
        found = (
            await operation.session.execute(
                text("SELECT * FROM submit_contribution(:kind, :category, CAST(:content AS jsonb), :evidence)"),
                {
                    "kind": new.kind.value, "category": new.category, "content": json.dumps(new.content),
                    "evidence": new.evidence,
                },
            )
        ).one()  # fmt: skip
        if found.outcome == "too_many":
            raise TeamRefused("Você já enviou 50 contribuições nas últimas 24 horas. Continue amanhã.")
        subject.id = found.made
    return found.made


async def _changed(operation: Any, call: str, values: dict[str, Any]) -> None:
    if not await operation.session.scalar(text(f"SELECT {call}"), values):  # noqa: S608 (só chamadas daqui)
        raise TeamChanged(CHANGED)


async def correct(database: Database, who: Identity, contribution: uuid.UUID, seen: int, new: Written) -> None:
    """Outra versão, de quem escreveu. A anterior continua no histórico, e a decisão começa de novo."""
    async with administering(
        database, who, Action.CONTRIBUTION_CORRECTED, contribution, Permission.USE_CHAT
    ) as operation:  # fmt: skip
        kind = await operation.session.scalar(
            select(KnowledgeContribution.kind).where(KnowledgeContribution.id == contribution)
        )
        if kind != new.kind.value:
            raise TeamRefused("O assunto de uma contribuição não muda. Retire esta e escreva outra.")
        if new.kind is Kind.CORRECTION:
            await _check_target(operation, new.content)
        values = {
            "id": contribution, "seen": seen, "category": new.category, "content": json.dumps(new.content),
            "evidence": new.evidence,
        }  # fmt: skip
        call = "correct_contribution(:id, :seen, :category, CAST(:content AS jsonb), :evidence)"
        await _changed(operation, call, values)


async def withdraw(database: Database, who: Identity, contribution: uuid.UUID, seen: int) -> None:
    async with administering(
        database, who, Action.CONTRIBUTION_WITHDRAWN, contribution, Permission.USE_CHAT
    ) as operation:  # fmt: skip
        await _changed(operation, "withdraw_contribution(:id, :seen)", {"id": contribution, "seen": seen})


async def review(
    database: Database, who: Identity, contribution: uuid.UUID, seen: int, decision: State, reason: str | None
) -> None:
    """Uma por vez, sempre: não há decisão em lote para o que pode dizer que uma peça serve."""
    reason = clean(reason or "") or None
    if decision not in (State.ACCEPTED, State.RETURNED, State.REJECTED):
        raise TeamRefused("Aceite, devolva ou recuse.")
    if decision is not State.ACCEPTED and not reason:
        raise TeamRefused("Escreva o motivo, para quem enviou saber o que fazer.")
    async with administering(
        database, who, Action.CONTRIBUTION_REVIEWED, contribution, Permission.CURATE
    ) as operation:  # fmt: skip
        values = {"id": contribution, "seen": seen, "decision": decision.value, "reason": reason}
        await _changed(operation, "review_contribution(:id, :seen, :decision, :reason)", values)


# --- ler ----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Known:
    row: KnowledgeContribution
    now: KnowledgeContributionVersion
    author: str | None
    mine: bool
    history: tuple["Step", ...] = ()
    contested: str | None = None  # como a pessoa reconhece o registro; nada, se ele saiu da base


@dataclass(frozen=True)
class Step:
    """O que foi escrito ou decidido, na ordem. `decision` vazia: uma versão."""

    at: datetime
    by: str | None
    version: int
    decision: str | None = None
    reason: str | None = None


def _curates(access: Access) -> bool:
    return access.allows(Permission.CURATE)


async def listing(
    database: Database, who: Identity, *, state: State | None, everyone: bool, before: uuid.UUID | None
) -> tuple[list[Known], bool]:
    """As da própria pessoa; as da empresa, para quem cuida da curadoria. O banco impõe o mesmo."""
    async with company_transaction(database, who) as operation:
        operation.access.require(Permission.CURATE if everyone else Permission.USE_CHAT)
        query = (
            select(KnowledgeContribution, KnowledgeContributionVersion, User.name)
            .join(
                KnowledgeContributionVersion,
                and_(
                    KnowledgeContributionVersion.contribution_id == KnowledgeContribution.id,
                    KnowledgeContributionVersion.number == KnowledgeContribution.version,
                ),
            )
            .outerjoin(User, User.id == KnowledgeContribution.author_id)
            .where(KnowledgeContribution.company_id == who.company_id)
        )
        if not everyone:
            query = query.where(KnowledgeContribution.author_id == who.user_id)
        if state is not None:
            query = query.where(KnowledgeContribution.state == state.value)
        if before is not None:
            query = query.where(KnowledgeContribution.id < before)
        rows = (await operation.session.execute(query.order_by(KnowledgeContribution.id.desc()).limit(PAGE + 1))).all()
        steps = await _steps(operation, [row.id for row, _, _ in rows[:PAGE]])
        names = await _contested(operation, [version.content.get("target_id") for _, version, _ in rows[:PAGE]])
        found = [
            Known(
                row, version, author, row.author_id == who.user_id, tuple(steps.get(row.id, ())),
                names.get(version.content.get("target_id")),
            )
            for row, version, author in rows[:PAGE]
        ]  # fmt: skip
    return found, len(rows) > PAGE


async def _contested(operation: Any, wanted: Sequence[str | None]) -> dict[str | None, str]:
    """Quem decide precisa saber de que peça ou modelo se fala, e um identificador não diz."""
    if not (known := {uuid.UUID(one) for one in wanted if one}):
        return {}
    rows = await operation.session.execute(
        select(KnowledgeEntry.record_id, KnowledgeEntry.title, KnowledgeEntry.brand, KnowledgeEntry.body)
        .join(KnowledgePublication, KnowledgePublication.id == KnowledgeEntry.publication_id)
        .where(
            KnowledgeEntry.record_id.in_(known),
            KnowledgePublication.channel == Channel.VERIFIED.value,
            KnowledgePublication.ended_at.is_(None),
        )
    )
    return {
        str(record): ", ".join(filter(None, (title, body.get("primary_code"), named(brand))))
        for record, title, brand, body in rows
    }


async def _steps(operation: Any, wanted: Sequence[uuid.UUID]) -> dict[uuid.UUID, list[Step]]:
    if not wanted:
        return {}
    writer, judge = aliased(User), aliased(User)
    version, decided = KnowledgeContributionVersion, KnowledgeContributionReview
    made = await operation.session.execute(
        select(version.contribution_id, version.created_at, writer.name, version.number)
        .outerjoin(writer, writer.id == version.created_by)
        .where(version.contribution_id.in_(wanted))
    )
    judged = await operation.session.execute(
        select(
            decided.contribution_id, decided.created_at, judge.name, decided.version, decided.decision, decided.reason
        )
        .outerjoin(judge, judge.id == decided.created_by)
        .where(decided.contribution_id.in_(wanted))
    )
    found: dict[uuid.UUID, list[Step]] = {}
    for one, *rest in (*made, *judged):
        found.setdefault(one, []).append(Step(*rest))
    return {one: sorted(steps, key=lambda step: (step.at, step.version)) for one, steps in found.items()}


async def waiting_count(database: Database, who: Identity) -> int:
    """Quantas esperam uma decisão; zero para quem não decide."""
    async with company_transaction(database, who) as operation:
        if not _curates(operation.access):
            return 0
        waiting = (KnowledgeContribution.company_id == who.company_id, KnowledgeContribution.state == "waiting")
        return await operation.session.scalar(select(func.count()).select_from(KnowledgeContribution).where(*waiting))


# --- exportar -------------------------------------------------------------------------------------


def author_of(company: uuid.UUID, person: uuid.UUID) -> str:
    """Quem escreveu, sem dizer quem é: a base só precisa saber que quem verifica é outra pessoa."""
    return uuid.uuid5(company, str(person)).hex[:16]


async def export(database: Database, who: Identity, *, again: bool, now: datetime | None = None) -> tuple[bytes, int]:
    """As aceitas, no formato que a base lê. `again` repete as que já saíram: a base reconhece cada uma pelo id."""
    async with administering(
        database, who, Action.CONTRIBUTION_EXPORTED, None, Permission.CURATE
    ) as operation:  # fmt: skip
        taken = (
            await operation.session.scalars(
                text("SELECT * FROM export_contributions(:most, :again)"), {"most": MOST, "again": again}
            )
        ).all()
        if not taken:
            raise TeamRefused("Não há contribuições aceitas para exportar.")
        row, version = KnowledgeContribution, KnowledgeContributionVersion
        rows = await operation.session.execute(
            select(row, version)
            .join(version, and_(version.contribution_id == row.id, version.number == row.version))
            .where(row.id.in_(taken))
            .order_by(row.id)
        )
        items = [exported(contribution, content) for contribution, content in rows]
    stamp = (now or datetime.now(UTC)).isoformat()
    envelope = {"schema": SCHEMA, "exported_at": stamp, "contributions": items}
    return json.dumps(envelope, ensure_ascii=False, indent=1).encode("utf-8"), len(items)


def exported(row: KnowledgeContribution, version: KnowledgeContributionVersion) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "kind": row.kind,
        "author": author_of(row.company_id, row.author_id),
        "submitted_at": version.created_at.isoformat(),
        "appliance_category": row.category,
        "payload": version.content,
        "evidence_note": version.evidence,
    }


async def pending_export(database: Database, who: Identity) -> bool:
    async with company_transaction(database, who) as operation:
        if not _curates(operation.access):
            return False
        ready = exists().where(
            KnowledgeContribution.company_id == who.company_id,
            KnowledgeContribution.state == "accepted",
            KnowledgeContribution.exported_at.is_(None),
        )
        return bool(await operation.session.scalar(select(ready)))
