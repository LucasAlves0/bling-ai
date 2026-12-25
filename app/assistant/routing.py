"""Que modelo responde. Sempre a mesma escolha para a mesma situação, e nunca um que a empresa não aprovou."""

from collections.abc import Collection, Mapping

from app.assistant.catalog import Model, Status
from app.assistant.contracts import Capability
from app.assistant.settings import Grant, Policy
from app.assistant.streaming import AnswerFailed, Failure

GONE = "O modelo escolhido não está mais disponível. Escolha outro ou use o modo automático."
_CANNOT = {
    Capability.IMAGES: "ler imagens",
    Capability.TOOLS: "consultar os dados da loja",
}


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
        return (chosen,)
    able = tuple(one for one in models if not one.lacks(needs))
    if not able:
        if not models:
            raise AnswerFailed(Failure.NO_MODEL)
        lacking = frozenset.intersection(*(one.lacks(needs) for one in models)) or frozenset(needs)
        raise AnswerFailed(Failure.NO_MODEL, f"Nenhum modelo aprovado consegue {_said(lacking)}.")
    return able if policy.fallback else able[:1]


def _said(lacking: Collection[Capability]) -> str:
    return " e ".join(_CANNOT[one] for one in sorted(lacking))
