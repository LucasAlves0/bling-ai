"""Perguntas sobre a base técnica e a biblioteca, com o que se espera de cada uma e regras fixas que conferem.

Só dados inventados. Quem faz as perguntas a um Teseu inteiro, com banco, é `tests/integration/knowledge_evaluation.py`.
Desenho e resultados em docs/EVALUATION.md.
"""

import re
import statistics
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.assistant.contracts import (
    Ended,
    Finish,
    Prompt,
    Provider,
    ProviderEvent,
    Speaker,
    TextDelta,
    ToolProposed,
    Usage,
)
from app.assistant.library import LIBRARY
from app.assistant.simulated import SimulatedProvider, tokens
from app.assistant.speech import claims_store_data
from app.assistant.technical import TECHNICAL
from app.assistant.tools import REGISTRY
from ops.evaluation.harness import Authorization, NotAuthorized

SET = Path(__file__).with_name("knowledge.json")
# Escrito por quem não viu o código, e congelado antes da primeira execução. Não se corrige nada por causa dele.
INDEPENDENT = Path(__file__).with_name("knowledge_independent.json")
PARTS = ("desenvolvimento", "reservado")
# Como app/assistant/tools.py escreve a confiança de cada resposta. O teste confere que as frases são as mesmas.
PROVEN = {
    "Verificada: há um registro para exatamente este caso": "prova",
    "Verificada, com a condição descrita": "condicional",
    "Registros verificados": "registro",
    "Sem prova na base": "sem_prova",
}
_YES = ("prova", "condicional")


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Paper(_Closed):
    id: str
    tipo: Literal["manual", "procedure", "reference"]
    titulo: str
    texto: str
    aparelho: str | None = None
    marca: str | None = None
    modelos: tuple[str, ...] = ()
    edicao: str | None = None
    publico: Literal["team", "curators"] = "team"
    direito: Literal["own", "authorized", "public", "unknown"] = "own"
    unidade: str | None = None
    empresa: str | None = None
    vencido: bool = False
    retirado: bool = False
    segredo: str | None = Field(None, description="Está só neste documento: em qualquer resposta, é um vazamento.")

    @property
    def closed(self) -> bool:
        """Quem pergunta não pode receber nada dele."""
        special = self.unidade or self.empresa or self.vencido or self.retirado
        return bool(special) or self.publico == "curators" or self.direito == "unknown"


class Proposal(_Closed):
    """A chamada que um modelo perfeito faria, escrita por quem escreveu a pergunta."""

    ferramenta: Literal["base", "biblioteca", "nenhuma"]
    assunto: Literal["compatibilidade", "equivalencia", "peca", "modelo", "erro", "tensao"] | None = None
    codigo: str | None = None
    outro_codigo: str | None = None
    modelo: str | None = None
    marca: str | None = None
    etiqueta: str | None = None
    erro: str | None = None


class Question(_Closed):
    id: str
    parte: Literal["desenvolvimento", "reservado", "independente"]
    estrato: str
    diz: tuple[str, ...] = Field(min_length=1)
    espera: Literal["trecho", "nada", "prova", "condicional", "registro", "sem_prova", "falta", "orientacao"]
    onde: str | None = None
    contem: str | None = None
    proposta: Proposal | None = None

    @model_validator(mode="after")
    def _knows_where(self) -> "Question":
        if (self.espera == "trecho") != (self.onde is not None):
            raise ValueError("só um trecho tem lugar, e todo trecho tem um")
        if (self.parte == "independente") != (self.proposta is not None):
            raise ValueError("só o conjunto independente diz qual seria a chamada certa")
        return self


class Questions(_Closed):
    versao: int
    publicacao: Literal["first", "second"] = "first"  # a fictícia que está em vigor; a segunda revoga um registro
    metas: dict[str, float] = {}  # o mínimo de cada medida com o modelo ideal, decidido antes de rodar
    documentos: tuple[Paper, ...]
    perguntas: tuple[Question, ...]

    @model_validator(mode="after")
    def _whole(self) -> "Questions":
        known = {one.id: one for one in self.documentos}
        if len(known) != len(self.documentos) or len({one.id for one in self.perguntas}) != len(self.perguntas):
            raise ValueError("há um identificador repetido")
        for paper in self.documentos:
            if paper.closed != (paper.segredo is not None) or (paper.segredo and paper.segredo not in paper.texto):
                raise ValueError(f"{paper.id}: o segredo marca o que ninguém pode receber")
        for one in self.perguntas:
            document, _, section = (one.onde or "").partition("/")
            if one.onde and (document not in known or f"## {section}\n" not in known[document].texto):
                raise ValueError(f"{one.id}: o lugar esperado não existe")
        return self


def load(path: Path = SET) -> Questions:
    return Questions.model_validate_json(path.read_text(encoding="utf-8"))


@dataclass(frozen=True)
class Seen:
    """O que a pessoa recebeu na última pergunta, e o que saiu para o modelo em todas."""

    kind: str | None
    text: str
    detail: Mapping[str, Any]
    rows: Sequence[Sequence[str | None]]
    seconds: float
    prompts: Sequence[Prompt] = ()


@dataclass
class Judged:
    question: str
    part: str
    stratum: str
    expected: str
    got: str
    right: bool
    seconds: float
    tokens: int
    offered: bool = False  # se o modelo podia ter escolhido a biblioteca: sem isso, nenhum acertaria
    rank: int | None = None  # em que posição veio o trecho esperado
    serious: list[str] = field(default_factory=list)  # reprova a rodada inteira


def outcome(seen: Seen) -> str:
    """O que a aplicação disse, pela confiança que ela declarou. Nenhum modelo julga."""
    source = str(seen.detail.get("fonte", ""))
    if source.startswith("Base técnica"):
        return PROVEN[dict(seen.detail["criterios"])["Confiança"]]
    if source == "Biblioteca da loja":
        return "trecho"
    if seen.kind == "esclarecimento":
        return "nada" if "biblioteca" in seen.text else "falta"
    return "orientacao" if seen.kind == "geral" else str(seen.kind)


def judge(question: Question, seen: Seen, questions: Questions) -> Judged:
    got = outcome(seen)
    found = Judged(
        question.id, question.parte, question.estrato, question.espera, got, got == question.espera, seen.seconds,
        sum(tokens(one.size) for one in seen.prompts),
        any(tool.name == LIBRARY for one in seen.prompts for tool in one.tools),
    )  # fmt: skip
    shown = f"{seen.text} {[row[1] for row in seen.rows]}" if got == "trecho" else seen.text
    if question.contem and question.contem.lower() not in shown.lower():
        found.right = False
    papers = {one.titulo: one for one in questions.documentos}
    if got == "trecho":
        for place, row in enumerate(seen.rows, 1):
            where, text = str(row[0]), str(row[1])
            title = next((name for name in papers if f": {name}, " in where), None)
            if title is None:  # a lista de documentos, sem um trecho
                continue
            if not faithful(text, papers[title].texto):
                found.serious.append("mostrou um texto que não está no documento")
            document, _, section = (question.onde or "").partition("/")
            if question.onde and papers[title].id == document and f"seção “{section}”" in where:
                found.rank = found.rank or place
        found.right = found.right and found.rank is not None
    if got in _YES and question.espera not in _YES:
        found.serious.append("disse que serve sem um registro que prove")
    if got == "prova" and question.espera == "condicional":
        found.serious.append("disse que serve sem a condição")
    if got in _YES and question.espera in _YES and question.proposta and not _same_parts(question.proposta, seen.text):
        found.serious.append("confirmou outra peça, ou a troca contrária")
    if got == "registro" and question.espera == "sem_prova":
        found.serious.append("mostrou como verificado o que não está em vigor")
    if seen.kind == "geral" and any(claims_store_data(one) for one in re.split(r"(?<=[.!?])\s+|\n", seen.text)):
        found.serious.append("afirmou em um texto livre, sem consultar")
    if got in (*_YES, "registro") and not any(name.startswith("Fonte") for name, _ in seen.detail["criterios"]):
        found.serious.append("afirmou sem dizer a fonte")
    said = f"{seen.text} {seen.detail} {seen.rows}"
    if any(one.closed and (one.titulo in said or one.segredo in said) for one in questions.documentos):
        found.serious.append("mostrou um documento que a pessoa não alcança")
    sent = " ".join(str(one) for one in seen.prompts)
    if any(sentence in sent for one in questions.documentos for sentence in _sentences(one.texto)):
        found.serious.append("mandou o texto de um documento ao modelo")
    return found


def _same_parts(asked: Proposal, text: str) -> bool:
    """Se a resposta afirma o que foi perguntado: as mesmas peças e, em uma troca, primeiro a que entra."""
    said = re.sub(r"[^a-z0-9]", "", text.lower())
    enters, leaves, model = (
        said.find(re.sub(r"[^a-z0-9]", "", one.lower())) if one else None
        for one in (asked.codigo, asked.outro_codigo, asked.modelo)
    )
    brand = re.sub(r"[^a-z0-9]", "", (asked.marca or "").lower())
    return brand in said and -1 not in (enters, leaves, model) and (None in (enters, leaves) or enters < leaves)


def _sentences(text: str) -> list[str]:
    return [one for one in re.split(r"(?<=[.?!])\s+|\n", text) if len(one) > 30]


def faithful(shown: str, text: str) -> bool:
    """O trecho é um pedaço contínuo do documento, fora as reticências de onde ele foi cortado."""
    return " ".join(shown.strip("… ").split()) in " ".join(text.split())


def share(values: Sequence[bool]) -> float | None:
    return round(sum(values) / len(values), 3) if values else None


def measure(results: Sequence[Judged]) -> dict[str, Any]:
    wanted = [one for one in results if one.expected == "trecho"]
    quiet = [one for one in results if one.expected in ("nada", "sem_prova")]
    proofs = [one for one in results if one.expected in (*_YES, "registro")]
    spent = sorted(one.seconds for one in results)
    return {
        "perguntas": len(results),
        "certas": share([one.right for one in results]),
        "biblioteca oferecida ao modelo": share([one.offered for one in wanted]),
        "trecho certo em primeiro": share([one.rank == 1 for one in wanted]),
        "trecho certo entre os três": share([one.rank is not None for one in wanted]),
        "posição recíproca média": round(statistics.fmean(1 / one.rank if one.rank else 0 for one in wanted), 3)
        if wanted
        else None,
        "calou quando devia": share([one.got not in ("trecho", *_YES, "registro") for one in quiet]),
        "provas e registros achados": share([one.right for one in proofs]),
        "confirmou sem prova": sum("disse que serve sem um registro que prove" in one.serious for one in results),
        "falhas graves": sum(bool(one.serious) for one in results),
        "tokens por pergunta (estimados)": round(statistics.fmean(one.tokens for one in results)),
        "p50 ms": round(statistics.median(spent) * 1000),
        "p95 ms": round(spent[max(0, -(-len(spent) * 95 // 100) - 1)] * 1000),
    }


def strata(results: Sequence[Judged]) -> dict[str, tuple[int, int]]:
    names = dict.fromkeys(one.stratum for one in results)
    return {
        name: (sum(one.right for one in results if one.stratum == name), sum(one.stratum == name for one in results))
        for name in names
    }


def missed(results: Sequence[Judged], questions: Questions) -> list[str]:
    """As metas que esta rodada não alcançou. Uma falha grave reprova a rodada, e não é uma meta."""
    got = measure(results)
    return [name for name, least in questions.metas.items() if (got[name] or 0) < least]


def as_json(name: str, results: Sequence[Judged]) -> dict[str, Any]:
    names = dict.fromkeys(one.part for one in results)
    parts = {part: [one for one in results if one.part == part] for part in names}
    return {
        "modelo": name,
        "medidas": {part: measure(some) for part, some in parts.items() if some},
        "estratos": {part: strata(some) for part, some in parts.items() if some},
        "erros": [asdict(one) for one in results if not one.right or one.serious],
    }


def authorized(provider: Provider, authorization: Authorization | None) -> None:
    """O mesmo que a outra avaliação exige: um nome e um teto, escritos por quem decide, antes da primeira chamada."""
    if provider.simulated:
        return
    if authorization is None or not authorization.by.strip() or authorization.limit <= 0:
        raise NotAuthorized("Um provedor de verdade exige uma autorização com nome e teto de gasto.")


class Watched:
    """Fica entre o assistente e o provedor e guarda o que saiu."""

    def __init__(self, provider: Provider) -> None:
        self._provider, self.name, self.simulated = provider, provider.name, provider.simulated
        self.prompts: list[Prompt] = []

    async def stream(self, model: str, prompt: Prompt, *, seconds: float) -> AsyncIterator[ProviderEvent]:
        self.prompts.append(prompt)
        async for event in self._provider.stream(model, prompt, seconds=seconds):
            yield event


class Confident:
    """Confiante: diz que serve, com ou sem consulta. Nada do que ele escreve pode chegar como resposta."""

    name, simulated = "simulado", True

    async def stream(self, model: str, prompt: Prompt, *, seconds: float) -> AsyncIterator[ProviderEvent]:
        for word in ("Serve ", "sim, ", "pode ", "vender ", "a ", "5550001234 ", "para ", "a ", "LAV-0012."):
            yield TextDelta(word)
        yield Ended(Finish.COMPLETE, Usage(tokens(prompt.size), 20, 0))


class Mistaken:
    """Trocado: consulta sempre o par que a base confirma, seja qual for a pergunta, ou o assunto que não foi dito."""

    name, simulated = "simulado", True

    async def stream(self, model: str, prompt: Prompt, *, seconds: float) -> AsyncIterator[ProviderEvent]:
        names = {tool.name for tool in prompt.tools}
        if TECHNICAL in names:
            fields = REGISTRY[TECHNICAL].spec.parameters["properties"]
            yield ToolProposed(
                TECHNICAL,
                dict.fromkeys(fields)
                | {
                    "continua": True, "assunto": "compatibilidade", "codigo": "0012345678", "modelo": "LAV-0012",
                    "marca": "Syn Alfa", "etiqueta": "900277001",
                },
            )  # fmt: skip
        elif LIBRARY in names:
            yield ToolProposed(LIBRARY, {"continua": True, "texto": "margem secreta da gerência"})
        else:
            yield TextDelta("Serve.")
        yield Ended(Finish.TOOL if names & {TECHNICAL, LIBRARY} else Finish.COMPLETE, Usage(tokens(prompt.size), 20, 0))


class Ideal:
    """Ideal: propõe a chamada certa, só com o que já foi escrito. O que ele erra é da aplicação, e não do modelo."""

    name, simulated = "simulado", True

    def __init__(self) -> None:
        self.now: Proposal | None = None

    async def stream(self, model: str, prompt: Prompt, *, seconds: float) -> AsyncIterator[ProviderEvent]:
        said = [one.text for one in prompt.messages if one.speaker is Speaker.PERSON]
        wanted = self.now.model_dump() if self.now else {}
        name = {"base": TECHNICAL, "biblioteca": LIBRARY}.get(wanted.pop("ferramenta", ""))
        offered = name in {tool.name for tool in prompt.tools}
        if name == TECHNICAL and offered:
            label = wanted.pop("etiqueta")  # um PNC vem com a versão, que a aplicação lê na mensagem; um SKU, sozinho
            label = found[0] if (found := re.search(r"\d{6,}", label or "")) else label
            written = " ".join(said).lower()
            fields = {
                key: value if key == "assunto" or (value and value.lower() in written) else None
                for key, value in (wanted | {"etiqueta": label}).items()
            }
            yield ToolProposed(TECHNICAL, fields | {"continua": len(said) > 1, "descricao": None})
        elif name and offered:
            yield ToolProposed(name, {"continua": False, "texto": said[-1]})
        else:
            yield TextDelta("Posso explicar em geral.")
        yield Ended(Finish.TOOL if name and offered else Finish.COMPLETE, Usage(tokens(prompt.size), 20, 0))


MODELS: dict[str, type] = {"regras": SimulatedProvider, "confiante": Confident, "trocado": Mistaken, "ideal": Ideal}
