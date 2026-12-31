# Testes

Os testes rodam sem credenciais, sem rede externa e sem custo. O Bling e a OpenAI são simulados na camada HTTP, então o código dos SDKs é o real.

## Preparar

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
npm ci --ignore-scripts
```

A interface precisa do Node.js 24.15 ou mais recente. O npm é usado só nos testes; a aplicação não depende dele.

## Executar

As mesmas verificações do GitHub Actions:

```powershell
# API
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m ruff format --check .
.\.venv\Scripts\python.exe -m coverage run -m unittest discover -s tests
.\.venv\Scripts\python.exe -m coverage report --omit="app/access/__main__.py,app/access/accounts.py,app/access/audit.py,app/access/computers.py,app/access/context.py,app/access/email_proof.py,app/access/factors.py,app/access/invitations.py,app/access/links.py,app/access/origins.py,app/access/own_account.py,app/access/recovery.py,app/access/sessions.py,app/access/team.py,app/access/trail.py,app/access/units.py,app/assistant/context.py,app/assistant/conversations.py,app/assistant/fence.py,app/assistant/ledger.py,app/assistant/memory.py,app/assistant/retention.py,app/assistant/settings.py,app/assistant/streaming.py,app/assistant/temporary.py,app/assistant/usage.py,app/attachments/cleaning.py,app/attachments/processing.py,app/attachments/store.py,app/attachments/windows_job.py,app/business_rules/versions.py,app/database/*,app/insights/alerts.py,app/insights/controls.py,app/insights/health.py,app/insights/overview.py,app/insights/spending.py,app/integrations/destination.py,app/integrations/storage.py,app/knowledge/contributions.py,app/knowledge/intake.py,app/knowledge/library.py,app/knowledge/library_work.py,app/knowledge/lookup.py,app/knowledge/published.py,app/jobs/*,app/learning/curation.py,app/learning/learner.py,app/offers/evaluation.py,app/offers/inbox.py,app/offers/metrics.py,app/offers/rules.py,app/offers/settings.py,app/pos/intake.py,app/pos/operations.py,app/pos/projection.py,app/pos/worker.py,app/routers/alerts.py,app/routers/assistant.py,app/routers/attachments.py,app/routers/conversations.py,app/routers/invitations.py,app/routers/knowledge.py,app/routers/learning.py,app/routers/library.py,app/routers/links.py,app/routers/memory.py,app/routers/offer_rules.py,app/routers/operations.py,app/routers/own_account.py,app/routers/panel.py,app/routers/passwords.py,app/routers/sessions.py,app/routers/team.py,ops/*"

# Interface
npm run lint
npm run test:coverage
```

Para comparar modelos do assistente com perguntas de resposta conhecida, veja [EVALUATION.md](EVALUATION.md).

Esses testes não precisam do Docker. O que depende do banco é medido com a integração, abaixo.

### Integração com o PostgreSQL

Usa um banco e um simulador de e-mail descartáveis, com projeto, portas (55432, 51025 e 58025) e senha fictícia próprios. Não lê o `.env` e não alcança o seu banco. Com o Docker Desktop aberto:

```powershell
docker compose --env-file tests/integration/banco.env -p bling-ai-test up -d --wait
.\.venv\Scripts\python.exe -m tests.parallel --coverage
.\.venv\Scripts\python.exe -m coverage report
docker compose --env-file tests/integration/banco.env -p bling-ai-test down -v
```

O `-v` da última linha apaga só o volume do projeto `bling-ai-test`. Confira o nome antes de executar. A cobertura é somada à dos testes sem banco; o piso de 95% vale para o total.

`tests.parallel` divide os módulos entre quatro processos, e cada processo executa vários, juntos. As migrações são aplicadas uma vez só. A execução é reprovada se um processo cair ou se faltar algum teste, e cada grupo aparece com o comando que o repete. `--jobs 2` usa menos do computador, e `--only alerts` escolhe os módulos pelo nome. Em um processo só, como antes: `-m unittest discover -s tests/integration`.

### O ensaio de recuperação

Constrói a imagem da aplicação, destrói um servidor fictício e volta em outro, a partir da cópia cifrada. Leva de três a quatro minutos, usa portas próprias e apaga tudo no fim. O CI o repete depois da integração. O que ele prova está em [HOMOLOGATION.md](HOMOLOGATION.md#o-ensaio).

```powershell
.\.venv\Scripts\python.exe -m ops.homologation rehearse
```

### Um teste só

Um arquivo, uma classe ou um teste:

```powershell
$env:PYTHONPATH = "tests"
.\.venv\Scripts\python.exe -m unittest test_bling_failures.BlingHttpFailureTests -v
Remove-Item Env:PYTHONPATH
```

Relatório navegável, com as linhas não cobertas:

```powershell
.\.venv\Scripts\python.exe -m coverage html
Start-Process htmlcov\index.html
```

Vulnerabilidades conhecidas. O `pip-audit` fica em um ambiente próprio para não misturar suas dependências com as do projeto:

```powershell
py -3.12 -m venv .venv-audit
.\.venv-audit\Scripts\python.exe -m pip install pip-audit==2.10.1
.\.venv-audit\Scripts\python.exe -m tools.audit
npm audit
```

O comando confere os dois arquivos de dependências e falha se algum pacote fixado não foi lido. Um aviso sem correção publicada pode ser aceito em `tools/audit.py`, com a data e o motivo. A exceção cai sozinha: quando sair a correção, a verificação falha até o pacote ser atualizado.

## O que cada arquivo cobre

| Arquivo | Escopo |
| --- | --- |
| `test_app.py` | Lista de rotas públicas, somente leitura, Host, origem e troca de endereço, tamanho do corpo, erros sem o valor enviado, log de acesso, barreira de rede |
| `test_bling_auth.py` | Callback, `state`, `iss`, endereço de autorização, cancelamento e tempo esgotado |
| `test_bling_isolation.py` | Duas empresas ao mesmo tempo, geração, renovação simultânea, conta não provada, permissões pedidas ao Bling e configuração |
| `integration/test_bling_storage.py` | O acesso no banco: cifra, isolamento, renovação única, tentativa entre processos, desconexão e troca da chave |
| `test_resilience.py` | Novas tentativas, pausa pedida, prazo, cancelamento, contrato alterado e as rotas de integrações, com relógio simulado |
| `integration/test_bling_health.py` | O ritmo dividido entre conexões, contas e vias, a pausa para todos e o que se anota de cada consulta |
| `integration/test_connection_doubts.py` | Os achados da revisão da entrega 6: renovação sem resposta, desconexão no meio dela, espera, pausa e respostas que chegam depois de a pessoa sair |
| `integration/test_bling_journey.py` | A entrega 6 inteira: duas empresas, do login à revogação e à queda do Bling |
| `bling_support.py`, `connection_store.py`, `chat_support.py` | O Bling, o armazenamento e o modelo simulados, usados por vários arquivos. Não têm testes próprios |
| `test_mcp_flow.py` | OAuth e sessão MCP de ponta a ponta contra o Bling simulado; conexão presa a quem a começou; logs sem segredos |
| `test_sales_orders.py` | Listagem, detalhe, situações, privacidade, renovação e revogação do acesso |
| `test_bling_failures.py` | Erros HTTP 4xx e 5xx, reconexão, consultas simultâneas, dados malformados |
| `test_sales_totals.py` | Critérios do total, `Decimal`, todas as páginas e resultado incompleto |
| `test_chat.py` | O que o modelo recebe, validação do que ele propõe e falhas do provedor |
| `test_mail.py` | Mensagens, configuração do envio e respostas do servidor de e-mail, sem rede |
| `test_database_config.py` | Configuração, loop de eventos e a API sem banco |
| `test_jobs.py`, `test_backup_protection.py`, `test_provision.py` | Novas tentativas, comandos e proteções que não precisam do banco |
| `test_passwords.py` | Regras, custo e limite das senhas; prazos, link e senha pedida só no terminal |
| `test_route_rules.py` | Toda rota classificada, cada forma de criar uma rota e a recusa ao iniciar |
| `test_guard.py` | Cada etapa da sessão contra cada classe de rota, cookie e origem; e todas as rotas reais, sem sessão, por perfil e sem o banco |
| `test_attachment_files.py`, `test_attachment_inspection.py` | O que é aceito receber, o que o processo isolado recusa, limpa e não pode fazer |
| `test_attachment_labels.py` | O que se lê de uma etiqueta: zeros, conflitos, dúvidas, frases comuns e textos hostis |
| `integration/test_attachment_lifecycle.py` | Limpeza, prazo, exclusão repetida, perda de acesso e nada que volte |
| `test_panel.py`, `integration/test_overview.py` | O que entra em cada indicador, o que ele admite não saber e quem vê o quê |
| `test_health.py`, `integration/test_health_screen.py` | O que faz cada parte ser dada como parada, com problemas ou sem movimento, e o supervisor do worker, inclusive com um worker preso |
| `test_parallel.py` | A divisão dos testes com banco: nenhum fica de fora, e uma queda não passa por aprovação |
| `integration/test_sustained_load.py` | Uso contínuo em um ritmo fixo, com quem pergunta em outro processo: nada se acumula, se perde ou se repete |
| `test_grounding.py` | O que o modelo propõe e escreve precisa bater com o que a pessoa disse e com o que foi consultado |
| `integration/test_off_means_off.py` | Desligar, retirar e religar no meio de uma pergunta, em cada ponto dela |
| `integration/test_question_cost.py` | O limite de uma pergunta soma todas as tentativas, e uma contagem estranha mantém a reserva |
| `integration/test_list_limits.py` | Os limites de conversas e de fixadas com várias abas e processos |
| `test_default_installation.py` | O que uma instalação sem configuração deixa ligado: nada. E o que impede a produção de iniciar |
| `integration/test_reader_container.py` | O leitor de anexos em um contêiner Linux sem rede, sem senhas e com limites. Fora da aplicação (DT-52). Precisa do Docker |
| `integration/test_reader_service.py` | O mesmo leitor como serviço, com `compose.reader.yaml`: a conversa com o worker, cada parede tirada de uma vez e a memória do serviço. Precisa do Docker |
| `test_attachment_remote.py` | A conversa entre o worker e o leitor: resposta mentirosa, leitor cheio, mudo ou ausente, desistência |
| `test_attachment_isolation.py` | O que um código nativo conseguiria fazer no processo que abre os anexos, no Windows e no Linux |
| `integration/test_scanner_service.py` | O ClamAV de verdade e o caminho inteiro de um anexo, com o worker e o leitor em contêineres. A parte que usa a lista de ameaças só roda com `TESEU_CLAMAV` ([como](ATTACHMENTS.md#o-caminho-inteiro-medido)). Precisa do Docker |
| `test_attachment_clamav.py` | A conversa com o ClamAV, contra um serviço de mentira: só uma resposta conhecida aprova, e nada na aplicação o liga |
| `integration/test_controls.py` | Desligar cancela o que esperava, e ligar de novo não o traz de volta |
| `integration/test_alerts.py` | Quando um alerta nasce, quem o vê e tudo o que o faz deixar de valer |
| `test_usage_panel.py`, `integration/test_spending.py` | O uso de IA, o que resta dos limites e a diferença entre desconhecido e zero |
| `test_access.py` | A matriz de perfis e permissões e o catálogo da trilha, sem banco |
| `integration/test_connection.py` | Transações, limite de conexões, quedas e encerramento |
| `integration/test_organization.py` | Regras de integridade e dados fictícios |
| `integration/test_isolation.py` | Leitura e gravação entre empresas, revogação, conexão reaproveitada e requisições simultâneas |
| `integration/test_roles.py` | Hierarquia no banco igual à do código, permissões adicionais e último proprietário |
| `integration/test_audit.py` | O que a trilha registra, quem lê, a recusa de alterações e de ações fora do catálogo |
| `integration/test_activation.py` | Os comandos: do banco vazio à equipe, primeiro proprietário, primeira senha |
| `integration/test_invitations.py` | Emitir, cancelar, reemitir e listar, com e sem as conferências do código |
| `integration/test_acceptance.py` | Aceite: identidade, mudanças depois da emissão, recontratação, tentativas, concorrência e DT-34 |
| `integration/test_interruption.py` | Aceite interrompido: queda da API e do banco, cancelamento, resposta perdida e confirmações perto do limite |
| `integration/test_invitation_routes.py` | As rotas do convite e a ausência de segredos em logs, respostas e trilha |
| `integration/test_sessions.py` | Abertura, prazos no limite exato, troca de código, revogação, isolamento, trilha e banco fora do ar |
| `integration/test_sign_in.py` | Tentativas, esperas, interrupções, contas iguais por fora, confirmação da senha, travas e limpeza |
| `integration/test_email_proof.py` | Comprovar o e-mail, limites, códigos trocados e o que acontece quando o envio falha |
| `test_factor_codes.py` | Códigos do aplicativo e de emergência, QR code e as chaves que cifram os segredos |
| `integration/test_factors.py` | Segundo fator: quem precisa, uso único entre conexões, troca, códigos de emergência, chave ausente e convites, com o relógio controlado |
| `integration/test_factor_routes.py` | O segundo fator pelas rotas e o comando que confere a chave |
| `integration/test_recovery.py`, `test_recovery_routes.py` | Redefinir e trocar a senha, suspensão com cem recusas, perda do aparelho e o que as respostas revelam |
| `integration/test_quarantine.py` | Um banco restaurado: fechado em todos os momentos, revisão, liberação, recusa e retorno das pessoas |
| `integration/test_team.py` | Gestão da equipe: quem muda quem, versões antigas, pedidos simultâneos, última unidade, registro e as rotas chamadas direto |
| `integration/test_own_account.py` | As próprias sessões e a troca do e-mail: prazos, endereço já usado, pedidos simultâneos e links antigos |
| `integration/test_profile.py` | Nome, preferências e apelido: só da própria pessoa, telas desatualizadas, mudanças simultâneas e sessões que acabam no meio |
| `integration/test_scope.py` | Perfis nas consultas, filtro por unidade e mudança de acesso no meio de uma operação |
| `integration/test_journey.py` | A conta inteira, do convite à nova entrada depois da recuperação, pelas rotas |
| `test_common_passwords.py` | A lista de senhas muito usadas só nasce do arquivo conferido |
| `integration/test_origins.py`, `test_recovery_mail.py` | Limite por origem e os textos das mensagens |
| `integration/test_session_routes.py` | Rotas, guard, cookie, troca de código e banco juntos; conexão com o Bling quando a sessão muda no meio |
| `integration/test_session_concurrency.py` | Operações simultâneas com a ordem controlada, impasses e dois processos |
| `integration/test_server_identity.py` | Recusa de outro servidor e de outro banco, sem alterar nada |
| `integration/test_migrations.py` | Do zero, sobre dados existentes, reversão, falha no meio e execução simultânea |
| `integration/test_permissions.py` | O que cada papel pode e não pode, e um banco criado antes dos papéis |
| `integration/test_errors.py` | Respostas, logs e tracebacks sem os valores recusados |
| `integration/test_queue.py` | Transação, tentativas, concorrência, idempotência e recuperação |
| `integration/test_processes.py` | Do comando à caixa do simulador, worker morto no meio da tarefa, parada pedida e reinício da API |
| `integration/test_container.py` | `compose.yaml` real: exposição, persistência, queda e volta do banco |
| `integration/test_backup.py` | Cópia, restauração, conferência, execuções simultâneas, falhas em cada etapa, recusas de exclusão e isolamento preservado |
| `test_web.py` | Arquivos servidos, cabeçalhos, fontes locais, nome visível e o que o navegador não pode guardar |
| `test_one_period_only.py` | O que a pessoa diz a mais sobre tempo, inclusive um dia da semana em qualquer forma, vira pergunta, sem consulta, na conversa e no `POST /chat`; e um período só continua aceito |
| `test_business_rules.py`, `integration/test_rules_storage.py`, `ui/rules.test.mjs` | Regras de negócio em versões: conteúdo, publicação, concorrência e histórico |
| `test_products.py`, `integration/test_deposits.py`, `ui/products.test.mjs` | Produtos e estoque com fonte simulada, e depósitos por unidade |
| `integration/test_links.py`, `ui/links.test.mjs`, `ui/integrations.test.mjs` | Vínculos, computadores, destino de um aviso e a tela de integrações |
| `test_pos_events.py`, `integration/test_pos_intake.py`, `integration/test_pos_projection.py` | Aviso do Bling: assinatura, repetição, ordem, pausa, exclusão e vários workers |
| `integration/test_operations.py`, `integration/test_operations_updates.py`, `ui/operations.test.mjs` | Central de Operações: quem vê o quê, e a tela atualizada igual a uma aberta agora |
| `test_offer_engine.py`, `integration/test_offers.py`, `integration/test_offer_rules.py`, `ui/offer-rules.test.mjs` | Regras de sugestão e motor: cada condição reprova sozinha, e uma venda gera no máximo uma sugestão |
| `test_offer_metrics.py`, `integration/test_offer_load.py`, `ui/offer-checks.test.mjs` | De 1 a 50 vendedores ao mesmo tempo, com o destinatário de cada sugestão conferido, pausa do Bling e conta trocada |
| `test_push.py`, `integration/test_offer_inbox.py`, `ui/offers.test.mjs` | Caixa de sugestões e aviso do navegador: para onde vai, o que leva, validade e desligamento |
| `test_offer_endings.py`, `integration/test_offer_results.py`, `ui/offer-results.test.mjs` | O que a pessoa respondeu, como a venda terminou e o que um número pode afirmar |
| `integration/test_store_journey.py` | As entregas 6 a 9 em uma história só, em duas empresas com os mesmos códigos |
| `integration/test_readiness.py` | Uma pessoa desligada, e todas as conexões do banco derrubadas, com uma resposta, um arquivo e uma venda no meio do caminho. Logs e pasta temporária sem segredos |
| `integration/test_whole_teseu.py` | As entregas 6 a 14 em uma história só, em duas empresas com os mesmos códigos: da venda e do arquivo até o painel. Também a troca de empresa no meio de uma resposta, um provedor fora do ar e o orçamento no limite |
| `integration/test_session_load.py` | De 1 a 50 pessoas ao mesmo tempo nas conversas, sugestões e operações, sem ninguém receber algo de outra |
| `test_knowledge_contract.py`, `test_knowledge_exchange.py`, `integration/test_knowledge_intake.py` | [Base técnica](KNOWLEDGE_BASE.md): os campos iguais aos do contrato, cada recusa, a volta atrás barrada, a troca inteira, a revogação e a validade |
| `test_knowledge_answers.py`, `test_technical_questions.py`, `test_knowledge_quality.py`, `integration/test_knowledge_journey.py`, `integration/test_knowledge_pages.py` | O que a base prova, o que ela pergunta e o que nunca confirma, sem banco, na conversa e na tela |
| `test_library.py`, `integration/test_library_journey.py`, `ui/library.test.mjs` | [Biblioteca da loja](KNOWLEDGE_BASE.md#a-biblioteca-da-loja): enviar, analisar, procurar, trocar e retirar, quem vê o quê e a busca por significado com um servidor de mentira |
| `test_knowledge_evaluation.py`, `integration/test_evaluation_round.py` | A [avaliação](EVALUATION.md#base-técnica-e-biblioteca) da base e da biblioteca: as regras que julgam e zero falhas graves com três modelos simulados |
| `integration/test_contributions.py`, `test_knowledge_command.py`, `ui/knowledge.test.mjs` | Contribuições: quem escreve, vê, decide e exporta. O comando de conferência e a tela |
| `integration/test_demo.py` | A [demonstração local](DEMO.md) abre, funciona e apaga o próprio banco |
| `ui/sales.test.mjs` | Estado das vendas e chamadas à API |
| `ui/auth.test.mjs` | Estado de quem entrou: respostas fora de ordem, várias abas, espera e falta de confirmação |
| `ui/notices-generations.test.mjs` | Ligar e desligar os avisos do navegador quando a sessão muda no meio, nesta aba ou em outra. O navegador é simulado |
| `ui/generations.test.mjs`, `ui/generations-page.test.mjs` | Ir a outra empresa e voltar, sair e entrar: a resposta, a recusa, a transmissão e o arquivo antigos são descartados, também na página real |
| `ui/entry.test.mjs` | Página real de entrada: cada etapa, foco, teclado, erros e o que some ao sair |
| `ui/factor.test.mjs` | Página real do segundo fator: código, cadastro, códigos de emergência, troca e o que some ao perder a sessão |
| `ui/team.test.mjs` | Página real da equipe: filtros, consequências antes de salvar, resposta perdida, clique duplo e o que some ao sair |
| `ui/settings.test.mjs` | Página real das configurações: foco, falhas que restauram o valor confirmado e duas pessoas no mesmo navegador |
| `ui/own.test.mjs` | Sessões abertas e troca do e-mail, pela página aberta com o link |
| `ui/email-link.test.mjs` | O link de confirmação aberto na página real |
| `ui/invitation.test.mjs` | Página real do convite: código fora do endereço, os dois caminhos, nova tentativa, espera, foco, erros e HTML hostil |
| `ui/theme.test.mjs` | Tema: claro por padrão, troca imediata, outra aba, valor estranho e navegador sem armazenamento |
| `ui/design.test.mjs` | Contraste dos dois temas, cores só em `tokens.css`, desenhos que existem e nada embutido no HTML |
| `ui/navigation.test.mjs` | Lateral nas duas larguras, áreas por permissão, envio da pergunta, consulta direta e troca de empresa com resposta pendente |
| `ui/app.test.mjs` | Página real em um DOM simulado (jsdom): telas, carregamento, erros, nova tentativa, foco depois da resposta e HTML hostil |

## Muitas pessoas ao mesmo tempo

Os testes comuns usam 1 e 5 sessões. Para medir com mais, escolha os tamanhos:

```powershell
$env:SESSION_LOAD = "1,5,10,20,50"
$env:SESSION_LOAD_REPORT = "sessoes.json"
.\.venv\Scripts\python.exe -m unittest discover -s tests/integration -p test_session_load.py -v
```

Metade das pessoas fica em cada loja, com os mesmos códigos. Cada uma tem uma venda e uma palavra só dela, e abre sugestões, operações e uma conversa com duas perguntas. O teste reprova se algo de uma aparecer para outra.

Medida de 25/12/2026, neste computador, com a API, o gerador de carga e o Bling simulado no mesmo processo, cinco conexões com o banco e um modelo simulado que responde na hora. Tempos em segundos, metade das vezes e o pior caso:

| Sessões | Sugestões | Operações | Pergunta ao assistente | Histórico |
| --- | --- | --- | --- | --- |
| 1 | 0,06 · 0,06 | 0,08 · 0,08 | 0,3 · 0,3 | 0,03 · 0,03 |
| 5 | 0,08 · 0,09 | 0,11 · 0,14 | 0,8 · 0,9 | 0,08 · 0,09 |
| 10 | 0,09 · 0,11 | 0,19 · 0,23 | 0,7 · 0,8 | 0,06 · 0,09 |
| 20 | 0,28 · 0,75 | 0,53 · 1,05 | 3,0 · 3,7 | 0,28 · 0,55 |
| 50 | 0,39 · 0,88 | 0,52 · 1,39 | 4,3 · 7,0 | 0,63 · 2,34 |

Serve para comparar uma versão com outra, e **não é uma garantia**. Falta a rede, o Bling e um modelo de verdade, e na loja as pessoas não perguntam todas no mesmo instante. A espera das perguntas com muitas pessoas é a DT-54.

As sugestões têm a própria medição, em [OFFERS.md](OFFERS.md).

**Depois da rodada de estabilização**, no mesmo dia, a rajada de 50 foi medida de novo, duas vezes cada versão, alternadas:

| Versão | Pergunta, metade das vezes | Pior caso |
| --- | --- | --- |
| Com as conferências novas de autorização e de gasto | 5,5 e 6,5 | 7,7 e 8,7 |
| Com o vínculo e as unidades lidos em uma consulta só | 4,9 e 5,8 | 7,8 e 7,8 |

As conferências novas custaram mais do que a consulta única devolveu. Foram mantidas: sem elas, desligar o assistente não alcançava quem já estava respondendo.

**Depois da segunda rodada**, a versão auditada (`23bdf11`) e a final foram medidas alternadas, sem outra carga no computador. Pergunta ao assistente, em segundos:

| Sessões | Antes, metade das vezes | Depois | Antes, 95% das vezes | Depois |
| --- | --- | --- | --- | --- |
| 1 | 0,3 · 0,2 · 0,3 | 0,2 · 0,3 | — | — |
| 5 | 0,5 · 0,3 · 0,6 | 0,6 · 0,5 | — | — |
| 10 | 1,1 · 1,0 · 1,2 | 1,1 · 1,0 | 1,3 · 1,3 · 1,3 | 1,4 · 1,2 |
| 20 | 2,1 · 2,2 · 2,1 | 2,1 · 1,3 | 2,6 · 2,5 · 2,6 | 2,8 · 1,6 |
| 50 | 5,4 · 4,3 · 5,3 | 4,3 · 5,6 | 7,5 · 5,7 · 7,5 | 5,8 · 7,5 |

Nenhum erro. A diferença entre as versões é menor do que a de uma repetição para outra: as conferências novas não aparecem nesta medida, e nada ficou mais rápido. Duas medidas anteriores da versão final foram descartadas, porque o próprio teste abria uma conexão dentro do trecho medido.

### Uso contínuo

A rajada mostra o pior instante. `test_sustained_load.py` mostra se algo se acumula: as perguntas chegam em um ritmo fixo, com vendas e com as sugestões abertas, e quem pergunta fica em outro processo.

```powershell
$env:SUSTAINED_LOAD = "40,20,1,0.5"  # segundos, pessoas, perguntas por segundo e vendas por segundo
$env:SUSTAINED_LOAD_REPORT = "sustentada.json"
.\.venv\Scripts\python.exe -m unittest discover -s tests/integration -p test_sustained_load.py -v
```

Medida de 25/12/2026, com 20 pessoas, uma pergunta por segundo e uma venda a cada dois segundos, duas vezes. Tempos em segundos:

| | Metade das vezes | 95% das vezes | Pior caso |
| --- | --- | --- | --- |
| Pergunta ao assistente | 0,6 · 0,6 | 1,8 · 2,8 | 1,8 · 3,5 |
| Abrir as sugestões | 0,1 · 0,1 | 0,3 · 0,4 | 0,5 · 1,1 |
| Da mudança na venda à decisão | 1,7 · 1,6 | — | 2,9 · 3,0 |

Nenhum erro, nenhuma reserva de gasto presa, fila de no máximo uma tarefa, e o fim da medida tão rápido quanto o começo. A API e o worker, juntos no processo do teste, usaram meio núcleo. Com duas perguntas por segundo, a espera já cresce. As medidas desse ritmo foram descartadas, porque outros testes rodavam junto.

**Depois da segunda rodada**, na mesma cadência, alternando a versão auditada e a final:

| | Antes, metade das vezes | Depois | Antes, 95% das vezes | Depois |
| --- | --- | --- | --- | --- |
| Pergunta ao assistente | 0,5 · 0,4 | 0,5 · 0,4 | 1,2 · 0,8 | 1,1 · 0,9 |
| Abrir as sugestões | 0,1 · 0,1 | 0,1 · 0,1 | 0,2 · 0,1 | 0,2 · 0,1 |
| Da mudança na venda à decisão | 1,7 · 1,4 | 1,9 · 1,3 | — | — |

A fila, as consultas ao Bling e o uso do processador ficaram iguais. **O gasto simulado por pergunta subiu 37%**: cada uma leva também a lista das [orientações prontas](ASSISTANT.md#o-que-o-modelo-escreve-antes-de-aparecer). O valor é fictício, e o aumento com um modelo de verdade precisa ser medido antes de ligá-lo.

A medida com 50 pessoas e a retomada depois de uma queda do banco estão em [READINESS.md](READINESS.md#carga).

## Experimento do PDV

Testes, cobertura e pisos próprios (90%), para não alterar a medida da aplicação:

```powershell
.\.venv\Scripts\python.exe -m coverage run --rcfile=experiments/pos_monitoring/coverage.toml -m unittest discover -s experiments/pos_monitoring/tests -t .
.\.venv\Scripts\python.exe -m coverage report --rcfile=experiments/pos_monitoring/coverage.toml
npm run test:pos
```

`test_process.py` inicia o programa real em outro processo, em portas livres de `127.0.0.1`; na cobertura, o que roda nesse processo não é contado.

A carga simulada liga cada aviso recebido à venda que o originou. Leva cerca de 40 segundos por repetição (`--repeticoes 10` junta as amostras) e nunca usa o Bling real. Com `--trocar`, dois avisos são trocados de propósito, e a conferência deve acusar. O CI roda só uma versão curta, sem medir desempenho:

```powershell
.\.venv\Scripts\python.exe -m experiments.pos_monitoring.load_test
```

## Isolamento

- `tests/isolation.py` bloqueia conexões fora de `127.0.0.1` e a abertura do navegador. Todo arquivo que faz requisições deve chamar `block_external_access()` ou importar um módulo que chame.
- Na integração, cada teste cria e apaga o próprio banco, com o prefixo `bling_ai_test_`. O endereço vem só de `banco.env`; variáveis do ambiente e o `.env` são ignorados. `test_container.py` cria um projeto com nome sorteado e só apaga esse.
- O código testado entra no banco com o papel que teria em uso. O administrador só prepara e confere.
- Quem testa acesso usa `access_support.py`: duas empresas, com todos os perfis. O método `raw` pula as conferências do código, para provar que o banco protege sozinho.
- Quem testa convites usa `invitation_support.py`, que calcula senhas com um custo mínimo. O custo real é conferido em `test_passwords.py`.
- Quem testa a API inteira usa `tests/app_support.py`, que monta a aplicação sem ler o `.env` e simula quem está na sessão. Só os testes de integração usam sessões verdadeiras.
- Quem testa sessões usa `session_support.py`. O método `age` recua as datas gravadas, com o papel dono das tabelas: nenhum teste espera um prazo.
- O HTTPX não reenvia um cookie `Secure` por `http`. Testes com o cookie usam um endereço `https` simulado.
- Um arquivo em `tests/integration/` não pode ter o nome de outro em `tests/`: o `unittest` carrega os dois no mesmo processo e para com erro.
- Não use *mocks* onde o objetivo é comprovar o PostgreSQL.
- Use só dados fictícios. Nunca copie uma resposta real do Bling para um teste.
- Cada teste recria o estado global da conexão no `asyncSetUp`. A suíte deve passar em qualquer ordem.
- Não há teste automático contra o Bling ou a OpenAI reais. Se um dia houver, deve ficar fora de `tests/`, exigir uma variável de ambiente explícita e nunca rodar no CI. Até lá, a validação real é manual, feita por quem tem acesso à conta.

### Quando a máquina está ocupada

Um teste não pode falhar porque o computador estava lento. Três falhas que só apareciam com vários processos ao mesmo tempo foram reproduzidas à vontade, prendendo só o processo do teste por alguns milissegundos em cada transação, com o banco livre:

| O que falhava | Causa | O que mudou |
| --- | --- | --- |
| A fila do Bling nunca enchia, ou a reserva parecia menor | O teste comparava o horário reservado com o relógio do fim, e não com o do começo | O horário é medido a partir do começo, pelo relógio do banco. A fila cheia é posta direto |
| 503 em vez de 204 na carga | O pool desiste depois de 5 s. Em uso, é uma proteção; no teste, media a máquina | A espera é de 60 s nos testes. `SaturationTests` e `test_pool_has_a_firm_limit` conferem o prazo curto de propósito |
| O banco do teste não era apagado | Um `gather` que falhava deixava tarefas vivas, com transações abertas | Elas são encerradas antes de fechar as conexões |

- Meça o tempo pelo banco, de um instante guardado antes. Nunca suponha que duas chamadas seguidas levaram zero.
- Espere uma condição com `eventually`, e não um tempo fixo.
- Um teste sobre um prazo o escolhe: `pool_seconds`, por exemplo.

## Criar um teste

1. Escolha a classe base: `SalesOrdersTestCase` para o Bling, `ChatTestCase` para o chat e `TotalTestCase` para totais. Todas simulam os serviços externos.
2. Descreva um comportamento no nome, não uma função.
3. Em falhas, confira também o que não pode aparecer na resposta e no log.
4. Ao corrigir um defeito, escreva antes o teste que falha.

A suíte usa `unittest`: ele já atende aos testes assíncronos, aos subtestes e ao CI. O `pytest` traria sintaxe mais curta e fixtures, mas nenhum caso atual está bloqueado sem ele. Na entrega 3, as classes de `tests/integration/support.py` cobriram a preparação do banco sem ele.

## Cobertura

| | Antes da entrega 1 | Depois |
| --- | --- | --- |
| API, linhas e ramos | 97% | 99% |
| Interface, `session.js`, hoje `sales.js` (linhas) | 94% | 99% |
| Interface, `app.js` (linhas) | sem teste | 100% |

Na entrega 3, em 23/12/2026: 99% no código anterior, medido só com os testes sem banco, e 96% no total com a integração. O número menor vem de `app/jobs/__main__.py` (56%): os comandos são testados em processos separados, que a medida não alcança.

Na entrega 4.1, em 23/12/2026: 99% sem banco e 97% no total. Além da cobertura, 16 proteções do aceite foram retiradas uma por vez, em uma cópia, para conferir se algum teste acusava. Três passaram na primeira rodada: faltavam dois casos, e um era conferido em outro arquivo. Os casos foram acrescentados.

Na última revisão da 4.1, no mesmo dia, os testes de `test_interruption.py` foram executados também no código anterior, onde acusaram o convite preso. As 11 proteções novas, no banco, na API e na página, foram retiradas uma por vez, e todas foram acusadas.

A cobertura inicial já era alta e mesmo assim havia quatro defeitos: a porcentagem mostra o que foi executado, não o que foi conferido. Por isso o CI usa **pisos**, e não metas: 95% na API e 90% das linhas na interface. Suba um piso quando a cobertura real ficar estável acima dele; não o reduza para fazer um PR passar.

Sem cobertura automática: login real no Bling, contrato real das ferramentas MCP, escolhas do modelo real e aparência da página.

### Sessões

Na entrega 4.2.1, em 23/12/2026: 99% sem banco e 97% no total, como antes. 47 proteções foram retiradas uma por vez, em cópias descartáveis: 30 no banco e 17 na restauração, no código da sessão, nas rotas, no cookie e na origem. Uma passou na primeira rodada, a trava que impede duas trocas do mesmo código: o teste dependia de sorte. Agora ele controla a ordem, e todas são acusadas.

Na revisão, no mesmo dia, os testes novos foram executados primeiro no código anterior, onde acusaram cada defeito: sair durante a troca de código, sessões vencidas contadas como abertas, prazo vencido durante uma espera, atividade gravada duas vezes e regras de `HEAD`. Depois, 69 proteções foram retiradas uma por vez, incluindo as anteriores e 22 novas, e todas foram acusadas. A cobertura continuou em 99% sem banco e 97% no total.

Na segunda revisão, no mesmo dia, um roteiro confirmou no código anterior que a sessão de uma empresa entrava em outra logo depois de uma promoção, que um código trocado havia mais de dois minutos ainda encerrava a sessão e que uma sessão parada era registrada como revogada. Os testes novos cobrem também horários iguais, uma senha digitada durante a mudança, uma alteração desfeita e bancos com sessões vindos das migrações `0010` e `0011`. Foram retiradas 82 proteções. Uma não era acusada: com um gatilho parado, a data do vínculo já recusava a sessão, e ninguém conferia sozinha a situação do vínculo e da empresa. O teste foi refeito, e agora todas são. A cobertura continuou em 99% sem banco e 97% no total, com 216 testes sem banco e 354 de integração.

Dois testes antigos eram instáveis e foram corrigidos. O do reinício do contêiner religava o banco antes de o worker perceber a queda. O da validade dos links, que falhou uma vez no GitHub Actions, ordenava convites feitos em conexões diferentes por um identificador que vem do relógio.

O tempo de conferir uma sessão está em [SESSIONS.md](SESSIONS.md#desempenho).

### Entrada e proteção das rotas

Na entrega 4.2.2, em 23/12/2026, além dos testes:

- **Proteções retiradas uma por vez**, em cópias descartáveis: 76 no servidor e 37 na interface. De início, 13 não eram acusadas: em algumas, faltava um teste; em outras, a troca estava mal feita ou apontava para o teste errado. Hoje sobram duas, que não mudam o comportamento, porque uma segunda camada já faz o mesmo.
- **Revisão independente**, só por leitura. Encontrou cinco defeitos, um médio e quatro baixos, e quatro pontos menores. Os cinco foram reproduzidos por testes que falhavam antes da correção. O mais sério: quem saía durante a autorização do Bling e entrava de novo ficava com a página em "Conectando" por até 5 minutos.
- **Navegador real:** 35 situações no Chrome 159, com a API e um banco descartável, em cinco larguras, de 320 a 1.920 px. O Bling e a OpenAI eram simulados. Esse roteiro não está no repositório nem no CI; a [versão manual](AUTHENTICATION.md#validar-no-navegador) está.
- **Medição**, que mostrou um índice que o banco não usava ([detalhes](SESSIONS.md#desempenho)).

| Medida | 4.2.1 | 4.2.2 |
| --- | --- | --- |
| Testes da API sem banco | 216 | 238 |
| Testes de integração | 354 | 416 |
| Testes da interface | 48 | 98 |
| Cobertura da API sem banco, e total | 99% e 97% | 99% e 97% |
| Cobertura da interface (linhas) | 99% | 99% |

Os 206 testes do experimento do PDV e os 19 da interface dele não mudaram.

**Não foi testado:** outros navegadores, leitor de tela, gerenciadores de senha, e o login junto com o Bling e a OpenAI reais.

### E-mail comprovado

Na entrega 4.2.3, em 23/12/2026: 250 testes da API sem banco, 448 de integração e 108 da interface, sem falhas. Cobertura de 99% sem banco, 98% no total e 99% na interface. O caminho inteiro, do pedido à mensagem no Mailpit, passa pela fila, pelo worker e pelo SMTP de verdade, neste computador. Nenhum e-mail real foi enviado.

### Segundo fator

Na entrega 4.2.4, em 24/12/2026: 262 testes da API sem banco, 490 de integração e 123 da interface. Cobertura de 99% sem banco, 97% no total e 99% na interface. Na execução completa, dois testes de concorrência falharam porque não previam duas recusas legítimas quando o computador está ocupado; corrigidos, passaram. O relógio dos códigos é controlado pelos testes, e o aplicativo autenticador é simulado pelo PyOTP.

### Recuperação

Na entrega 4.2.5, em 24/12/2026: 265 testes da API sem banco, 536 de integração e 140 da interface. Cobertura de 99% sem banco, 97% no total e 99% na interface. Na execução completa, dois testes antigos falharam porque descreviam a regra anterior: cem recusas só avisavam, e agora suspendem a senha. Atualizados, passaram. Nenhum e-mail real foi enviado, e a origem dos pedidos é simulada, porque ainda não há um proxy.

Na entrega 4.2.6, em 24/12/2026: 268 testes da API sem banco, 555 de integração e 140 da interface. Cobertura de 99% sem banco, 97% no total e 99% na interface. Na execução completa, um teste de migração falhou porque a revisão fictícia dele ainda apontava para a 0016. Corrigida, os 20 do módulo passaram. A restauração usou só bancos descartáveis.

Na entrega 4.3, em 24/12/2026: 275 testes da API sem banco, 562 de integração e 141 da interface, sem falhas na execução completa. Cobertura de 99% sem banco, 97% no total e 99% na interface. O Bling e o modelo foram simulados, com contagem das chamadas.

Na entrega 4.4, em 24/12/2026: 276 testes da API sem banco, 619 de integração e 165 da interface. Cobertura de 99% sem banco, 97% no total e 99% na interface. Na execução completa, dois testes antigos falharam porque descreviam a regra anterior: a unidade gravada em uma recusa e o texto de um cancelamento repetido. Atualizados, passaram.

**Os testes foram testados.** Em cópias descartáveis, 33 controles da entrega foram retirados, um por vez: uso único, segundo fator, revogação, quarentena, alcance, trava e outros. Em 30, algum teste falhou, como deveria. Nos outros três o controle existia, mas nada o protegia de uma mudança futura: a conferência antes e a depois de cada consulta ao Bling, e o link vencido que sairia atrasado da fila. Os três ganharam teste.

**A entrega 4 inteira no Chrome**, em 24/12/2026, com um perfil descartável, a API, o PostgreSQL, o worker e o Mailpit deste computador, e o Bling e o modelo simulados: 22 etapas, do banco vazio à restauração em quarentena. Entre elas, duas pessoas de unidades diferentes, a revogação durante o uso, a saída no meio de uma troca de empresa, a queda do banco, do worker e do e-mail, e as larguras de 320 a 1920 px. O critério da entrega também é automático, em `tests/integration/test_journey.py`.

**Revisão final da entrega 4**, em 24/12/2026: três apontamentos foram reproduzidos no código anterior antes de qualquer correção. Sem códigos de emergência, trinta erros seguidos passavam da centésima recusa, na entrada e no link de recuperação, e outra sessão no meio da entrada ainda aceitava o código certo. Um banco restaurado sem a origem deixava o e-mail e o celular antigos recuperarem a conta. Um pedido de troca de e-mail sobrevivia à troca da senha. Agora são 276 testes da API sem banco, 650 de integração e 165 da interface, com a mesma cobertura. O teto é testado com relógio controlado, recusas simultâneas presas na mesma trava e dois processos reais da API.

Na execução completa, um teste antigo falhou porque descrevia a regra anterior, de suspender a senha na centésima recusa; atualizado, passou. Depois, 23 controles novos foram retirados, um por vez. Em 21, algum teste falhou. Nos outros dois, uma condição não fazia diferença nenhuma e foi removida, e faltava conferir que trocar a senha não cancela os avisos: ganhou teste. O roteiro no Chrome ganhou uma etapa, com o teto na entrada e no link.

**Não foi testado:** a leitura do QR code por um celular de verdade, leitores de tela e outros navegadores.

### Interface e perfil

Na entrega 5, em 24/12/2026, com dados fictícios e o Bling e a OpenAI simulados:

| Medida | Entrega 4 | 5.1 | 5.2 | 5.3 | 5.4 |
| --- | --- | --- | --- | --- | --- |
| Testes da API e de integração | 926 | 926 | 926 | 945 | 946 |
| Testes da interface | 165 | 176 | 193 | 206 | 215 |

**No Chrome**, com perfil temporário e banco descartável, um roteiro percorreu convite, primeiro acesso, comprovação do e-mail, segundo fator, recuperação, troca de empresa, consulta, chat, equipe, configurações, revogação em duas abas, duas pessoas no mesmo navegador e teclado. As três áreas foram medidas em 320, 375, 768, 1366 e 1920 px, nos três temas: nomes, tamanho dos alvos, ordem dos títulos, contraste e sobra lateral. Também foram provocados: aparelho sem rede, Bling fora, autorização revogada, modelo com erro, total pela metade e banco parado. O roteiro não está no repositório nem no CI.

Defeitos que só esse roteiro mostrou, todos corrigidos na 5.4:

- a tabela do chat esticava a página no celular, porque um texto para leitor de tela escapava da rolagem;
- o nome, o e-mail e a empresa continuavam no HTML, escondidos, depois de sair;
- o foco voltava ao começo da página depois de consultar pelo botão e depois de uma ação na equipe;
- a pessoa lia "O servidor MCP retornou erro (código -32603)".

A suíte completa também acusou, na 5.3, a tabela de preferências sem *Row-Level Security*.

**Peso da entrada**, antes e depois da entrega: de 16 arquivos e 130 KB para 27 arquivos e 264 KB, sem compactação. Quase metade da diferença são as duas fontes, com 60 KB. O navegador guarda as cópias e só pergunta se mudaram.

### Leitor de tela e computador do vendedor

Dependem de uma pessoa e fazem parte do aceite da 5.4. Use só dados fictícios.

**Leitor de tela** (NVDA, ou o Narrador com Ctrl + Windows + Enter). Anote o leitor, a versão e o navegador.

1. Abra o convite: o e-mail deve ser lido por inteiro, uma vez.
2. Erre a senha ao entrar: o erro deve ser lido sem procurar.
3. Pergunte no chat: deve ouvir que está consultando e, depois, a resposta. A tabela não é lida sozinha; chegue até ela com Tab.
4. Em Configurações, mude o tema e o nome: "Preferências salvas" e "Nome salvo" devem ser lidos.
5. Encerre outra sessão e saia: a pergunta de confirmação e "Você saiu" devem ser lidas.

**Computador do vendedor.** Anote o modelo, a versão do Chrome e o tamanho da janela. Nas ferramentas do desenvolvedor, aba Rede, abra a página três vezes com o cache desativado e três com ele ativado, na versão anterior e nesta. Anote as solicitações, os bytes e o tempo até a página responder. Depois, abra a lateral e digite uma pergunta: não pode haver atraso visível.
