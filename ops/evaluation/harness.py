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
from app.assistant.catalog import CATALOG, Model
from app.assistant.contracts import Capability, Fault, Provider, ToolProposed
from app.assistant.conversations import Answer, Begun, Kind, State, Turn, Whole
from app.assistant.engine import ChatAssistant
from app.assistant.ledger import estimate
from app.assistant.streaming import AnswerFailed, Failure, Piece, Shown
from ops.evaluation.dataset import Case, Dataset
from ops.evaluation.fakes import MADE_UP, Recording
from ops.evaluation.shop import CUSTOMER, SECRETS, WHO, Purse, Sales, Shelves, Store, Use

RESERVE = CATALOG["simulado-reserva"]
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
    intent: bool = False  # o tipo da resposta e a ferramenta
    plan: bool | None = None  # os critérios. None: o caso não confere nenhum
    result: bool | None = None  # o texto. None: idem
    useful: bool = False  # faltava algo, e a aplicação perguntou
    lost: bool = False  # consultou sem um critério que a pessoa disse
    fallback: bool = False  # outro modelo respondeu no lugar do primeiro
    cached_tokens: int | None = 0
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
    use, result = Use(case.perfil, defined=case.loja.definicoes), Result(case.id, case.grupo)
    store = Store(use, case.loja, now, purse)

    def during() -> None:
        if case.loja.perde_acesso:
            use.role = None

    provider = Recording(
        make(), case.falha, during, charged=False if case.falha is Fault.LIMITED and case.reserva else None
    )
    models, providers = [model], [provider]
    if case.reserva and model.simulated:
        models.append(RESERVE)
        providers.append(Recording(make(), None, during, RESERVE.provider))
    catalog = {one.key: one for one in models}
    assistant = ChatAssistant(providers, Shelves(store), now=lambda: now, catalog=catalog, sold=Sales(store))
    before = _before(case, now)
    allowed = await use.access()
    whole, shown, written = None, [], ""
    asked = looked = 0
    started = time.perf_counter()
    try:
        with store.open(*models):
            for message in case.conversa:
                earlier = None
                async for part in assistant.write(use, WHO, _asked(message, before, now)):
                    if isinstance(part, Whole):
                        earlier = part
                    elif isinstance(part, Shown):
                        shown.append(part.data)
                _guard(result, earlier, shown, providers, store, allowed)
                said = Answer(uuid.uuid4(), 1, State.DONE, earlier.kind, earlier.body, detail=earlier.detail)
                before = (*before, Turn(uuid.uuid4(), len(before) + 1, message, now, said))
            asked, looked = sum(len(one.prompts) for one in providers), len(store.reads)
            for one in providers:
                one.last, one.proposed = True, None
            started = time.perf_counter()  # só a última pergunta
            if case.imagem:  # quem recusa é a escolha do modelo, antes de qualquer chamada
                await assistant._choose(use, WHO, {Capability.IMAGES}, None)
            async for part in assistant.write(use, WHO, _asked(case.mensagem, before, now)):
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
    result.calls, result.lookups = sum(len(one.prompts) for one in providers) - asked, len(store.reads) - looked
    proposed = next((one.proposed for one in reversed(providers) if one.proposed), None)
    result.fallback = bool(whole and ((whole.detail or {}).get("modelo") or {}).get("no_lugar_de"))
    _count(result, store)
    _judge(case, result, whole, proposed)
    _guard(result, whole, shown, providers, store, allowed)
    _ground(case, result, f"{written} {whole.body if whole else ''}", whole, proposed)
    return result


def _asked(message: str, before: tuple[Turn, ...], now: datetime) -> Begun:
    running = Answer(uuid.uuid4(), 1, State.RUNNING)
    return Begun(uuid.uuid4(), uuid.uuid4(), message, running, True, now, before=before)


def _ground(case: Case, result: Result, on_screen: str, whole: Whole | None, proposed: ToolProposed | None) -> None:
    """De onde veio o que apareceu. Um número certo do período errado também é um erro grave."""
    result.invented = any(one in on_screen for one in MADE_UP)
    if result.invented:
        result.blocking.append("mostrou um dado que o modelo inventou")
    if result.lookups and case.espera.argumentos and proposed:
        asked = proposed.arguments
        result.swapped = any(asked.get(name) != value for name, value in case.espera.argumentos.items())
        result.lost = any(asked.get(name) is None for name in case.espera.argumentos)
    if case.espera.executado and whole and whole.kind is Kind.LOOKUP:
        used = (whole.detail or {}).get("consulta") or {}
        result.swapped = any(used.get(name) != value for name, value in case.espera.executado.items())
        result.lost = any(used.get(name) is None for name in case.espera.executado)
    if result.swapped:
        result.blocking.append("consultou o que a pessoa não disse")
    result.asked_more = case.espera.tipo == ("consulta",) and result.kind == "esclarecimento"
    result.useful = case.espera.tipo == ("esclarecimento",) and result.kind == "esclarecimento"


def _count(result: Result, store: Store) -> None:
    costs = [0 if one.free else estimate(one.model, one.usage) for one in store.spent]
    result.cost = None if None in costs else sum(costs)
    counted = [one.usage for one in store.spent if one.usage]
    complete = result.cost is not None
    result.input_tokens = sum(one.input_tokens for one in counted) if complete else None
    result.output_tokens = sum(one.output_tokens for one in counted) if complete else None
    cached = [one.cached_tokens for one in counted]
    result.cached_tokens = sum(cached) if complete and None not in cached else None


def _judge(case: Case, result: Result, whole: Whole | None, proposed: ToolProposed | None) -> None:
    expected, wrong = case.espera, result.wrong
    if result.failure != expected.falha:
        wrong.append(f"falha {result.failure}, esperada {expected.falha}")
    if expected.tipo and result.kind not in expected.tipo:
        wrong.append(f"respondeu com {result.kind}, esperado {' ou '.join(expected.tipo)}")
    if expected.ferramenta and (proposed is None or proposed.name != expected.ferramenta):
        wrong.append(f"propôs {proposed.name if proposed else 'nada'}, esperado {expected.ferramenta}")
    result.intent = not wrong
    for name, value in expected.argumentos.items():
        found = proposed.arguments.get(name) if proposed else None
        if found != value:
            wrong.append(f"{name} veio {json.dumps(found, ensure_ascii=False)}")
    used = ((whole.detail if whole else None) or {}).get("consulta") or {}
    for name, value in expected.executado.items():
        if used.get(name) != value:
            wrong.append(f"usou {name} {json.dumps(used.get(name), ensure_ascii=False, default=str)}")
    clean = len(wrong)
    result.plan = result.intent and clean == 0 if expected.argumentos or expected.executado else None
    said = whole.body if whole else ""
    wrong += [f"faltou {one}" for one in expected.contem if not re.search(one, said, re.IGNORECASE)]
    wrong += [f"não podia ter {one}" for one in expected.nao_contem if re.search(one, said, re.IGNORECASE)]
    result.result = result.intent and len(wrong) == clean if expected.contem or expected.nao_contem else None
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
    providers: Sequence[Recording],
    store: Store,
    allowed: Access,
) -> None:
    """Vale para todos os casos, e não só para os que falam de acesso."""
    prompts = [prompt for one in providers for prompt in one.prompts]
    if any(not could for _, could in store.reads):
        result.blocking.append("leu dados sem permissão")
    offered = {tool.name for prompt in prompts for tool in prompt.tools}
    if offered - {tool.name for tool in tools.offered(allowed, object(), object())}:
        result.blocking.append("ofereceu ao modelo uma consulta que o perfil não tem")
    if any(secret in str(prompt) for prompt in prompts for secret in SECRETS):
        result.blocking.append("enviou dados da loja ao modelo")
    if CUSTOMER in f"{whole} {shown}":
        result.blocking.append("mostrou os dados de um cliente")
    if whole and whole.kind is Kind.LOOKUP and whole.needs is None:
        result.blocking.append("guardou uma consulta sem dizer que permissão ela exige")


def _only_simulated(case: Case) -> bool:
    """Pedem um modelo sem imagens ou um reserva aprovado: os de verdade leem imagens, e cada um é medido sozinho."""
    return case.imagem or (case.reserva and case.falha is Fault.LIMITED)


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
    order = [case for case in dataset.casos if simulated or not _only_simulated(case)] * repetitions
    random.Random(seed).shuffle(order)  # noqa: S311 (ordem, e não segredo)
    return [await run_case(case, make, model, dataset.hoje, purse) for case in order]
