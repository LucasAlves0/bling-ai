"""Empresas, unidades, usuários, vínculos e auditoria. Diagrama e motivos em docs/DATABASE.md.

As regras de integridade ficam no banco, porque valem também para scripts, migrações e
correções manuais, e não só para o código que passa por aqui. O filtro por empresa, os gatilhos
e as permissões não aparecem nos modelos: estão nas migrações 0004, 0005 e 0007 a 0013.
"""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    LargeBinary,
    MetaData,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    literal_column,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.access.actions import AccountAction, Action
from app.access.permissions import Role
from app.integrations.codes import Connector, FailureCode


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
    # Quando a pessoa provou que lê esta caixa. Vazio: o endereço foi só digitado, por ela ou por outra. Um
    # gatilho o esvazia se o endereço mudar.
    email_verified_at: Mapped[datetime | None]


class UserPreferences(Base):
    """Como a própria pessoa prefere usar a página. Sem linha, valem os valores iniciais.

    Separada de `users`, que quem administra a empresa lê. A API só a alcança pelas funções da migração 0021.
    """

    __tablename__ = "user_preferences"
    __table_args__ = (CheckConstraint("theme::text IN ('light', 'dark', 'auto')", name="theme_known"),)

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    theme: Mapped[str] = mapped_column(String(10), server_default="light")
    enter_sends: Mapped[bool] = mapped_column(server_default=true())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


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
    # Última mudança de perfil ou de situação. Só o gatilho da 0012 escreve aqui, e qualquer outro valor
    # é desfeito. Não é updated_at, que muda em qualquer edição e é preenchido por quem edita.
    access_since: Mapped[datetime] = mapped_column(server_default=text("clock_timestamp()"))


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


class UserCredential(Base):
    """A senha, separada da pessoa: nenhuma listagem de pessoas a carrega.

    A API não tem permissão nesta tabela. Só as funções das migrações 0008 e 0009 a leem e gravam.
    """

    __tablename__ = "user_credentials"
    __table_args__ = (
        CheckConstraint("password_hash ~ '^[$]argon2id[$]'", name="argon2id_only"),
        CheckConstraint("consecutive_refusals >= 0", name="refusals_counted"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), primary_key=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    # Recusas desde a última senha certa. Ao contrário de `password_attempts`, não vence com o tempo: ao chegar
    # a 100, a senha é suspensa, e só redefini-la pelo e-mail a devolve.
    consecutive_refusals: Mapped[int] = mapped_column(server_default="0")
    suspended_at: Mapped[datetime | None]
    # Só uma troca de verdade o muda. `updated_at` também muda quando o custo do cálculo aumenta.
    changed_at: Mapped[datetime] = mapped_column(server_default=text("clock_timestamp()"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Invitation(Base):
    """Convite para participar de uma empresa. Sem `invited_by`, é a ativação do primeiro proprietário.

    O link não está aqui: ele nasce no envio e fica em `OutgoingEmail`. A API não pode ler `failed_attempts`
    e `accepted_by`: consulte colunas, e não o objeto inteiro.
    """

    __tablename__ = "invitations"
    __table_args__ = (
        CheckConstraint("email = lower(btrim(email)) AND position('@' in email) > 1", name="email_normalized"),
        CheckConstraint(f"role::text IN ({', '.join(repr(role.value) for role in Role)})", name="role_known"),
        CheckConstraint(
            "status::text IN ('pending', 'accepted', 'cancelled', 'replaced', 'expired', 'locked')",
            name="status_known",
        ),
        CheckConstraint(
            "expires_at > created_at AND expires_at <= created_at + interval '31 days'", name="expires_soon"
        ),
        CheckConstraint("(status = 'pending') = (closed_at IS NULL)", name="closed_when_decided"),
        CheckConstraint("(status = 'accepted') = (accepted_by IS NOT NULL)", name="accepted_by_someone"),
        CheckConstraint("invited_by IS NOT NULL OR role = 'owner'", name="activation_is_for_owner"),
        # A quinta recusa encerra o convite: um pendente sempre tem ao menos uma tentativa.
        CheckConstraint("status <> 'pending' OR failed_attempts < 5", name="pending_has_attempts"),
        ForeignKeyConstraint(
            ["company_id", "invited_by"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            name="fk_invitations_invited_by",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["company_id", "accepted_by"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            name="fk_invitations_accepted_by",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["company_id", "replaces_id"],
            ["invitations.company_id", "invitations.id"],
            name="fk_invitations_replaces",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("company_id", "id"),
        # Um convite vencido continua "pending" até alguém emitir outro: um índice não sabe que horas são.
        Index(
            "uq_invitations_one_pending",
            "company_id",
            "email",
            unique=True,
            postgresql_where=text("status = 'pending'"),
        ),
        Index(
            "uq_invitations_one_activation",
            "company_id",
            unique=True,
            postgresql_where=text("status = 'pending' AND invited_by IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = _new_id()
    company_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("companies.id", ondelete="RESTRICT"))
    email: Mapped[str] = mapped_column(String(254))
    role: Mapped[str] = mapped_column(String(16))
    invited_by: Mapped[uuid.UUID | None]
    replaces_id: Mapped[uuid.UUID | None]  # o convite que este substituiu, na reemissão
    status: Mapped[str] = mapped_column(String(16), server_default=text("'pending'"))
    failed_attempts: Mapped[int] = mapped_column(SmallInteger, server_default=text("0"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    expires_at: Mapped[datetime]
    closed_at: Mapped[datetime | None]
    accepted_by: Mapped[uuid.UUID | None]


class InvitationUnit(Base):
    """Onde a pessoa vai atuar. `company_id` participa das duas chaves, como em `UnitMembership`."""

    __tablename__ = "invitation_units"
    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "invitation_id"], ["invitations.company_id", "invitations.id"], ondelete="RESTRICT"
        ),
        ForeignKeyConstraint(["company_id", "unit_id"], ["units.company_id", "units.id"], ondelete="RESTRICT"),
    )

    invitation_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    unit_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    company_id: Mapped[uuid.UUID]


class OutgoingEmail(Base):
    """Uma mensagem pedida, com o link dela, se houver. Uma linha é uma geração: pedir de novo cria outra.

    O código só existe na mensagem. O worker o sorteia ao enviar e grava o hash; se o envio se repetir, o
    anterior continua valendo até o mesmo prazo. Ninguém tem permissão nesta tabela, só nas funções da 0014.
    Os dados ficam fora do backup.
    """

    __tablename__ = "outgoing_emails"
    __table_args__ = (
        # `carries_link`, no banco, diz quais levam um link. As outras só avisam.
        CheckConstraint(
            "kind::text IN ('invitation', 'verify', 'reset', 'factor_enabled', 'factor_disabled', 'codes_renewed', "
            "'recovery_used', 'password_changed', 'password_locked', 'factor_locked', 'change_email', 'email_changed', "
            "'reset_locked')",
            name="kind_known",
        ),
        CheckConstraint(
            "(kind = 'invitation') = (invitation_id IS NOT NULL) AND (kind = 'invitation') = (user_id IS NULL)",
            name="one_subject",
        ),
        CheckConstraint("email = lower(btrim(email)) AND position('@' in email) > 1", name="email_normalized"),
        CheckConstraint("octet_length(token_hash) = 32", name="token_is_hashed"),
        CheckConstraint(
            "octet_length(previous_token_hash) = 32 AND previous_token_hash <> token_hash", name="previous_is_hashed"
        ),
        CheckConstraint(
            "expires_at > created_at AND expires_at <= created_at + interval '31 days'", name="expires_soon"
        ),
        CheckConstraint("(closed_at IS NULL) = (close_reason IS NULL)", name="closed_with_reason"),
        CheckConstraint("close_reason::text IN ('used', 'replaced', 'cancelled')", name="reason_known"),
        CheckConstraint("delivery::text IN ('waiting', 'sent', 'failed')", name="delivery_known"),
        CheckConstraint("(delivery = 'waiting') = (delivered_at IS NULL)", name="delivery_with_time"),
        UniqueConstraint("token_hash"),
        UniqueConstraint("previous_token_hash"),
        Index(
            "uq_outgoing_emails_open_user_id",
            "kind",
            "user_id",
            unique=True,
            postgresql_where=text("closed_at IS NULL"),
        ),
        Index(
            "uq_outgoing_emails_open_invitation_id",
            "kind",
            "invitation_id",
            unique=True,
            postgresql_where=text("closed_at IS NULL"),
        ),
        Index(None, "email", "created_at"),
    )

    id: Mapped[uuid.UUID] = _new_id()
    kind: Mapped[str] = mapped_column(String(16))
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    invitation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("invitations.id", ondelete="RESTRICT"), index=True
    )
    # O destino no dia do pedido. Se a pessoa trocar de endereço, a mensagem antiga não vale para o novo.
    email: Mapped[str] = mapped_column(String(254))
    token_hash: Mapped[bytes | None] = mapped_column(LargeBinary)
    previous_token_hash: Mapped[bytes | None] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(server_default=text("clock_timestamp()"))
    expires_at: Mapped[datetime]
    closed_at: Mapped[datetime | None]
    close_reason: Mapped[str | None] = mapped_column(String(16))
    # Aceita pelo servidor de e-mail, e não lida nem recebida.
    delivery: Mapped[str] = mapped_column(String(16), server_default=text("'waiting'"))
    delivered_at: Mapped[datetime | None]


class PasswordAttempt(Base):
    """Senhas erradas por e-mail, exista ou não a conta. Só as funções das migrações a usam."""

    __tablename__ = "password_attempts"
    __table_args__ = (
        CheckConstraint(
            "purpose::text IN ('invitation', 'sign_in', 'reauthentication', 'second_factor')", name="purpose_known"
        ),
    )

    # Separado por uso: errar em um convite não atrasa o login.
    purpose: Mapped[str] = mapped_column(String(16), primary_key=True)
    email_hash: Mapped[bytes] = mapped_column(LargeBinary, primary_key=True)
    # No convite, tentativas começadas. No login e na confirmação, só as recusas comprovadas.
    failures: Mapped[int]
    # Conferências em andamento, no login e na confirmação. Cada uma vence sozinha em 30 segundos.
    reserved_at: Mapped[list[datetime]] = mapped_column(
        ARRAY(DateTime(timezone=True)), server_default=text("'{}'::timestamptz[]")
    )
    last_attempt_at: Mapped[datetime]
    blocked_until: Mapped[datetime | None]


class OriginAttempt(Base):
    """Contas recusadas a partir de uma mesma origem, para o limite opcional. Só as funções da 0016 a usam."""

    __tablename__ = "origin_attempts"
    __table_args__ = (
        CheckConstraint("octet_length(origin_hash) = 32", name="origin_is_hashed"),
        CheckConstraint("octet_length(subject_hash) = 32", name="subject_is_hashed"),
    )

    origin_hash: Mapped[bytes] = mapped_column(LargeBinary, primary_key=True)
    subject_hash: Mapped[bytes] = mapped_column(LargeBinary, primary_key=True)
    last_at: Mapped[datetime] = mapped_column(index=True)
    refused: Mapped[bool]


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


class Session(Base):
    """Uma sessão, desde a senha certa. Só fatos: a etapa é calculada por `session_step`, na 0012.

    A API não tem permissão nesta tabela, só nas funções das migrações 0010 a 0013. Os dados ficam fora do backup.
    """

    __tablename__ = "sessions"
    __table_args__ = (
        CheckConstraint("octet_length(token_hash) = 32", name="token_is_hashed"),
        CheckConstraint(
            "expires_at > created_at AND expires_at <= created_at + interval '12 hours'", name="expires_soon"
        ),
        CheckConstraint(
            "last_activity_at >= created_at AND last_activity_at <= expires_at", name="activity_within_lifetime"
        ),
        CheckConstraint("password_confirmed_at >= created_at", name="confirmed_after_opening"),
        # Toda sessão nova pede o fator de novo. Por isso, comparar `access_since` com a hora da senha já basta.
        CheckConstraint("factor_confirmed_at >= password_confirmed_at", name="factor_after_password"),
        CheckConstraint("(ended_at IS NULL) = (end_reason IS NULL)", name="ended_with_reason"),
        CheckConstraint(
            "end_reason::text IN ('signed_out', 'all_signed_out', 'access_changed', 'idle')", name="end_reason_known"
        ),
        CheckConstraint("cardinality(retired_token_hashes) <= 5", name="few_retired_tokens"),
        CheckConstraint("cardinality(retired_at) = cardinality(retired_token_hashes)", name="retired_with_time"),
        CheckConstraint("idle_minutes >= 1 AND idle_minutes <= 60", name="idle_limit_allowed"),
        CheckConstraint("btrim(label) <> '' AND btrim(label) = label", name="label_filled"),
        # Com a pessoa na chave, uma sessão não existe em uma empresa sem vínculo.
        ForeignKeyConstraint(
            ["company_id", "user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="RESTRICT",
        ),
        UniqueConstraint("token_hash"),
        Index("ix_sessions_open_by_user", "user_id", postgresql_where=text("ended_at IS NULL")),
        Index("ix_sessions_retired_tokens", "retired_token_hashes", postgresql_using="gin"),
    )

    id: Mapped[uuid.UUID] = _new_id()
    token_hash: Mapped[bytes] = mapped_column(LargeBinary)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    company_id: Mapped[uuid.UUID | None]  # vazio até a pessoa escolher
    created_at: Mapped[datetime]
    expires_at: Mapped[datetime] = mapped_column(index=True)
    # Sem índice: muda com frequência, e cada índice encareceria a gravação.
    last_activity_at: Mapped[datetime]
    # Quando a conferência da senha começou, e não quando a sessão foi gravada.
    password_confirmed_at: Mapped[datetime]
    factor_confirmed_at: Mapped[datetime | None]  # quando a pessoa apresentou o segundo fator, se o fez
    epoch: Mapped[int] = mapped_column(server_default=text("1"))  # quantas empresas já passaram; só o gatilho o muda
    ended_at: Mapped[datetime | None]
    end_reason: Mapped[str | None] = mapped_column(String(20))
    # Os códigos anteriores e a hora em que cada um foi trocado, na mesma ordem. Por dois minutos, servem
    # só para encerrar esta sessão.
    retired_token_hashes: Mapped[list[bytes]] = mapped_column(ARRAY(LargeBinary), server_default=text("'{}'::bytea[]"))
    retired_at: Mapped[list[datetime]] = mapped_column(
        ARRAY(DateTime(timezone=True)), server_default=text("'{}'::timestamptz[]")
    )
    # O limite do perfil ao entrar na empresa, para os gatilhos distinguirem uma sessão que já tinha vencido.
    idle_minutes: Mapped[int] = mapped_column(SmallInteger)
    # Como a própria pessoa chama este acesso. Não identifica um computador e nunca serve para autorizar nada.
    label: Mapped[str | None] = mapped_column(String(40))


class TotpFactor(Base):
    """O segundo fator de uma pessoa: a chave que ela guardou no aplicativo autenticador, cifrada.

    Sem `activated_at`, é um cadastro que ainda não foi confirmado, e não protege nem exige nada. A chave que
    abre `secret` fica fora do banco (app/access/factor_keys.py). Só as funções da 0015 usam esta tabela.
    """

    __tablename__ = "totp_factors"
    __table_args__ = (
        CheckConstraint("(activated_at IS NULL) = (last_counter IS NULL)", name="active_with_counter"),
        CheckConstraint("octet_length(secret) >= 100", name="secret_is_sealed"),
        CheckConstraint("key_version >= 1", name="key_version_positive"),
        CheckConstraint("consecutive_refusals >= 0", name="refusals_counted"),
        CheckConstraint("suspended_at IS NULL OR activated_at IS NOT NULL", name="only_active_suspended"),
        CheckConstraint("reset_suspended_at IS NULL OR activated_at IS NOT NULL", name="only_active_reset_suspended"),
        Index("uq_totp_factors_one_active", "user_id", unique=True, postgresql_where=text("activated_at IS NOT NULL")),
        Index("uq_totp_factors_one_pending", "user_id", unique=True, postgresql_where=text("activated_at IS NULL")),
    )

    id: Mapped[uuid.UUID] = _new_id()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    secret: Mapped[bytes] = mapped_column(LargeBinary)
    key_version: Mapped[int] = mapped_column(SmallInteger)
    created_at: Mapped[datetime] = mapped_column(server_default=text("clock_timestamp()"))
    activated_at: Mapped[datetime | None]
    last_counter: Mapped[int | None] = mapped_column(BigInteger)  # o último intervalo aceito: não vale outra vez
    consecutive_refusals: Mapped[int] = mapped_column(server_default="0")
    codes_saved_at: Mapped[datetime | None]  # a pessoa disse que guardou os códigos de emergência
    suspended_at: Mapped[datetime | None]  # não prova mais nada: só um código de emergência e um novo cadastro
    reset_suspended_at: Mapped[datetime | None]  # recusas demais pelo link: ele não vale até o fator ser provado


class RecoveryCode(Base):
    """Um dos dez códigos de emergência, de uso único. Só o hash: a pessoa os vê uma vez."""

    __tablename__ = "recovery_codes"
    __table_args__ = (CheckConstraint("octet_length(code_hash) = 32", name="code_is_hashed"),)

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), primary_key=True)
    code_hash: Mapped[bytes] = mapped_column(LargeBinary, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(server_default=text("clock_timestamp()"))
    used_at: Mapped[datetime | None]


class AccountEvent(Base):
    """O que aconteceu com a conta de uma pessoa, em qualquer empresa ou em nenhuma. Só acréscimos.

    Separada de `audit_events`, que exige uma empresa: uma delas veria a atividade da pessoa em outra.
    """

    __tablename__ = "account_events"
    __table_args__ = (
        CheckConstraint(
            f"action::text IN ({', '.join(repr(action.value) for action in AccountAction)})", name="action_known"
        ),
        CheckConstraint("outcome::text IN ('succeeded', 'denied', 'failed')", name="outcome_known"),
        Index(None, "user_id", "occurred_at"),
    )

    id: Mapped[uuid.UUID] = _new_id()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    action: Mapped[str] = mapped_column(String(40))
    outcome: Mapped[str] = mapped_column(String(16))
    session_id: Mapped[uuid.UUID | None]  # sem chave estrangeira: a sessão é apagada, e a trilha fica
    correlation_id: Mapped[uuid.UUID]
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


_CONNECTORS = f"connector::text IN ({', '.join(repr(item.value) for item in Connector)})"


class BlingConnection(Base):
    """A conexão de uma empresa com o Bling, sem nenhum segredo. A API só lê; quem muda são as funções da 0022."""

    __tablename__ = "bling_connections"
    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "connected_by"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint(_CONNECTORS, name="connector_known"),
        CheckConstraint("status::text IN ('active', 'reconnect', 'disconnected')", name="status_known"),
        CheckConstraint("generation > 0 AND version >= 0", name="counts_forward"),
        CheckConstraint("(status::text = 'active') = (ended_at IS NULL)", name="ended_has_date"),
        CheckConstraint(
            "CASE WHEN status::text = 'disconnected' THEN remote_revocation::text IN ('pending', 'done') "
            "ELSE remote_revocation IS NULL END",
            name="revocation_known",
        ),
        CheckConstraint(
            "(renewal_id IS NULL) = (renewal_until IS NULL) AND (renewal_id IS NULL OR status::text = 'active')",
            name="renewal_whole",
        ),
    )

    company_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("companies.id", ondelete="RESTRICT"), primary_key=True)
    connector: Mapped[str] = mapped_column(String(20), primary_key=True)
    id: Mapped[uuid.UUID] = mapped_column(
        server_default=text("uuidv7()"), unique=True
    )  # para a trilha, que não guarda o nome do conector
    status: Mapped[str] = mapped_column(String(20))
    generation: Mapped[int]
    version: Mapped[int] = mapped_column(server_default="0")
    account_id: Mapped[str | None] = mapped_column(String(200))  # só se o próprio conector a informar
    scopes: Mapped[list[str]] = mapped_column(ARRAY(Text))
    token_endpoint: Mapped[str] = mapped_column(String(500))
    revocation_endpoint: Mapped[str | None] = mapped_column(String(500))
    resource: Mapped[str] = mapped_column(String(500))
    expires_at: Mapped[datetime | None]
    connected_by: Mapped[uuid.UUID]
    connected_at: Mapped[datetime]
    renewed_at: Mapped[datetime | None]
    ended_at: Mapped[datetime | None]
    remote_revocation: Mapped[str | None] = mapped_column(String(10))
    # A renovação que a desconexão interrompeu: o código que ela recebeu ainda precisa ser desligado no Bling.
    interrupted_renewal: Mapped[uuid.UUID | None]
    # Quem está renovando, e até quando os outros esperam por ele.
    renewal_id: Mapped[uuid.UUID | None] = mapped_column(unique=True)
    renewal_until: Mapped[datetime | None]


class BlingHealth(Base):
    """Como anda a comunicação: horários, motivos e o resumo do contrato. Nada do que foi consultado."""

    __tablename__ = "bling_health"
    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "connector"],
            ["bling_connections.company_id", "bling_connections.connector"],
            ondelete="CASCADE",
        ),
        CheckConstraint("octet_length(fingerprint) = 32", name="fingerprint_is_hash"),
        CheckConstraint("duration_ms >= 0 AND attempts >= 0", name="counts_forward"),
    )

    company_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    connector: Mapped[str] = mapped_column(String(20), primary_key=True)
    generation: Mapped[int]  # as linhas de uma conexão anterior não dizem nada da atual
    answered_at: Mapped[datetime | None]
    duration_ms: Mapped[int | None]
    attempts: Mapped[int | None] = mapped_column(SmallInteger)
    failure: Mapped[str | None] = mapped_column(String(40))
    failed_at: Mapped[datetime | None]
    limited_at: Mapped[datetime | None]
    fingerprint: Mapped[bytes | None]
    tools: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    broken: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    checked_at: Mapped[datetime | None]
    changed_at: Mapped[datetime | None]


class BlingTurn(Base):
    """De quando é a próxima vez de cada fila. Sem acesso para ninguém: só as funções da 0024 e da 0025."""

    __tablename__ = "bling_turns"
    __table_args__ = (CheckConstraint("lane::text IN ('common', 'urgent')", name="lane_known"),)

    queue: Mapped[str] = mapped_column(String(80), primary_key=True)
    lane: Mapped[str] = mapped_column(String(10), primary_key=True)
    next_at: Mapped[datetime]
    held_until: Mapped[datetime | None]  # a pausa que o Bling pediu, que vale também para quem já tinha a vez


class BlingCredential(Base):
    """Os segredos de uma conexão, cifrados pela aplicação (app/integrations/secrets.py). Ficam fora do backup."""

    __tablename__ = "bling_credentials"
    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "connector"],
            ["bling_connections.company_id", "bling_connections.connector"],
            ondelete="CASCADE",
        ),
    )

    company_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    connector: Mapped[str] = mapped_column(String(20), primary_key=True)
    key_version: Mapped[int] = mapped_column(SmallInteger)
    access: Mapped[bytes]
    refresh: Mapped[bytes | None]
    client: Mapped[bytes]


class BlingAttempt(Base):
    """A última tentativa de conectar. A API só a alcança pelas funções da 0022. Fica fora do backup."""

    __tablename__ = "bling_attempts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="CASCADE",
        ),
        CheckConstraint(_CONNECTORS, name="connector_known"),
        CheckConstraint(
            f"failure::text IN ({', '.join(repr(code.value) for code in FailureCode)})", name="failure_known"
        ),
        CheckConstraint("octet_length(state_hash) = 32", name="state_is_hashed"),
        CheckConstraint(
            "ended_at IS NULL OR num_nonnulls(state_hash, key_version, url, answer) = 0", name="ended_keeps_nothing"
        ),
    )

    company_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    connector: Mapped[str] = mapped_column(String(20), primary_key=True)
    id: Mapped[uuid.UUID] = mapped_column(unique=True)
    user_id: Mapped[uuid.UUID]
    session_id: Mapped[uuid.UUID]  # sem chave estrangeira: as sessões são temporárias
    session_epoch: Mapped[int]  # voltar à empresa não devolve a tentativa
    base_generation: Mapped[int]
    started_at: Mapped[datetime]
    seen_at: Mapped[datetime]  # o último sinal do processo que a conduz
    expires_at: Mapped[datetime]
    answered_at: Mapped[datetime | None]
    ended_at: Mapped[datetime | None]
    failure: Mapped[str | None] = mapped_column(String(40))
    state_hash: Mapped[bytes | None] = mapped_column(unique=True)
    key_version: Mapped[int | None] = mapped_column(SmallInteger)
    url: Mapped[bytes | None]
    answer: Mapped[bytes | None]


def _reasons(*names: str) -> CheckConstraint:
    return CheckConstraint(f"end_reason::text IN ({', '.join(map(repr, names))})", name="end_reason_known")


def _member(column: str, name: str | None = None) -> ForeignKeyConstraint:
    parent = ["company_memberships.company_id", "company_memberships.user_id"]
    return ForeignKeyConstraint(["company_id", column], parent, name=name, ondelete="RESTRICT")


def _link_rules() -> tuple[ForeignKeyConstraint | CheckConstraint, ...]:
    return (
        ForeignKeyConstraint(
            ["company_id", "connector"],
            ["bling_connections.company_id", "bling_connections.connector"],
            ondelete="RESTRICT",
        ),
        CheckConstraint(_CONNECTORS, name="connector_known"),
        CheckConstraint("external_id ~ '^[!-~]+$'", name="external_plain"),
        CheckConstraint("(ended_at IS NULL) = (end_reason IS NULL)", name="ended_with_reason"),
    )


class _BlingLink:
    """Um código do Bling, opaco, e a conexão em que alguém o confirmou. A API só lê; as funções da 0023 gravam."""

    company_id: Mapped[uuid.UUID]
    connector: Mapped[str] = mapped_column(String(20))
    external_id: Mapped[str] = mapped_column(String(64))
    generation: Mapped[int]
    account_id: Mapped[str | None] = mapped_column(String(200))
    confirmed_by: Mapped[uuid.UUID]
    confirmed_at: Mapped[datetime]
    ended_at: Mapped[datetime | None]
    end_reason: Mapped[str | None] = mapped_column(String(20))


def _place_rules(table: str) -> tuple[ForeignKeyConstraint | CheckConstraint | Index, ...]:
    return (
        *_link_rules(),
        _member("confirmed_by", f"fk_{table}_confirmed_by"),
        ForeignKeyConstraint(["company_id", "unit_id"], ["units.company_id", "units.id"], ondelete="RESTRICT"),
        _reasons("removed", "unit_closed"),
        Index(
            f"uq_{table}_open",
            "company_id",
            "connector",
            "external_id",
            unique=True,
            postgresql_where=text("ended_at IS NULL"),
        ),
    )


class BlingStoreLink(_BlingLink, Base):
    """Qual loja do Bling é qual unidade. Uma loja pertence a uma unidade só; a unidade pode reunir várias."""

    __tablename__ = "bling_store_links"
    __table_args__ = _place_rules("bling_store_links")

    id: Mapped[uuid.UUID] = _new_id()
    unit_id: Mapped[uuid.UUID]


class BlingDepositLink(_BlingLink, Base):
    """Qual depósito do Bling guarda o estoque de qual unidade. Um depósito nunca conta em duas."""

    __tablename__ = "bling_deposit_links"
    __table_args__ = _place_rules("bling_deposit_links")

    id: Mapped[uuid.UUID] = _new_id()
    unit_id: Mapped[uuid.UUID]


class BlingPersonLink(_BlingLink, Base):
    """Qual vendedor ou operador do Bling é qual pessoa. Uma pessoa pode ter mais de um código."""

    __tablename__ = "bling_person_links"
    __table_args__ = (
        *_link_rules(),
        _member("confirmed_by", "fk_bling_person_links_confirmed_by"),
        _member("user_id"),
        CheckConstraint("kind::text IN ('seller', 'operator')", name="kind_known"),
        _reasons("removed", "access_ended"),
        Index(
            "uq_bling_person_links_open",
            "company_id",
            "connector",
            "kind",
            "external_id",
            unique=True,
            postgresql_where=text("ended_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = _new_id()
    kind: Mapped[str] = mapped_column(String(20))
    user_id: Mapped[uuid.UUID]


class Computer(Base):
    """Onde uma pessoa atua, autorizado por quem administra, em uma unidade. Fica fora do backup."""

    __tablename__ = "computers"
    __table_args__ = (
        ForeignKeyConstraint(["company_id", "unit_id"], ["units.company_id", "units.id"], ondelete="RESTRICT"),
        _member("user_id"),
        _member("approved_by", "fk_computers_approved_by"),
        CheckConstraint("octet_length(token_hash) = 32", name="token_is_hashed"),
        CheckConstraint("btrim(label) <> '' AND btrim(label) = label", name="label_filled"),
        CheckConstraint("check_code ~ '^[0-9]{6}$'", name="check_code_digits"),
        CheckConstraint("num_nonnulls(unit_id, approved_by, approved_at) IN (0, 3)", name="approved_whole"),
        CheckConstraint("(ended_at IS NULL) = (end_reason IS NULL)", name="ended_with_reason"),
        _reasons("removed", "replaced", "access_ended", "unit_closed"),
        Index(
            "uq_computers_pending",
            "company_id",
            "user_id",
            unique=True,
            postgresql_where=text("approved_at IS NULL AND ended_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = _new_id()
    company_id: Mapped[uuid.UUID]
    user_id: Mapped[uuid.UUID]
    unit_id: Mapped[uuid.UUID | None]
    token_hash: Mapped[bytes] = mapped_column(unique=True)  # a API não lê, nem a sessão
    label: Mapped[str] = mapped_column(String(40))
    check_code: Mapped[str] = mapped_column(String(6))
    requested_at: Mapped[datetime]
    approved_by: Mapped[uuid.UUID | None]
    approved_at: Mapped[datetime | None]
    expires_at: Mapped[datetime]
    session_id: Mapped[uuid.UUID]  # a última em que se apresentou; sem chave estrangeira, que é temporária
    seen_at: Mapped[datetime]
    ended_at: Mapped[datetime | None]
    end_reason: Mapped[str | None] = mapped_column(String(20))


class BlingEventSource(Base):
    """Por onde chegam os avisos de uma empresa. O segredo, cifrado, só confere a assinatura."""

    __tablename__ = "bling_event_sources"
    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "connector"],
            ["bling_connections.company_id", "bling_connections.connector"],
            ondelete="RESTRICT",
        ),
        _member("created_by", "fk_bling_event_sources_created_by"),
        CheckConstraint(_CONNECTORS, name="connector_known"),
        CheckConstraint("account ~ '^[!-~]+$'", name="account_plain"),
        CheckConstraint(
            "num_nonnulls(key_version, secret) = CASE WHEN ended_at IS NULL THEN 2 ELSE 0 END",
            name="ended_keeps_no_secret",
        ),
        Index(
            "uq_bling_event_sources_open",
            "company_id",
            "connector",
            unique=True,
            postgresql_where=text("ended_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)  # vem de quem cadastra: faz parte do que foi cifrado
    company_id: Mapped[uuid.UUID]
    connector: Mapped[str] = mapped_column(String(20))
    account: Mapped[str] = mapped_column(String(100))  # o companyId dos avisos
    generation: Mapped[int]
    account_id: Mapped[str | None] = mapped_column(String(200))
    key_version: Mapped[int | None] = mapped_column(SmallInteger)
    secret: Mapped[bytes | None]
    created_by: Mapped[uuid.UUID]
    created_at: Mapped[datetime]
    ended_at: Mapped[datetime | None]


class BlingEvent(Base):
    """Um aviso de venda aceito, sem nada de quem comprou. Os códigos valem na geração em que ele chegou."""

    __tablename__ = "bling_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "connector"],
            ["bling_connections.company_id", "bling_connections.connector"],
            ondelete="RESTRICT",
        ),
        # O identificador é da conta que enviou o aviso: outra conexão pode trazer o mesmo.
        UniqueConstraint("company_id", "connector", "generation", "event_id", name="uq_bling_events_once"),
        CheckConstraint("kind::text IN ('created', 'updated', 'deleted')", name="kind_known"),
        CheckConstraint("state::text IN ('pending', 'done', 'ignored', 'failed')", name="state_known"),
        CheckConstraint(
            "num_nonnulls(outcome, finished_at) = CASE state WHEN 'pending' THEN 0 ELSE 2 END", name="finished_whole"
        ),
        Index("ix_bling_events_received", "company_id", "received_at"),
        Index(
            "ix_bling_events_waiting",
            "company_id",
            "received_at",
            postgresql_where=text("state::text = 'pending'"),
        ),
        Index("ix_bling_events_order", "company_id", "connector", "order_ref", "occurred_at"),
        Index(
            "ix_bling_events_pending",
            "company_id",
            "connector",
            "order_ref",
            postgresql_where=text("state = 'pending'"),
        ),
    )

    id: Mapped[uuid.UUID] = _new_id()
    company_id: Mapped[uuid.UUID]
    connector: Mapped[str] = mapped_column(String(20))
    generation: Mapped[int]
    event_id: Mapped[str] = mapped_column(String(100))
    kind: Mapped[str] = mapped_column(String(20))
    order_ref: Mapped[str] = mapped_column(String(64))
    store_ref: Mapped[str | None] = mapped_column(String(64))  # "0": o Bling declarou que não há
    seller_ref: Mapped[str | None] = mapped_column(String(64))
    status_ref: Mapped[str | None] = mapped_column(String(64))
    total: Mapped[Decimal | None] = mapped_column(Numeric(20, 6))
    occurred_at: Mapped[datetime]  # segundo o Bling
    received_at: Mapped[datetime]
    state: Mapped[str] = mapped_column(String(20), server_default=text("'pending'"))
    outcome: Mapped[str | None] = mapped_column(String(40))
    attempts: Mapped[int] = mapped_column(server_default=text("0"))
    finished_at: Mapped[datetime | None]


class OfferRule(Base):
    """Uma regra "quem leva X pode precisar de Y". O conteúdo fica nas versões; aqui, o que vale para todas."""

    __tablename__ = "offer_rules"
    __table_args__ = (_member("created_by", "fk_offer_rules_created_by"), UniqueConstraint("company_id", "id"))

    id: Mapped[uuid.UUID] = _new_id()
    company_id: Mapped[uuid.UUID]
    revision: Mapped[int] = mapped_column(server_default=text("1"))  # muda a cada gravação
    paused_at: Mapped[datetime | None]
    steady_since: Mapped[datetime | None]  # a última pausa ou retomada: o que foi sugerido antes dela não vale
    archived_at: Mapped[datetime | None]
    created_by: Mapped[uuid.UUID]
    created_at: Mapped[datetime]


class OfferRuleVersion(Base):
    """Rascunho, em vigor ou antiga: as datas dizem qual. Depois de publicada, só o fim dela é escrito."""

    __tablename__ = "offer_rule_versions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "rule_id"],
            ["offer_rules.company_id", "offer_rules.id"],
            name="fk_offer_rule_versions_offer_rules",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["company_id", "connector"],
            ["bling_connections.company_id", "bling_connections.connector"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(["company_id", "unit_id"], ["units.company_id", "units.id"], ondelete="RESTRICT"),
        _member("created_by", "fk_offer_rule_versions_created_by"),
        _member("published_by", "fk_offer_rule_versions_published_by"),
        UniqueConstraint("company_id", "id"),
        UniqueConstraint("company_id", "rule_id", "number"),
        CheckConstraint("trigger_product <> offer_product", name="different_products"),
        CheckConstraint("compatibility::text IN ('unknown', 'confirmed', 'incompatible')", name="compatibility_known"),
        CheckConstraint("(published_at IS NULL) = (published_by IS NULL)", name="published_whole"),
        CheckConstraint(
            "published_at IS NULL OR (compatibility::text = 'confirmed' AND btrim(coalesce(evidence, '')) <> '')",
            name="published_with_evidence",
        ),
        CheckConstraint("ended_at IS NULL OR published_at IS NOT NULL", name="ended_after_published"),
        CheckConstraint("ends_at > starts_at", name="period_in_order"),
        CheckConstraint("btrim(title) <> ''", name="title_filled"),
        CheckConstraint("min_stock > 0", name="stock_positive"),
        CheckConstraint("priority BETWEEN 1 AND 100", name="priority_bounded"),
        Index(
            "uq_offer_rule_versions_draft",
            "company_id",
            "rule_id",
            unique=True,
            postgresql_where=text("published_at IS NULL"),
        ),
        Index(
            "uq_offer_rule_versions_current",
            "company_id",
            "rule_id",
            unique=True,
            postgresql_where=text("published_at IS NOT NULL AND ended_at IS NULL"),
        ),
        Index(
            "uq_offer_rule_versions_pair",
            "company_id",
            "connector",
            "generation",
            "trigger_product",
            "offer_product",
            text("COALESCE(unit_id, '00000000-0000-0000-0000-000000000000'::uuid)"),
            unique=True,
            postgresql_where=text("published_at IS NOT NULL AND ended_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = _new_id()
    company_id: Mapped[uuid.UUID]
    rule_id: Mapped[uuid.UUID]
    number: Mapped[int]
    connector: Mapped[str] = mapped_column(String(20))
    generation: Mapped[int]
    account_id: Mapped[str | None] = mapped_column(String(200))
    title: Mapped[str] = mapped_column(String(80))
    trigger_product: Mapped[str] = mapped_column(String(64))  # X
    trigger_code: Mapped[str | None] = mapped_column(String(64))
    trigger_name: Mapped[str] = mapped_column(String(200))
    offer_product: Mapped[str] = mapped_column(String(64))  # Y
    offer_code: Mapped[str | None] = mapped_column(String(64))
    offer_name: Mapped[str] = mapped_column(String(200))
    unit_id: Mapped[uuid.UUID | None]
    compatibility: Mapped[str] = mapped_column(String(20))
    evidence: Mapped[str | None] = mapped_column(String(500))
    note: Mapped[str | None] = mapped_column(String(500))
    min_stock: Mapped[Decimal] = mapped_column(Numeric(14, 4))
    priority: Mapped[int]
    starts_at: Mapped[datetime | None]
    ends_at: Mapped[datetime | None]
    created_by: Mapped[uuid.UUID]
    created_at: Mapped[datetime]
    published_by: Mapped[uuid.UUID | None]
    published_at: Mapped[datetime | None]
    ended_at: Mapped[datetime | None]


class OfferSettings(Base):
    """Se a empresa avalia as vendas. Sem uma linha, não."""

    __tablename__ = "offer_settings"
    __table_args__ = (CheckConstraint("mode::text IN ('off', 'shadow', 'live')", name="mode_known"),)

    company_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("companies.id", ondelete="RESTRICT"), primary_key=True)
    mode: Mapped[str] = mapped_column(String(20), server_default=text("'off'"))
    since: Mapped[datetime]  # nada de antes disto é avaliado


def _of_sale(table: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["company_id", "sale_id"],
        ["pos_orders.company_id", "pos_orders.id"],
        name=f"fk_{table}_pos_orders",
        ondelete="CASCADE",
    )


class OfferDecision(Base):
    """O que foi decidido sobre uma leitura da venda, e por quê. Sem `outcome`, ainda espera."""

    __tablename__ = "offer_decisions"
    __table_args__ = (
        _of_sale("offer_decisions"),
        UniqueConstraint("company_id", "id"),
        UniqueConstraint("company_id", "sale_id", "claim", name="uq_offer_decisions_claim"),
        CheckConstraint("outcome::text ~ '^[a-z_]{3,40}$'", name="outcome_is_a_code"),
        CheckConstraint("(outcome IS NULL) = (finished_at IS NULL)", name="finished_whole"),
        Index("ix_offer_decisions_created", "company_id", "created_at"),
        Index("ix_offer_decisions_waiting", "created_at", postgresql_where=text("outcome IS NULL")),
    )

    id: Mapped[uuid.UUID] = _new_id()
    company_id: Mapped[uuid.UUID]
    sale_id: Mapped[uuid.UUID]
    claim: Mapped[int]  # a leitura da venda que a causou
    revision: Mapped[int]
    event_at: Mapped[datetime]
    received_at: Mapped[datetime | None]
    created_at: Mapped[datetime]
    mode_since: Mapped[datetime | None]  # quando começou o modo em que ela nasceu
    claimed_at: Mapped[datetime | None]
    attempts: Mapped[int] = mapped_column(server_default=text("0"))
    finished_at: Mapped[datetime | None]
    outcome: Mapped[str | None] = mapped_column(String(40))
    refusals: Mapped[dict[str, Any] | None]  # quantas regras cada motivo recusou
    stock_calls: Mapped[int] = mapped_column(server_default=text("0"))
    stock_at: Mapped[datetime | None]  # quando o Bling informou o estoque usado


class Offer(Base):
    """Uma sugestão. No máximo uma por venda, para sempre, inclusive as que ninguém recebeu."""

    __tablename__ = "offers"
    __table_args__ = (
        _of_sale("offers"),
        ForeignKeyConstraint(
            ["company_id", "decision_id"],
            ["offer_decisions.company_id", "offer_decisions.id"],
            name="fk_offers_offer_decisions",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["company_id", "version_id"],
            ["offer_rule_versions.company_id", "offer_rule_versions.id"],
            name="fk_offers_offer_rule_versions",
            ondelete="RESTRICT",
        ),
        CheckConstraint("(withdrawn_at IS NULL) = (withdrawal IS NULL)", name="withdrawn_whole"),
        CheckConstraint("added_when::text IN ('after', 'before', 'unclear')", name="added_when_known"),
        CheckConstraint("(added_at IS NULL) = (added_when IS NULL)", name="added_whole"),
        _member("user_id", "fk_offers_user_id"),
        ForeignKeyConstraint(["company_id", "unit_id"], ["units.company_id", "units.id"], ondelete="RESTRICT"),
        UniqueConstraint("company_id", "id"),
        UniqueConstraint("company_id", "sale_id", name="uq_offers_sale"),
        CheckConstraint("mode::text IN ('shadow', 'live')", name="mode_known"),
        Index("ix_offers_person", "company_id", "user_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = _new_id()
    company_id: Mapped[uuid.UUID]
    sale_id: Mapped[uuid.UUID]
    decision_id: Mapped[uuid.UUID]
    version_id: Mapped[uuid.UUID]
    user_id: Mapped[uuid.UUID]
    unit_id: Mapped[uuid.UUID]
    computer_id: Mapped[uuid.UUID]  # sem chave: os computadores não voltam de uma cópia de segurança
    mode: Mapped[str] = mapped_column(String(20))
    sale_revision: Mapped[int]
    seller_ref: Mapped[str | None] = mapped_column(String(64))  # de quem era a venda ao sugerir
    store_ref: Mapped[str | None] = mapped_column(String(64))  # e de que loja
    available: Mapped[Decimal] = mapped_column(Numeric(20, 4))
    deposits: Mapped[list[str] | None] = mapped_column(ARRAY(Text))  # de onde veio a prova do estoque
    rules_number: Mapped[int | None]  # as regras da empresa que disseram que a venda estava aberta
    created_at: Mapped[datetime]
    expires_at: Mapped[datetime]
    delivered_at: Mapped[datetime | None]  # chegou à página da pessoa
    seen_at: Mapped[datetime | None]  # esteve à vista
    withdrawn_at: Mapped[datetime | None]
    withdrawal: Mapped[str | None] = mapped_column(String(40))  # o motivo; não tem volta
    added_at: Mapped[datetime | None]  # a primeira leitura com Y na venda
    added_when: Mapped[str | None] = mapped_column(String(20))  # depois ou antes de a pessoa ver, pelos avisos do Bling


class OfferAnswer(Base):
    """O que a pessoa disse que fez. Uma linha nunca muda; só as funções da migração 0036 leem e gravam."""

    __tablename__ = "offer_answers"
    __table_args__ = (
        CheckConstraint("kind::text IN ('offered', 'dismissed', 'incompatible')", name="kind_known"),
        ForeignKeyConstraint(
            ["company_id", "offer_id"],
            ["offers.company_id", "offers.id"],
            name="fk_offer_answers_offers",
            ondelete="CASCADE",
        ),
        UniqueConstraint("offer_id", "kind", name="uq_offer_answers_once"),
    )

    id: Mapped[uuid.UUID] = _new_id()
    company_id: Mapped[uuid.UUID]
    offer_id: Mapped[uuid.UUID]
    kind: Mapped[str] = mapped_column(String(20))
    sale_revision: Mapped[int]
    created_at: Mapped[datetime]


class OfferPreference(Base):
    """Quem pediu para não receber sugestões. Só as funções da migração 0035 leem e gravam, como nas duas abaixo."""

    __tablename__ = "offer_preferences"
    __table_args__ = (_member("user_id", "fk_offer_preferences_user_id"),)

    company_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    paused_at: Mapped[datetime | None]


class PushSubscription(Base):
    """Um navegador em que alguém ligou os avisos. O endereço é cifrado pela aplicação e apagado ao encerrar."""

    __tablename__ = "push_subscriptions"
    __table_args__ = (
        _member("user_id", "fk_push_subscriptions_user_id"),
        ForeignKeyConstraint(
            ["computer_id"], ["computers.id"], name="fk_push_subscriptions_computers", ondelete="CASCADE"
        ),
        CheckConstraint("octet_length(endpoint_hash) = 32", name="endpoint_is_hashed"),
        CheckConstraint(
            "(ended_at IS NULL) = (end_reason IS NULL) AND (ended_at IS NULL) = (sealed IS NOT NULL)",
            name="ended_whole",
        ),
        _reasons("left", "replaced", "computer_ended", "gone", "unreadable"),
        *(
            Index(f"uq_push_subscriptions_{name}", name, unique=True, postgresql_where=text("ended_at IS NULL"))
            for name in ("endpoint_hash", "computer_id")
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    company_id: Mapped[uuid.UUID]
    user_id: Mapped[uuid.UUID]
    computer_id: Mapped[uuid.UUID]
    endpoint_hash: Mapped[bytes]
    key_version: Mapped[int] = mapped_column(SmallInteger)
    sealed: Mapped[bytes | None]
    created_at: Mapped[datetime]
    ended_at: Mapped[datetime | None]
    end_reason: Mapped[str | None] = mapped_column(String(20))


class OfferPush(Base):
    """Um aviso ao navegador. Aceito pelo serviço, recebido pelo navegador e visto pela pessoa são coisas diferentes."""

    __tablename__ = "offer_pushes"
    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "offer_id"],
            ["offers.company_id", "offers.id"],
            name="fk_offer_pushes_offers",
            ondelete="CASCADE",
        ),
        UniqueConstraint("offer_id", "subscription_id", name="uq_offer_pushes_once"),
        CheckConstraint(
            "state::text IN ('created', 'sending', 'accepted', 'received', 'failed', 'expired', 'withdrawn', "
            "'unsubscribed', 'skipped')",
            name="state_known",
        ),
        CheckConstraint("failure::text ~ '^[a-z_]{3,40}$'", name="failure_is_a_code"),
        Index("ix_offer_pushes_waiting", "created_at", postgresql_where=text("state::text IN ('created', 'sending')")),
    )

    id: Mapped[uuid.UUID] = _new_id()
    company_id: Mapped[uuid.UUID]
    offer_id: Mapped[uuid.UUID]
    subscription_id: Mapped[uuid.UUID]  # sem chave: as inscrições não voltam de uma cópia de segurança
    state: Mapped[str] = mapped_column(String(20), server_default=text("'created'"))
    attempts: Mapped[int] = mapped_column(server_default=text("0"))
    created_at: Mapped[datetime]
    claimed_at: Mapped[datetime | None]
    sent_at: Mapped[datetime | None]  # a primeira tentativa
    accepted_at: Mapped[datetime | None]
    received_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    failure: Mapped[str | None] = mapped_column(String(40))


class PosCompany(Base):
    """O contador de mudanças das vendas de uma empresa: a página pede só o que mudou depois do número que ela tem."""

    __tablename__ = "pos_companies"
    __table_args__ = (CheckConstraint("inactive_minutes BETWEEN 5 AND 480", name="inactivity_bounded"),)

    company_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("companies.id", ondelete="RESTRICT"), primary_key=True)
    version: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    listed_at: Mapped[datetime | None]
    inactive_minutes: Mapped[int] = mapped_column(server_default=text("20"))
    # A procura pelas vendas do dia, que nenhum aviso contou: em que página está e quando foi a última completa.
    listing_generation: Mapped[int | None]
    listing_claim: Mapped[int] = mapped_column(server_default=text("0"))
    listing_page: Mapped[int] = mapped_column(server_default=text("1"))
    listing_start: Mapped[date | None]
    listing_begun_at: Mapped[datetime | None]
    covered_at: Mapped[datetime | None]
    covered_whole: Mapped[bool | None]  # falso: parou antes da última página


class PosCoveredSpan(Base):
    """Um intervalo em que nenhuma venda pode ter passado sem ser vista. O que não está em nenhum não se sabe.

    Só as funções da 0058 a leem e escrevem. Entre dois há um buraco: uma falha maior do que a procura alcança.
    """

    __tablename__ = "pos_covered_spans"
    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "connector"],
            ["bling_connections.company_id", "bling_connections.connector"],
            ondelete="RESTRICT",
        ),
        CheckConstraint("ended_at > began_at", name="forward"),
    )

    company_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    connector: Mapped[str] = mapped_column(String(20), primary_key=True)
    generation: Mapped[int] = mapped_column(primary_key=True)
    began_at: Mapped[datetime] = mapped_column(primary_key=True)
    ended_at: Mapped[datetime]


class PosOrder(Base):
    """Uma venda acompanhada: o que o Bling respondeu por último, e a dúvida que houver sobre isso.

    `stage` é a leitura do Teseu, pelas regras da empresa. `status_ref` é o que está no Bling.
    """

    __tablename__ = "pos_orders"
    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "connector"],
            ["bling_connections.company_id", "bling_connections.connector"],
            ondelete="RESTRICT",
        ),
        UniqueConstraint("company_id", "connector", "generation", "order_ref", name="uq_pos_orders_order"),
        UniqueConstraint("company_id", "id"),
        CheckConstraint("stage::text IN ('open', 'finished', 'cancelled', 'deleted', 'unknown')", name="stage_known"),
        CheckConstraint("(deleted_at IS NOT NULL) = (stage::text = 'deleted')", name="deleted_stays"),
        Index("ix_pos_orders_version", "company_id", "version"),
        Index("ix_pos_orders_observed", "company_id", "observed_at", postgresql_where=text("observed_at IS NOT NULL")),
        Index("ix_pos_orders_moved", "company_id", text("GREATEST(last_event_at, changed_at, created_at)")),
        Index("ix_pos_orders_due", "due_at", postgresql_where=text("due_at IS NOT NULL")),
    )

    id: Mapped[uuid.UUID] = _new_id()
    company_id: Mapped[uuid.UUID]
    connector: Mapped[str] = mapped_column(String(20))
    generation: Mapped[int]
    order_ref: Mapped[str] = mapped_column(String(64))
    number: Mapped[str | None] = mapped_column(String(64))
    store_ref: Mapped[str | None] = mapped_column(String(64))
    seller_ref: Mapped[str | None] = mapped_column(String(64))
    status_ref: Mapped[str | None] = mapped_column(String(64))
    status_name: Mapped[str | None] = mapped_column(String(80))
    stage: Mapped[str] = mapped_column(String(20), server_default=text("'unknown'"))
    doubt: Mapped[str | None] = mapped_column(String(40), server_default=text("'not_read'"))
    total: Mapped[Decimal | None] = mapped_column(Numeric(20, 6))
    items: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default=text("'[]'"))
    rules_number: Mapped[int | None]  # com qual versão das regras a etapa foi decidida
    revision: Mapped[int] = mapped_column(server_default=text("0"))  # quantas vezes o conteúdo mudou
    version: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))  # o número da última mudança na empresa
    claims: Mapped[int] = mapped_column(server_default=text("0"))  # leituras começadas
    applied: Mapped[int] = mapped_column(server_default=text("0"))  # a mais nova que foi gravada
    failures: Mapped[int] = mapped_column(server_default=text("0"))
    retry_at: Mapped[datetime | None]  # até quando vai a espera da última falha: outra antes disso não conta
    created_at: Mapped[datetime]
    first_event_at: Mapped[datetime | None]
    last_event_at: Mapped[datetime | None]
    waiting_since: Mapped[datetime | None]  # o aviso mais antigo ainda sem resposta do Bling
    observed_at: Mapped[datetime | None]
    changed_at: Mapped[datetime | None]
    due_at: Mapped[datetime | None]
    requested_at: Mapped[datetime | None]
    deleted_at: Mapped[datetime | None]


class BusinessRules(Base):
    """Uma versão das regras de negócio. Rascunho, em vigor ou antiga: as datas dizem qual."""

    __tablename__ = "business_rules"
    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "restored_from"],
            ["business_rules.company_id", "business_rules.id"],
            name="fk_business_rules_restored_from",
            ondelete="RESTRICT",
        ),
        _member("edited_by", "fk_business_rules_edited_by"),
        _member("published_by", "fk_business_rules_published_by"),
        UniqueConstraint("company_id", "id"),
        UniqueConstraint("company_id", "number"),
        CheckConstraint("num_nonnulls(number, published_by, published_at) IN (0, 3)", name="published_whole"),
        CheckConstraint("number > 0", name="number_positive"),
        CheckConstraint("ended_at >= published_at", name="ended_after"),
        CheckConstraint("ended_at IS NULL OR published_at IS NOT NULL", name="only_published_ends"),
        CheckConstraint(
            "jsonb_typeof(content) = 'object' AND octet_length(content::text) <= 20000", name="content_bounded"
        ),
        Index("uq_business_rules_draft", "company_id", unique=True, postgresql_where=text("published_at IS NULL")),
        Index(
            "uq_business_rules_active",
            "company_id",
            unique=True,
            postgresql_where=text("published_at IS NOT NULL AND ended_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = _new_id()
    company_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("companies.id", ondelete="RESTRICT"))
    number: Mapped[int | None]
    content: Mapped[dict[str, Any]]
    restored_from: Mapped[uuid.UUID | None]
    edited_by: Mapped[uuid.UUID]
    updated_at: Mapped[datetime]
    published_by: Mapped[uuid.UUID | None]
    published_at: Mapped[datetime | None]
    ended_at: Mapped[datetime | None]


def _owned(table: str, parent: str, column: str) -> ForeignKeyConstraint:
    """A linha de cima, sempre com a mesma pessoa e a mesma empresa."""
    return ForeignKeyConstraint(
        ["company_id", "user_id", column],
        [f"{parent}.company_id", f"{parent}.user_id", f"{parent}.id"],
        name=f"fk_{table}_{parent}",
        ondelete="CASCADE",
    )


def _member(table: str) -> ForeignKeyConstraint:
    """De quem é a linha: some com o vínculo da pessoa com a empresa."""
    return ForeignKeyConstraint(
        ["company_id", "user_id"],
        ["company_memberships.company_id", "company_memberships.user_id"],
        name=f"fk_{table}_user_id",
        ondelete="CASCADE",
    )


class Conversation(Base):
    """Uma conversa de uma pessoa, em uma empresa. O banco não a mostra a mais ninguém, em nenhum perfil."""

    __tablename__ = "conversations"
    __table_args__ = (
        _member("conversations"),
        CheckConstraint("btrim(title) <> ''", name="title_filled"),
        CheckConstraint("pinned_at IS NULL OR archived_at IS NULL", name="pinned_or_archived"),
        UniqueConstraint("company_id", "user_id", "id", name="uq_conversations_owner"),
        UniqueConstraint("company_id", "user_id", "request_key", name="uq_conversations_request"),
        Index("ix_conversations_recent", "company_id", "user_id", "last_at", "id"),
        Index("ix_conversations_last_at", "last_at"),  # para o prazo de guarda
    )

    id: Mapped[uuid.UUID] = _new_id()
    company_id: Mapped[uuid.UUID]
    user_id: Mapped[uuid.UUID]
    request_key: Mapped[uuid.UUID]  # escolhida pela página: repetir o pedido não cria outra conversa
    title: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    last_at: Mapped[datetime] = mapped_column(server_default=func.now())
    pinned_at: Mapped[datetime | None]
    archived_at: Mapped[datetime | None]


class ChatQuestion(Base):
    __tablename__ = "chat_questions"
    __table_args__ = (
        _owned("chat_questions", "conversations", "conversation_id"),
        CheckConstraint("length(body) BETWEEN 1 AND 1000", name="body_bounded"),
        CheckConstraint("number > 0", name="number_positive"),
        CheckConstraint("shown_attempt > 0", name="shown_positive"),
        UniqueConstraint("company_id", "user_id", "id", name="uq_chat_questions_owner"),
        UniqueConstraint("conversation_id", "number", name="uq_chat_questions_number"),
        UniqueConstraint("conversation_id", "request_key", name="uq_chat_questions_request"),
    )

    id: Mapped[uuid.UUID] = _new_id()
    company_id: Mapped[uuid.UUID]
    user_id: Mapped[uuid.UUID]
    conversation_id: Mapped[uuid.UUID]
    request_key: Mapped[uuid.UUID]
    number: Mapped[int]
    body: Mapped[str] = mapped_column(Text)
    asked_at: Mapped[datetime] = mapped_column(server_default=func.now())
    shown_attempt: Mapped[int | None] = mapped_column(SmallInteger)  # a escolhida. Nula: a última que terminou


class Attachment(Base):
    """Uma foto ou um documento de uma conversa. Os bytes ficam em outra tabela, para nenhuma lista os ler."""

    __tablename__ = "attachments"
    __table_args__ = (
        _owned("attachments", "conversations", "conversation_id"),
        _owned("attachments", "chat_questions", "question_id"),
        CheckConstraint("btrim(name) <> ''", name="name_filled"),
        CheckConstraint("kind::text IN ('jpeg', 'png', 'pdf')", name="kind_known"),
        CheckConstraint("state::text IN ('quarantine', 'processing', 'ready', 'rejected')", name="state_known"),
        CheckConstraint("(state = 'rejected') = (reason IS NOT NULL)", name="reason_said"),
        CheckConstraint("(ended_at IS NOT NULL) = (state::text IN ('ready', 'rejected'))", name="ended_when_over"),
        CheckConstraint("question_id IS NULL OR state = 'ready'", name="only_ready_is_asked"),
        CheckConstraint("size BETWEEN 1 AND 10485760", name="size_bounded"),
        CheckConstraint("width > 0 AND height > 0", name="dimensions_positive"),
        CheckConstraint("pages > 0", name="pages_positive"),
        CheckConstraint(
            "(state = 'processing') = (lease IS NOT NULL) AND (lease IS NULL) = (lease_until IS NULL)",
            name="lease_while_processing",
        ),
        CheckConstraint("attempts BETWEEN 0 AND 3", name="attempts_counted"),
        Index(
            "ix_attachments_waiting",
            "created_at",
            "id",
            postgresql_where=text("state::text IN ('quarantine', 'processing')"),
        ),
        UniqueConstraint("company_id", "user_id", "id", name="uq_attachments_owner"),
        UniqueConstraint("company_id", "user_id", "request_key", name="uq_attachments_request"),
        Index("ix_attachments_conversation", "conversation_id"),
        Index("ix_attachments_question", "question_id"),
    )

    id: Mapped[uuid.UUID] = _new_id()
    company_id: Mapped[uuid.UUID]
    user_id: Mapped[uuid.UUID]
    conversation_id: Mapped[uuid.UUID]
    question_id: Mapped[uuid.UUID | None]
    request_key: Mapped[uuid.UUID]
    name: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(10))
    size: Mapped[int]
    sha256: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(20))
    reason: Mapped[str | None] = mapped_column(String(40))
    width: Mapped[int | None]
    height: Mapped[int | None]
    pages: Mapped[int | None]
    # Quem está analisando, e até quando. Um código novo a cada vez: a resposta de quem perdeu o prazo não vale.
    attempts: Mapped[int] = mapped_column(SmallInteger, server_default="0")
    lease: Mapped[uuid.UUID | None]
    lease_until: Mapped[datetime | None]
    retry_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    ended_at: Mapped[datetime | None]


class AttachmentContent(Base):
    """Os bytes. A API só os lê com `approved`: quem garante é a política do banco."""

    __tablename__ = "attachment_contents"
    __table_args__ = (_owned("attachment_contents", "attachments", "attachment_id"),)

    attachment_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    company_id: Mapped[uuid.UUID]
    user_id: Mapped[uuid.UUID]
    approved: Mapped[bool] = mapped_column(server_default=text("false"))
    content: Mapped[bytes] = mapped_column(LargeBinary)


class AttachmentField(Base):
    """Um dado lido em um arquivo, com o lugar de onde saiu, e o que a pessoa confirmou no lugar dele."""

    __tablename__ = "attachment_fields"
    __table_args__ = (
        _owned("attachment_fields", "attachments", "attachment_id"),
        CheckConstraint("field::text IN ('marca', 'codigo', 'modelo', 'revisao', 'tensao')", name="field_known"),
        CheckConstraint("certainty::text IN ('lido', 'incerto', 'conflito', 'ausente')", name="certainty_known"),
        CheckConstraint("method::text IN ('texto', 'imagem', 'simulado', 'nenhum')", name="method_known"),
        CheckConstraint("(value IS NOT NULL) = (certainty::text IN ('lido', 'incerto'))", name="value_when_one"),
        CheckConstraint(
            "(cardinality(candidates) BETWEEN 2 AND 5) = (certainty = 'conflito')", name="candidates_in_conflict"
        ),
        CheckConstraint("btrim(confirmed) <> ''", name="confirmed_filled"),
        CheckConstraint("confirmed IS NULL OR confirmed_at IS NOT NULL", name="confirmed_when"),
    )

    attachment_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    field: Mapped[str] = mapped_column(String(20), primary_key=True)
    company_id: Mapped[uuid.UUID]
    user_id: Mapped[uuid.UUID]
    certainty: Mapped[str] = mapped_column(String(20))
    value: Mapped[str | None] = mapped_column(String(60))
    snippet: Mapped[str | None] = mapped_column(String(160))
    page: Mapped[int | None] = mapped_column(SmallInteger)
    method: Mapped[str] = mapped_column(String(20))
    candidates: Mapped[list[str]] = mapped_column(ARRAY(String(60)), server_default="{}")
    confirmed: Mapped[str | None] = mapped_column(String(60))
    confirmed_at: Mapped[datetime | None]


class ChatAnswer(Base):
    """Uma tentativa de responder. Só a que terminou inteira guarda o texto, e depois disso ela não muda."""

    __tablename__ = "chat_answers"
    __table_args__ = (
        _owned("chat_answers", "chat_questions", "question_id"),
        _owned("chat_answers", "conversations", "conversation_id"),
        CheckConstraint("state::text IN ('running', 'done', 'stopped', 'failed', 'interrupted')", name="state_known"),
        CheckConstraint("(state = 'done') = (body IS NOT NULL)", name="only_whole_is_kept"),
        CheckConstraint("(state = 'done') = (kind IS NOT NULL)", name="kind_when_done"),
        CheckConstraint("(state = 'running') = (ended_at IS NULL)", name="ended_when_over"),
        CheckConstraint("(state = 'failed') = (failure IS NOT NULL)", name="failure_said"),
        CheckConstraint("units IS NULL OR needs IS NOT NULL", name="units_need_permission"),
        CheckConstraint("length(body) <= 20000", name="body_bounded"),
        CheckConstraint(
            "jsonb_typeof(detail) = 'object' AND octet_length(detail::text) <= 8000", name="detail_bounded"
        ),
        CheckConstraint("rating IN (-1, 1)", name="rating_known"),
        CheckConstraint("attempt > 0", name="attempt_positive"),
        UniqueConstraint("question_id", "attempt", name="uq_chat_answers_attempt"),
        Index("uq_chat_answers_running", "conversation_id", unique=True, postgresql_where=text("state = 'running'")),
    )

    id: Mapped[uuid.UUID] = _new_id()
    company_id: Mapped[uuid.UUID]
    user_id: Mapped[uuid.UUID]
    question_id: Mapped[uuid.UUID]
    conversation_id: Mapped[uuid.UUID]
    attempt: Mapped[int] = mapped_column(SmallInteger)
    state: Mapped[str] = mapped_column(String(20))
    kind: Mapped[str | None] = mapped_column(String(20))
    body: Mapped[str | None] = mapped_column(Text)
    # Nulo é nulo, e não o `null` do JSON. A consulta feita e seus critérios, nunca os registros do Bling.
    detail: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    needs: Mapped[str | None] = mapped_column(String(40))  # a permissão que ler esta resposta continua exigindo
    units: Mapped[list[uuid.UUID] | None] = mapped_column(ARRAY(Uuid))  # nulo com `needs`: a empresa toda
    failure: Mapped[str | None] = mapped_column(String(40))
    rating: Mapped[int | None] = mapped_column(SmallInteger)
    started_at: Mapped[datetime]
    deadline_at: Mapped[datetime]  # depois disto ninguém mais a está gerando, mesmo que o processo tenha caído
    ended_at: Mapped[datetime | None]


class ChatMemory(Base):
    """Se a pessoa ligou a memória, nesta empresa. Sem linha, desligada."""

    __tablename__ = "chat_memory"
    __table_args__ = (_member("chat_memory"),)

    company_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    enabled: Mapped[bool]
    changed_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ChatMemoryItem(Base):
    """Algo que a pessoa mandou lembrar. Só ela o lê, e nada entra aqui sem um gesto dela."""

    __tablename__ = "chat_memories"
    __table_args__ = (
        _member("chat_memories"),
        ForeignKeyConstraint(
            ["company_id", "user_id", "conversation_id"],
            ["conversations.company_id", "conversations.user_id", "conversations.id"],
            name="fk_chat_memories_conversations",
            ondelete="SET NULL (conversation_id)",
        ),
        CheckConstraint("length(body) BETWEEN 3 AND 200", name="body_bounded"),
        CheckConstraint("origin::text IN ('settings', 'conversation')", name="origin_known"),
        CheckConstraint("conversation_id IS NULL OR origin = 'conversation'", name="origin_matches"),
        UniqueConstraint("company_id", "user_id", "body", name="uq_chat_memories_body"),
        Index("ix_chat_memories_conversation_id", "conversation_id"),
    )

    id: Mapped[uuid.UUID] = _new_id()
    company_id: Mapped[uuid.UUID]
    user_id: Mapped[uuid.UUID]
    body: Mapped[str] = mapped_column(Text)
    origin: Mapped[str] = mapped_column(String(20))
    conversation_id: Mapped[uuid.UUID | None]  # nulo depois que a conversa é apagada
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    changed_at: Mapped[datetime | None]


class Erasure(Base):
    """O que foi apagado, sem dizer o que era nem de quem. Só gatilhos escrevem, e só `ops/quarantine.py` lê."""

    __tablename__ = "erasures"
    __table_args__ = (CheckConstraint("kind::text IN ('journal', 'conversation', 'memory')", name="kind_known"),)

    kind: Mapped[str] = mapped_column(String(20), primary_key=True)
    target: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    erased_at: Mapped[datetime]


class AssistantSettings(Base):
    """O que a empresa decidiu sobre o assistente. Sem uma linha, ele está desligado."""

    __tablename__ = "assistant_settings"
    __table_args__ = (
        CheckConstraint(
            "cardinality(models) <= 10 AND array_position(models, NULL) IS NULL"
            " AND array_to_string(models, ' ') ~ '^([a-z0-9.-]{1,60}( [a-z0-9.-]{1,60})*)?$'",
            name="models_are_names",
        ),
        CheckConstraint("version > 0", name="version_positive"),
        CheckConstraint(
            "num_nulls(question_limit, person_day_limit, company_day_limit, company_month_limit, person_minute_calls)"
            " IN (0, 5)",
            name="limits_together",
        ),
        CheckConstraint(
            "question_limit > 0 AND person_day_limit >= question_limit AND company_day_limit >= person_day_limit"
            " AND company_month_limit >= company_day_limit AND person_minute_calls BETWEEN 1 AND 60",
            name="limits_in_order",
        ),
        CheckConstraint("NOT enabled OR company_month_limit IS NOT NULL", name="on_needs_limits"),
        CheckConstraint("warn_percent BETWEEN 50 AND 95", name="warn_percent_known"),
    )

    company_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("companies.id", ondelete="RESTRICT"), primary_key=True)
    enabled: Mapped[bool]
    fallback: Mapped[bool]
    models: Mapped[list[str]] = mapped_column(ARRAY(Text))
    version: Mapped[int]
    changed_at: Mapped[datetime]
    # Em bilionésimos de dólar, menos o último.
    question_limit: Mapped[int | None] = mapped_column(BigInteger)
    person_day_limit: Mapped[int | None] = mapped_column(BigInteger)
    company_day_limit: Mapped[int | None] = mapped_column(BigInteger)
    company_month_limit: Mapped[int | None] = mapped_column(BigInteger)
    person_minute_calls: Mapped[int | None] = mapped_column(SmallInteger)
    warn_percent: Mapped[int] = mapped_column(SmallInteger, server_default="80")  # quando o painel diz que está perto
    # Só um gatilho os muda: quantas vezes foi desligado, e quantas cada modelo foi retirado.
    switch_epoch: Mapped[int] = mapped_column(server_default="0")
    model_epochs: Mapped[dict[str, int]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))


class WebSettings(Base):
    """Se a empresa pesquisa na internet, com quem e até quanto. Sem uma linha, nada é pesquisado."""

    __tablename__ = "web_settings"
    __table_args__ = (
        CheckConstraint("mode::text IN ('off', 'manual', 'automatic')", name="mode_known"),
        CheckConstraint(
            "cardinality(roles) >= 1 AND cardinality(roles) <= 4"
            " AND roles <@ ARRAY['owner'::text, 'admin'::text, 'manager'::text, 'seller'::text]",
            name="roles_known",
        ),
        CheckConstraint(
            "person_day_limit > 0 AND company_day_limit >= person_day_limit AND company_day_limit <= 5000",
            name="limits_in_order",
        ),
        CheckConstraint("version > 0", name="version_positive"),
    )

    company_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("companies.id", ondelete="RESTRICT"), primary_key=True)
    mode: Mapped[str] = mapped_column(String(20))
    roles: Mapped[list[str]] = mapped_column(ARRAY(Text))
    person_day_limit: Mapped[int]
    company_day_limit: Mapped[int]
    version: Mapped[int]
    changed_at: Mapped[datetime]


class WebSearched(Base):
    """Uma pesquisa na internet: quem, quando, por onde e a que custo. Nunca o que foi pesquisado."""

    __tablename__ = "web_searches"
    __table_args__ = (
        CheckConstraint("origin::text IN ('manual', 'automatic')", name="origin_known"),
        CheckConstraint("state::text IN ('started', 'found', 'empty', 'failed', 'refused')", name="state_known"),
        CheckConstraint("(state = 'started') = (ended_at IS NULL)", name="ended_when_over"),
        CheckConstraint("pages >= 0 AND cost >= 0", name="numbers_not_negative"),
        ForeignKeyConstraint(
            ["company_id", "user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            name="fk_web_searches_user_id",
            ondelete="RESTRICT",
        ),
        Index("ix_web_searches_period", "company_id", "created_at"),
        Index("ix_web_searches_created_at", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    company_id: Mapped[uuid.UUID]
    user_id: Mapped[uuid.UUID]
    origin: Mapped[str] = mapped_column(String(20))
    state: Mapped[str] = mapped_column(String(20))
    engine: Mapped[str | None] = mapped_column(String(40))
    simulated: Mapped[bool | None]
    cached: Mapped[bool]
    pages: Mapped[int]
    cost: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime]
    ended_at: Mapped[datetime | None]


class AiUsage(Base):
    """Uma chamada de IA: a reserva, o custo estimado e o que o provedor contou. Nenhum texto."""

    __tablename__ = "ai_usage"
    __table_args__ = (
        CheckConstraint("feature::text IN ('conversation', 'temporary', 'question')", name="feature_known"),
        CheckConstraint("state::text IN ('reserved', 'settled', 'released', 'unknown')", name="state_known"),
        CheckConstraint("reserved > 0", name="reserved_positive"),
        CheckConstraint("(state = 'settled') = (cost IS NOT NULL)", name="cost_when_settled"),
        CheckConstraint("cost >= 0", name="cost_not_negative"),
        CheckConstraint("(state = 'reserved') = (ended_at IS NULL)", name="ended_when_over"),
        CheckConstraint("input_tokens >= 0 AND output_tokens >= 0 AND cached_tokens >= 0", name="tokens_not_negative"),
        ForeignKeyConstraint(
            ["company_id", "user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            name="fk_ai_usage_user_id",
            ondelete="RESTRICT",
        ),
        CheckConstraint("mismatch::text IN ('over_reserve', 'inconsistent')", name="mismatch_known"),
        Index("ix_ai_usage_period", "company_id", "created_at"),
        Index("ix_ai_usage_question", "company_id", "origin_id"),
        Index("ix_ai_usage_open", "expires_at", postgresql_where=text("state = 'reserved'")),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    company_id: Mapped[uuid.UUID]
    user_id: Mapped[uuid.UUID]
    feature: Mapped[str] = mapped_column(String(20))
    # A pergunta, com todas as tentativas dela: é a soma do limite. As duas continuam aqui sem a conversa.
    origin_id: Mapped[uuid.UUID]
    attempt_id: Mapped[uuid.UUID]
    provider: Mapped[str] = mapped_column(String(40))
    model: Mapped[str] = mapped_column(String(60))
    price_version: Mapped[str] = mapped_column(String(40))
    simulated: Mapped[bool]
    state: Mapped[str] = mapped_column(String(20))
    reserved: Mapped[int] = mapped_column(BigInteger)
    cost: Mapped[int | None] = mapped_column(BigInteger)
    # O que entra nos limites. Sem um fim conhecido, a reserva inteira.
    counted: Mapped[int] = mapped_column(
        BigInteger, Computed("CASE state WHEN 'settled' THEN cost WHEN 'released' THEN 0 ELSE reserved END")
    )
    input_tokens: Mapped[int | None]
    output_tokens: Mapped[int | None]
    cached_tokens: Mapped[int | None]
    mismatch: Mapped[str | None] = mapped_column(String(20))  # gastou acima da reserva, ou a contagem não fecha
    created_at: Mapped[datetime]
    expires_at: Mapped[datetime]
    ended_at: Mapped[datetime | None]


class ChatTemporaryRun(Base):
    """Uma resposta de conversa temporária, só enquanto é escrita. Nenhum texto, e a linha some no fim."""

    __tablename__ = "chat_temporary_runs"
    __table_args__ = (
        _member("chat_temporary_runs"),
        Index("ix_chat_temporary_runs_owner", "company_id", "user_id"),
    )

    id: Mapped[uuid.UUID] = _new_id()
    company_id: Mapped[uuid.UUID]
    user_id: Mapped[uuid.UUID]
    stopped: Mapped[bool] = mapped_column(server_default=text("false"))
    deadline_at: Mapped[datetime]


class AlertSettings(Base):
    """Se a loja recebe alertas. Sem uma linha, não. Religar começa outra história: `enabled_since` anda."""

    __tablename__ = "alert_settings"

    company_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("companies.id", ondelete="RESTRICT"), primary_key=True)
    enabled_since: Mapped[datetime | None]


class AlertRule(Base):
    """Uma versão de uma regra de alerta. O conteúdo nunca muda; só o que diz se ela está em vigor."""

    __tablename__ = "alert_rules"
    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "unit_id"],
            ["units.company_id", "units.id"],
            name="fk_alert_rules_units",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("company_id", "id", name="uq_alert_rules_company"),
        UniqueConstraint("company_id", "rule_id", "number", name="uq_alert_rules_number"),
        CheckConstraint(
            "kind::text IN ('new_sale', 'cancelled_sale', 'high_value', 'stalled_sale')", name="kind_known"
        ),
        CheckConstraint("btrim(title) <> ''", name="title_filled"),
        CheckConstraint("number > 0", name="number_positive"),
        CheckConstraint(
            "(kind = 'high_value') = (amount IS NOT NULL) AND (amount IS NULL OR amount > 0)", name="amount_when_high"
        ),
        CheckConstraint(
            "(kind = 'stalled_sale') = (minutes IS NOT NULL) AND (minutes IS NULL OR minutes BETWEEN 5 AND 1440)",
            name="minutes_when_stalled",
        ),
        CheckConstraint(
            "cardinality(roles) >= 1 AND cardinality(roles) <= 3"
            " AND roles <@ ARRAY['owner'::text, 'admin'::text, 'manager'::text]",
            name="roles_known",
        ),
        CheckConstraint("priority::text IN ('normal', 'high')", name="priority_known"),
        CheckConstraint("cooldown_minutes BETWEEN 0 AND 1440", name="cooldown_bounded"),
        CheckConstraint(
            "active_since IS NULL OR simulated_at IS NOT NULL AND archived_at IS NULL", name="active_was_simulated"
        ),
        Index(
            "uq_alert_rules_active",
            "company_id",
            "rule_id",
            unique=True,
            postgresql_where=text("active_since IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = _new_id()
    company_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("companies.id", ondelete="RESTRICT"))
    rule_id: Mapped[uuid.UUID]  # a regra, de que esta é a versão `number`
    number: Mapped[int]
    kind: Mapped[str] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(String(80))
    unit_id: Mapped[uuid.UUID | None]
    amount: Mapped[Decimal | None] = mapped_column(Numeric(20, 6))
    minutes: Mapped[int | None]
    roles: Mapped[list[str]] = mapped_column(ARRAY(Text))
    priority: Mapped[str] = mapped_column(String(10))
    cooldown_minutes: Mapped[int]
    ends_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.clock_timestamp())
    simulated_at: Mapped[datetime | None]
    active_since: Mapped[datetime | None]
    archived_at: Mapped[datetime | None]


class Alert(Base):
    """Uma venda que se encaixou em uma regra. Só `my_alerts` diz quem a vê, e se ainda vale."""

    __tablename__ = "alerts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "version_id"],
            ["alert_rules.company_id", "alert_rules.id"],
            name="fk_alerts_alert_rules",
            ondelete="RESTRICT",
        ),
        _of_sale("alerts"),
        ForeignKeyConstraint(["grouped_into"], ["alerts.id"], name="fk_alerts_alerts", ondelete="CASCADE"),
        UniqueConstraint("company_id", "id", name="uq_alerts_company"),
        UniqueConstraint("rule_id", "sale_id", "occurrence", name="uq_alerts_once"),
        CheckConstraint("NOT held OR grouped_into IS NULL", name="held_alone"),
        Index("ix_alerts_recent", "company_id", "created_at"),
        Index("ix_alerts_grouped", "grouped_into"),
        Index("ix_alerts_sale", "company_id", "sale_id"),
    )

    id: Mapped[uuid.UUID] = _new_id()
    company_id: Mapped[uuid.UUID]
    rule_id: Mapped[uuid.UUID]
    version_id: Mapped[uuid.UUID]
    sale_id: Mapped[uuid.UUID]
    unit_id: Mapped[uuid.UUID | None]
    occurrence: Mapped[int] = mapped_column(BigInteger)
    happened_at: Mapped[datetime]
    grouped_into: Mapped[uuid.UUID | None]  # veio dentro do intervalo da regra: conta no alerta anterior
    held: Mapped[bool]  # passou do limite por hora da empresa
    created_at: Mapped[datetime]
    expires_at: Mapped[datetime]


class AlertRead(Base):
    __tablename__ = "alert_reads"
    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "alert_id"],
            ["alerts.company_id", "alerts.id"],
            name="fk_alert_reads_alerts",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["company_id", "user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            name="fk_alert_reads_company_memberships",
            ondelete="RESTRICT",
        ),
    )

    alert_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    company_id: Mapped[uuid.UUID]
    seen_at: Mapped[datetime] = mapped_column(server_default=func.clock_timestamp())


def _learned(table: str, column: str, parent: str, ondelete: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["company_id", column],
        [f"{parent}.company_id", f"{parent}.id"],
        name=f"fk_{table}_{parent}",
        ondelete=ondelete,
    )


def _by(table: str, column: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["company_id", column],
        ["company_memberships.company_id", "company_memberships.user_id"],
        name=f"fk_{table}_{column}",
        ondelete="RESTRICT",
    )


class LearningRun(Base):
    """Uma análise das vendas passadas. Do resultado ficam contagens; os pedidos lidos, nunca."""

    __tablename__ = "learning_runs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "connector"],
            ["bling_connections.company_id", "bling_connections.connector"],
            name="fk_learning_runs_bling_connections",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["company_id", "unit_id"],
            ["units.company_id", "units.id"],
            name="fk_learning_runs_units",
            ondelete="RESTRICT",
        ),
        _by("learning_runs", "requested_by"),
        UniqueConstraint("company_id", "id", name="uq_learning_runs_company"),
        CheckConstraint("state::text IN ('waiting', 'running', 'done', 'refused')", name="state_known"),
        CheckConstraint("starts_on < ends_on AND ends_on - starts_on < 400", name="window_in_order"),
        CheckConstraint("(state = 'refused') = (reason IS NOT NULL)", name="reason_when_refused"),
        CheckConstraint("(state = 'done') = (facts IS NOT NULL AND rules_number IS NOT NULL)", name="facts_when_done"),
        CheckConstraint("(state::text IN ('done', 'refused')) = (finished_at IS NOT NULL)", name="finished_whole"),
        Index(
            "uq_learning_runs_open",
            "company_id",
            unique=True,
            postgresql_where=text("state::text IN ('waiting', 'running')"),
        ),
    )

    id: Mapped[uuid.UUID] = _new_id()
    company_id: Mapped[uuid.UUID]
    connector: Mapped[str] = mapped_column(String(20))
    generation: Mapped[int]
    unit_id: Mapped[uuid.UUID | None]
    starts_on: Mapped[date]
    ends_on: Mapped[date]
    criteria: Mapped[dict[str, Any]]
    source: Mapped[str] = mapped_column(String(80))
    simulated: Mapped[bool]
    requested_by: Mapped[uuid.UUID]
    requested_at: Mapped[datetime]
    state: Mapped[str] = mapped_column(String(10), server_default=text("'waiting'"))
    attempts: Mapped[int] = mapped_column(server_default=text("0"))
    claimed_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    reason: Mapped[str | None] = mapped_column(String(40))
    rules_number: Mapped[int | None]  # a regra da empresa que disse o que é uma venda. Zero é a inicial do Teseu
    facts: Mapped[dict[str, Any] | None]


class LearningPair(Base):
    """A → B em contagens: na descoberta e, à parte, no fim da janela."""

    __tablename__ = "learning_pairs"
    __table_args__ = (
        _learned("learning_pairs", "run_id", "learning_runs", "CASCADE"),
        UniqueConstraint("company_id", "id", name="uq_learning_pairs_company"),
        UniqueConstraint("run_id", "trigger_product", "offer_product", name="uq_learning_pairs_once"),
        CheckConstraint("trigger_product <> offer_product", name="different_products"),
        CheckConstraint("together > 0 AND together <= least(with_trigger, with_offer)", name="counts_fit"),
        CheckConstraint(
            "later_together >= 0 AND later_together <= least(later_trigger, later_offer)", name="later_fits"
        ),
    )

    id: Mapped[uuid.UUID] = _new_id()
    company_id: Mapped[uuid.UUID]
    run_id: Mapped[uuid.UUID]
    place: Mapped[int]
    trigger_product: Mapped[str] = mapped_column(String(64))
    trigger_code: Mapped[str | None] = mapped_column(String(64))
    trigger_name: Mapped[str] = mapped_column(String(200))
    offer_product: Mapped[str] = mapped_column(String(64))
    offer_code: Mapped[str | None] = mapped_column(String(64))
    offer_name: Mapped[str] = mapped_column(String(200))
    with_trigger: Mapped[int]
    with_offer: Mapped[int]
    together: Mapped[int]
    later_trigger: Mapped[int]
    later_offer: Mapped[int]
    later_together: Mapped[int]
    weeks: Mapped[int]


class LearningReview(Base):
    """O que uma pessoa decidiu sobre um par. Só cresce: a de maior número vale."""

    __tablename__ = "learning_reviews"
    __table_args__ = (
        _learned("learning_reviews", "pair_id", "learning_pairs", "RESTRICT"),
        _by("learning_reviews", "created_by"),
        UniqueConstraint("company_id", "id", name="uq_learning_reviews_company"),
        UniqueConstraint("pair_id", "number", name="uq_learning_reviews_number"),
        CheckConstraint("decision::text IN ('accepted', 'rejected')", name="decision_known"),
        CheckConstraint("compatibility::text IN ('unknown', 'confirmed', 'incompatible')", name="compatibility_known"),
        CheckConstraint("decision = 'rejected' OR btrim(coalesce(title, '')) <> ''", name="accepted_with_title"),
        CheckConstraint("decision = 'rejected' OR compatibility <> 'incompatible'", name="accepted_fits"),
        CheckConstraint(
            "compatibility <> 'confirmed' OR btrim(coalesce(evidence, '')) <> ''", name="confirmed_with_evidence"
        ),
        CheckConstraint("decision = 'accepted' OR btrim(coalesce(reason, '')) <> ''", name="rejected_with_reason"),
        CheckConstraint("min_stock > 0", name="stock_positive"),
        CheckConstraint("priority BETWEEN 1 AND 100", name="priority_bounded"),
    )

    id: Mapped[uuid.UUID] = _new_id()
    company_id: Mapped[uuid.UUID]
    pair_id: Mapped[uuid.UUID]
    number: Mapped[int]
    decision: Mapped[str] = mapped_column(String(10))
    title: Mapped[str | None] = mapped_column(String(80))
    compatibility: Mapped[str] = mapped_column(String(20))
    evidence: Mapped[str | None] = mapped_column(String(500))
    reason: Mapped[str | None] = mapped_column(String(500))
    min_stock: Mapped[Decimal] = mapped_column(Numeric(14, 4))
    priority: Mapped[int]
    created_by: Mapped[uuid.UUID]
    created_at: Mapped[datetime]


class LearningPublication(Base):
    """Um conjunto de regras aprendidas posto em vigor de uma vez. Uma por empresa vale; as outras são história."""

    __tablename__ = "learning_publications"
    __table_args__ = (
        _learned("learning_publications", "restored_from", "learning_publications", "RESTRICT"),
        _by("learning_publications", "published_by"),
        _by("learning_publications", "ended_by"),
        UniqueConstraint("company_id", "id", name="uq_learning_publications_company"),
        UniqueConstraint("company_id", "number", name="uq_learning_publications_number"),
        CheckConstraint("(ended_at IS NULL) = (ended_by IS NULL)", name="ended_whole"),
        Index(
            "uq_learning_publications_current",
            "company_id",
            unique=True,
            postgresql_where=text("ended_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = _new_id()
    company_id: Mapped[uuid.UUID]
    number: Mapped[int]
    restored_from: Mapped[uuid.UUID | None]
    published_by: Mapped[uuid.UUID]
    published_at: Mapped[datetime]
    ended_by: Mapped[uuid.UUID | None]
    ended_at: Mapped[datetime | None]


class LearningRule(Base):
    """De qual decisão nasceu cada regra de sugestão publicada por uma análise."""

    __tablename__ = "learning_rules"
    __table_args__ = (
        _learned("learning_rules", "publication_id", "learning_publications", "RESTRICT"),
        _learned("learning_rules", "review_id", "learning_reviews", "RESTRICT"),
        _learned("learning_rules", "rule_id", "offer_rules", "RESTRICT"),
        UniqueConstraint("publication_id", "review_id", name="uq_learning_rules_once"),
    )

    rule_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    company_id: Mapped[uuid.UUID]
    publication_id: Mapped[uuid.UUID]
    review_id: Mapped[uuid.UUID]


# --- base de conhecimento ----------------------------------------------------------------------


class KnowledgePublication(Base):
    """O cabeçalho de cada publicação aceita. O conteúdo é só o da que está em vigor."""

    __tablename__ = "knowledge_publications"
    __table_args__ = (
        CheckConstraint("channel::text IN ('verified', 'exploratory')", name="channel_known"),
        CheckConstraint("published_at < expires_at", name="window_in_order"),
        CheckConstraint("(ended_at IS NULL) = (end_reason IS NULL)", name="ended_whole"),
        CheckConstraint(
            "end_reason::text IN ('replaced', 'expired', 'untrusted_key', 'withdrawn')", name="reason_known"
        ),
        Index("uq_knowledge_publications_current", "channel", unique=True, postgresql_where=text("ended_at IS NULL")),
        Index("ix_knowledge_publications_newest", "channel", "published_at"),
    )

    id: Mapped[uuid.UUID] = _new_id()
    channel: Mapped[str] = mapped_column(String(20))
    snapshot_id: Mapped[uuid.UUID]
    schema_version: Mapped[str] = mapped_column(String(40))
    published_at: Mapped[datetime]
    expires_at: Mapped[datetime]
    key_id: Mapped[str] = mapped_column(String(16))
    sha256: Mapped[str] = mapped_column(String(64))
    synthetic: Mapped[bool]
    counts: Mapped[dict[str, Any]]
    received_at: Mapped[datetime]
    ended_at: Mapped[datetime | None]
    end_reason: Mapped[str | None] = mapped_column(String(20))


class _Published:
    publication_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("knowledge_publications.id", ondelete="CASCADE"), primary_key=True
    )
    record_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)


_SEARCH = "to_tsvector('portuguese'::regconfig, words)"


class KnowledgeEntry(_Published, Base):
    """Um registro verificado, como foi publicado. `refs` são os registros de que ele fala."""

    __tablename__ = "knowledge_entries"
    __table_args__ = (
        CheckConstraint(
            "kind::text IN ('model', 'variant', 'part', 'compatibility', 'equivalence', 'error_code')",
            name="kind_known",
        ),
        Index("ix_knowledge_entries_search", "search", postgresql_using="gin"),
        Index("ix_knowledge_entries_refs", "refs", postgresql_using="gin"),
    )

    kind: Mapped[str] = mapped_column(String(20))
    brand: Mapped[str] = mapped_column(String(80))
    category: Mapped[str] = mapped_column(String(60))
    title: Mapped[str] = mapped_column(String(300))
    refs: Mapped[list[uuid.UUID]] = mapped_column(ARRAY(Uuid))
    body: Mapped[dict[str, Any]]
    words: Mapped[str] = mapped_column(Text)
    search: Mapped[Any] = mapped_column(TSVECTOR, Computed(_SEARCH, persisted=True))


class KnowledgeCode(_Published, Base):
    """Cada código pelo qual um registro é achado, com os zeros à esquerda e quem o emitiu ("": não se sabe)."""

    __tablename__ = "knowledge_codes"
    __table_args__ = (
        Index(
            "ix_knowledge_codes_near",
            "publication_id",
            literal_column("ltrim(code, '0')").label("bare"),
            postgresql_ops={"bare": "text_pattern_ops"},
        ),
    )

    code: Mapped[str] = mapped_column(String(120), primary_key=True)
    kind: Mapped[str] = mapped_column(String(20), primary_key=True)
    issuer: Mapped[str] = mapped_column(String(80), primary_key=True)


class KnowledgeCandidate(_Published, Base):
    """Um registro que ninguém verificou. Nunca responde a uma pergunta nem sustenta uma recomendação."""

    __tablename__ = "knowledge_candidates"
    __table_args__ = (
        CheckConstraint("confidence::text IN ('candidate', 'incomplete', 'conflicting')", name="confidence_known"),
        Index("ix_knowledge_candidates_search", "search", postgresql_using="gin"),
        Index("ix_knowledge_candidates_codes", "codes", postgresql_using="gin"),
    )

    kind: Mapped[str] = mapped_column(String(20))
    confidence: Mapped[str] = mapped_column(String(20))
    label: Mapped[str] = mapped_column(String(300))
    brand: Mapped[str | None] = mapped_column(String(80))
    category: Mapped[str | None] = mapped_column(String(60))
    voltage: Mapped[str | None] = mapped_column(String(20))
    markets: Mapped[list[str]] = mapped_column(ARRAY(Text))
    divergences: Mapped[dict[str, Any]]
    sources: Mapped[list[str]] = mapped_column(ARRAY(Text))
    codes: Mapped[list[str]] = mapped_column(ARRAY(Text))
    words: Mapped[str] = mapped_column(Text)
    search: Mapped[Any] = mapped_column(TSVECTOR, Computed(_SEARCH, persisted=True))


class KnowledgeContribution(Base):
    """O que alguém da equipe propôs. Aceitar só permite exportar: quem verifica é a base, com um especialista."""

    __tablename__ = "knowledge_contributions"
    __table_args__ = (
        _by("knowledge_contributions", "author_id"),
        UniqueConstraint("company_id", "id", name="uq_knowledge_contributions_company"),
        CheckConstraint(
            "kind::text IN ('model', 'part', 'compatibility', 'equivalence', 'error_code', 'correction', "
            "'field_report')",
            name="kind_known",
        ),
        CheckConstraint(
            "state::text IN ('waiting', 'returned', 'accepted', 'rejected', 'withdrawn')", name="state_known"
        ),
        CheckConstraint("exported_at IS NULL OR state = 'accepted'", name="exported_when_accepted"),
        Index("ix_knowledge_contributions_queue", "company_id", "state", "id"),
        Index("ix_knowledge_contributions_author", "company_id", "author_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = _new_id()
    company_id: Mapped[uuid.UUID]
    author_id: Mapped[uuid.UUID]
    kind: Mapped[str] = mapped_column(String(20))
    category: Mapped[str] = mapped_column(String(60))
    state: Mapped[str] = mapped_column(String(20), server_default=text("'waiting'"))
    version: Mapped[int] = mapped_column(server_default=text("1"))
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime]
    exported_at: Mapped[datetime | None]


class KnowledgeContributionVersion(Base):
    """O que foi escrito em cada versão. Só cresce."""

    __tablename__ = "knowledge_contribution_versions"
    __table_args__ = (
        _learned("knowledge_contribution_versions", "contribution_id", "knowledge_contributions", "RESTRICT"),
        _by("knowledge_contribution_versions", "created_by"),
        CheckConstraint(
            "jsonb_typeof(content) = 'object' AND pg_column_size(content) < 20000", name="content_is_an_object"
        ),
        CheckConstraint("btrim(evidence) <> ''", name="with_evidence"),
    )

    company_id: Mapped[uuid.UUID]
    contribution_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    number: Mapped[int] = mapped_column(primary_key=True)
    content: Mapped[dict[str, Any]]
    evidence: Mapped[str] = mapped_column(String(600))
    created_by: Mapped[uuid.UUID]
    created_at: Mapped[datetime]


class KnowledgeContributionReview(Base):
    """O que quem cuida da curadoria decidiu sobre uma versão. Só cresce."""

    __tablename__ = "knowledge_contribution_reviews"
    __table_args__ = (
        _learned("knowledge_contribution_reviews", "contribution_id", "knowledge_contributions", "RESTRICT"),
        _by("knowledge_contribution_reviews", "created_by"),
        CheckConstraint("decision::text IN ('returned', 'accepted', 'rejected')", name="decision_known"),
        CheckConstraint("decision = 'accepted' OR btrim(coalesce(reason, '')) <> ''", name="refused_with_reason"),
        Index("ix_knowledge_contribution_reviews_of", "contribution_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = _new_id()
    company_id: Mapped[uuid.UUID]
    contribution_id: Mapped[uuid.UUID]
    version: Mapped[int]
    decision: Mapped[str] = mapped_column(String(20))
    reason: Mapped[str | None] = mapped_column(String(500))
    created_by: Mapped[uuid.UUID]
    created_at: Mapped[datetime]


class LibraryDocument(Base):
    """Um documento da loja. `current` é a versão que vale: sem ela, nada dele é achado."""

    __tablename__ = "library_documents"
    __table_args__ = (
        _by("library_documents", "created_by"),
        UniqueConstraint("company_id", "id", name="uq_library_documents_company"),
        CheckConstraint("current BETWEEN 1 AND latest", name="current_exists"),
        CheckConstraint("withdrawn_at IS NULL OR current IS NULL", name="withdrawn_is_empty"),
    )

    id: Mapped[uuid.UUID] = _new_id()
    company_id: Mapped[uuid.UUID]
    current: Mapped[int | None]
    latest: Mapped[int]
    created_by: Mapped[uuid.UUID]
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime]
    withdrawn_at: Mapped[datetime | None]


class LibraryVersion(Base):
    """O cabeçalho de cada versão. O texto é só o da que vale, em `library_passages`."""

    __tablename__ = "library_versions"
    __table_args__ = (
        _learned("library_versions", "document_id", "library_documents", "RESTRICT"),
        _by("library_versions", "created_by"),
        ForeignKeyConstraint(
            ["company_id", "unit_id"], ["units.company_id", "units.id"], name="fk_library_versions_units",
            ondelete="RESTRICT",
        ),
        CheckConstraint("state::text IN ('waiting', 'ready', 'refused')", name="state_known"),
        CheckConstraint("(state = 'refused') = (refusal IS NOT NULL)", name="refused_with_reason"),
        CheckConstraint("kind::text IN ('manual', 'procedure', 'reference')", name="kind_known"),
        CheckConstraint("audience::text IN ('team', 'curators')", name="audience_known"),
        CheckConstraint("rights::text IN ('own', 'authorized', 'public', 'unknown')", name="rights_known"),
        CheckConstraint("media::text IN ('text', 'pdf')", name="media_known"),
        CheckConstraint("btrim(title) <> '' AND btrim(origin) <> ''", name="with_title"),
    )  # fmt: skip

    company_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    document_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    number: Mapped[int] = mapped_column(primary_key=True)
    state: Mapped[str] = mapped_column(String(10))
    refusal: Mapped[str | None] = mapped_column(String(20))
    kind: Mapped[str] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(String(160))
    category: Mapped[str | None] = mapped_column(String(60))
    brand: Mapped[str | None] = mapped_column(String(80))
    models: Mapped[list[str]] = mapped_column(ARRAY(Text))  # como `normalize` os escreve
    unit_id: Mapped[uuid.UUID | None]
    audience: Mapped[str] = mapped_column(String(10))
    edition: Mapped[str | None] = mapped_column(String(60))
    origin: Mapped[str] = mapped_column(String(300))
    rights: Mapped[str] = mapped_column(String(20))
    valid_until: Mapped[date | None]
    media: Mapped[str] = mapped_column(String(10))
    file_name: Mapped[str | None] = mapped_column(String(120))
    sha256: Mapped[str] = mapped_column(String(64))
    pages: Mapped[int | None]
    created_by: Mapped[uuid.UUID]
    created_at: Mapped[datetime]


def _of_version(table: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["company_id", "document_id", "number"],
        ["library_versions.company_id", "library_versions.document_id", "library_versions.number"],
        name=f"fk_{table}_library_versions",
        ondelete="CASCADE",
    )


class LibraryFile(Base):
    """Um PDF em quarentena, até a análise terminar. Ninguém o lê pela API, e ele é apagado no fim."""

    __tablename__ = "library_files"
    __table_args__ = (_of_version("library_files"), Index("ix_library_files_next", "next_at"))

    company_id: Mapped[uuid.UUID]
    document_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    number: Mapped[int]
    content: Mapped[bytes] = mapped_column(LargeBinary)
    attempts: Mapped[int] = mapped_column(server_default=text("0"))
    lease: Mapped[uuid.UUID | None]
    next_at: Mapped[datetime]


class LibraryPassage(Base):
    """Um trecho da versão que vale. `vector` é opcional, e só aproxima textos parecidos."""

    __tablename__ = "library_passages"
    __table_args__ = (
        _of_version("library_passages"),
        CheckConstraint("(vector IS NULL) = (vector_model IS NULL)", name="vector_whole"),
        UniqueConstraint("document_id", "place", name="uq_library_passages_place"),
        Index("ix_library_passages_company", "company_id", "document_id"),
        Index("ix_library_passages_search", "search", postgresql_using="gin"),
        Index("ix_library_passages_codes", "codes", postgresql_using="gin"),
    )

    id: Mapped[uuid.UUID] = _new_id()
    company_id: Mapped[uuid.UUID]
    document_id: Mapped[uuid.UUID]
    number: Mapped[int]
    place: Mapped[int]
    page: Mapped[int | None]
    section: Mapped[str | None] = mapped_column(String(120))
    body: Mapped[str] = mapped_column(Text)
    codes: Mapped[list[str]] = mapped_column(ARRAY(Text))
    words: Mapped[str] = mapped_column(Text)
    search: Mapped[Any] = mapped_column(TSVECTOR, Computed(_SEARCH, persisted=True))
    vector: Mapped[bytes | None] = mapped_column(LargeBinary)
    vector_model: Mapped[str | None] = mapped_column(String(80))
