# Teseu • Roteiro de entregas

**Versão 1 · 22/12/2026 · 17 entregas principais · 74 subentregas**

## Estado de progresso

Atualizado em 29/12/2026. "Adiantado" indica código que já existe, mas ainda não passou pelo aceite do tópico. Evidências em [PROJECT_AUDIT.md](PROJECT_AUDIT.md); pendências em [TECHNICAL_DEBT.md](TECHNICAL_DEBT.md).

| Entrega | Estado | O que já existe |
| --- | --- | --- |
| 1 | **Concluída**, aceita em 22/12/2026 | Inventário, testes, pipeline e documentação |
| 2 | **Concluída**, aceita em 23/12/2026 | [Viável com restrições, validação parcial](experiments/POS_MONITORING_RESULTS.md): pedidos observados no Bling real antes do pagamento. O que não foi testado passou para 8.5 e 9.6 |
| 3 | **Concluída**, aceita em 23/12/2026 | [Banco, migrações e papéis](DATABASE.md), [fila e worker](WORKER.md), [backup e restauração](BACKUP.md), validados com dados fictícios |
| 4 | **Concluída**, aceita em 24/12/2026 | [Perfis, isolamento, trilha e convites](ACCESS.md), [entrada, saída e proteção das rotas](AUTHENTICATION.md), [segundo fator e recuperação](ACCOUNT_SECURITY.md) e [gestão da equipe](TEAM.md), validados com dados fictícios |
| 5 | **Concluída**, aceita em 24/12/2026 com pendências de validação | Identidade Teseu, navegação, perfil e experiência de uso, com dados fictícios. [Aceite e limites](#5-interface-moderna-e-perfil-pessoal) |
| 6 | Implementada, **em revisão** | [Conexão por empresa](BLING.md), [vínculos e computadores](LINKS.md) e [situação das integrações](INTEGRATIONS.md), com o Bling simulado |
| 7 | Implementada, **em revisão** | [Regras em versões](RULES.md), [pedidos, totais e comparações](SALES.md) e [produtos e estoque](PRODUCTS.md). Produtos só com catálogo simulado |
| 8 | 8.1 a 8.4 implementadas, **em revisão** | [Entrada dos avisos](POS_EVENTS.md) e [Central de Operações](OPERATIONS.md), com avisos simulados. Falta a 8.5, na loja |
| 9 | 9.1 a 9.5 implementadas, **em revisão** | [Regras, motor, avisos e resultados](OFFERS.md), com tudo simulado. Falta a 9.6, na loja |
| 10 | Implementada, **em revisão** | [Conversas privadas, transmissão, consultas, contexto e memória](ASSISTANT.md), com modelo e Bling simulados. O chat de uma pergunta por vez continua |
| 11 | Implementada, **em revisão** | [Provedores, modelos e orçamento](ASSISTANT.md#provedores-de-modelo) e [avaliação](EVALUATION.md). Nenhum modelo real foi chamado |
| 12 | Implementada, **em revisão** | [Anexos](ATTACHMENTS.md), com arquivos inventados. Desligados fora da demonstração, por falta de um analisador de ameaças |
| 13 | Implementada em parte, **em revisão** e desligada | [Base técnica, biblioteca da loja, busca, respostas com fonte e contribuições](KNOWLEDGE_BASE.md), com dados fictícios. Não há conhecimento verificado para publicar |
| 14 | Implementada, **em revisão** | [Painel, alertas e controles](PANEL.md), com dados fictícios |
| 15 | 15.1 a 15.4 implementadas, **em revisão** | [Recomendações aprendidas](LEARNING.md), com vendas inventadas e desligadas. Faltam uma fonte real e as decisões da loja |
| 16 | 16.1 e 16.4 com preparação local, **em revisão** | [Homologação local](HOMOLOGATION.md) e [prontidão](READINESS.md), só com dados fictícios. Nada foi hospedado nem contratado |
| 17 | Não iniciada | — |

Em 29/12/2026, o backlog das entregas 6 a 14 foi consolidado ([plano e matriz](https://github.com/LucasAlves0/bling-ai/issues/228)): Lucas aceitou o **escopo técnico** de tarefas já integradas, que foram encerradas. Isso não é aceite de entrega. O que falta segue nas issues de cada entrega, na homologação restrita ([#230](https://github.com/LucasAlves0/bling-ai/issues/230)) e nos portões do piloto ([#231](https://github.com/LucasAlves0/bling-ai/issues/231)).

As caixas abaixo só são marcadas no aceite do proprietário do projeto.

## Como usar com os agentes

- GPT especifica Issues vinculadas aos IDs permanentes; Claude ou Gemini executam apenas tarefas autorizadas. Consulte [COLLABORATION.md](COLLABORATION.md) e [TASK_MANAGEMENT.md](TASK_MANAGEMENT.md). O roadmap permanece a fonte dos aceites.

- **“Prompt do tópico 4”** inclui 4.1 a 4.4 e o teste integrado da entrega. **“Prompt do tópico 4.2”** solicita apenas o fluxo de autenticação daquele item. Um tópico principal é a integração dos filhos, sem repetir o que já foi concluído.
- Os números são permanentes. Acrescentar itens ao fim da seção correspondente e manter referências a itens concluídos ou substituídos. Não ordenar os códigos como números decimais.
- As caixas representam aceite nesta versão do plano. Um item aberto pode já ter código pronto. Na primeira revisão, assinalar o que estiver comprovado e registrar a evidência. Usar **parcial**, **bloqueado** ou **aguarda validação real** quando apropriado.
- A ordem dentro de cada entrega é sugerida. Para pedir um subitem isolado, usar os contratos já entregues ou simulações explícitas. Se uma dependência faltar, registrar o limite sem declarar a integração real concluída.
- Um tópico pode ocupar uma branch de funcionalidade e vários commits. Separar PRs quando as mudanças forem independentes. Preservar alterações locais e seguir a política do repositório. O plano não autoriza merges, deploys, envios externos ou gastos.

## Caminho recomendado

1. **Começar pelo tópico 1.** O [repositório](https://github.com/LucasAlves0/bling-ai) tinha três PRs abertos na consulta de 22/12/2026, referentes a [OAuth e MCP](https://github.com/LucasAlves0/bling-ai/pull/1), [pedidos](https://github.com/LucasAlves0/bling-ai/pull/2) e [chat](https://github.com/LucasAlves0/bling-ai/pull/3). Houve validação real relatada dessas funções. A pasta local pode conter outras entregas.
2. **Executar 2 e 3 em paralelo**, quando possível. O teste do caixa não deve atrasar login, interface e dados. O pedido já aparece antes do pagamento e cada funcionário usa PC e conta individuais no Chrome. Ainda precisamos medir o evento e a identificação do responsável.
3. **Concluir 4 a 7** para ter acesso individual e consultas confiáveis. Depois seguir em duas frentes, balcão em 8–9 e assistente em 10–13.
4. **Consolidar 14 e preparar 16.** O tópico 15 pode iniciar com dados suficientes. Se o histórico for insuficiente, a versão 1.0 pode operar apenas com recomendações aprovadas manualmente.
5. **Abrir o piloto em 17.** A análise de 15.4 pode terminar depois do piloto. Não impedir a liberação de funções independentes por falta de evidência de ganho comercial.

## Critério comum de conclusão

- Conferir AGENTS.md, README, estado do Git, implementação atual e testes relevantes antes de alterar código. Aproveitar o que funcionar.
- Manter segurança, autorização no servidor, métricas de custo, testes de falhas e documentação em cada entrega desde o início. Aplicar limites antes de habilitar chamadas pagas. Usar dados sintéticos em testes e demonstrações.
- Manter o Bling em modo de consulta. Recomendações são informativas. A venda continua no Frente de Caixa mesmo se o assistente estiver indisponível.
- Cada handoff de implementação (PR ou Issue) deve indicar itens abordados, alterações, testes executados e resultados, evidências, pendências e como validar no Windows. Diferenciar simulação de validação real.
- Para cada tópico, registrar data, versão ou commit, verificações e decisão de aceite. Considerá-lo concluído quando os subitens aplicáveis e o teste integrado forem validados.

---

## 1. Base validada e testes automáticos

**Dependências** — Início

**Aceite do tópico** — Uma pessoa consegue reproduzir o projeto e verificar as funcionalidades existentes sem usar credenciais reais.

- [x] **1.1 · Inventário do projeto** — Comparar o checkout local, a main, as branches, os PRs 1–3 e o plano v2. Registrar por recurso o que funciona, o que existe parcialmente e o que falta, incluindo UI e totais.
- [x] **1.2 · Versão de referência** — Identificar a base que preserva o trabalho local e documentar a ordem de integração dos PRs, sem sobrescrever alterações, publicar ou fazer merge automaticamente.
- [x] **1.3 · Testes de regressão** — Rodar a suíte e cobrir saúde da API, autorização, paginação, detalhes, situações e chat com dados fictícios. Registrar falhas preexistentes.
- [x] **1.4 · Integração contínua** — Executar testes em PRs sem depender de Bling ou IA reais. Documentar execução em PowerShell e manter README e AGENTS.md coerentes com a versão verificada.

**Registro de aceite** — Data 22/12/2026 · Versão `main` em `a713558` · Evidência [PROJECT_AUDIT.md](PROJECT_AUDIT.md) e [GitHub Actions na `main`](https://github.com/LucasAlves0/bling-ai/actions/runs/51123971350) · Pendências: nenhuma que impeça as próximas entregas; limitações em [TECHNICAL_DEBT.md](TECHNICAL_DEBT.md)

## 2. Prova de viabilidade no Frente de Caixa

**Dependências** — 1 • pode avançar junto com 3

**Aceite do tópico** — Um relatório demonstra se é possível sugerir a peça no computador certo antes do pagamento, com evidências e limitações.

- [x] **2.1 · Receptor de teste** — Preparar ambiente isolado para eventos de pedidos do app Bling, separado do login MCP. Validar assinatura e empresa, usar HTTPS e excluir dados sensíveis do registro.
- [x] **2.2 · Linha do tempo da venda** — Medir inserção, alteração, remoção de item e finalização ou cancelamento. Comparar hora da ação, evento e disponibilidade dos itens no detalhe do pedido.
- [x] **2.3 · Identificação do vendedor** — Testar dois usuários em dois PCs ao mesmo tempo. Registrar quando loja, pedido e vendedor ou operador ficam identificáveis. Não presumir que o usuário logado é o vendedor registrado.
- [x] **2.4 · Aviso experimental e decisão** — Com permissão, testar um aviso fictício no Chrome com o caixa em primeiro plano. Se faltar vínculo ou tempo hábil, avaliar associação explícita do pedido ou integração autorizada. Registrar decisão e evidências, mesmo se o resultado for negativo.

**Situação em 23/12/2026** — Viável com restrições, validação parcial. **As caixas registram o aceite da prova, não que todos os testes foram feitos:** a tabela diz o que faltou e para onde foi. Evidências em [POS_MONITORING_RESULTS.md](experiments/POS_MONITORING_RESULTS.md); roteiro em [POS_MONITORING.md](experiments/POS_MONITORING.md).

| Item | O que foi feito | O que não foi feito, e onde continua |
| --- | --- | --- |
| 2.1 | Receptor validado experimentalmente com o Bling real | — |
| 2.2 | Inclusão, quantidade e remoção observadas | Desconto, trocas, venda parada, finalização, cancelamento e tempo útil para oferecer: 8.5 |
| 2.3 | O vendedor vem no pedido, mas só depois que a venda é salva | Como tê-lo desde o início, com prioridade para um login ligado ao cadastro de vendedor, e dois caixas ao mesmo tempo: 9.6 |
| 2.4 | Aviso visto no Windows em simulação; decisão registrada | Aviso a partir de uma venda real, com o caixa em primeiro plano: 9.6 |

**Registro de aceite** — Data 23/12/2026 · Versão `main`, com o PR 8 · Evidência [POS_MONITORING_RESULTS.md](experiments/POS_MONITORING_RESULTS.md) · Pendências: as da tabela, transferidas para 8.5 e 9.6; não impedem a entrega 3

## 3. Banco de dados e ambiente reproduzível

**Dependências** — 1

**Aceite do tópico** — A aplicação sobe em ambiente limpo, preserva dados após reinício e permite desfazer uma atualização de teste.

- [x] **3.1 · Ambiente local** — Preservar FastAPI e a interface existente. Preparar PostgreSQL, configuração por ambiente e inicialização documentada com Docker Compose ou equivalente já adotado.
- [x] **3.2 · Migrações e modelo inicial** — Criar empresas, unidades, usuários, vínculos e restrições de integridade. Testar criação do zero e atualização de uma cópia sintética.
- [x] **3.3 · Processamento em segundo plano** — Disponibilizar um trabalhador para eventos e arquivos com tarefas persistentes, limites de tentativas e acompanhamento de falhas. Validar retomada após interrupção.
- [x] **3.4 · Recuperação dos dados** — Gerar dados de demonstração, testar restauração em banco isolado e documentar como recuperar a versão anterior sem perder registros.

**Evidências** — Só com dados fictícios e bancos descartáveis:

| Item | Documento | Testes, em `tests/integration/` |
| --- | --- | --- |
| 3.1 | [Primeira vez](DATABASE.md#primeira-vez) e [papéis](DATABASE.md#papéis-e-permissões) | `test_connection.py`, `test_container.py`, `test_permissions.py` |
| 3.2 | [Modelo](DATABASE.md#modelo-de-dados) e [migrações](DATABASE.md#migrações) | `test_organization.py`, `test_migrations.py`, `test_errors.py` |
| 3.3 | [Garantias da fila](WORKER.md#garantias) | `test_queue.py`, `test_processes.py` |
| 3.4 | [Backup e recuperação](BACKUP.md) | `test_backup.py` |

**Registro de aceite** — Data 23/12/2026 · Versão PR 9, código em `19a043d` · Evidência tabela acima e [GitHub Actions](https://github.com/LucasAlves0/bling-ai/actions/runs/51376612310): 155 testes sem banco, 91 de integração e 96% de cobertura · Pendências: DT-24 e DT-26 a DT-31 em [TECHNICAL_DEBT.md](TECHNICAL_DEBT.md); volume real, Azure e recuperação em outro computador não foram testados

## 4. Login, cadastro e permissões

**Dependências** — 3

**Aceite do tópico** — Duas pessoas de unidades diferentes entram, acessam apenas o permitido e perdem acesso assim que o vínculo é revogado.

- [x] **4.1 · Proprietário e convites** — Ativar a primeira conta de proprietário sem senha padrão. Permitir convite individual, expiração, cancelamento e conclusão do cadastro.
- [x] **4.2 · Telas de autenticação** — Entregar login, recuperação de acesso, segundo fator para contas privilegiadas e logout. Comprovar o controle do e-mail antes do acesso efetivo, com envio simulado no desenvolvimento. Testar tentativas excessivas, sessão expirada e revogação. [Decisões e etapas](ACCESS.md#decisões-para-a-42).
- [x] **4.3 · Perfis e unidades** — Aplicar no backend a matriz de proprietário, administrador, gerente e vendedor. Prever permissão de curadoria, acesso por unidade e limites para valores, custos e margens.
- [x] **4.4 · Gestão de acesso** — Convidar, alterar permissões, bloquear contas, encerrar sessões e consultar a trilha administrativa. Provar que a API recusa acesso indevido mesmo por ID direto.

**Evidências por etapa** — Só com dados fictícios, com o Bling, a OpenAI e o e-mail simulados.

| Etapa | PR | Documento | Testes, em `tests/integration/` |
| --- | --- | --- | --- |
| 4.2.2 a 4.2.6 | 13 a 17 | [Entrada e saída](AUTHENTICATION.md), [segundo fator e recuperação](ACCOUNT_SECURITY.md) e [quarentena](BACKUP.md#depois-de-restaurar) | `test_session_routes.py`, `test_mail.py`, `test_factors.py`, `test_recovery.py`, `test_quarantine.py` |
| 4.3 | 18 | [Como uma operação é autorizada](ACCESS.md#como-uma-operação-é-autorizada) | `test_scope.py` |
| 4.4 | 19 | [Gestão da equipe](TEAM.md) | `test_team.py`, `test_own_account.py` |
| Correções da revisão final | 20 | [Teto do segundo fator e links](ACCOUNT_SECURITY.md#tentativas-demais) e [restauração sem a origem](BACKUP.md#sem-o-banco-de-origem) | `test_limits.py`, `test_quarantine.py` |
| Aceite do tópico | o da 4.4 | — | `test_journey.py`: duas pessoas de unidades diferentes, antes e depois da revogação |

**Registro de aceite da 4.1** — Data 23/12/2026 · Versão PR 11, código em `9ef596d` · Evidência [GitHub Actions](https://github.com/LucasAlves0/bling-ai/actions/runs/51425132521): 183 testes sem banco, 246 de integração, 48 da interface e 97% de cobertura; regras e testes em [ACCESS.md](ACCESS.md#regras-da-entrega-41) · Pendências: DT-35, DT-36 e DT-37, na 4.2; e-mails longos e leitor de tela, na 5.4. Validada só com dados fictícios

**Registro de aceite da entrega** — Data 24/12/2026 · Versão PRs 10 a 20, código em `8d7005c` · Evidência tabela acima e [GitHub Actions](https://github.com/LucasAlves0/bling-ai/actions/runs/51591334787): 276 testes sem banco, 650 de integração, 165 da interface e 97% de cobertura; roteiro de 23 etapas no Chrome · Pendências: DT-27, DT-39, DT-40 e DT-41 em [TECHNICAL_DEBT.md](TECHNICAL_DEBT.md); outros navegadores, leitor de tela, gerenciadores de senha e o login com o Bling e a OpenAI reais não foram testados. O aceite não libera dados reais

## 5. Interface moderna e perfil pessoal

**Dependências** — 4 • protótipos podem começar depois de 1

**Aceite do tópico** — O funcionário acessa o aplicativo no computador ou celular, configura seu perfil e encontra as funções permitidas.

As quatro etapas foram autorizadas juntas em 24/12/2026, implementadas em PRs empilhados e integradas na ordem 22, 24, 25 e 26. Lucas aprovou a revisão visual e autorizou os merges. As caixas registram esse aceite, não que todos os testes físicos foram feitos; veja as exceções abaixo.

| Subentrega | Situação |
| --- | --- |
| 5.1 | Aceita e integrada. [Sistema visual](design/README.md) |
| 5.2 | Aceita e integrada. [Navegação](INTERFACE.md#navegação). O seletor de unidade ficou para a 6.3: até lá, o Bling não informa a unidade de um pedido, e um seletor não filtraria nada |
| 5.3 | Aceita e integrada. [Perfil, preferências e apelido](PROFILE.md). O apelido identifica a sessão; o computador autorizado é da 6.3 |
| 5.4 | Aceita e integrada. [Estados, falhas e acessibilidade](INTERFACE.md#estados-e-falhas). Faltam o leitor de tela real, o Chrome de um vendedor e o celular físico com teclado virtual, que dependem de pessoas |

- [x] **5.1 · Sistema visual** — Aplicar tipografia, cores, componentes e temas claro, escuro e automático às telas existentes. Conferir contraste e foco por teclado.
- [x] **5.2 · Navegação responsiva** — Entregar barra lateral, seletor de unidade e navegação para chat, vendas, biblioteca, alertas e administração. Ocultar seções indisponíveis, sem botões fictícios.
- [x] **5.3 · Meu perfil e dispositivos** — Editar nome e preferências, consultar sessões, identificar o PC atual e desconectar um dispositivo. Confirmar persistência após novo login.
- [x] **5.4 · Experiência de uso** — Tratar carregamento, ausência de resultados, falha de rede e sessão expirada. Validar teclado, leitor de tela real, telas estreitas e Chrome dos vendedores. Mostrar por inteiro um e-mail longo no celular: na página do convite, ele aparece cortado em 320 px.

**Registro de aceite** — Data 24/12/2026 · Versão `main` em `de9c35f969268f138a59ceec9e8ee53142e5ec51` · PRs [22](https://github.com/LucasAlves0/bling-ai/pull/22), [24](https://github.com/LucasAlves0/bling-ai/pull/24), [25](https://github.com/LucasAlves0/bling-ai/pull/25) e [26](https://github.com/LucasAlves0/bling-ai/pull/26) · [CI final da main](https://github.com/LucasAlves0/bling-ai/actions/runs/51639767951), quatro verificações aprovadas.

**Evidências e limites:** segundo o relatório de implementação, 946 testes de API/integração (97% de cobertura), 215 de interface (99,75% das linhas), 96 verificações no Chrome sem falha e migração `0021` executada somente em bancos descartáveis. Na suíte local, quatro erros de conexão foram seguidos pela aprovação da repetição dos quatro módulos (152 testes); o CI final passou. Bling e OpenAI simulados. E03 (leitor de tela real, DT-42) e E09 (computador de vendedor, DT-43) continuam pendentes; E04 e E10 foram verificados por emulação, ainda sem celular físico. DT-44 continua aberta. Seletor de unidade transferido para 6.3. O aceite não libera dados reais (DT-27 e DT-41) nem autoriza a entrega 6.

## 6. Integração empresarial com o Bling

**Dependências** — 4 e 5 • aproveitar evidências de 2

**Aceite do tópico** — O proprietário conecta a empresa uma vez, acompanha o estado da integração e pode revogar o acesso.

- [ ] **6.1 · Conexões por empresa** — Distinguir o conector MCP das credenciais do app REST e de seus webhooks. Definir permissões mínimas e expor à aplicação apenas operações de leitura aprovadas.
- [ ] **6.2 · Persistência da autorização** — Proteger tokens no servidor, renovar quando aplicável, tratar concorrência, reconectar e revogar. Testar reinício e expiração sem expor segredos.
- [ ] **6.3 · Vínculo de vendedores** — Mapear usuário do app, vendedor ou operador confirmado no Bling, unidade e dispositivo autorizado. Impedir encaminhamento em caso de ambiguidade. Com o vínculo entre unidade e loja, entregar o seletor de unidade que ficou da 5.2.
- [ ] **6.4 · Tela de integrações** — Exibir última comunicação, estado das conexões, permissões, falhas tratadas e ações de reconexão. Testar indisponibilidade sem afetar o uso do caixa.

**Andamento** — Autorizada pelo proprietário em 24/12/2026, com um PR por etapa e aceite integrado na [Issue 27](https://github.com/LucasAlves0/bling-ai/issues/27). Nada foi aceito ainda.

| Subentrega | Situação |
| --- | --- |
| 6.1 | Implementada e em revisão, só com o Bling simulado. [Conexões](BLING.md) e [decisão 0001](decisions/0001-conectores-do-bling.md), que aguarda aceite |
| 6.2 | Implementada e em revisão, só com o Bling simulado. [Onde o acesso fica](BLING.md#onde-o-acesso-fica) |
| 6.3 | Implementada e em revisão, só com dados fictícios. [Vínculos e computadores](LINKS.md). Os pedidos por unidade continuam bloqueados: o MCP não tem filtro de loja |
| 6.4 | Implementada e em revisão, só com o Bling simulado. [Situação, falhas e ritmo](INTEGRATIONS.md) e [roteiro de validação](INTEGRATIONS.md#roteiro-de-validação-da-entrega-6) da entrega inteira. O limite real de consultas não foi medido (DT-19) |

**Registro de aceite** — Data ___ · Versão ___ · Evidência ___ · Pendências ___

## 7. Vendas, produtos e estoque confiáveis

**Dependências** — 6

**Aceite do tópico** — Um gestor reproduz os números no Bling e um vendedor consulta a disponibilidade de uma peça na unidade permitida.

- [ ] **7.1 · Regras comerciais aprovadas** — Versionar com a loja quais situações contam, devoluções, cancelamentos, descontos, frete, data, fuso e agrupamento por unidade. Não inventar decisões pendentes.
- [ ] **7.2 · Consulta de pedidos** — Validar ou completar filtros, paginação, detalhes, itens e situações. Mostrar nomes do catálogo da conta e tratar datas ausentes, inclusive 0000-00-00.
- [ ] **7.3 · Totais e comparações** — Calcular em Python com Decimal e todas as páginas, sem duplicidade. Reconciliar com o ERP e evitar apresentar uma soma parcial como definitiva.
- [ ] **7.4 · Catálogo e estoque** — Consultar código, descrição, preço permitido e saldo por unidade ou depósito. Mostrar horário de atualização e distinguir saldo zero de informação indisponível.

**Andamento** — Autorizada pelo proprietário em 24/12/2026, com aceite integrado na [Issue 35](https://github.com/LucasAlves0/bling-ai/issues/35). Nada foi aceito ainda.

| Subentrega | Situação |
| --- | --- |
| 7.1 | Implementada e em revisão. [Regras em versões](RULES.md). Pedidos em aberto, fuso e períodos relativos esperam a decisão do proprietário |
| 7.2 | Implementada e em revisão. [Pedidos](SALES.md). O filtro por situação nunca foi observado no Bling real (DT-48) |
| 7.3 | Implementada e em revisão. [Totais e comparações](SALES.md). Falta reconciliar com o ERP real |
| 7.4 | Implementada e em revisão, **só com catálogo simulado**. [Produtos e estoque](PRODUCTS.md). Nenhum contrato real lido (DT-49) |

**Registro de aceite** — Data ___ · Versão ___ · Evidência ___ · Pendências ___

## 8. Central de vendas ao vivo

**Dependências** — 2, 6 e 7

**Aceite do tópico** — A gerência acompanha pedidos por unidade. Eventos repetidos, atrasados e cancelamentos preservam os totais corretos.

- [ ] **8.1 · Entrada confiável de eventos** — Promover o receptor validado em 2 para uso contínuo. Persistir o evento validado, deduplicar por empresa e integração e confirmar o recebimento.
- [ ] **8.2 · Atualização de pedidos** — Processar a fila, consultar detalhes somente quando necessário e reconciliar alterações fora de ordem, exclusões e falhas. Testar reprocessamento.
- [ ] **8.3 · Tela de operações** — Exibir pedidos ativos, unidades, vendedor quando identificado, duração, itens, valores permitidos e última sincronização. Usar 20 minutos como inatividade configurável.
- [ ] **8.4 · Atualização da tela e recuperação** — Atualizar sem recarregar, recuperar lacunas após reconexão e sinalizar defasagem. Se 2 não confirmar venda em andamento, mostrar apenas os estados observados.
- [ ] **8.5 · Cenários de venda que a prova não cobriu** — No Bling real, com autorização, repetir os cenários controlados e executar os que faltaram: desconto, troca de cliente e de vendedor, venda parada, finalização e cancelamento. Medir o tempo entre identificar a oportunidade e o último momento em que ainda dá para oferecer o produto.

**Andamento** — Autorizada pelo proprietário em 24/12/2026, com aceite integrado na [Issue 40](https://github.com/LucasAlves0/bling-ai/issues/40). Nada foi aceito ainda.

| Subentrega | Situação |
| --- | --- |
| 8.1 | Implementada e em revisão, só com avisos simulados. [Entrada](POS_EVENTS.md#entrada) |
| 8.2 | Implementada e em revisão, só com o Bling simulado. [O que é guardado](POS_EVENTS.md#o-que-o-teseu-guarda-de-cada-venda) |
| 8.3 | Implementada e em revisão. [Central de Operações](OPERATIONS.md) |
| 8.4 | Implementada e em revisão. [Atualização sozinha](OPERATIONS.md#atualização-sozinha) |
| 8.5 | **Não executada.** [Roteiro pronto](REAL_VALIDATION.md#85--vendas), à espera de autorização |

**Registro de aceite** — Data ___ · Versão ___ · Evidência ___ · Pendências ___

## 9. Sugestões de venda e notificações no Chrome

**Dependências** — 5 e 8 • avisos ao vivo condicionados a 2

**Aceite do tópico** — Uma sugestão útil chega uma única vez ao vendedor correto, sem chamada a modelo generativo e sem alterar o pedido.

- [ ] **9.1 · Editor de regras** — Permitir que a gerência cadastre e simule pares X → Y por unidade, compatibilidade e vigência. Começar com 10 a 20 pares aprovados pela equipe, se disponíveis.
- [ ] **9.2 · Motor de recomendação local** — Verificar X presente, Y ausente, compatibilidade, estoque disponível e pedido ativo. Revalidar antes do envio e suprimir sugestões repetidas ou obsoletas.
- [ ] **9.3 · Simulação silenciosa** — Registrar oportunidades, motivos de descarte, latência e custo sem enviar avisos. Testar caixas simultâneos, item removido e pagamento realizado.
- [ ] **9.4 · Central de notificações e Web Push** — Entregar avisos internos e notificações opcionais por dispositivo, com opt-in, pausa, expiração e desligamento global. Começar com uma sugestão por pedido e bloquear destinos incertos.
- [ ] **9.5 · Resultado da oferta** — Registrar “Já ofereci”, “Dispensar” e “Incompatível”. Identificar inclusão posterior e permanência do item na venda finalizada, separando essas etapas.
- [ ] **9.6 · Vendedor e aviso no caixa real** — Antes de ligar avisos: verificar se um login ligado ao cadastro de vendedor preenche o campo desde o primeiro produto; confirmar o aviso com o Frente de Caixa em primeiro plano, a partir de uma venda real; e provar que, em dois computadores, cada vendedor recebe só o seu. Sem isso, não há avisos ao vivo.

**Andamento** — Autorizada pelo proprietário em 24/12/2026, com aceite integrado na [Issue 45](https://github.com/LucasAlves0/bling-ai/issues/45). Nada foi aceito ainda. A [demonstração local](DEMO.md) percorre as entregas 6 a 9.

| Subentrega | Situação |
| --- | --- |
| 9.1 | Implementada e em revisão. [Regras](OFFERS.md#regras). Faltam os pares aprovados pela equipe |
| 9.2 | Implementada e em revisão. [Como a decisão é tomada](OFFERS.md#como-a-decisão-é-tomada) |
| 9.3 | Implementada e em revisão, com 1 a 50 vendedores simulados. [Desempenho medido](OFFERS.md#desempenho-medido) |
| 9.4 | Implementada e em revisão, com o serviço de avisos simulado. [Como a pessoa recebe](OFFERS.md#como-a-pessoa-recebe) |
| 9.5 | Implementada e em revisão. [Como os resultados são contados](OFFERS.md#como-os-resultados-são-contados) |
| 9.6 | **Não executada.** [Roteiro pronto](REAL_VALIDATION.md#96--avisos), à espera de autorização |

**Registro de aceite** — Data ___ · Versão ___ · Evidência ___ · Pendências ___

## 10. Chat com histórico e memória

**Dependências** — 5 e 7 • pode avançar junto com 8 e 9

**Aceite do tópico** — O vendedor retoma uma conversa, faz perguntas gerais e continua consultas à loja sem repetir filtros ou perder a referência à peça.

- [ ] **10.1 · Conversas privadas** — Criar, renomear, pesquisar, fixar, arquivar e excluir chats. Testar persistência e isolamento por pessoa e empresa.
- [ ] **10.2 · Experiência de conversa** — Exibir respostas progressivas, botão de interromper, copiar, tentar novamente e avaliar. Mostrar fontes, tabelas e detalhes em painel lateral.
- [ ] **10.3 · Perguntas e ferramentas** — Responder sobre o setor e o uso do Bling, pedir dados faltantes e consultar pedidos, totais, catálogo ou estoque só quando necessário. Usar contrato comum de IA e validar permissões no servidor.
- [ ] **10.4 · Continuidade da conversa** — Preservar período, loja, peça e filtros para pedidos como “agora só os cancelados” e “e na outra unidade?”. Confirmar referências ambíguas e revalidar acesso.
- [ ] **10.5 · Memória controlada** — Separar histórico, preferências pessoais e conhecimento aprovado da loja. Permitir ver, corrigir, desligar e apagar memórias. Incluir conversa temporária e informar limites de retenção.

| Subentrega | Situação |
| --- | --- |
| 10.1 | Implementada e em revisão. [De quem é uma conversa](ASSISTANT.md#de-quem-é-uma-conversa) |
| 10.2 | Implementada e em revisão, com um assistente simulado. [Como a resposta chega](ASSISTANT.md#como-a-resposta-chega) |
| 10.3 | Implementada e em revisão, com provedor, Bling e catálogo simulados. [Quem decide o quê](ASSISTANT.md#quem-decide-o-quê) |
| 10.4 | Implementada e em revisão, com provedor, Bling e catálogo simulados. [O que uma pergunta aproveita](ASSISTANT.md#o-que-uma-pergunta-aproveita-da-anterior) |
| 10.5 | Implementada e em revisão. O prazo de guarda espera uma decisão. [Memória](ASSISTANT.md#memória), [conversa temporária](ASSISTANT.md#conversa-temporária) e [prazo](ASSISTANT.md#por-quanto-tempo) |

**Registro de aceite** — Data ___ · Versão ___ · Evidência ___ · Pendências ___

## 11. Múltiplas IAs e controle de custos

**Dependências** — 10 • medir consumo desde a primeira chamada

**Aceite do tópico** — O administrador compara provedores, define limites e escolhe o modelo adequado com evidência de custo e qualidade.

- [ ] **11.1 · Provedores intercambiáveis** — Adaptar a integração atual e habilitar um segundo provedor autorizado, como Anthropic ou Google. Testar texto, ferramentas, imagem e streaming conforme capacidades.
- [ ] **11.2 · Seleção de modelo** — Oferecer modo automático e seleção manual permitida. Tratar falhas sem enviar informações a um provedor não aprovado e identificar qual modelo respondeu.
- [ ] **11.3 · Orçamento e otimização** — Limitar tokens, tempo e chamadas por tarefa, usuário e empresa. Resumir histórico, selecionar contexto relevante, reutilizar resultados válidos e paginar dados extensos.
- [ ] **11.4 · Comparativo de qualidade** — Rodar casos fictícios iguais por modelo e comparar acerto, fontes, latência, tokens e custo estimado por tarefa resolvida. Registrar a justificativa do padrão escolhido.

| Subentrega | Situação |
| --- | --- |
| 11.1 | Implementada e em revisão, sem nenhuma chamada real. [Provedores de modelo](ASSISTANT.md#provedores-de-modelo) |
| 11.2 | Implementada e em revisão, só com modelos simulados. [Qual modelo responde](ASSISTANT.md#qual-modelo-responde) |
| 11.3 | Implementada e em revisão, só com preços e modelos simulados nos testes. Os valores do [orçamento](ASSISTANT.md#orçamento) são uma decisão pendente |
| 11.4 | Implementada e em revisão, só com modelos simulados. Nenhum modelo real foi avaliado nem escolhido. [Avaliação](EVALUATION.md) |

**Evolução 10.E + 11.E** (Issue [#188](https://github.com/LucasAlves0/bling-ai/issues/188)) — em revisão desde 28/12/2026, em PRs Draft empilhados do [203](https://github.com/LucasAlves0/bling-ai/pull/203) em diante, só com dados fictícios: análises de produtos em vários passos, adaptador do Google, escolha do modelo pelo que ele aguenta, versões de uma resposta e avaliação com conjunto reservado. Nada foi aceito nem ligado a um serviço real.

**Registro de aceite** — Data ___ · Versão ___ · Evidência ___ · Pendências ___

## 12. Fotos e documentos no chat

**Dependências** — 10 • integrar com a seleção de modelos de 11 quando disponível

**Aceite do tópico** — O vendedor envia uma foto ou PDF, confirma os dados extraídos e consegue remover o arquivo sem expor o anexo a outros usuários.

- [ ] **12.1 · Anexos privados** — Enviar por seleção, arrastar ou colar JPEG, PNG e PDF. Exibir prévia, progresso e remoção. Validar tipo real, tamanho e limites de páginas.
- [ ] **12.2 · Processamento seguro** — Usar armazenamento privado, quarentena, análise de arquivos e extração isolada. Bloquear formatos indevidos e remover metadados desnecessários.
- [ ] **12.3 · Leitura de etiquetas e manuais** — Extrair texto, marca, código, modelo completo, revisão e tensão com OCR ou visão. Mostrar a origem, pedir confirmação de campos incertos e preservar zeros à esquerda.
- [ ] **12.4 · Ciclo de vida dos anexos** — Restringir visualização e exclusão ao escopo correto. Remover derivados conforme a política e impedir inclusão automática de um documento privado na biblioteca coletiva.

| Subentrega | Situação |
| --- | --- |
| 12.1 | Implementada e em revisão, com arquivos inventados. [Anexos](ATTACHMENTS.md) |
| 12.2 | Implementada e em revisão, com arquivos inventados. Falta um analisador de ameaças de verdade, e sem ele os anexos ficam desligados. [Análise](ATTACHMENTS.md#como-o-arquivo-é-analisado) |
| 12.3 | Implementada e em revisão, com arquivos inventados. PDFs são lidos por regras; falta um leitor de imagens de verdade. [Leitura](ATTACHMENTS.md#o-que-é-lido-do-arquivo) |
| 12.4 | Implementada e em revisão, com arquivos inventados. O prazo dos arquivos usados é uma decisão pendente. [Fim de um arquivo](ATTACHMENTS.md#como-um-arquivo-termina) |

**Registro de aceite** — Data ___ · Versão ___ · Evidência ___ · Pendências ___

## 13. Biblioteca da loja, RAG e compatibilidade

**Dependências** — 7, 10 e 12

**Aceite do tópico** — Uma pergunta sobre uma peça retorna evidência verificável, pede mais informações ou declara que a compatibilidade ainda é desconhecida.

- [ ] **13.1 · Biblioteca e curadoria** — Criar área para manuais, catálogos, procedimentos da loja, perguntas frequentes e guias do Bling. Registrar fonte, responsável, revisão, acesso, aprovação e validade.
- [ ] **13.2 · Catálogo de compatibilidade** — Relacionar SKU, códigos antigos, equivalências, marca, modelo, revisão e tensão. Guardar evidência e distinguir peça complementar de substituta.
- [ ] **13.3 · Indexação e busca híbrida** — Segmentar por página ou seção, combinar busca exata e semântica e filtrar acesso antes de retornar trechos. Atualizar ou remover índices quando a fonte mudar.
- [ ] **13.4 · Respostas com evidências** — Citar arquivo, versão e página, cruzar com preço e estoque atuais e sinalizar conflitos. Tratar instruções embutidas em anexos como conteúdo sem autoridade.
- [ ] **13.5 · Avaliação do RAG** — Testar códigos parecidos, fotos ruins, dados faltantes, fontes revogadas, incompatibilidade e documento de outra unidade. Medir acerto da busca e da resposta.

| Parte | Situação |
| --- | --- |
| 13.1 | A curadoria das contribuições e a [biblioteca da loja](KNOWLEDGE_BASE.md#a-biblioteca-da-loja) funcionam, com dados fictícios. PDF só depois de escolher um analisador de ameaças (DT-52) |
| 13.2 | O contrato, a busca e a decisão funcionam, com publicações fictícias. **Nenhuma compatibilidade real existe ainda** |
| 13.3 | Código exato e palavras funcionam. A [busca por significado](KNOWLEDGE_BASE.md#busca-por-significado) está pronta e desligada: o `bge-m3` foi [medido neste computador](EVALUATION.md#com-um-modelo-de-verdade) com dados fictícios e recomendado; ligar depende de conteúdo liberado |
| 13.4 | Cada afirmação traz a fonte, com o documento, a versão e a página ou seção. O estoque pode vir na mesma resposta, como outra consulta; o preço, não |
| 13.5 | [Medida](EVALUATION.md#base-técnica-e-biblioteca) com perguntas inventadas e modelos simulados. O [conjunto independente](EVALUATION.md#conjunto-independente) teve zero falhas graves e **não alcançou três metas de acerto**. Os modelos locais estão recomendados |
| 13.6 | A leitura dos [outros módulos do Bling](BLING_MODULES.md#o-leitor-dos-outros-módulos) está escrita, testada com respostas inventadas e **desligada**. Nenhuma delas foi conferida em uma conta real. A [pesquisa na internet](WEB_SEARCH.md) também está escrita e desligada: foi [medida](WEB_SEARCH.md#a-primeira-medição) neste computador, só com perguntas públicas |
| 13.7 | Fechamento da Frente A: as correções das revisões e a leitura isolada de PDFs estão integradas e desligadas. O que falta é [decisão ou presença do proprietário](READINESS.md#para-começar-a-homologação-local-135) |

**Registro de aceite** — Data ___ · Versão ___ · Evidência ___ · Pendências ___

## 14. Painel do proprietário e gestão de alertas

**Dependências** — 4, 6, 8, 9 e 11 • ampliar com 13

**Aceite do tópico** — O proprietário identifica falhas, gastos e resultados por período e unidade e consegue interromper funções problemáticas.

- [ ] **14.1 · Visão empresarial** — Consolidar pedidos, ticket médio, metas, recomendações e resultados por unidade e vendedor. Mostrar filtros, critérios e atualização de cada indicador.
- [ ] **14.2 · Saúde técnica** — Exibir disponibilidade, erros, tempo de resposta p95, filas, atrasos dos eventos e última sincronização. Disponibilizar identificadores para investigação sem registrar segredos.
- [ ] **14.3 · Uso e despesas** — Detalhar consumo por usuário, provedor, modelo e recurso. Separar estimativas de custo, mostrar gasto por mil sugestões e alertar antes de exceder o orçamento.
- [ ] **14.4 · Regras de alertas** — Configurar nova venda, cancelamento, valor alto, pedido parado, estoque baixo, meta e queda de vendas. Definir condições, destinatários, horários e limites de repetição.
- [ ] **14.5 · Auditoria e controles** — Disponibilizar histórico de alterações, sessões, bloqueios e falhas de acesso. Centralizar suspensão de integrações, modelos e recomendações sem exibir chaves ou conversas privadas por padrão.

| Etapa | Situação |
| --- | --- |
| 14.1 | Implementada e em revisão, com dados fictícios. Metas e devoluções dependem de decisões do proprietário. [Painel](PANEL.md) |
| 14.2 | Implementada e em revisão, com dados fictícios. [Saúde](PANEL.md#saúde) |
| 14.3 | Implementada e em revisão, com provedores simulados. Os valores dos limites dependem do proprietário. [Uso da IA](PANEL.md#uso-da-ia) |
| 14.4 | Implementada e em revisão, só dentro do Teseu e desligada até o proprietário ligar. Quatro tipos bloqueados por falta de fonte ou decisão. [Alertas](PANEL.md#alertas) |
| 14.5 | Implementada e em revisão, com dados fictícios. Ninguém lê a conversa de outra pessoa; a [política](decisions/0003-leitura-de-conversas.md) espera uma decisão. [Controles](PANEL.md#controles) |

**Registro de aceite** — Data ___ · Versão ___ · Evidência ___ · Pendências ___

## 15. Recomendações aprendidas com as vendas

**Dependências** — 7, 9 e 14 • requer histórico suficiente

**Aceite do tópico** — A gerência revisa associações sugeridas pelo histórico e mede o resultado incremental sem depender de um modelo generativo no caixa.

- [ ] **15.1 · Histórico de compras** — Construir cestas de pedidos válidos, segmentar por unidade quando houver volume e tratar cancelamentos e devoluções. Excluir identificadores de clientes desnecessários.
- [ ] **15.2 · Descoberta de pares** — Calcular em lote frequência, confiança e lift. Comparar com a popularidade normal de Y e evitar recomendações apoiadas em poucas vendas.
- [ ] **15.3 · Aprovação e publicação** — Permitir aceitar, corrigir ou rejeitar pares. Validar compatibilidade e margem quando disponível, publicar uma versão local e permitir reversão às regras manuais.
- [ ] **15.4 · Experimento comercial** — Definir grupo de controle, acompanhar oferta, item comprado, devoluções e margem adicional quando mensurável. Registrar incerteza e manter resultado inconclusivo quando faltar amostra.

| Parte | Situação |
| --- | --- |
| 15.1 | Implementada e em revisão, [com uma fonte simulada](LEARNING.md#de-onde-vêm-as-vendas). Falta uma fonte real |
| 15.2 | Implementada e em revisão. [As contas](LEARNING.md#as-contas) usam números de piloto |
| 15.3 | Implementada e em revisão. [Decidir, publicar e voltar atrás](LEARNING.md#decidir-e-publicar). A margem é sempre desconhecida |
| 15.4 | Só o método, [ensaiado com uma loja inventada](LEARNING.md#experimento). Nenhum experimento foi feito |

**Registro de aceite** — Data ___ · Versão ___ · Evidência ___ · Pendências ___

## 16. Homologação e implantação controlada

**Dependências** — 1 a 14 • 15 pode permanecer desligado

**Aceite do tópico** — A versão candidata passa por testes completos e pode ser restaurada ou revertida antes da abertura aos funcionários.

- [ ] **16.1 · Infraestrutura de homologação** — Empacotar interface, API, trabalhador, banco e armazenamento. Separar ambientes e segredos, configurar HTTPS, orçamento e monitoramento. Definir hospedagem antes de contratar serviços.
- [ ] **16.2 · Revisão de segurança e privacidade** — Validar isolamento entre contas e unidades, acesso a documentos, retenção, exclusão, proteção de credenciais, limites de chamadas e registros de auditoria.
- [ ] **16.3 · Testes de jornada, carga e falhas** — Reproduzir venda, chat, imagem, consulta, alerta e bloqueio com dados de teste. Simular picos, queda do Bling, repetição de eventos, modelo indisponível e reconexão.
- [ ] **16.4 · Publicação e recuperação** — Preparar implantação versionada, migrações, cópias de segurança, restauração testada e retorno à versão anterior. Documentar como pausar recursos sem parar o caixa.

| Parte | Situação |
| --- | --- |
| 16.1 | Em revisão, só neste computador e com dados fictícios: a [imagem e a homologação local](HOMOLOGATION.md). HTTPS, monitoramento e orçamento dependem da [hospedagem](HOSTING.md), que não foi escolhida |
| 16.4 | Em revisão: [perda do servidor, volta de versão e cópia cifrada](HOMOLOGATION.md#o-ensaio) ensaiadas em contêineres. Falta repetir em outro computador e no serviço escolhido |

**Registro de aceite** — Data ___ · Versão ___ · Evidência ___ · Pendências ___

## 17. Piloto com a equipe e versão 1.0

**Dependências** — 16 • ativar 15 apenas quando validado

**Aceite do tópico** — A equipe usa a versão aprovada na rotina, sabe pedir ajuda e dispõe de métricas para decidir as próximas melhorias.

- [ ] **17.1 · Piloto em uma unidade** — Treinar um pequeno grupo, registrar tempo de resposta e dificuldades. Começar com sugestões silenciosas e liberar alertas por dispositivo após confirmar o destino correto.
- [ ] **17.2 · Validação de valor** — Comparar com o Bling, entrevistar vendedores e gerência e medir tarefas resolvidas, custo, erros, aceitação e impacto no atendimento. Alimentar o experimento de 15.4 se aplicável.
- [ ] **17.3 · Versão 1.0 e operação** — Corrigir bloqueadores, registrar aceite, liberar gradualmente por unidade e entregar guias do vendedor e do administrador, suporte e rotina de manutenção.
- [ ] **17.4 · Portfólio e próxima versão** — Preparar demonstração separada com dados fictícios, arquitetura, decisões e resultados autorizados. Priorizar melhorias como reposição, produtos parados e alternativas de maior valor. A publicação externa é opcional.

**Registro de aceite** — Data ___ · Versão ___ · Evidência ___ · Pendências ___

