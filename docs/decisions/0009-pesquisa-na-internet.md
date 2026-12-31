# 0009 · Pesquisa na internet com um buscador próprio

- **Data:** 30/12/2026
- **Estado:** aprovada para avaliação local em 30/12/2026, e medida. Usar na loja continua sendo uma proposta. O código está desligado e nada foi contratado.
- **Referências:** Issue [#246](https://github.com/LucasAlves0/bling-ai/issues/246), [WEB_SEARCH.md](../WEB_SEARCH.md), decisões [0002](0002-provedores-de-modelo.md) e [0007](0007-respostas-gerais-com-fonte.md)

## Contexto

O balcão precisa de informação pública que a base técnica não tem. O orçamento é zero, e nenhum dado da loja pode sair. O texto de uma página é de quem a escreveu: pode estar errado, ou tentar dar ordens ao modelo.

## Alternativas

Preços e termos lidos nas páginas oficiais em 30/12/2026. A última coluna supõe 3.000 pesquisas por mês, cerca de 100 por dia.

| | Preço | Condições que pesam | Estimativa por mês |
| --- | --- | --- | --- |
| **SearXNG próprio** | Grátis, [AGPL-3.0](https://github.com/searxng/searxng) | Alguém opera o servidor. Os buscadores de origem podem recusar ou limitar | US$ 0, mais o servidor |
| Brave | [US$ 5 por mil](https://api-dashboard.search.brave.com/documentation/pricing), com US$ 5 de crédito por mês | Pede cartão. Os [termos](https://api-dashboard.search.brave.com/terms-of-service) proíbem guardar os resultados | US$ 10 |
| Tavily | [US$ 8 por mil](https://docs.tavily.com/guides/api-credits), com mil grátis por mês, sem cartão | A [ajuda](https://docs.tavily.com/faq/faq.md) fala em não reter dados, e os [termos](https://www.tavily.com/terms) pedem uma licença ampla: esclarecer antes | US$ 16 |
| Busca da OpenAI | [US$ 10 por mil](https://developers.openai.com/api/docs/pricing), mais tokens | O provedor recebe a conversa, e o modelo lê as páginas | US$ 30, mais tokens |
| Busca da Anthropic | [US$ 10 por mil](https://platform.claude.com/docs/en/agents-and-tools/tool-use/web-search-tool), mais tokens | As mesmas, e obriga a mostrar as citações | US$ 30, mais tokens |
| Busca do Gemini | [5 mil grátis por mês no nível pago](https://aistudio.google.com/docs/pricing), depois US$ 14 por mil | As mesmas, e [limita o que se guarda](https://aistudio.google.com/docs/terms) | Só os tokens, dentro da cota |

A API de busca do Google não aceita clientes novos e [termina em 1/1/2027](https://developers.google.com/custom-search/v1/overview). Só o SearXNG foi [medido](../WEB_SEARCH.md#a-primeira-medição): 20 de 20 perguntas respondidas, mediana de 1,6 a 3,1 s, trechos úteis em 14. As pagas não foram, porque pediriam uma conta.

## Decisão proposta

1. **SearXNG do próprio operador**, porque custa zero e nenhum fornecedor recebe quem perguntou. Os buscadores de origem ainda recebem as palavras, vindas do servidor da loja.
2. **A busca dos provedores de modelo fica de fora:** ela daria a conversa ao provedor e o texto das páginas ao modelo.
3. **O modelo não lê as páginas.** A resposta traz os trechos e os endereços, sem resumo. É menos cômodo, e uma página não consegue mandar em nada.
4. O contrato (`SearchEngine`) aceita outro buscador sem mudar o resto. A Brave seria a primeira opção paga, sem guardar os resultados por uma hora nem os endereços na conversa, ou com uma licença que permita.

## Consequências

- Um SearXNG instável deixa a pesquisa instável. Três dos sete buscadores de origem já recusaram ou falharam na primeira pergunta, e só alguns dias de uso dirão o resto.
- Uma resposta redigida a partir das páginas exige outra decisão, com prova contra instruções escondidas.

## O que o proprietário decide

Se aceita o buscador próprio na loja, quem o opera e onde. Antes, alguém do balcão confere os trechos.
