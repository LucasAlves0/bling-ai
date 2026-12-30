"""Uma pesquisa: procura, abre poucas páginas, guarda por uma hora e desiste no prazo.

O que volta daqui é texto de fora. Ele vai para a tela, com o endereço de onde saiu, e nunca para o modelo, para a base
técnica nem para a memória.
"""

import asyncio
import logging
import time
import uuid
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from app.assistant.contracts import Fault
from app.assistant.cooldown import Cooldown
from app.websearch.contracts import Hit, NothingHeard, SearchEngine, Seen, WebUnavailable
from app.websearch.engines import SearXNG
from app.websearch.excerpt import MOST_CHARS, MOST_TITLE, best, blocks, clean
from app.websearch.fetch import NotRead, Page, Reader, checked

logger = logging.getLogger("uvicorn.error")

HITS, READS = 8, 3  # os endereços pedidos ao buscador, e os que são abertos
SHOWN = 4
SECONDS, ENGINE_SECONDS = 14.0, 6.0
KEPT_SECONDS, MOST_KEPT = 3600.0, 200


@dataclass(frozen=True)
class Reference:
    url: str
    site: str
    title: str
    excerpt: str
    seen: Seen
    at: datetime  # quando esta aplicação a abriu, ou quando o buscador a mostrou


@dataclass(frozen=True)
class Found:
    query: str
    engine: str
    simulated: bool
    references: tuple[Reference, ...]
    cost: int = 0
    cached: bool = False

    @property
    def read(self) -> int:
        return sum(one.seen is Seen.READ for one in self.references)


class WebSearch:
    def __init__(
        self,
        engines: Sequence[SearchEngine],
        reader: Reader | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not engines:
            raise ValueError("Sem um mecanismo não há pesquisa.")
        self._engines, self._reader = tuple(engines), reader or Reader()
        self._now, self._clock = now, clock
        self._cooldown = Cooldown(clock)
        self._kept: OrderedDict[tuple[uuid.UUID, str], tuple[float, Found]] = OrderedDict()

    @property
    def simulated(self) -> bool:
        return any(one.simulated for one in self._engines)

    async def look(self, company: uuid.UUID, query: str, still: Callable[[], Awaitable[None]] | None = None) -> Found:
        """`company` separa o que cada empresa pesquisou: nem o tempo de resposta diz a uma o que a outra procurou."""
        key, moment = (company, query), self._clock()
        if (kept := self._kept.get(key)) and moment - kept[0] < KEPT_SECONDS:
            return replace(kept[1], cost=0, cached=True)
        started = time.monotonic()
        engine, hits, left = None, (), SECONDS
        for one in self._engines:
            if self._cooldown.resting(one.name) or left <= 0:
                continue
            if still is not None:  # a permissão pode ter saído enquanto o mecanismo anterior não respondia
                await still()
            try:
                async with asyncio.timeout(min(ENGINE_SECONDS, left)):
                    hits = await one.search(query, HITS)
            except (WebUnavailable, TimeoutError) as exc:
                if not isinstance(exc, NothingHeard):  # uma empresa com perguntas sem resposta não o tira das outras
                    self._cooldown.failed(one.name, Fault.UNREACHABLE)
                # O motivo é desta aplicação, e as palavras pesquisadas não vão para o registro.
                logger.warning("Pesquisa na internet: %s falhou (%s).", one.name, type(exc).__name__)
                left = SECONDS - (time.monotonic() - started)
                continue
            self._cooldown.worked(one.name)
            engine = one
            break
        if engine is None:
            raise WebUnavailable("nenhum mecanismo respondeu")
        left = SECONDS - (time.monotonic() - started)
        read, whole = await self._read(query, _usable(hits), max(left, 1.0), still)
        found = Found(query, engine.name, engine.simulated, read, engine.price)
        logger.info(
            "Pesquisa na internet: %d resultados e %d páginas lidas em %.1f s.",
            len(hits), found.read, time.monotonic() - started,
        )  # fmt: skip
        if whole:
            self._kept[key] = (moment, found)
            self._kept.move_to_end(key)
        while len(self._kept) > MOST_KEPT:
            self._kept.popitem(last=False)
        return found

    async def _read(
        self, query: str, hits: Sequence[Hit], seconds: float, still: Callable[[], Awaitable[None]] | None
    ) -> tuple[tuple[Reference, ...], bool]:
        """O que foi achado, e se vale guardar: uma rede que falhou agora pode voltar no minuto seguinte."""
        if still is not None and hits:
            await still()
        opened = [asyncio.create_task(self._open(one, query)) for one in hits[:READS]]
        try:
            if opened:
                await asyncio.wait(opened, timeout=seconds)
        finally:  # também se a pessoa desistiu: nenhuma página continua sendo lida depois
            for one in opened:
                one.cancel()
            await asyncio.gather(*opened, return_exceptions=True)
        found: list[Reference] = []
        failed = 0
        for place, hit in enumerate(hits):
            if place < len(opened):
                task = opened[place]
                why = "prazo" if task.cancelled() else task.exception()
                if why is None:
                    if read := task.result():
                        found.append(read)
                    continue  # aberta e sem o assunto: o que o buscador disse dela não se confirmou
                failed += str(why) in ("prazo", "sem resposta")
            if listed := self._listed(hit, query):
                found.append(listed)
        # As abertas primeiro: o trecho delas foi lido na página, e não no buscador.
        found.sort(key=lambda one: one.seen is not Seen.READ)
        found = found[:SHOWN]
        return tuple(found), not failed or any(one.seen is Seen.READ for one in found)

    async def _open(self, hit: Hit, query: str) -> Reference | None:
        """None: a página foi aberta e não fala do que foi pedido. NotRead: não foi aberta."""
        page = await self._reader.read(hit.url)
        # Ler e comparar ocupa o processador: fora do laço, uma página ruim não atrasa as outras pessoas.
        title, excerpt = await asyncio.to_thread(_told, page, query)
        if excerpt is None:
            return None
        title = title or clean(hit.title, MOST_TITLE)
        return Reference(page.url, checked(page.url)[0], title, excerpt, Seen.READ, self._now())

    def _listed(self, hit: Hit, query: str) -> Reference | None:
        """Do que não foi aberto, só o que o próprio buscador mostrou, e só se falar do que foi pedido."""
        said = clean(hit.snippet, MOST_CHARS)
        if best([said], query) is None:
            return None
        return Reference(
            hit.url, checked(hit.url)[0], clean(hit.title, MOST_TITLE), said, Seen.LISTED, self._now()
        )  # fmt: skip


def _told(page: Page, query: str) -> tuple[str, str | None]:
    title, found = blocks(page.text, page.html)
    return title, best(found, query)


def own(address: str) -> WebSearch | None:
    """O buscador de quem opera o servidor. Ter o serviço não liga nada: quem liga é o proprietário de cada empresa."""
    return WebSearch([SearXNG(address)]) if address else None


def _usable(hits: Sequence[Hit]) -> list[Hit]:
    """Só endereços públicos, sem repetir, e no máximo dois do mesmo site: três cópias não são três fontes."""
    found: list[Hit] = []
    sites: list[str] = []
    for one in hits:
        try:
            host, path = checked(one.url)
        except NotRead:
            continue
        url = f"https://{host}{path}"
        if sites.count(host) < 2 and all(url != other.url for other in found):
            sites.append(host)
            found.append(replace(one, url=url))
    return found
