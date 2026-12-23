"""Empresas, unidades, usuários, vínculos e auditoria. Diagrama e motivos em docs/DATABASE.md.

As regras de integridade ficam no banco, porque valem também para scripts, migrações e
correções manuais, e não só para o código que passa por aqui. O filtro por empresa, os gatilhos
e as permissões não aparecem nos modelos: estão nas migrações 0004 e 0005.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    MetaData,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.access.actions import Action
from app.access.permissions import Role


class Base(DeclarativeBase):
    # Nomes previsíveis: uma migração futura precisa citar a restrição pelo nome para alterá-la.
    metadata = MetaData(
        naming_convention={
            "pk": "pk_%(table_name)s",
            "fk": "fk_%(table_name)s_%(referred_table_name)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "ix": "ix_%(table_name)s_%(column_0_N_name)s",
        }
    )
    type_annotation_map = {datetime: DateTime(timezone=True), dict[str, Any]: JSONB}


class _Record:
    """Datas de auditoria e desativação. Nada é apagado no uso normal: desativar guarda quando."""

    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())
    deactivated_at: Mapped[datetime | None]


def _new_id() -> Mapped[uuid.UUID]:
    # UUIDv7: não revela quantos registros existem e, por ser ordenado no tempo, não fragmenta o índice.
    return mapped_column(primary_key=True, server_default=text("uuidv7()"))


class Company(_Record, Base):
    __tablename__ = "companies"
    __table_args__ = (CheckConstraint("btrim(name) <> ''", name="name_filled"),)

    id: Mapped[uuid.UUID] = _new_id()
    name: Mapped[str] = mapped_column(String(120))  # empresas diferentes podem ter o mesmo nome


class Unit(_Record, Base):
    __tablename__ = "units"
    __table_args__ = (
        CheckConstraint("btrim(name) <> ''", name="name_filled"),
        # Redundante para o id, mas é o alvo da chave composta que prende o vínculo à empresa.
        UniqueConstraint("company_id", "id"),
        Index("uq_units_company_id_lower_name", "company_id", text("lower(name)"), unique=True),
    )

    id: Mapped[uuid.UUID] = _new_id()
    company_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("companies.id", ondelete="RESTRICT"))
    name: Mapped[str] = mapped_column(String(120))


class User(_Record, Base):
    """A pessoa, uma só vez, mesmo que trabalhe em mais de uma empresa. O perfil fica no vínculo."""

    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("btrim(name) <> ''", name="name_filled"),
        # Maiúsculas e espaços criariam duas contas para o mesmo endereço.
        CheckConstraint("email = lower(btrim(email)) AND position('@' in email) > 1", name="email_normalized"),
        UniqueConstraint("email"),
    )

    id: Mapped[uuid.UUID] = _new_id()
    email: Mapped[str] = mapped_column(String(254))
    name: Mapped[str] = mapped_column(String(120))


class CompanyMembership(_Record, Base):
    """Quem participa de qual empresa, com qual perfil e quais permissões adicionais."""

    __tablename__ = "company_memberships"
    __table_args__ = (
        # ::text nas listas: sem ele, o pg_dump devolve a regra escrita de outro modo, e a conferência
        # da restauração a veria como diferente.
        CheckConstraint(f"role::text IN ({', '.join(repr(role.value) for role in Role)})", name="role_known"),
        # O proprietário já tem as duas, e um vendedor nunca vê custos. Desligar ao desativar impede
        # que uma reativação devolva em silêncio o que só o proprietário pode conceder.
        CheckConstraint(
            "NOT can_view_costs OR (role::text IN ('admin', 'manager') AND deactivated_at IS NULL)",
            name="costs_allowed",
        ),
        CheckConstraint("NOT can_curate OR (role <> 'owner' AND deactivated_at IS NULL)", name="curation_allowed"),
    )

    company_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("companies.id", ondelete="RESTRICT"), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), primary_key=True, index=True
    )
    role: Mapped[str] = mapped_column(String(16))  # sem valor padrão: quem cria o vínculo escolhe
    can_view_costs: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    can_curate: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))


class UnitMembership(_Record, Base):
    """Em quais unidades a pessoa atua.

    `company_id` parece repetido, mas participa das duas chaves: o banco recusa uma unidade de
    outra empresa e uma pessoa sem vínculo com aquela empresa.
    """

    __tablename__ = "unit_memberships"
    __table_args__ = (
        ForeignKeyConstraint(["company_id", "unit_id"], ["units.company_id", "units.id"], ondelete="RESTRICT"),
        ForeignKeyConstraint(
            ["company_id", "user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="RESTRICT",
        ),
        Index(None, "company_id", "user_id"),
    )

    unit_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    company_id: Mapped[uuid.UUID]


class AuditEvent(Base):
    """Uma ação administrativa. Só aceita acréscimos: um gatilho recusa alterar e apagar.

    Não há campo de texto livre: é por ele que senhas e dados pessoais acabam em registros.
    """

    __tablename__ = "audit_events"
    __table_args__ = (
        ForeignKeyConstraint(["company_id", "unit_id"], ["units.company_id", "units.id"], ondelete="RESTRICT"),
        ForeignKeyConstraint(
            ["company_id", "actor_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint("outcome::text IN ('succeeded', 'denied', 'failed')", name="outcome_known"),
        CheckConstraint(f"action::text IN ({', '.join(repr(action.value) for action in Action)})", name="action_known"),
        CheckConstraint("resource_type::text = split_part(action::text, '.', 1)", name="resource_type_matches"),
        Index(None, "company_id", "occurred_at"),
    )

    id: Mapped[uuid.UUID] = _new_id()
    company_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("companies.id", ondelete="RESTRICT"))
    unit_id: Mapped[uuid.UUID | None]
    actor_id: Mapped[uuid.UUID | None]  # vazio: comando local ou tarefa, identificados por recorded_by
    action: Mapped[str] = mapped_column(String(64))
    resource_type: Mapped[str] = mapped_column(String(40))
    resource_id: Mapped[uuid.UUID | None]
    outcome: Mapped[str] = mapped_column(String(16))
    correlation_id: Mapped[uuid.UUID]
    # Preenchidos pelo banco; a API não tem permissão para escolher estes valores.
    recorded_by: Mapped[str] = mapped_column(String(63), server_default=text("session_user"))
    occurred_at: Mapped[datetime] = mapped_column(server_default=func.now())


class TaskResult(Base):
    """Uma linha por tarefa concluída, gravada na mesma transação do efeito dela.

    A fila pode entregar a mesma tarefa mais de uma vez; a chave primária garante um só efeito.
    """

    __tablename__ = "task_results"

    task: Mapped[str] = mapped_column(String(128), primary_key=True)
    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    result: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    completed_at: Mapped[datetime] = mapped_column(server_default=func.now())
