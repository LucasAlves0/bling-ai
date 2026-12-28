"""Que modelo responde. Sempre a mesma escolha para a mesma situação, e nunca um que a empresa não aprovou.

A ordem é a da empresa. Um modelo só é pulado por um motivo desta lista, e a resposta diz qual foi.
"""

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from enum import StrEnum

from app.assistant.catalog import Model, Status
from app.assistant.contracts import Capability
from app.assistant.ledger import REFUSALS, ceiling
from app.assistant.settings import Grant, Policy
from app.assistant.streaming import AnswerFailed, Failure

VERSION = 1  # das regras abaixo. Fica em cada resposta: mudar uma regra é outra versão

GONE = "O modelo escolhido não está mais disponível. Escolha outro ou use o modo automático."
_CANNOT = {
    Capability.IMAGES: "ler imagens",
    Capability.TOOLS: "consultar os dados da loja",
}


class Why(StrEnum):
    """Por que um modelo aprovado ficou de fora. Os três primeiros são da instalação, e não da pergunta."""

    NO_PROVIDER = "sem_provedor"
    RETIRED = "aposentado"
    NO_PRICE = "sem_preco"
    CAPABILITY = "capacidade"
    CONTEXT = "contexto"
    BUDGET = "orcamento"
    RESTING = "instavel"
    REFUSED = "recusou"


@dataclass(frozen=True)
class Load:
    """O tamanho de uma pergunta já montada. O limite de custo é o da empresa, por pergunta."""

    size: int
    max_output_tokens: int
    limit: int | None = None

    def misfit(self, model: Model) -> Why | None:
        """O que já se sabe antes de reservar. Quem decide de verdade, com o que já foi gasto, é o banco."""
        try:
            most = ceiling(model, self.size, self.max_output_tokens)
        except AnswerFailed:
            return Why.CONTEXT
        return Why.BUDGET if self.limit is not None and most > self.limit else None


def missing(catalog: Mapping[str, Model], providers: Collection[str], policy: Policy) -> tuple[tuple[Model, Why], ...]:
    """Os aprovados que este servidor não consegue usar, e por quê."""
    found = []
    for model in (catalog[key] for key in policy.models if key in catalog):
        if model.status is not Status.ACTIVE:
            found.append((model, Why.RETIRED))
        elif model.price is None:
            found.append((model, Why.NO_PRICE))
        elif model.provider not in providers:
            found.append((model, Why.NO_PROVIDER))
    return tuple(found)


def passed_over(models: tuple[Model, ...], needs: Collection[Capability], load: Load) -> dict[str, Why | None]:
    """Cada modelo, na ordem da empresa, com o que impede esta pergunta de usá-lo. None é nada."""
    return {one.key: Why.CAPABILITY if one.lacks(needs) else load.misfit(one) for one in models}


def available(catalog: Mapping[str, Model], providers: Collection[str], policy: Policy) -> tuple[Model, ...]:
    """Os aprovados pela empresa que este servidor consegue usar agora, na ordem dela."""
    found = (catalog.get(key) for key in policy.models)
    usable = (one for one in found if one and one.status is Status.ACTIVE and one.price is not None)
    return tuple(one for one in usable if one.provider in providers)


def choose(
    models: tuple[Model, ...],
    policy: Policy,
    needs: Collection[Capability],
    choice: str | None = None,
    grant: Grant | None = None,
    load: Load | None = None,
) -> tuple[Model, ...]:
    """O modelo que responde e, se a empresa deixou, os que podem substituí-lo.

    Quem escolhe um modelo recebe a resposta dele ou uma explicação, e nunca a de outro. `grant` é o que valia quando a
    pergunta começou: o que saiu desde então não volta para ela, mesmo aprovado de novo.
    """
    grant = grant or policy.grant
    if not policy.honours(grant):
        raise AnswerFailed(Failure.OFF)
    models = tuple(one for one in models if policy.honours(grant, one.key))
    if choice is not None:
        chosen = next((one for one in models if one.key == choice), None)
        if chosen is None:
            raise AnswerFailed(Failure.NO_MODEL, GONE)
        if lacking := chosen.lacks(needs):
            raise AnswerFailed(
                Failure.NO_MODEL, f"{chosen.label} não consegue {_said(lacking)}. Escolha outro ou use o automático."
            )
        if load and load.misfit(chosen):
            raise AnswerFailed(Failure.BUDGET, REFUSALS["question"])
        return (chosen,)
    able = tuple(one for one in models if not one.lacks(needs))
    if not able:
        if not models:
            raise AnswerFailed(Failure.NO_MODEL)
        lacking = frozenset.intersection(*(one.lacks(needs) for one in models)) or frozenset(needs)
        raise AnswerFailed(Failure.NO_MODEL, f"Nenhum modelo aprovado consegue {_said(lacking)}.")
    if load:
        able = tuple(one for one in able if load.misfit(one) is None)
        if not able:
            raise AnswerFailed(Failure.BUDGET, REFUSALS["question"])
    return able if policy.fallback else able[:1]


def _said(lacking: Collection[Capability]) -> str:
    return " e ".join(_CANNOT[one] for one in sorted(lacking))
