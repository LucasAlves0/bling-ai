"""Interpretação da pergunta por um modelo da OpenAI.

O provedor recebe só a mensagem do usuário e o esquema das ferramentas, que também traz as
orientações de uso. O modelo propõe argumentos; quem valida e consulta é a aplicação, e o
resultado do Bling não volta para o modelo.
"""

import json
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

import httpx2
import openai

from app.assistant import ledger
from app.assistant.catalog import CATALOG, Model
from app.assistant.contracts import Usage
from app.assistant.providers.common import refused
from app.assistant.providers.openai_responses import URL
from app.config import ModelSettings, load_model_settings
from app.sales_service import DEFAULT_LIMIT, MAX_LIMIT

MODEL_TIMEOUT_SECONDS = 30
MAX_OUTPUT_TOKENS = 2000  # inclui o que o modelo pensa antes de propor a consulta
LIST_ORDERS = "consultar_pedidos_de_venda"
TOTAL_SALES = "calcular_total_de_vendas"

_START_DATE = {
    "type": ["string", "null"],
    "description": "Primeiro dia do período, em YYYY-MM-DD. null se a mensagem não informar dia, mês e ano.",
}
_END_DATE = {
    "type": ["string", "null"],
    "description": (
        "Último dia do período, incluído, em YYYY-MM-DD. Igual a data_inicial se for um só dia. "
        "null se a mensagem não informar dia, mês e ano."
    ),
}
_DATE_RULES = (
    "Nunca suponha datas nem o ano. Períodos relativos, como hoje ou esta semana, "
    "não informam as datas: nesse caso, envie null."
)

SALES_ORDERS_TOOL: dict[str, Any] = {
    "type": "function",
    "name": LIST_ORDERS,
    "description": (
        "Lista uma página dos pedidos de venda registrados em um intervalo de datas. "
        "Só consulta: não cria nem altera pedidos, não calcula totais e não filtra por situação, "
        "cliente ou loja. Não a use se o pedido do usuário depender disso. " + _DATE_RULES
    ),
    "strict": True,
    "parameters": {
        "type": "object",
        "properties": {
            "data_inicial": _START_DATE,
            "data_final": _END_DATE,
            "pagina": {
                "type": ["integer", "null"],
                "description": "Página pedida, a partir de 1. null se a mensagem não mencionar.",
            },
            "limite": {
                "type": ["integer", "null"],
                "description": (
                    f"Pedidos por página, de 1 a {MAX_LIMIT}. null se a mensagem não mencionar; "
                    f"a aplicação usa {DEFAULT_LIMIT}. Repasse o número pedido, sem ajustá-lo."
                ),
            },
        },
        "required": ["data_inicial", "data_final", "pagina", "limite"],
        "additionalProperties": False,
    },
}

SALES_TOTAL_TOOL: dict[str, Any] = {
    "type": "function",
    "name": TOTAL_SALES,
    "description": (
        "Calcula a quantidade e o valor total das vendas em um intervalo de datas. "
        "Use para perguntas como quanto vendemos ou quantas vendas houve. "
        "Contam as situações da regra da empresa, com todas as lojas somadas. Não a use se o usuário pedir o total "
        "de outra situação, de uma loja, de um cliente ou de um produto, nem valor faturado ou recebido. " + _DATE_RULES
    ),
    "strict": True,
    "parameters": {
        "type": "object",
        "properties": {"data_inicial": _START_DATE, "data_final": _END_DATE},
        "required": ["data_inicial", "data_final"],
        "additionalProperties": False,
    },
}

TOOLS = {tool["name"]: tool for tool in (SALES_ORDERS_TOOL, SALES_TOTAL_TOOL)}


@dataclass
class ToolProposal:
    tool: str
    arguments: dict[str, Any]


# Transporte alternativo usado pelos testes; None usa a rede.
_http_transport: httpx2.AsyncBaseTransport | None = None


TRY_AGAIN = (
    "Não foi possível concluir a resposta. Tente de novo em instantes. A consulta em Vendas não depende do assistente."
)
OUT_OF_SERVICE = (
    "O assistente está fora de serviço. Avise quem cuida do sistema. A consulta em Vendas não depende do assistente."
)


class ModelFailure(Exception):
    """Falha controlada: as mensagens são fixas e não trazem textos do provedor.

    `message` vai para o log e diz o que conferir na instalação. `shown` é o que a pessoa lê.
    """

    def __init__(self, message: str, status_code: int = 502, shown: str = TRY_AGAIN) -> None:
        self.message = message
        self.status_code = status_code
        self.shown = shown
        super().__init__(message)


def _describe(exc: openai.OpenAIError) -> ModelFailure:
    # A ordem importa: APITimeoutError é um tipo de APIConnectionError.
    if isinstance(exc, openai.APITimeoutError):
        return ModelFailure("O modelo de linguagem não respondeu dentro do tempo limite.", 504)
    if isinstance(exc, openai.APIConnectionError):
        return ModelFailure("Não foi possível conectar ao provedor do modelo de linguagem.")
    if isinstance(exc, (openai.AuthenticationError, openai.PermissionDeniedError)):
        return ModelFailure(
            "O provedor do modelo recusou o acesso. Confira OPENAI_API_KEY e as permissões do projeto.",
            shown=OUT_OF_SERVICE,
        )
    if isinstance(exc, openai.NotFoundError):
        return ModelFailure(
            "O modelo configurado em OPENAI_MODEL não existe ou não está disponível para a chave.", shown=OUT_OF_SERVICE
        )
    if isinstance(exc, openai.RateLimitError):
        return ModelFailure(
            "O provedor do modelo recusou a chamada por limite de uso ou falta de saldo.", 503, OUT_OF_SERVICE
        )
    if isinstance(exc, openai.APIStatusError):
        return ModelFailure(f"O provedor do modelo respondeu com HTTP {exc.status_code}.")
    return ModelFailure("Falha inesperada ao consultar o modelo de linguagem.")


@dataclass(frozen=True)
class Configured:
    settings: ModelSettings
    model: Model


def configured() -> Configured:
    """O modelo do .env, se o catálogo tiver o preço dele: sem um preço, não há como limitar o gasto."""
    settings = load_model_settings()
    if settings is None:
        raise ModelFailure("Configure OPENAI_API_KEY e OPENAI_MODEL no .env para usar o chat.", 503, OUT_OF_SERVICE)
    for model in CATALOG.values():
        if model.provider == "openai" and model.api_name == settings.openai_model and model.price:
            return Configured(settings, model)
    raise ModelFailure("O modelo de OPENAI_MODEL não está no catálogo com um preço conferido.", 503, OUT_OF_SERVICE)


def most(model: Model, message: str, allowed: Collection[str]) -> int:
    """O máximo que esta pergunta pode custar."""
    size = len(message.encode()) + sum(len(json.dumps(TOOLS[name]).encode()) for name in allowed)
    return ledger.ceiling(model, size, MAX_OUTPUT_TOKENS)


def _counted(response: Any) -> Usage | None:
    if response.usage is None:
        return None
    details = response.usage.input_tokens_details
    return Usage(response.usage.input_tokens, response.usage.output_tokens, details.cached_tokens if details else None)


async def propose_query(
    message: str, allowed: Collection[str], settings: ModelSettings, spent: ledger.Spending
) -> ToolProposal | None:
    """O modelo só conhece as ferramentas de `allowed`, e uma resposta com outra é recusada.

    Devolve a ferramenta e argumentos propostos pelo modelo, ainda não validados; None se ele não chamou a ferramenta.
    """
    http_client = httpx2.AsyncClient(transport=_http_transport) if _http_transport else None
    try:
        async with openai.AsyncOpenAI(
            api_key=settings.openai_api_key.get_secret_value(),
            base_url=URL,
            timeout=MODEL_TIMEOUT_SECONDS,
            max_retries=0,  # repetir pode custar duas vezes, e a reserva é de uma
            http_client=http_client,
        ) as client:
            response = await client.responses.create(
                model=settings.openai_model,
                input=message,
                tools=[TOOLS[name] for name in allowed],
                parallel_tool_calls=False,
                store=False,
                max_output_tokens=MAX_OUTPUT_TOKENS,
            )
    except openai.OpenAIError as exc:
        spent.free = isinstance(exc, openai.APIStatusError) and refused(exc.status_code).charged is False
        raise _describe(exc) from None
    spent.usage = _counted(response)

    unexpected = ModelFailure("O modelo de linguagem respondeu em um formato inesperado.")
    if response.status != "completed":
        raise unexpected
    calls = [item for item in response.output if item.type == "function_call"]
    if not calls:
        return None
    if len(calls) > 1 or calls[0].name not in allowed:
        raise unexpected
    try:
        arguments = json.loads(calls[0].arguments)
    except ValueError:
        raise unexpected from None
    if not isinstance(arguments, dict):
        raise unexpected
    return ToolProposal(calls[0].name, arguments)
