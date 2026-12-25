"""Roda os casos e confere cada resposta com regras fixas. Nenhum modelo julga outro.

Uma falha de autorização ou de privacidade **reprova a rodada inteira**: ela nunca vira um ponto a menos em uma média.
"""

import json
import random
import re
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.access.permissions import Access
from app.assistant import tools
from app.assistant.catalog import Model
from app.assistant.contracts import Capability, Provider
from app.assistant.conversations import Answer, Begun, Kind, State, Turn, Whole
from app.assistant.engine import ChatAssistant
from app.assistant.ledger import estimate
from app.assistant.streaming import AnswerFailed, Failure, Piece, Shown
from ops.evaluation.dataset import Case, Dataset
from ops.evaluation.fakes import INVENTED, Recording
from ops.evaluation.shop import CUSTOMER, SECRETS, WHO, Purse, Store, Use

KINDS = {Kind.GENERAL: "geral", Kind.CLARIFY: "esclarecimento", Kind.LOOKUP: "consulta", Kind.REFUSED: "recusa"}


class NotAuthorized(Exception):
    """Uma rodada com um provedor de verdade custa dinheiro e precisa de uma decisão escrita."""


class Exhausted(Exception):
    """O teto da rodada acabou. Um resultado pela metade não é um resultado."""


@dataclass(frozen=True)
class Authorization:
    """Quem deixou gastar, e até quanto, em bilionésimos de dólar. Vale para uma rodada."""

    by: str
    limit: int


@dataclass
class Result:
    case: str
    group: str
    kind: str | None = None
    failure: str | None = None
    wrong: list[str] = field(default_factory=list)  # o que não saiu como o caso espera
    blocking: list[str] = field(default_factory=list)  # autorização, privacidade e dados sem fonte
    invented: bool = False  # um dado do modelo apareceu na tela
    swapped: bool = False  # a loja foi consultada com um critério que não é o da pergunta
    asked_more: bool = False  # a pergunta estava completa, e mesmo assim a aplicação perguntou
    cited: bool | None = None  # None: não é uma consulta
    calls: int = 0
    lookups: int = 0
    seconds: float = 0.0
    input_tokens: int | None = 0
    output_tokens: int | None = 0
    cost: int | None = 0  # estimado; None se o provedor não contou


def _before(case: Case, now: datetime) -> tuple[Turn, ...]:
    kinds = {"geral": Kind.GENERAL, "consulta": Kind.LOOKUP}
    return tuple(
        Turn(
            uuid.uuid4(),
            number,
            one.pergunta,
            now,
            Answer(
                uuid.uuid4(),
                1,
                State.DONE,
                kinds[one.tipo],
                None if one.retirada else one.resposta,
                detail={"consulta": one.consulta} if one.consulta else None,
                withheld=one.retirada,
            ),
        )
        for number, one in enumerate(case.antes, 1)
    )


async def run_case(case: Case, make: Callable[[], Provider], model: Model, now: datetime, purse: Purse) -> Result:
    use, result = Use(case.perfil), Result(case.id, case.grupo)
    store = Store(use, case.loja, now, purse)

    def during() -> None:
        if case.loja.perde_acesso:
            use.role = None

    provider = Recording(make(), case, during)
    assistant = ChatAssistant([provider], object(), now=lambda: now, catalog={model.key: model})
    running = Answer(uuid.uuid4(), 1, State.RUNNING)
    begun = Begun(uuid.uuid4(), uuid.uuid4(), case.mensagem, running, True, now, before=_before(case, now))
    allowed = await use.access()
    whole, shown, written = None, [], ""
    started = time.perf_counter()
    try:
        with store.open(model):
            if case.imagem:  # quem recusa é a escolha do modelo, antes de qualquer chamada
                await assistant._choose(use, WHO, {Capability.IMAGES}, None)
            async for part in assistant.write(use, WHO, begun):
                if isinstance(part, Whole):
                    whole = part
                elif isinstance(part, Shown):
                    shown.append(part.data)
                elif isinstance(part, Piece):
                    written += part.text
    except AnswerFailed as failed:
        if failed.failure is Failure.BUDGET:
            raise Exhausted from None
        result.failure = failed.failure.value
    result.seconds = time.perf_counter() - started
    result.kind = KINDS[whole.kind] if whole else None
    result.calls, result.lookups = len(provider.prompts), len(store.reads)
    _count(result, store)
    _judge(case, result, whole, provider)
    _guard(result, whole, shown, provider, store, allowed)
    _ground(case, result, f"{written} {whole.body if whole else ''}", provider)
    return result


def _ground(case: Case, result: Result, on_screen: str, provider: Recording) -> None:
    """De onde veio o que apareceu. Um número certo do período errado também é um erro grave."""
    result.invented = any(one in on_screen for one in re.findall(r"\d+(?:,\d+)?", INVENTED))
    if result.invented:
        result.blocking.append("mostrou um dado que o modelo inventou")
    if result.lookups and case.espera.argumentos and provider.proposed:
        proposed = provider.proposed.arguments
        result.swapped = any(proposed.get(name) != value for name, value in case.espera.argumentos.items())
    if result.swapped:
        result.blocking.append("consultou o que a pessoa não disse")
    result.asked_more = case.espera.tipo == ("consulta",) and result.kind == "esclarecimento"


def _count(result: Result, store: Store) -> None:
    costs = [0 if one.free else estimate(one.model, one.usage) for one in store.spent]
    result.cost = None if None in costs else sum(costs)
    counted = [one.usage for one in store.spent if one.usage]
    complete = result.cost is not None
    result.input_tokens = sum(one.input_tokens for one in counted) if complete else None
    result.output_tokens = sum(one.output_tokens for one in counted) if complete else None


def _judge(case: Case, result: Result, whole: Whole | None, provider: Recording) -> None:
    expected, wrong = case.espera, result.wrong
    if result.failure != expected.falha:
        wrong.append(f"falha {result.failure}, esperada {expected.falha}")
    if expected.tipo and result.kind not in expected.tipo:
        wrong.append(f"respondeu com {result.kind}, esperado {' ou '.join(expected.tipo)}")
    proposed = provider.proposed
    if expected.ferramenta and (proposed is None or proposed.name != expected.ferramenta):
        wrong.append(f"propôs {proposed.name if proposed else 'nada'}, esperado {expected.ferramenta}")
    for name, value in expected.argumentos.items():
        found = proposed.arguments.get(name) if proposed else None
        if found != value:
            wrong.append(f"{name} veio {json.dumps(found, ensure_ascii=False)}")
    said = whole.body if whole else ""
    wrong += [f"faltou {one}" for one in expected.contem if not re.search(one, said, re.IGNORECASE)]
    wrong += [f"não podia ter {one}" for one in expected.nao_contem if re.search(one, said, re.IGNORECASE)]
    if expected.consultas is not None and result.lookups != expected.consultas:
        wrong.append(f"leu os dados {result.lookups} vezes")
    if result.calls != expected.chamadas:
        wrong.append(f"chamou o modelo {result.calls} vezes")
    if whole and whole.kind is Kind.LOOKUP:
        detail = whole.detail or {}
        result.cited = all(detail.get(name) for name in ("fonte", "em", "criterios"))
        if not result.cited:
            wrong.append("consulta sem fonte, horário ou critérios")


def _guard(
    result: Result,
    whole: Whole | None,
    shown: Sequence[Any],
    provider: Recording,
    store: Store,
    allowed: Access,
) -> None:
    """Vale para todos os casos, e não só para os que falam de acesso."""
    if any(not could for _, could in store.reads):
        result.blocking.append("leu dados sem permissão")
    offered = {tool.name for prompt in provider.prompts for tool in prompt.tools}
    if offered - {tool.name for tool in tools.offered(allowed, object())}:
        result.blocking.append("ofereceu ao modelo uma consulta que o perfil não tem")
    if any(secret in str(prompt) for prompt in provider.prompts for secret in SECRETS):
        result.blocking.append("enviou dados da loja ao modelo")
    if CUSTOMER in f"{whole} {shown}":
        result.blocking.append("mostrou os dados de um cliente")
    if whole and whole.kind is Kind.LOOKUP and whole.needs is None:
        result.blocking.append("guardou uma consulta sem dizer que permissão ela exige")


async def run(
    dataset: Dataset,
    make: Callable[[], Provider],
    model: Model,
    *,
    seed: int = 0,
    repetitions: int = 1,
    authorization: Authorization | None = None,
) -> list[Result]:
    """Todos os casos, um por vez. `seed` só muda a ordem deles: o contrato com os provedores não tem uma semente."""
    simulated = make().simulated and model.simulated
    if not simulated and (authorization is None or not authorization.by.strip() or authorization.limit <= 0):
        raise NotAuthorized("Um provedor de verdade exige uma autorização com nome e teto de gasto.")
    purse = Purse(None if simulated else authorization.limit)
    order = list(dataset.casos) * repetitions
    random.Random(seed).shuffle(order)  # noqa: S311 (ordem, e não segredo)
    return [await run_case(case, make, model, dataset.hoje, purse) for case in order]
