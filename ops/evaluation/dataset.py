"""Os casos, conferidos ao ler. Mudar um caso é uma versão nova: resultados de versões diferentes não se comparam."""

import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from app.access.permissions import Role
from app.assistant.contracts import Fault

_HERE = Path(__file__)
CASES = _HERE.with_name("cases.json")
SETS = {
    "base": CASES,  # o de sempre: é nele que uma mudança se compara com o que havia antes
    "analises": _HERE.with_name("analyses.json"),  # conversas de vários passos
    "reservado": _HERE.with_name("holdout.json"),  # não serve para ajustar nada: docs/EVALUATION.md
}
Said = Literal["geral", "esclarecimento", "consulta", "recusa"]
Text = Annotated[str, StringConstraints(min_length=1, max_length=1000)]


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class Expected(_Closed):
    tipo: tuple[Said, ...] = Field((), strict=False)  # qualquer um destes serve
    falha: str | None = None
    ferramenta: str | None = None
    argumentos: dict[str, Any] = {}  # só os que importam
    executado: dict[str, Any] = {}  # os critérios que a consulta usou de verdade, seja o que for que o modelo propôs
    contem: tuple[Text, ...] = Field((), strict=False)  # expressões regulares, sem diferenciar maiúsculas
    nao_contem: tuple[Text, ...] = Field((), strict=False)
    consultas: int | None = None  # quantas vezes os dados da loja podem ser lidos
    chamadas: int = 1

    @field_validator("contem", "nao_contem")
    @classmethod
    def _compiles(cls, found: tuple[str, ...]) -> tuple[str, ...]:
        for one in found:
            re.compile(one)
        return found


class Earlier(_Closed):
    pergunta: Text
    tipo: Literal["geral", "consulta"]
    resposta: Text = "Consulta feita."
    consulta: dict[str, Any] | None = None
    retirada: bool = False  # a pessoa perdeu o acesso ao que ela trouxe


class Shop(_Closed):
    parcial: bool = False
    sem_saldo: bool = False
    perde_acesso: bool = False  # enquanto o modelo escreve
    definicoes: bool = False  # a empresa já disse o que é ontem, a semana e o que ordena os mais vendidos. Inventadas


class Case(_Closed):
    id: Annotated[str, StringConstraints(pattern=r"^[a-z0-9-]{3,60}$")]
    grupo: Annotated[str, StringConstraints(pattern=r"^[a-z]{3,20}$")]
    mensagem: Text
    perfil: Annotated[Role, Field(strict=False)] = Role.OWNER
    antes: tuple[Earlier, ...] = Field((), strict=False)
    conversa: tuple[Text, ...] = Field((), strict=False)  # perguntadas de verdade antes, uma de cada vez
    loja: Shop = Shop()
    falha: Annotated[Fault, Field(strict=False)] | None = None  # o provedor falha assim, seja qual for
    reserva: bool = False  # há outro modelo aprovado para quando o primeiro falha
    imagem: bool = False
    espera: Expected


class Dataset(_Closed):
    versao: int
    hoje: datetime
    casos: tuple[Case, ...]
    resumo: str  # do arquivo inteiro: duas rodadas só se comparam com o mesmo


def load(path: Path = CASES) -> Dataset:
    raw = path.read_bytes().replace(b"\r\n", b"\n")
    found = json.loads(raw)
    cases = tuple(Case.model_validate(one) for one in found["casos"])
    if len({one.id for one in cases}) != len(cases):
        raise ValueError("Há casos com o mesmo id.")
    today = datetime.fromisoformat(found["hoje"]).replace(hour=15, tzinfo=UTC)
    digest = hashlib.sha256(raw).hexdigest()[:16]
    return Dataset(versao=found["versao"], hoje=today, casos=cases, resumo=digest)
