"""As conexões no PostgreSQL: valem depois de reiniciar e em todos os processos da API.

As regras de concorrência estão nas funções da migração 0022. Aqui os segredos são cifrados antes de sair e abertos
depois de voltar. Nenhuma transação fica aberta enquanto o Bling responde.
"""

import asyncio
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import replace
from datetime import UTC, datetime
from functools import cache
from typing import Any

from mcp.client.auth import AuthorizationCodeResult
from sqlalchemy import Row, TextClause, bindparam, select, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.types import Text

from app.access.actions import Action
from app.access.audit import audited
from app.access.context import Entrance, Identity, SessionMark, member_transaction
from app.access.sessions import limits
from app.access.tokens import hash_token
from app.config import AccessSettings
from app.database.engine import Database
from app.database.errors import DatabaseUnavailable
from app.database.models import BlingConnection, BlingCredential, BlingHealth
from app.integrations.codes import Connector, FailureCode, SecretsUnavailable
from app.integrations.contracts import (
    AccountMismatch,
    AttemptView,
    Authorization,
    Call,
    Discard,
    Health,
    Link,
    RemoteRevocation,
    Renewal,
    RenewalUnresolved,
    RenewalUnsent,
    Signal,
    StarterLost,
    Superseded,
    Withdrawn,
)
from app.integrations.resilience import PATIENCE_SECONDS, Lane, Turn, interval
from app.integrations.secrets import ConnectionKeys, Kind, Owner
from app.mcp_auth import AuthorizationDenied, RenewalLost

logger = logging.getLogger("uvicorn.error")

# Toda a tentativa, da descoberta à última leitura. A pessoa tem menos do que isso para autorizar.
ATTEMPT_SECONDS = 420
# Mais do que uma renovação pode levar (RENEWAL_TIMEOUT_SECONDS). Quem passa disso parou no meio, e o código dele não
# é usado de novo.
RENEWAL_LEASE_SECONDS = 60
_WAIT_SECONDS = 0.2
_SAVE_TRIES = 5


class DatabaseConnections:
    def __init__(
        self,
        database: Callable[[], Database | None],
        settings: AccessSettings,
        keys: ConnectionKeys,
        connector: Connector = Connector.BLING_MCP,
        enter: Entrance = member_transaction,
    ) -> None:
        self._find_database, self._settings, self._keys, self._connector = database, settings, keys, connector
        self._enter = enter
        self._renewing: set[asyncio.Task[Authorization]] = set()

    @property
    def _database(self) -> Database:
        database = self._find_database()
        if database is None:
            raise DatabaseUnavailable()
        return database

    async def close(self) -> None:
        """Ao parar: espera as renovações em andamento, porque o código anterior já pode não valer mais."""
        await asyncio.gather(*self._renewing, return_exceptions=True)

    async def _ask(self, who: Identity, call: str, **values: Any) -> Row:
        """Uma função do banco, dentro da empresa de quem pede."""
        async with self._enter(self._database, who) as session:
            return (await session.execute(_statement(call), values)).one()

    async def _tell(self, call: str, **values: Any) -> Row:
        """Uma função que reconhece o trabalho pelo identificador, e não pela pessoa."""
        async with self._database.transaction() as session:
            return (await session.execute(_statement(call), values)).one()

    def _owner(self, who: Identity, subject: object = "") -> Owner:
        return Owner(who.company_id, self._connector, str(subject or ""))

    def _seal(self, owner: Owner, value: Authorization) -> dict[str, Any]:
        refresh = value.refresh_token
        return {
            "key": self._keys.require(),
            "access": self._keys.seal(owner, Kind.ACCESS, value.access_token),
            "refresh": None if refresh is None else self._keys.seal(owner, Kind.REFRESH, refresh),
            "client": self._keys.seal(owner, Kind.CLIENT, value.client),
        }

    def _open(self, owner: Owner, link: Any, sealed: Any) -> Authorization:
        version, refresh = sealed.key_version, sealed.refresh
        return Authorization(
            access_token=self._keys.open(owner, Kind.ACCESS, version, sealed.access),
            refresh_token=None if refresh is None else self._keys.open(owner, Kind.REFRESH, version, refresh),
            client=self._keys.open(owner, Kind.CLIENT, version, sealed.client),
            token_endpoint=link.token_endpoint,
            revocation_endpoint=link.revocation_endpoint,
            resource=link.resource,
            scopes=frozenset(link.scopes),
            expires_at=link.expires_at,
            account_id=link.account_id,
            generation=link.generation,
            version=link.version,
        )

    # --- a autorização ------------------------------------------------------------

    def _own(self, table: type, who: Identity):
        # O banco já filtra pela empresa do contexto. A condição repete a intenção onde ela é lida.
        return select(table).where(table.company_id == who.company_id, table.connector == self._connector.value)

    async def _find(self, who: Identity) -> BlingConnection | None:
        async with self._enter(self._database, who) as session:
            return await session.scalar(self._own(BlingConnection, who))

    async def link(self, who: Identity) -> Link | None:
        found = await self._find(who)
        if found is None:
            return None
        return Link(
            generation=found.generation,
            active=found.status == "active",
            account_id=found.account_id,
            expires_at=found.expires_at,
            connected_at=found.connected_at,
            changed_at=found.ended_at or found.connected_at,
            remote_revocation=RemoteRevocation(found.remote_revocation) if found.remote_revocation else None,
            scopes=frozenset(found.scopes),
            renewing=found.renewal_until is not None and found.renewal_until > datetime.now(UTC),
        )

    async def load(self, who: Identity) -> Authorization | None:
        async with self._enter(self._database, who) as session:
            # Em uma consulta só, os dados e os segredos são sempre da mesma versão.
            both = select(BlingConnection, BlingCredential).join(BlingCredential)
            found = (
                await session.execute(
                    both.where(
                        BlingConnection.company_id == who.company_id,
                        BlingConnection.connector == self._connector.value,
                        BlingConnection.status == "active",
                    )
                )
            ).one_or_none()
        if found is None:
            return None
        link, sealed = found
        return self._open(self._owner(who, link.account_id), link, sealed)

    async def renew(
        self, who: Identity, used: Authorization, renewal: Renewal, discard: Discard | None = None
    ) -> Authorization:
        limit = time.monotonic() + RENEWAL_LEASE_SECONDS
        while True:
            lease = uuid.uuid4()
            turn = (
                await self._ask(
                    who,
                    "begin_bling_renewal(:connector, :generation, :version, :lease, :seconds) AS turn",
                    connector=self._connector.value,
                    generation=used.generation,
                    version=used.version,
                    lease=lease,
                    seconds=RENEWAL_LEASE_SECONDS,
                )
            ).turn
            if turn == "granted":
                # Em uma tarefa própria: quem desiste da consulta não interrompe a troca pela metade.
                task = asyncio.create_task(self._renew(who, used, renewal, discard, lease))
                self._renewing.add(task)
                task.add_done_callback(self._renewing.discard)
                return await asyncio.shield(task)
            if turn == "renewed":
                current = await self.load(who)
                if current is None or current.generation != used.generation:
                    raise Superseded()
                return current
            if turn == "lost":
                raise RenewalLost()
            if turn != "busy":
                raise Superseded()
            if time.monotonic() > limit:
                raise RenewalUnresolved()
            await asyncio.sleep(_WAIT_SECONDS)

    async def _renew(
        self, who: Identity, used: Authorization, renewal: Renewal, discard: Discard | None, lease: uuid.UUID
    ) -> Authorization:
        sent = False
        try:
            self._keys.require()  # antes de gastar o código: sem chave, o novo não teria onde ficar
            sent = True
            fresh = await renewal(used)
        except BaseException as exc:
            # Recusado ou sem resposta, dá no mesmo: o código não é usado outra vez.
            refused = sent and not isinstance(exc, RenewalUnsent)
            await self._tell("fail_bling_renewal(:lease, :refused)", lease=lease, refused=refused)
            raise
        values = self._seal(self._owner(who, used.account_id), fresh)
        version = await self._insist(
            lambda: self._tell(
                "finish_bling_renewal(:lease, :scopes, :expires, :key, :access, :refresh, :client) AS version",
                lease=lease,
                scopes=sorted(fresh.scopes),
                expires=fresh.expires_at,
                **values,
            )
        )
        if version.version is None:  # desconectada, trocada, ou esta renovação foi dada como perdida
            if discard is not None and await discard(fresh):
                await self._tell("settle_bling_renewal(:lease)", lease=lease)
            raise Superseded()
        return replace(fresh, account_id=used.account_id, generation=used.generation, version=version.version)

    async def _insist(self, save: Callable[[], Awaitable[Row]]) -> Row:
        """O código anterior já foi gasto: uma oscilação do banco agora perderia o acesso da empresa."""
        for again in range(1, _SAVE_TRIES):
            try:
                return await save()
            except DatabaseUnavailable:
                await asyncio.sleep(again)
        return await save()

    async def refuse(self, who: Identity, used: Authorization) -> None:
        await self._ask(
            who,
            "refuse_bling_authorization(:connector, :generation, :version)",
            connector=self._connector.value,
            generation=used.generation,
            version=used.version,
        )

    async def withdraw(self, who: Identity) -> Withdrawn | None:
        known = await self._find(who)
        if known is None or known.status == "disconnected":
            await self.cancel(who)  # quem desconecta também não quer a tentativa em andamento
            return None
        async with audited(self._database, who, Action.CONNECTION_REVOKED, known.id) as operation:
            before = await operation.session.scalar(self._own(BlingConnection, who))
            found = (
                await operation.session.execute(
                    _statement("disconnect_bling(:connector)"), {"connector": self._connector.value}
                )
            ).one()
        if found.connection is None:
            return None
        authorization = None
        if found.access is not None and before is not None:
            with suppress(SecretsUnavailable):  # desligada do mesmo jeito; no Bling, só pela mão de alguém
                authorization = self._open(self._owner(who, before.account_id), before, found)
        return Withdrawn(found.connection, found.generation, authorization, found.renewing)

    async def settle(self, withdrawn: Withdrawn) -> bool:
        found = await self._tell(
            "settle_bling_revocation(:connection, :generation) AS settled",
            connection=withdrawn.connection_id,
            generation=withdrawn.generation,
        )
        return found.settled

    # --- a comunicação ------------------------------------------------------------

    async def turn(self, who: Identity, lane: Lane) -> Turn:
        lane, seconds = interval(lane)
        found = await self._ask(
            who,
            "take_bling_turn(:connector, :lane, :interval, :patience)",
            connector=self._connector.value,
            lane=lane.value,
            interval=seconds,
            patience=PATIENCE_SECONDS,
        )
        return Turn(found.granted, found.seconds)

    async def pause(self, who: Identity) -> float:
        return (await self._ask(who, "bling_pause(:connector) AS seconds", connector=self._connector.value)).seconds

    async def hold(self, who: Identity, generation: int, seconds: float) -> None:
        await self._ask(
            who,
            "hold_bling(:connector, :generation, :seconds)",
            connector=self._connector.value,
            generation=generation,
            seconds=seconds,
        )

    async def note(self, who: Identity, call: Call) -> None:
        catalog = call.catalog
        await self._ask(
            who,
            "note_bling_call(:connector, :generation, :failure, :duration, :attempts, :limited, :fingerprint, "
            "CAST(:tools AS text[]), CAST(:broken AS text[]))",
            connector=self._connector.value,
            generation=call.generation,
            failure=call.failure,
            duration=round(call.seconds * 1000),
            attempts=call.attempts,
            limited=call.limited,
            fingerprint=catalog and catalog.fingerprint,
            tools=catalog and list(catalog.tools),
            broken=catalog and sorted(catalog.broken),
        )

    async def health(self, who: Identity) -> Health:
        async with self._enter(self._database, who) as session:
            both = select(BlingHealth).join(
                BlingConnection,
                (BlingConnection.company_id == BlingHealth.company_id)
                & (BlingConnection.connector == BlingHealth.connector)
                & (BlingConnection.generation == BlingHealth.generation),
            )
            found = await session.scalar(
                both.where(BlingHealth.company_id == who.company_id, BlingHealth.connector == self._connector.value)
            )
        if found is None:
            return Health()
        return Health(
            answered_at=found.answered_at,
            failure=FailureCode(found.failure) if found.failure else None,
            failed_at=found.failed_at,
            seconds=None if found.duration_ms is None else found.duration_ms / 1000,
            attempts=found.attempts,
            limited_at=found.limited_at,
            tools=tuple(found.tools or ()),
            broken=frozenset(found.broken or ()),
            checked_at=found.checked_at,
            changed_at=found.changed_at,
        )

    # --- a tentativa --------------------------------------------------------------

    async def begin(self, who: Identity, mark: SessionMark, attempt: uuid.UUID) -> bool:
        self._keys.require()  # antes de mandar alguém ao Bling por um acesso que não poderia ser guardado
        found = await self._ask(
            who,
            "start_bling_attempt(:connector, :attempt, :session, :epoch, :seconds, :idle, :seller_idle) AS started",
            connector=self._connector.value,
            attempt=attempt,
            session=mark.session_id,
            epoch=mark.epoch,
            seconds=ATTEMPT_SECONDS,
            **limits(self._settings),
        )
        return found.started

    async def show(self, who: Identity, attempt: uuid.UUID, state: str, url: str) -> bool:
        found = await self._tell(
            "show_bling_attempt(:attempt, :state, :key, :url) AS shown",
            attempt=attempt,
            state=hash_token(state),
            key=self._keys.require(),
            url=self._keys.seal(self._owner(who, attempt), Kind.URL, url),
        )
        return found.shown

    async def answer(self, state: str, answer: AuthorizationCodeResult | Exception) -> uuid.UUID | None:
        found = await self._tell("find_bling_attempt(:state)", state=hash_token(state))
        if found.attempt is None or found.connector != self._connector:
            return None
        if isinstance(answer, AuthorizationDenied):
            content = {"error": answer.code}
        elif isinstance(answer, AuthorizationCodeResult):
            content = {"code": answer.code, "state": answer.state, "iss": answer.iss}
        else:
            raise TypeError("Retorno desconhecido.")
        owner = Owner(found.company, self._connector, str(found.attempt))
        kept = await self._tell(
            "answer_bling_attempt(:attempt, :key, :answer) AS kept",
            attempt=found.attempt,
            key=self._keys.require(),
            answer=self._keys.seal(owner, Kind.ANSWER, json.dumps(content)),
        )
        return found.attempt if kept.kept else None

    async def follow(self, who: Identity, attempt: uuid.UUID) -> Signal:
        found = await self._tell("follow_bling_attempt(:attempt)", attempt=attempt)
        if found.answer is None:
            return Signal(found.alive)
        content = json.loads(self._keys.open(self._owner(who, attempt), Kind.ANSWER, found.key_version, found.answer))
        if "error" in content:
            return Signal(True, AuthorizationDenied(content["error"]))
        return Signal(True, AuthorizationCodeResult(**content))

    async def end(self, attempt: uuid.UUID, failure: str | None = None) -> None:
        await self._tell("end_bling_attempt(:attempt, :failure)", attempt=attempt, failure=failure)

    async def cancel(self, who: Identity) -> bool:
        found = await self._ask(who, "cancel_bling_attempt(:connector) AS ended", connector=self._connector.value)
        return found.ended

    async def attempt(self, who: Identity, session_id: uuid.UUID | None) -> AttemptView:
        found = await self._ask(
            who,
            "view_bling_attempt(:connector, :session, :idle, :seller_idle)",
            connector=self._connector.value,
            session=session_id,
            **limits(self._settings),
        )
        url = None
        if found.url is not None:
            # O identificador da tentativa faz parte do que foi cifrado, e só o banco o conhece aqui.
            url = self._keys.open(self._owner(who, found.attempt), Kind.URL, found.key_version, found.url)
        return AttemptView(found.state == "running", url, found.failure, found.ended_at)

    async def save(self, who: Identity, attempt: uuid.UUID, fresh: Authorization) -> Authorization:
        # O identificador novo só é usado na primeira conexão da empresa por este conector.
        known = await self._find(who)
        connection = known.id if known else uuid.uuid4()
        async with audited(self._database, who, Action.CONNECTION_ESTABLISHED, connection) as operation:
            found = (
                await operation.session.execute(
                    _statement(
                        "save_bling_authorization(:attempt, :connection, :account, :scopes, :token_endpoint, "
                        ":revocation_endpoint, :resource, :expires, :key, :access, :refresh, :client, :idle, "
                        ":seller_idle)"
                    ),
                    {
                        "attempt": attempt,
                        "connection": connection,
                        "account": fresh.account_id,
                        "scopes": sorted(fresh.scopes),
                        "token_endpoint": fresh.token_endpoint,
                        "revocation_endpoint": fresh.revocation_endpoint,
                        "resource": fresh.resource,
                        "expires": fresh.expires_at,
                        **self._seal(self._owner(who, fresh.account_id), fresh),
                        **limits(self._settings),
                    },
                )
            ).one()
            if found.outcome != "saved":  # dentro do bloco: a trilha registra que não foi concluída
                raise _REFUSALS[found.outcome]()
        return replace(fresh, generation=found.generation, version=0)


@cache
def _statement(call: str) -> TextClause:
    """`call` é sempre um texto fixo deste arquivo; os valores vão à parte."""
    found = text(f"SELECT * FROM {call}")  # noqa: S608
    return found.bindparams(bindparam("scopes", type_=ARRAY(Text))) if ":scopes" in call else found


_REFUSALS = {"changed": Superseded, "not_allowed": StarterLost, "other_account": AccountMismatch}
