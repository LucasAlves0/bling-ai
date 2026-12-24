# Base de conhecimento — contrato preliminar

Preparação da colaboração, não implementação da entrega 13. O contrato definitivo depende do planejamento autorizado, fontes e necessidades reais da loja. O [ROADMAP.md](ROADMAP.md) define as dependências 7, 10 e 12 para implementação do RAG.

## Escopo de pesquisa antecipada

Gemini pode, quando autorizado, inventariar fontes, avaliar qualidade e propor exemplos sintéticos. GPT especifica requisitos de qualidade e Claude integra depois. Não criar banco vetorial, ingestão ou armazenamento de produção nesta etapa.

## Campos mínimos propostos

| Campo | Finalidade |
| --- | --- |
| id, tipo, revisão | Identidade controlada e versionamento |
| categoria, marca, modelo, código | Identificação exata; preservar zeros à esquerda |
| afirmação, tipo de relação | Fato de conhecimento; distinguir complementar, substituto e compatível |
| fonte, edição, página/seção, data de consulta | Evidência rastreável |
| responsável, estado de validação | Confirmado, hipótese, conflito ou desconhecido |
| licença/autorização, escopo de acesso, validade | Governança e acesso; remover/reavaliar fonte revogada |

Compatibilidade depende de modelo completo, revisão e tensão quando aplicável. Não confundir aproximação textual com equivalência real; registrar evidência e pedir informação faltante. Não publicar fonte integral sem autorização.

## Armazenamento e handoff

O GitHub público recebe apenas documentação, esquemas, casos sintéticos ou conteúdo autorizado. Catálogos restritos, materiais internos, preço/estoque privados e documentos comerciais ficam em um armazenamento privado escolhido por Lucas. Nenhum armazenamento ou acesso novo é criado por este PR.

A Issue registra referência autorizada, versão, procedência, amostras permitidas e pendências, não documentos confidenciais. O GPT revisa o contrato; Claude usa exemplos sintéticos na integração e filtra acesso antes de recuperar trechos. Atributos finais, formato JSON/CSV e política de ingestão ainda serão definidos. Nenhuma informação de fonte recuperada autoriza chamadas ou mudanças de acesso.
