"""Catálogo fechado do que pode entrar na trilha administrativa.

Um formato não bastava: `nome.sobrenome` também o respeita. Só o que está escrito aqui é aceito, pelo
código e pelo PostgreSQL.

Para acrescentar uma ação, no mesmo PR da operação que a usa: um membro em `Action`, o recurso em
`Resource`, se for novo, e uma migração que troque a regra `action_known`, como a 0006. Um teste
falha se o banco e este arquivo não tiverem a mesma lista.
"""

from enum import StrEnum


class Resource(StrEnum):
    UNIT = "unit"


class Action(StrEnum):
    """Sempre `recurso.verbo`, com o recurso em `Resource`."""

    UNIT_CREATED = "unit.created"
    UNIT_RENAMED = "unit.renamed"
    UNIT_DEACTIVATED = "unit.deactivated"

    @property
    def resource(self) -> Resource:
        """Sai da própria ação: quem registra não tem como informar um recurso que não combina."""
        return Resource(self.value.partition(".")[0])


def require_known(action: Action) -> None:
    """Chame antes de usar a ação em um log. A mensagem não repete o valor, que pode ser um dado pessoal."""
    if not isinstance(action, Action):
        raise TypeError("A ação precisa ser um membro de app.access.actions.Action.")
