"""Catálogo fechado do que pode entrar na trilha administrativa.

Um formato não bastava: `nome.sobrenome` também o respeita. Só o que está escrito aqui é aceito, pelo
código e pelo PostgreSQL.

Para acrescentar uma ação, no mesmo PR da operação que a usa: um membro em `Action`, o recurso em
`Resource`, se for novo, e uma migração que troque a regra `action_known`, como a 0007. Um teste
falha se o banco e este arquivo não tiverem a mesma lista.
"""

from enum import StrEnum


class Resource(StrEnum):
    COMPANY = "company"
    UNIT = "unit"
    ACTIVATION = "activation"  # o convite do primeiro proprietário
    INVITATION = "invitation"
    MEMBERSHIP = "membership"
    ACCOUNT = "account"
    CONNECTION = "connection"  # com um sistema de fora, como o Bling
    STORE_LINK = "store_link"  # uma loja do Bling e uma unidade
    DEPOSIT_LINK = "deposit_link"  # um depósito do Bling e uma unidade
    PERSON_LINK = "person_link"  # um vendedor ou operador do Bling e uma pessoa
    BUSINESS_RULES = "business_rules"  # uma versão das regras de negócio
    POS_SETTINGS = "pos_settings"  # como as vendas do caixa são acompanhadas; o registro é o da empresa
    OFFER_RULE = "offer_rule"  # quem leva X pode precisar de Y
    OFFER_SETTINGS = "offer_settings"  # se as vendas são avaliadas; o registro é o da empresa
    ASSISTANT_SETTINGS = "assistant_settings"  # os modelos aprovados; o registro é o da empresa
    WEB_SETTINGS = "web_settings"  # se a loja pesquisa na internet; o registro é o da empresa
    ALERT_RULE = "alert_rule"  # quando avisar quem acompanha a loja
    ALERT_SETTINGS = "alert_settings"  # se a loja recebe alertas; o registro é o da empresa
    LEARNING = "learning"  # o que as vendas passadas sugerem: a análise, a decisão ou a publicação
    CONTRIBUTION = "contribution"  # o que alguém da equipe propôs para a base de conhecimento
    LIBRARY = "library"  # um documento da biblioteca da loja
    EVENT_SOURCE = "event_source"  # por onde chegam os avisos de venda do Bling
    COMPUTER = "computer"  # onde uma pessoa atua, autorizado por quem administra


class Action(StrEnum):
    """Sempre `recurso.verbo`, com o recurso em `Resource`."""

    UNIT_CREATED = "unit.created"
    UNIT_RENAMED = "unit.renamed"
    UNIT_DEACTIVATED = "unit.deactivated"
    COMPANY_CREATED = "company.created"
    COMPANY_RESTORED = "company.restored"  # veio de um backup, revisado e liberado por ops.quarantine
    ACTIVATION_ISSUED = "activation.issued"
    ACTIVATION_REISSUED = "activation.reissued"
    ACTIVATION_CANCELLED = "activation.cancelled"
    ACTIVATION_ACCEPTED = "activation.accepted"  # o proprietário foi ativado
    INVITATION_ISSUED = "invitation.issued"
    INVITATION_REISSUED = "invitation.reissued"
    INVITATION_CANCELLED = "invitation.cancelled"
    INVITATION_ACCEPTED = "invitation.accepted"
    MEMBERSHIP_CREATED = "membership.created"
    MEMBERSHIP_REACTIVATED = "membership.reactivated"
    MEMBERSHIP_CHANGED = "membership.changed"  # outro perfil
    MEMBERSHIP_DEACTIVATED = "membership.deactivated"
    MEMBERSHIP_UNITS_CHANGED = "membership.units_changed"
    MEMBERSHIP_PERMISSIONS_CHANGED = "membership.permissions_changed"  # custos ou curadoria
    MEMBERSHIP_SESSIONS_CLOSED = "membership.sessions_closed"  # por quem administra, só nesta empresa
    ACCOUNT_ACTIVATED = "account.activated"  # primeira senha definida pelo procedimento local
    CONNECTION_ESTABLISHED = "connection.established"
    CONNECTION_REVOKED = "connection.revoked"
    STORE_LINK_CONFIRMED = "store_link.confirmed"
    STORE_LINK_REMOVED = "store_link.removed"
    DEPOSIT_LINK_CONFIRMED = "deposit_link.confirmed"
    DEPOSIT_LINK_REMOVED = "deposit_link.removed"
    PERSON_LINK_CONFIRMED = "person_link.confirmed"
    PERSON_LINK_REMOVED = "person_link.removed"
    COMPUTER_AUTHORIZED = "computer.authorized"
    COMPUTER_REMOVED = "computer.removed"
    RULES_SAVED = "business_rules.saved"  # o rascunho
    RULES_PUBLISHED = "business_rules.published"
    RULES_DISCARDED = "business_rules.discarded"
    EVENT_SOURCE_REGISTERED = "event_source.registered"
    EVENT_SOURCE_REMOVED = "event_source.removed"
    POS_SETTINGS_CHANGED = "pos_settings.changed"
    OFFER_RULE_SAVED = "offer_rule.saved"  # o rascunho
    OFFER_RULE_PUBLISHED = "offer_rule.published"
    OFFER_RULE_PAUSED = "offer_rule.paused"
    OFFER_RULE_RESUMED = "offer_rule.resumed"
    OFFER_RULE_ARCHIVED = "offer_rule.archived"
    OFFER_SETTINGS_CHANGED = "offer_settings.changed"
    ASSISTANT_SETTINGS_CHANGED = "assistant_settings.changed"
    WEB_SETTINGS_CHANGED = "web_settings.changed"
    ALERT_RULE_SAVED = "alert_rule.saved"  # uma versão nova, ainda parada
    ALERT_RULE_ACTIVATED = "alert_rule.activated"
    ALERT_RULE_PAUSED = "alert_rule.paused"
    ALERT_RULE_ARCHIVED = "alert_rule.archived"
    ALERT_SETTINGS_CHANGED = "alert_settings.changed"
    LEARNING_REQUESTED = "learning.requested"  # uma análise das vendas passadas
    LEARNING_REVIEWED = "learning.reviewed"  # um par aceito, corrigido ou rejeitado
    LEARNING_PUBLISHED = "learning.published"  # as regras das decisões aceitas, de uma vez
    LEARNING_REVERTED = "learning.reverted"
    CONTRIBUTION_SUBMITTED = "contribution.submitted"
    CONTRIBUTION_CORRECTED = "contribution.corrected"  # outra versão, por quem escreveu
    CONTRIBUTION_WITHDRAWN = "contribution.withdrawn"
    CONTRIBUTION_REVIEWED = "contribution.reviewed"  # aceita para a base, devolvida ou recusada
    CONTRIBUTION_EXPORTED = "contribution.exported"  # as aceitas saíram em um arquivo
    LIBRARY_ADDED = "library.added"
    LIBRARY_REPLACED = "library.replaced"  # outra versão, que pode ainda esperar a análise
    LIBRARY_WITHDRAWN = "library.withdrawn"  # os trechos e os vetores foram apagados

    @property
    def resource(self) -> Resource:
        """Sai da própria ação: quem registra não tem como informar um recurso que não combina."""
        return Resource(self.value.partition(".")[0])


class AccountAction(StrEnum):
    """O que entra na trilha da conta, que é da pessoa e não de uma empresa.

    Só as funções do banco a gravam. Uma ação nova entra aqui, na regra `action_known` de
    `account_events`, por uma migração, e na função que a registra.
    """

    SESSION_OPENED = "session.opened"
    COMPANY_CHOSEN = "session.company_chosen"
    SESSION_CLOSED = "session.closed"
    ALL_SESSIONS_CLOSED = "session.all_closed"
    SESSION_REVOKED = "session.revoked"  # o banco encerrou: perfil, vínculo, conta ou empresa mudou
    EMAIL_VERIFIED = "email.verified"
    EMAIL_CHANGE_REQUESTED = "email.change_requested"
    EMAIL_CHANGED = "email.changed"
    FACTOR_ENABLED = "factor.enabled"
    FACTOR_REPLACED = "factor.replaced"  # outro aparelho
    FACTOR_DISABLED = "factor.disabled"
    FACTOR_CONFIRMED = "factor.confirmed"  # apresentado em uma entrada, com sucesso ou não
    CODES_RENEWED = "factor.codes_renewed"
    RECOVERY_CODE_USED = "factor.recovery_used"
    FACTOR_SUSPENDED = "factor.suspended"  # cem recusas seguidas, ou a pessoa perdeu o aparelho
    PASSWORD_CHANGED = "password.changed"  # noqa: S105 (não é uma senha); pela própria pessoa, já dentro
    PASSWORD_RESET = "password.reset"  # noqa: S105 (idem); pelo link de recuperação, com sucesso ou não
    PASSWORD_SUSPENDED = "password.suspended"  # noqa: S105 (idem); recusas demais da senha ou do código
    RESET_SUSPENDED = "password.reset_suspended"  # recusas demais do código, pelo link de recuperação
    NAME_CHANGED = "profile.name_changed"  # pela própria pessoa; os nomes não são gravados


def require_known(action: Action) -> None:
    """Chame antes de usar a ação em um log. A mensagem não repete o valor, que pode ser um dado pessoal."""
    if not isinstance(action, Action):
        raise TypeError("A ação precisa ser um membro de app.access.actions.Action.")
