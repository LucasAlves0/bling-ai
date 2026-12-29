# Gestão de tarefas no GitHub

Em 29/12/2026, com autorização de Lucas, foram criadas só as labels `owner:lucas`, `agent:claude`, `status:acceptance`, `status:blocked` e `status:needs-decision`, aplicadas às issues mantidas abertas (menos a #226). O restante desta configuração, incluindo o quadro, continua proposto e não aplicado. O [roadmap](ROADMAP.md) continua fonte estratégica; não fazer migração retroativa de todas as tarefas.

## Labels propostas

Reaproveitar labels genéricas (bug, documentation, enhancement etc.). Os papéis são labels, não usuários GitHub. Aplicar uma label de responsável e uma de estado por Issue; trocar estado, não acumular. Usar áreas conforme necessário; o ID da entrega/subentrega fica no título e no corpo.

| Label | Cor (hex) | Propósito |
| --- | --- | --- |
| agent:gpt | 8250df | Planejamento e revisão |
| agent:claude | d97706 | Desenvolvimento |
| agent:gemini | 0969da | Conhecimento |
| owner:lucas | 57606a | Decisão do proprietário |
| status:backlog | bfc7d5 | Ainda não priorizado |
| status:ready | 2da44e | Requisitos e autorização conferidos |
| status:in-progress | 0969da | Em execução |
| status:review | bf8700 | Aguarda revisão |
| status:blocked | cf222e | Dependência impede avanço |
| status:needs-decision | 8250df | Decisão do proprietário |
| status:acceptance | 1a7f37 | Aguarda aceite |
| area:frontend | c5def5 | Interface |
| area:backend | c5def5 | API |
| area:security | c5def5 | Segurança |
| area:database | c5def5 | Persistência |
| area:ai | c5def5 | Modelos |
| area:rag | c5def5 | Busca e evidências |
| area:knowledge | c5def5 | Base de conhecimento |
| area:infrastructure | c5def5 | Infraestrutura |
| area:documentation | c5def5 | Documentação |

## Quadro Teseu — Desenvolvimento

Uma visão de Issues/PRs vinculados, preferencialmente em GitHub Projects. Colunas: Backlog, Pronto, Em andamento, Em revisão, Bloqueado/Aguarda decisão, Aguarda aceite, Concluído. Até configurar automação, atualizar labels manualmente; não manter dois estados independentes: o quadro deve refletir as labels/Issue, e o fechamento/aceite depende do proprietário. Se Projects não estiver disponível, filtros por label nas Issues bastam.

## Fluxo de estados

Backlog → Ready (autorização explícita e dependências atendidas) → In progress → Review → Acceptance → Closed (aceite registrado). Revisão com correções volta a In progress. Bloqueios e decisões pendentes retornam ao estado apropriado quando resolvidos. Não usar fechamento automático de Issue ao merge quando o aceite da entrega ainda estiver pendente; vincular com `Refs #N`. Se merge autorizado for parte do aceite, fechar após registrar evidência.

## Encerramento depois do merge

Proposto na consolidação de 29/12/2026, para o backlog não voltar a acumular. Vale a partir do aceite deste texto.

1. **Tarefa** (subentrega ou achado): fecha quando está na `main`, com CI, evidência comentada e revisão. O aceite do escopo técnico é pedido junto com a autorização do merge.
2. **Entrega:** só fecha com o aceite e a caixa do roadmap.
3. No mesmo passo do merge, comentar SHA, CI e o que falta; fechar a tarefa autorizada ou marcar `status:acceptance`.
4. A pendência que sobrevive à tarefa vai para a issue aberta da entrega ou para [TECHNICAL_DEBT.md](TECHNICAL_DEBT.md) antes do fechamento.
5. Ao encerrar uma entrega, conferir que toda issue ligada a ela está fechada ou tem uma label de estado.

## Primeiras tarefas candidatas — não criadas nem autorizadas por este documento

| Tarefa | Papel | Dependência/condição | Resultado |
| --- | --- | --- | --- |
| [5.4] Validações físicas pendentes | Lucas | Entrega 5 aceita; E03, E04, E09 e E10 pendentes; DT-42 e DT-43 permanecem abertas | Evidências com leitor de tela real, computador de vendedor e celular físico, sem dados reais |
| [6.1] Especificar conectores | GPT | Conferir entregas 4/5, limites do MCP e evidência do PDV; planejamento não autoriza implementação | Contratos e critérios de aceite para 6.1 |
| [13.1-pesquisa] Inventário de fontes e estrutura | Gemini | Autorizar pesquisa, armazenamento e publicação; não antecipar ingestão/RAG | Inventário com fontes, licença, escopo, lacunas e amostra permitida |
| [DT-13] Proteção da main | Lucas | Avaliar revisões com conta compartilhada e checks atuais, autorização administrativa | Configuração verificada em etapa separada |

Não criar Issues retroativas para PRs já integrados. A próxima sessão valida estado remoto e local, cria apenas tarefas que não dupliquem trabalho e registra autorização. Modelos: [.github/ISSUE_TEMPLATE](../.github/ISSUE_TEMPLATE) e [PR](../.github/pull_request_template.md).
