"""Monta o assistente de verdade a partir da configuração do servidor. Sem ASSISTANT_ENABLED, não há um.

Montar não liga nada para uma empresa: o proprietário ainda aprova os modelos, põe os limites de gasto e liga
(docs/ASSISTANT.md#ligar-neste-computador). O que um modelo escreve sozinho continua sem aparecer (DT-55).
"""

from collections.abc import Callable, Mapping

from pydantic import SecretStr

from app.assistant.contracts import Provider
from app.assistant.engine import ChatAssistant
from app.assistant.providers.anthropic_messages import AnthropicProvider
from app.assistant.providers.openai_responses import OpenAIProvider
from app.config import AccessSettings, AssistantSettings, BlingSettings, KnowledgeSettings, WebSearchSettings
from app.erp.coverage import Data
from app.products.bling import from_bling
from app.products.bling_sold import BlingSold
from app.websearch.service import own

# Os provedores que o proprietário autorizou experimentar. O do Google existe, e fica de fora até ser autorizado.
PROVIDERS: Mapping[str, Callable[[SecretStr], Provider]] = {"anthropic": AnthropicProvider, "openai": OpenAIProvider}


def assemble(
    settings: AssistantSettings,
    access: AccessSettings,
    bling: BlingSettings,
    knowledge: KnowledgeSettings,
    web: WebSearchSettings,
) -> ChatAssistant | None:
    settings.check(access)
    searcher = own(web.address())  # um endereço errado aparece ao iniciar, mesmo com o assistente desligado
    if not settings.enabled:
        return None
    return ChatAssistant(
        [PROVIDERS[name](key) for name, key in settings.keys().items()],
        from_bling(bling.reads),
        sold=BlingSold() if Data.ORDERS in bling.reads else None,
        knowledge=knowledge.enabled,
        erp=bool(bling.reads - {Data.CATALOG, Data.STOCK}),
        embedder=knowledge.embedder(),
        web=searcher,
    )
