"""O que uma resposta com dados da loja usou, anotado na leitura e conferido de novo antes de ela sair.

Nada aqui é reconstruído depois: uma segunda leitura do acesso diria o que a pessoa pode ver agora, e não de onde o
número veio. Com uma unidade a menos, um saldo de duas passaria a valer como se fosse de uma só.
"""

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from app.access.capabilities import refusal
from app.access.context import Operation
from app.access.links import DepositScope, connection_generation, read_deposit_scope
from app.access.permissions import AccessDenied, Permission
from app.bling_mcp import BlingReading
from app.business_rules.versions import RulesVersion, number_in_force
from app.knowledge import library
from app.knowledge.contract import Channel
from app.knowledge.published import current
from app.mcp_auth import ConnectionChanged
from app.sales_service import Company
from app.websearch.settings import read_in

Needs = Permission | tuple[Permission, ...]


def each(needs: Needs) -> tuple[Permission, ...]:
    return (needs,) if isinstance(needs, Permission) else needs


def written(needs: Needs | None) -> str | None:
    """Como fica guardado. Quem só conhece uma permissão por resposta não reconhece esta, e não mostra a resposta."""
    return None if needs is None else "+".join(one.value for one in each(needs))


@dataclass(frozen=True)
class Proof:
    needs: Needs  # todas as que a leitura usou: perder uma basta para a resposta não valer
    generation: int | None  # a conexão do Bling em que tudo foi lido; sem nenhuma fonte, a prova não vale
    deposits: DepositScope | None = None  # só o estoque é separado por unidade
    unit: uuid.UUID | None = None
    rules: int | None = None  # a versão da regra, se a resposta só vale por ela
    base: uuid.UUID | None = None  # a publicação da base técnica: revogada ou trocada, a resposta não sai
    documents: tuple[tuple[uuid.UUID, int], ...] = ()  # os da biblioteca, com a versão citada de cada um
    owners: frozenset[uuid.UUID] = frozenset()  # as unidades desses documentos
    web: int | None = None  # se há algo da internet, a versão da decisão do proprietário que a permitiu

    @property
    def units(self) -> frozenset[uuid.UUID] | None:
        """De quem reler vai ser exigido. None é a empresa toda."""
        if self.unit is not None:
            return frozenset({self.unit})
        if self.owners:
            return self.owners
        return None if self.deposits is None or self.deposits.whole_company else self.deposits.reached


async def holds(operation: Operation, proof: Proof) -> bool:
    """Se o que foi lido ainda vale, na transação de quem vai entregar. Perder e recuperar também muda a prova."""
    if any(refusal(operation.access, one) for one in each(proof.needs)):
        return False
    if proof.generation is None and proof.base is None and not proof.documents and proof.web is None:
        return False
    if proof.web is not None:
        policy = await read_in(operation.session, operation.access.company_id)
        if policy.version != proof.web or not policy.lets(operation.access.role):
            return False
    if proof.generation is not None and await connection_generation(operation) != proof.generation:
        return False
    if proof.base is not None:
        standing = await current(operation.session, Channel.VERIFIED)
        if standing is None or standing.id != proof.base:
            return False
    if not await library.still(operation.session, operation.access.company_id, proof.documents):
        return False
    if proof.rules is not None and await number_in_force(operation) != proof.rules:
        return False
    if proof.deposits is None:
        return True
    try:
        return await read_deposit_scope(operation, Permission.VIEW_STOCK, unit=proof.unit) == proof.deposits
    except AccessDenied:  # a unidade fechou ou deixou de ser da pessoa
        return False


class Witness:
    """A empresa da sessão, anotando em que conexão do Bling cada leitura aconteceu."""

    def __init__(
        self, use: Company, still: Callable[[], Awaitable[None]] | None = None, generation: int | None = None
    ) -> None:
        """`still` recusa com uma exceção. É perguntado antes de cada consulta, e não só no começo.

        `generation` é a conexão de que a pergunta depende, se ela cita algo lido antes. Sem ela, vale a da primeira
        leitura. Nenhuma consulta sai em outra.
        """
        self._use, self._still = use, still
        self.generation = generation

    async def require(self, permission: Permission) -> None:
        await self._use.require(permission)

    async def rules(self) -> RulesVersion:
        return await self._use.rules()

    async def run[T](
        self, permission: Permission, call: Callable[[BlingReading], Awaitable[T]], *, unit: uuid.UUID | None = None
    ) -> T:
        async def noted(bling: BlingReading) -> T:
            async def same_connection() -> None:
                if self.generation not in (None, bling.generation):  # em outra conta, a mesma identidade é outra coisa
                    raise ConnectionChanged()
                if self._still is not None:
                    await self._still()

            with bling.only_while(same_connection):
                result = await call(bling)
            if bling.generation is None:  # nada foi pedido ao Bling: não há conta para comparar, nem para anotar
                return result
            if self.generation not in (None, bling.generation):
                raise ConnectionChanged()
            self.generation = bling.generation
            return result

        if self._still is not None:
            await self._still()
        return await self._use.run(permission, noted, unit=unit)
