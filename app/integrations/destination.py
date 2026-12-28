"""Para qual computador vai algo que o Bling informou sobre uma venda: um só, ou nenhum.

É o contrato que as entregas 8 e 9 vão usar. Aqui nada é enviado. Só o worker pode perguntar, porque um aviso do
Bling não tem uma pessoa por trás. Uma recusa nunca vira outra tentativa, nem um envio a todos.
"""

import uuid
from dataclasses import dataclass
from enum import StrEnum

from sqlalchemy import text

from app.access.sessions import limits
from app.config import AccessSettings
from app.database.engine import Database
from app.integrations.codes import Connector


class Refusal(StrEnum):
    NO_CONNECTION = "no_connection"
    OLD_CONNECTION = "old_connection"  # o aviso é de outra geração: os códigos dele podem ser de outra conta
    UNKNOWN_STORE = "unknown_store"
    UNKNOWN_PERSON = "unknown_person"
    CONFIRM_AGAIN = "confirm_again"  # a empresa conectou de novo, e o vínculo não foi confirmado depois
    MANY_PEOPLE = "many_people"  # vendedor e operador são pessoas diferentes
    OUT_OF_UNIT = "out_of_unit"  # a pessoa não atua na unidade daquela loja
    NO_COMPUTER = "no_computer"  # nenhum autorizado, com a pessoa dentro e em uso
    MANY_COMPUTERS = "many_computers"


@dataclass(frozen=True)
class Destination:
    user_id: uuid.UUID
    unit_id: uuid.UUID
    computer_id: uuid.UUID


async def resolve_destination(
    database: Database,
    settings: AccessSettings,
    company_id: uuid.UUID,
    connector: Connector,
    generation: int,
    *,
    store: str,
    seller: str | None = None,
    operator: str | None = None,
) -> Destination | Refusal:
    """Os códigos vêm do Bling. A empresa e a geração, da conexão que recebeu o aviso, e nunca de um valor dele.

    A geração é a guardada ao receber. Ler a atual aqui daria a um aviso antigo o destino de hoje.
    """
    call = text(
        "SELECT * FROM resolve_bling_destination(:company, :connector, :generation, :store, :seller, :operator, :idle, "
        ":seller_idle)"
    )
    values = {
        "company": company_id,
        "connector": connector.value,
        "generation": generation,
        "store": store,
        "seller": seller,
        "operator": operator,
    }
    async with database.transaction() as session:
        found = (await session.execute(call, values | limits(settings))).one()
    if found.outcome != "found":
        return Refusal(found.outcome)
    return Destination(found.user_id, found.unit_id, found.computer)
