# Decisões arquiteturais (ADRs)

Use um ADR para decisões novas com impacto relevante, alternativas ou consequências duradouras. Não recrie decisões históricas já documentadas apenas para preencher a pasta. Consulte [ARCHITECTURE.md](../ARCHITECTURE.md) e [BUSINESS_RULES.md](../BUSINESS_RULES.md).

Formato sugerido: identificador permanente, título, data, estado (proposto/aceito/substituído), contexto, alternativas, decisão, consequências, decisão explícita do proprietário quando necessária, referências ao roadmap/Issue/PR e decisão que substitui. Uma proposta não é aceite ou autorização. Preserve registros substituídos e não altere decisões aprovadas silenciosamente.

| Decisão | Estado |
| --- | --- |
| [0001 · MCP para consultas, REST só para o que ele não faz](0001-conectores-do-bling.md) | Proposta, aguarda o aceite do proprietário |
| [0002 · Dois provedores de modelo, atrás de um contrato só](0002-provedores-de-modelo.md) | Proposta, aguarda o aceite do proprietário |
| [0004 · Interpretação estruturada, lida duas vezes](0004-interpretacao-estruturada.md) | Proposta. Só com dados simulados |
| [0005 · Gemini e modelos locais](0005-gemini-e-modelos-locais.md) | Proposta. Nada foi ligado nem instalado |
| [0006 · Roteamento por regras, contexto por necessidade e nenhum cache de respostas](0006-roteamento-contexto-e-cache.md) | Proposta. Só com modelos simulados |
| [0007 · Respostas gerais só com uma fonte escrita](0007-respostas-gerais-com-fonte.md) | Proposta. O texto livre continua bloqueado |
| [0008 · O caminho de volta de quem perdeu todas as provas](0008-recuperacao-humana.md) | Proposta. Nada existe no código |
| [0009 · Pesquisa na internet com um buscador próprio](0009-pesquisa-na-internet.md) | Proposta. O código está desligado |
| [0003 · Leitura das conversas de alguém por quem administra](0003-leitura-de-conversas.md) | Proposta. Nada foi habilitado |
