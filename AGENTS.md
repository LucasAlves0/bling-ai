# AGENTS.md — Bling AI

Contexto e instruções para assistentes que trabalham neste repositório.
Estado de referência: 24 de dezembro de 2026. Os arquivos locais e as decisões mais recentes do usuário devem ser consultados para confirmar o progresso.

| Para saber | Consulte |
| --- | --- |
| O que fazer a seguir e em que ordem | [docs/ROADMAP.md](docs/ROADMAP.md) |
| Como o sistema funciona e por quê | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) |
| Quem pode o quê e como as empresas são isoladas | [docs/ACCESS.md](docs/ACCESS.md) |
| Entrar, sair e o que cada rota exige | [docs/AUTHENTICATION.md](docs/AUTHENTICATION.md) |
| Segundo fator e a chave que o cifra | [docs/ACCOUNT_SECURITY.md](docs/ACCOUNT_SECURITY.md) |
| Gestão da equipe, sessões e e-mail próprios | [docs/TEAM.md](docs/TEAM.md) |
| Sessões, cookie e classificação das rotas | [docs/SESSIONS.md](docs/SESSIONS.md) |
| Banco, tarefas em segundo plano e backup | [docs/DATABASE.md](docs/DATABASE.md), [docs/WORKER.md](docs/WORKER.md), [docs/BACKUP.md](docs/BACKUP.md) |
| O que está pronto e com qual evidência | [docs/PROJECT_AUDIT.md](docs/PROJECT_AUDIT.md) |
| O que precisa melhorar | [docs/TECHNICAL_DEBT.md](docs/TECHNICAL_DEBT.md) |
| Nome, preferências e apelido da sessão | [docs/PROFILE.md](docs/PROFILE.md) |
| Como as páginas são organizadas e o que preservar nelas | [docs/INTERFACE.md](docs/INTERFACE.md) |
| Marca, cores, peças e temas | [docs/design/README.md](docs/design/README.md) |
| Como testar | [docs/TESTING.md](docs/TESTING.md) |
| Branches, commits e PRs | [docs/GIT_WORKFLOW.md](docs/GIT_WORKFLOW.md) |

## 1. Como colaborar com o usuário

**Este é um projeto de aprendizado. O usuário implementa; o assistente orienta.**

- Responda em português do Brasil, com linguagem simples e explicações técnicas proporcionais à dúvida.
- Para programação, correção de bugs, instalações, Git, banco de dados, nuvem e outras tarefas práticas, ensine o usuário a executar. Por padrão, não edite arquivos nem execute mudanças por ele.
- Pode ler arquivos e fazer inspeções sem alteração para entender o projeto e revisar o código. Se tiver acesso ao repositório, consulte os arquivos antes de pedir que o usuário copie seus conteúdos no chat.
- Um pedido como “me ajude a implementar” deve ser atendido com orientação. Mude esse modo de colaboração somente diante de um pedido explícito para executar uma ação específica.
- Um pedido para executar uma entrega ou um tópico do roadmap é um pedido explícito de execução. Implemente, teste e documente dentro do escopo, e explique as principais decisões: por que a solução foi escolhida, que problema resolve, quais alternativas havia e como afeta a evolução do projeto. Não é preciso explicar linha por linha.
- Pedidos explícitos para redigir documentação, como README ou este arquivo, autorizam produzir o documento solicitado.
- Explique o propósito de cada etapa antes de apresentar os requisitos ou comandos. Trabalhe com incrementos que o usuário consiga implementar e revisar.
- Para conceitos novos, forneça um exemplo pequeno ou uma assinatura e deixe uma parte significativa para o usuário implementar. Evite entregar arquivos completos como solução automática de um exercício.
- Revise as tentativas com precisão: diga o que está correto, localize o problema e explique sua consequência. Não reescreva todo o arquivo quando bastar corrigir uma linha.
- Conceitos básicos já explicados devem ser aplicados diretamente. Volte à explicação quando houver uma dúvida expressa ou uma dificuldade concreta, sem repetir todo o conteúdo anterior.
- O objetivo é aprender usando escolhas coerentes com o projeto e com a prática profissional. Explique os critérios e os custos de uma decisão; não apresente preferências pessoais como uma regra universal do mercado.
- Evite tanto concentrar toda a aplicação em um arquivo quanto criar camadas, frameworks e infraestrutura sem necessidade atual.
- Não solicite confirmações repetidas para continuar explicando, lendo ou revisando. Quando faltar uma decisão essencial, faça uma pergunta objetiva e continue o que puder ser feito de forma independente.

## 2. O que é o projeto

Bling AI é um assistente de IA para consultar informações do ERP Bling em linguagem natural. O primeiro uso real será na empresa da mãe do usuário, com testes feitos pelo próprio usuário e pelos funcionários.

O projeto também serve como aprendizado e portfólio para atuação em Conversational AI e Applied AI Engineering. Há interesse em divulgar o código para estudo e obter feedback de outras pessoas. Disponibilizar o código não autoriza publicar dados ou credenciais da empresa.

**Visão do produto:** evoluir para um assistente empresarial da loja, do segmento de peças de eletrodomésticos: consultas de vendas, produtos e estoque, sugestões de venda no balcão, histórico de conversas e base de conhecimento. São 17 entregas, uma de cada vez. Use o roadmap para não bloquear a evolução, sem antecipar funcionalidades.

### MVP definido

**Vendas: consultar pedidos, situações e totais por período.**

Exemplos de perguntas que o MVP deverá atender:

- Quais pedidos foram registrados em determinado período?
- Qual é a situação de um pedido específico?
- Quais pedidos estão em determinada situação?
- Quantos pedidos e qual o total de vendas do período, considerando as regras acordadas?

O escopo inicial é de consulta. Criação, alteração e exclusão de pedidos, produtos ou outros registros ficam fora do MVP atual.

## 3. Decisões de arquitetura

- Python e FastAPI são a base do backend, em um monólito modular. Não introduza microsserviços.
- O modelo propõe; a aplicação decide. O modelo nunca escolhe sozinho quais operações são permitidas.
- A integração principal escolhida é o **servidor MCP oficial do Bling**. Nossa aplicação será cliente desse servidor.
- Usaremos o SDK oficial do protocolo MCP para Python, pacote `mcp`. Ele é diferente de um SDK específico para a API REST do Bling.
- A autorização e a listagem de ferramentas pelo MCP foram validadas com o Bling real. A listagem de pedidos por período, o detalhe e as situações também. Se surgir uma limitação concreta de filtros, operações, paginação ou comportamento, avalie complementar com REST.
- Não implemente um servidor MCP próprio apenas para acessar o servidor que o Bling já oferece.
- Não é necessário programar uma operação para cada frase possível do usuário. A IA utilizará ferramentas reutilizáveis com parâmetros, e a aplicação controlará as operações permitidas.
- As funções utilizadas pela IA não precisam, todas, virar endpoints HTTP públicos.
- Regras de negócio, validação, permissões e cálculos determinísticos continuam sendo responsabilidade da aplicação.
- MCP não substitui a integração com o modelo de linguagem e não garante, sozinho, que o modelo escolha a operação ou os filtros corretos.
- O servidor oficial oferece operações de escrita também. Disponibilize ao agente somente as operações de consulta necessárias ao MVP.
- O banco é PostgreSQL, também usado pela fila de tarefas; não introduza Redis ou RabbitMQ sem um volume que justifique. A hospedagem pretendida é Azure, e o deploy ainda precisa ser implementado e validado.
- Não introduza fine-tuning, banco vetorial, RAG ou um framework de agentes sem um requisito que justifique sua adoção.

### Tecnologias e estado

| Tecnologia | Estado conhecido |
| --- | --- |
| Python 3.12.3 | Versão local informada e utilizada pelo usuário |
| FastAPI | API inicial funcionando |
| HTTPX | Instalado; previsto para necessidades de comunicação HTTP |
| Pydantic Settings | Instalado e utilizado para carregar configurações |
| SDK MCP `mcp` | Versão 2.3.0 declarada no `requirements.txt` e validada com o Bling real |
| SDK da OpenAI `openai` | Versão 3.74.1, usada no `POST /chat`; validada com o modelo e o Bling reais |
| PostgreSQL 18 | Em contêiner, só em `127.0.0.1:5433`; validado com dados fictícios. Sem ele, ninguém entra |
| SQLAlchemy 2.1, Psycopg 3, Alembic | Acesso assíncrono e migrações; versões em `requirements.txt` |
| PyOTP 2.12, `cryptography` 51 e `qrcode` 8.3 | Segundo fator: código, cifra do segredo e desenho do QR |
| argon2-cffi 25.1 | Cálculo das senhas (Argon2id); parâmetros em `app/access/passwords.py` |
| Procrastinate 3.12 | Fila no PostgreSQL, com worker em processo separado; só tarefas fictícias |
| Azure | Destino de hospedagem escolhido; deploy ainda não realizado |
| Docker Compose | Banco e simulador de e-mail (Mailpit); a API e o worker rodam na `.venv` |
| Interface de chat | HTML, CSS e JavaScript sem framework, servidos pelo FastAPI em `/`; testada com dados simulados, inclusive no Chrome |
| Ruff, Coverage.py, Biome e jsdom | Só desenvolvimento e CI, em `requirements-dev.txt` e `package.json`; a aplicação não usa npm em execução |
| GitHub Actions | Lint, testes, cobertura e vulnerabilidades, sem credenciais; primeira execução aprovada em 22/12/2026 |

Use as versões efetivamente instaladas como referência. Não misture exemplos de versões diferentes do SDK MCP nem recomende uma atualização apenas porque um exemplo consultado usa outra interface. Confira a documentação e, quando necessário, as assinaturas disponíveis localmente.

## 4. Ambiente local e organização

O usuário desenvolve no Windows, utilizando VS Code e PowerShell. O repositório se chama `bling-ai`. Os comandos devem partir da raiz do repositório e utilizar o ambiente virtual `.venv`.

O papel de cada arquivo de `app/` está em [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#componentes). Fora dele:

| Caminho | Responsabilidade |
| --- | --- |
| `tests/` | Testes locais com dados fictícios, sem rede; os da interface ficam em `tests/ui/` |
| `tests/integration/` | Testes com PostgreSQL real, em um banco descartável |
| `compose.yaml` | PostgreSQL e simulador de e-mail locais |
| `ops/` | Papéis do banco, primeiro proprietário, backup e restauração; `app/` não importa nada daqui |
| `requirements.txt` | Dependências de execução, com versões fixas |
| `requirements-dev.txt`, `pyproject.toml` | Ferramentas de desenvolvimento da API e suas regras |
| `package.json`, `biome.json` | Ferramentas de teste da interface |
| `experiments/` | Provas de viabilidade, com testes e `.env` próprios; `app/` não importa nada daqui |
| `.github/workflows/tests.yml` | Verificações automáticas |
| `.env` | Configuração local privada; não deve ser aberta nem versionada |
| `.env.example` | Modelo das variáveis do chat, sem valores secretos |

Use `APIRouter` para agrupar as rotas de autorização e `app.include_router(...)` para registrá-las em `app/application.py`. Não crie outra instância de `FastAPI` dentro do arquivo de rotas. Mantenha o caminho final do callback consistente; evite duplicar um prefixo no router e no decorador.

Cada pacote pode ter seu próprio `__init__.py`. Um arquivo desse nome na raiz do repositório não substitui `app/__init__.py` ou `app/routers/__init__.py`. Não mova ou remova arquivos apenas com base em suposições sobre a estrutura.

### Comandos locais já utilizados

Use somente quando forem relevantes à etapa e oriente o usuário a executá-los:

```powershell
# Criar o ambiente virtual, somente quando ainda não existir
py -3.12 -m venv .venv

# Instalar as dependências declaradas
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt

# Executar a API em desenvolvimento
.\.venv\Scripts\fastapi.exe dev app/main.py

# Executar a API sem recarregar, para autorizar no Bling (cada recarga perde a autorização)
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --loop app.runtime:new_event_loop

# Banco, papéis, migrações e worker
docker compose up -d --wait
.\.venv\Scripts\python.exe -m ops.provision
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m app.jobs worker

# Primeiro proprietário, convites e o identificador para ACCESS_BLING_COMPANY (docs/ACCESS.md)
.\.venv\Scripts\python.exe -m ops.access --help
.\.venv\Scripts\python.exe -m app.access --help

# Executar os testes
.\.venv\Scripts\python.exe -m unittest discover -s tests -v

# Executar os testes da interface (Node.js 24.15 ou mais recente)
npm test

# Consultar a versão instalada do SDK MCP
.\.venv\Scripts\python.exe -c "from importlib.metadata import version; print(version('mcp'))"

# Ver o que mudou no ambiente; copie para requirements.txt só o que a aplicação usa
.\.venv\Scripts\python.exe -m pip freeze -r requirements-dev.txt
```

As demais verificações estão em [docs/TESTING.md](docs/TESTING.md). Não é necessário ativar o ambiente virtual para executar esses comandos. Não sugira alterar a política de execução do PowerShell apenas para usar a `.venv`.

Endereços locais já utilizados:

- Interface e API: `http://bling-ai.localhost:8000`. O PowerShell não resolve esse nome; o `curl.exe`, sim
- Documentação interativa: `http://bling-ai.localhost:8000/docs`, desligada em produção
- Em `http://127.0.0.1:8000` só funcionam `/health`, `/ready` e o callback do Bling. As páginas levam ao endereço novo, e o resto responde 421

## 5. O que já foi feito

Os itens abaixo registram o que foi confirmado na conversa de origem. Revalide apenas o necessário para a tarefa atual, considerando que o código pode ter evoluído.

### Confirmado pelo usuário

- Ambiente virtual e dependências iniciais preparados.
- FastAPI com aplicação chamada `app` e título orientado como `Bling AI API`.
- `GET /health` funcionando, com retorno `{"status":"OK"}`.
- Acesso à documentação em `/docs` funcionando.
- Repositório Git iniciado na branch `main` e primeiro commit enviado ao GitHub. A URL do repositório não foi informada nesta documentação.
- README simplificado, voltado ao objetivo do projeto, tecnologias utilizadas e execução local.
- Configuração com `BaseSettings` e `SettingsConfigDict`, lendo `.env` em UTF-8.
- Teste de configuração exibindo a URL base REST `https://api.bling.com.br/Api/v3`.
- Aplicativo privado cadastrado na própria conta Bling da empresa para a etapa anterior de integração REST.
- Autorização REST utilizada no Postman para consultar `GET /pedidos/vendas` com sucesso.
- Pacote `mcp` instalado e versão `2.3.0` exibida no terminal.
- **Marco concluído em dezembro de 2026: autenticação MCP com o Bling real.** Após o login e o consentimento do usuário, `GET /auth/bling/status` retornou `succeeded` e a lista de ferramentas em `tools`. O procedimento está no README.

- **Marco concluído em 22 de dezembro de 2026: primeira consulta de vendas.** O usuário consultou duas páginas consecutivas de pedidos do Bling real por `GET /pedidos/vendas`, com `proxima_pagina` indicando a continuação.
- **Marco concluído em 22 de dezembro de 2026: detalhe e situações.** O usuário abriu um pedido real a partir do `id` da listagem e identificou o nome da situação pelo catálogo da própria conta.
- **Marco concluído em 22 de dezembro de 2026: primeira pergunta pelo chat.** O usuário perguntou pelos pedidos de um período em `POST /chat`, e a página devolvida foi idêntica à de `GET /pedidos/vendas` com os mesmos parâmetros. Foi uma pergunta; a avaliação com um conjunto variado ainda não foi feita.
- **Marco concluído em 22 de dezembro de 2026: MVP no navegador.** O usuário seguiu o roteiro do README com o Bling e o modelo reais (conexão, listagem, detalhe, total na página e no chat, comparação com o Bling) e informou que estava tudo certo. Foi um período; não há registro dos números comparados.

### Limites dessas validações

- A validação da autenticação executou apenas `list_tools()`. Depois dela, foram invocadas somente as ferramentas de leitura de `READ_TOOLS`.
- Os tokens e o registro do cliente ficam em memória. Reiniciar o processo exige nova autorização e novo registro dinâmico.
- O consentimento inclui escrita (`bling:read bling:write`), porque o SDK adota o escopo exigido pelo servidor. A restrição a consultas é responsabilidade da aplicação.

### Como a autenticação funciona

- `POST /auth/bling/connect` inicia a conexão em segundo plano; `GET /auth/bling/status` informa `idle`, `running`, `succeeded` ou `failed`; `GET /auth/bling/tools` mostra os contratos das ferramentas lidos na última conexão.
- `GET /auth/bling/callback` só entrega o retorno, ou a recusa, à tentativa cujo `state` confere. O SDK valida `state` e `iss` em seguida; não desligue essas validações.
- Há uma tentativa por vez, no mesmo processo. Vários usuários ou processos exigirão isolamento por sessão.
- Ao descartar uma autorização recusada, descarte também o provedor do SDK: ele guarda uma cópia dos tokens.
- Status e logs usam mensagens fixas por etapa. Não registre textos de exceções, corpos de resposta ou URLs de autorização.
- A abertura do navegador serve ao uso local; o fluxo web deverá ser adaptado ao uso hospedado.

### Como o chat funciona

- O modelo recebe só a mensagem e o esquema de duas ferramentas: listar pedidos e calcular o total. As orientações ficam na descrição das ferramentas; não há prompt de sistema nem data atual, e os pedidos nunca são enviados ao provedor.
- O modelo propõe datas, página e limite. A aplicação valida com as regras de `GET /pedidos/vendas`, usa a mesma função `fetch_orders_page` e escreve a resposta.
- Um ano que não aparece na mensagem foi suposto pelo modelo: a aplicação descarta a proposta e pede o período. Períodos relativos dependem da definição de fuso da seção 7.
- Cada mensagem é independente; não há histórico de conversa.

### Experimento do PDV (entrega 2)

- **Prova aceita pelo usuário em 23 de dezembro de 2026, como viável com restrições e validação parcial.** O que não foi testado passou para as entregas 8.5 e 9.6 e não deve ser descrito como feito. Código em `experiments/pos_monitoring/`, validado em simulação e, em 23 de dezembro de 2026, em parte com o Bling real. Roteiro em [docs/experiments/POS_MONITORING.md](docs/experiments/POS_MONITORING.md); evidências e hipóteses em [POS_MONITORING_RESULTS.md](docs/experiments/POS_MONITORING_RESULTS.md).
- O Bling real enviou eventos antes do pagamento, mas só depois de salvar a venda. Nos testes, isso exigiu o vendedor já escolhido. **Não afirme que a opção "Vendedor obrigatório" é a causa:** não foi testado.
- A identificação antecipada do vendedor está em espera por decisão do usuário. Não a retome sem pedido.
- Usa webhooks e REST de um aplicativo próprio do Bling, com autorização separada da do MCP. Só leitura.
- Só a porta 8100 pode ser exposta por um túnel, com autorização explícita do usuário. Nunca 8000, 8101 ou 8102.
- Na dúvida sobre o vendedor, ninguém é avisado. Nunca envie a todos os dispositivos.
- As regras de validade de um aviso ficam só em `Monitor._ineligible` e valem ao criar, ao reler e ao enviar. Ligar, retomar ou parear vale só para eventos recebidos depois. Receber não é exibir: não trate o recibo do gerador de carga como prova de notificação no Chrome.

### Banco, fila e backup (entrega 3)

- **Concluída e aceita pelo usuário em 23 de dezembro de 2026, validada só com dados fictícios.** O banco do usuário ainda não foi criado por ele.
- No Windows, o Psycopg assíncrono não aceita o loop padrão. Mantenha `--loop app.runtime:new_event_loop`; não mude a política global do asyncio.
- Tabelas mudam só por migração do Alembic, aplicada à parte. Nunca use `create_all` nem edite uma migração publicada.
- Cada processo entra no banco com o próprio papel, e a matriz está em [docs/DATABASE.md](docs/DATABASE.md#papéis-e-permissões). A API e o worker nunca usam o administrador, nem como reserva de uma senha ausente. Uma tabela nova só é acessível se a migração conceder o acesso.
- Erros do banco saem por `app/database/errors.py`, sem os valores recusados. Não registre nem devolva o texto de uma exceção do banco.
- Toda tabela que pertence a uma empresa tem `company_id`, e vínculos usam chave estrangeira composta, para o banco recusar cruzamentos.
- A fila entrega ao menos uma vez. Uma tarefa nova usa `idempotent_task`, com efeito e chave na mesma transação. Argumentos levam identificadores, nunca dados pessoais.
- `ops.backup discard` só apaga um banco com prova de origem. O nome não é prova; não afrouxe essa verificação.
- `ops/server.py` prova que o servidor é o deste projeto. Toda operação administrativa nova passa por ele antes de alterar algo.
- A restauração vai sempre para um banco novo. Testes e restaurações nunca apontam para o banco de desenvolvimento.
- O Docker Compose, o Pydantic e o Alembic carregam o `.env` da pasta atual. Ao validar algo, use uma cópia sem `.env` ou configuração explícita, como em `tests/integration/support.py`.

### Acesso e isolamento (entrega 4)

- **Aceita pelo usuário por inteiro em 24 de dezembro de 2026, nos PRs 10 a 20, e validada só com dados fictícios.** As rotas exigem login desde a 4.2.2 e aplicam os perfis desde a 4.3. Regras, matriz e plano em [docs/ACCESS.md](docs/ACCESS.md).
- **Um vínculo só nasce ou volta por um convite aceito**, dentro de `finish_acceptance`, no banco. Nunca devolva à API o `INSERT` em `company_memberships`, nem crie uma função que aceite identificador de pessoa, empresa ou unidade.
- **Uma interrupção não é uma recusa.** `failed_attempts` só aumenta em `finish_acceptance`, junto com a trilha; a espera é contada antes, em `begin_acceptance`. Não volte a somar na reserva. A página não repete um aceite sozinha, e um defeito do banco nunca vira a mensagem de identidade.
- Uma regra do aceite muda na migração, em `docs/ACCESS.md` e em `tests/integration/test_acceptance.py`. A conferência que vale é a de dentro da transação, com as linhas bloqueadas na ordem escrita na função.
- Recusas de identidade têm uma só mensagem. Não diferencie "não existe", "bloqueada" e "senha errada", nem avise quem convida sobre outras empresas.
- Senhas passam por `app/access/passwords.py`: `check_policy` ao criar, `slot()` antes de contar a tentativa. Nunca em argumentos, logs, `repr` ou respostas, e nunca a serviços externos.
- O código do convite aparece uma vez e vai depois do `#`. Não o coloque em parâmetros de consulta, no log ou na trilha.
- `ops.access` é só para o primeiro proprietário e a primeira senha de cadastros antigos. Não o transforme em recuperação de senha.
- Dados de empresa são lidos e gravados só dentro de `company_transaction`. A `Identity` vem da sessão no servidor, nunca do navegador. Nos comandos de `app.access`, vem da senha conferida.
- Uma tabela nova com `company_id` recebe *Row-Level Security*, regras e permissões na mesma migração. Nunca dê `BYPASSRLS` nem o papel da dona à API ou ao worker para contornar uma recusa.
- Perfis e permissões mudam em `app/access/permissions.py`, na migração, em `docs/ACCESS.md` e em `tests/test_access.py`, juntos. Um teste compara o banco com o código.
- `Access` vale para uma transação; não o guarde. Sem unidade informada, a pergunta é sobre a empresa toda, e gerentes e vendedores recebem não.
- Ações administrativas usam `audited`, com uma `Action` de `app/access/actions.py`. O catálogo é fechado no código e no banco: uma ação nova entra no PR da operação que a usa, com uma migração como a `0007`. Não aceite textos no lugar da ação nem acrescente campos para nomes, e-mails ou mensagens.
- Em regras `CHECK` com lista de textos, use `coluna::text IN (…)`. Sem isso, o `pg_dump` devolve a regra escrita de outro modo, e a conferência da restauração acusa uma diferença.
- A pessoa é global e a senha será uma só: um administrador não pode redefinir a de quem é proprietário ou administrador em qualquer empresa.

### Sessões e rotas (entrega 4.2.1)

- **Aceita pelo usuário em 23 de dezembro de 2026, no PR 12, e validada só com dados fictícios.**
- Desenho, prazos, travas e medições em [docs/SESSIONS.md](docs/SESSIONS.md). O `SessionGuard` é uma dependência global desde a 4.2.2.
- **Uma rota nova entra em `app/route_rules.py`**, com classe e motivo, ou a API não inicia. Não contorne a verificação. Rota que a página chama sozinha leva `activity=False`.
- **A etapa de uma sessão é calculada** em `session_step`, nunca guardada. Só `ready` vira `Identity`. Uma etapa nova entra no banco e em `Step`, juntas.
- **Mudanças de perfil, vínculo, empresa ou bloqueio encerram as sessões por gatilho**, na mesma transação. Não troque isso por uma conferência só na leitura: uma recontratação reviveria a sessão antiga.
- **Ordem das travas em qualquer função nova:** pessoa, vínculos, empresas, sessões e, por último, tentativas e credencial. `read_session` e `choose_company` rodam em transações separadas.
- O código da sessão só vai para o cookie. Nunca em logs, `repr`, endereços, trilha ou respostas. O banco guarda o SHA-256.
- **Um código já trocado só encerra a própria sessão**, por dois minutos contados da troca dele, e só `session_to_leave` o aceita. Sair de todas exige o código atual.
- Sair distingue `closed`, `expired`, `ended` e `none`. Uma sessão vencida nunca é contada nem registrada como encerrada pela pessoa.
- `HEAD` nunca é convertido em `GET` ao procurar a regra de uma rota: vale o método verificado ao iniciar.
- **Entrar em uma empresa exige uma senha conferida depois de `access_since`**, a data da última mudança do vínculo ou do encerramento das sessões por quem administra. Só o gatilho a escreve, com `clock_timestamp()`, e ela nunca recua. Horários iguais pedem nova autenticação. `password_confirmed_at` é o começo da conferência, nunca a gravação.
- **Sair usa a classe `leaving`**, que não lê a sessão antes. Não a troque por uma classe pública nem por `any_session`, que recusaria o código recém-trocado.
- Prazos usam só o relógio do banco. A atividade nunca muda `expires_at`.
- `account_events` guarda o que é da pessoa; `audit_events`, o que é da empresa. Os dois catálogos são fechados no código e no banco.
- Uma tabela temporária nova entra em `TRANSIENT`, em `ops/backup.py`, só se puder voltar vazia. Todo banco restaurado nasce em quarentena (4.2.6).
- Em uma consulta sobre muitas linhas, guarde `clock_timestamp()` em uma variável antes. Comparar uma coluna direto com ela impede o uso do índice.

### Entrar, sair e proteção das rotas (entrega 4.2.2)

- **Implementada em 23 de dezembro de 2026 e validada só com dados fictícios**, com o Bling e a OpenAI simulados. Funcionamento em [docs/AUTHENTICATION.md](docs/AUTHENTICATION.md).
- **Permissões (4.3):** a rota diz a permissão em `app/route_rules.py`, e a matriz fica só em `app/access/permissions.py`. Consultas ao Bling passam por `company_use(request).run(...)`, que confere antes e depois sem transação aberta; o chat usa o mesmo caminho. Gerentes e vendedores seguem sem pedidos até a entrega 6: não invente uma unidade para um pedido. Um recurso com unidade usa `within_reach` dentro da consulta. Esconder um botão não protege nada.
- **Uma tentativa é reservada antes do cálculo da senha e só vira recusa depois dele.** Não some falhas na reserva: uma queda do banco puniria a pessoa. Também não responda "senha incorreta" antes de gravar a recusa.
- **Cem recusas seguidas suspendem a senha ou o aplicativo**, nunca os dois sem uma saída (4.2.5).
- Entrar, confirmar a senha e aceitar convites têm contagens separadas.
- **A confirmação da senha exige que a sessão ainda esteja aberta** ao gravar. Sem isso, uma resposta atrasada reabre a sessão de quem saiu.
- **Só uma saída confirmada apaga o cookie.** Um 401 comum não apaga: poderia ser de uma consulta que levou o código anterior.
- **A página nunca diz que saiu sem a confirmação do servidor**, e tira os dados da tela antes de perguntar.
- Toda operação que muda o cookie passa pela trava do navegador, em `app/static/auth.js`. As vendas só existem depois de uma sessão autorizada, e são descartadas quando a pessoa ou a empresa muda.
- **A conexão com o Bling guarda a sessão de quem a começou** e confere `still_allowed`, com `MANAGE_BLING`, antes de trocar o código e antes de aceitar o acesso. O callback chega em `127.0.0.1`, sem cookie: nunca o use para saber quem é a pessoa.
- Sair não desconecta o Bling: a conexão é da empresa.
- Não use cabeçalhos de proxy para identificar o endereço de alguém (DT-40).
- `app/application.py` monta a API; `app/main.py` lê a configuração. Um teste usa `tests/app_support.py`, e nunca importa `app.main`.

### E-mail comprovado (entrega 4.2.3)

- **Implementada em 23/12/2026 e validada só com dados fictícios** e o Mailpit. Funcionamento em [docs/AUTHENTICATION.md](docs/AUTHENTICATION.md#confirmar-o-e-mail) e [docs/WORKER.md](docs/WORKER.md#e-mails).
- **O código de um link só existe no worker e na mensagem.** Nunca o devolva a uma rota, comando, log, fila ou tela, nem para facilitar um teste.
- **Um link só vale com a sessão da pessoa**, ou no aceite do convite. Abrir a página não confirma nada.
- **Uma rota da entrada diz em quais etapas vale** (`steps`, em `app/route_rules.py`). `ANY_SESSION` sozinho não autoriza nada.
- **Uma mensagem nova** entra em `outgoing_emails.kind`, em `compose` e nas condições de `prepare_email`, para uma tarefa atrasada não reviver um pedido fechado.
- **Fora de produção, só endereços `.example`.** Não afrouxe `SmtpMailer` nem `MailSettings` para testar com um e-mail real.

### Segundo fator (entrega 4.2.4)

- **Implementado em 23/12/2026 e validado só com dados fictícios.** Funcionamento e decisões em [docs/ACCOUNT_SECURITY.md](docs/ACCOUNT_SECURITY.md).
- **A obrigação é da pessoa** (`needs_factor`): basta um vínculo ativo de proprietário, administrador ou gerente. Uma sessão aberta em outra empresa continua, mas não alcança a que exige sem o fator.
- **A chave da cifra vem de `ACCESS_FACTOR_KEYS`** e nunca vai para o banco, o backup, os logs ou o Git. Sem ela, o acesso é recusado; nunca aceite só a senha no lugar.
- **Um código serve uma vez.** Quem decide é `use_factor`, no banco, com a linha travada. Não confira o código só no Python.
- A chave do aplicativo e os códigos de emergência aparecem uma vez, só na página. Nunca no terminal, nos logs ou em capturas.
- **Um caminho novo que confere a senha também confere o fator**, inclusive comandos. Sem isso, ele vira um desvio.
- Os testes comuns usam `factor_required = False`; os do segundo fator herdam de `FactorTestCase`, com a regra real e o relógio controlado.

### Recuperação (entrega 4.2.5)

- **Implementada em 24/12/2026 e validada só com dados fictícios.** Funcionamento e decisões em [docs/ACCOUNT_SECURITY.md](docs/ACCOUNT_SECURITY.md#recuperar-o-acesso).
- **Quem tem segundo fator precisa sempre de duas provas independentes**, também para se recuperar. Não crie senha mestra, comando em `ops` ou atalho administrativo que devolva o acesso.
- **`POST /senha/recuperacao` responde igual para qualquer endereço**, com tempo mínimo. Não acrescente mensagens que diferenciem.
- **Redefinir não abre sessão nem desativa o fator.** Só `store_password` troca uma senha, e `changed_at` muda só ali.
- **O teto de cem é absoluto e único** (`limit_factor`, migração `0020`): toda recusa do segundo fator soma na mesma coluna, em qualquer caminho, e a centésima suspende o aplicativo. Sem códigos de emergência, a nonagésima fecha só o caminho usado, a senha ou o link, e nunca os dois. Um caminho novo que confira o fator chama `limit_factor` na mesma transação da recusa.
- **Senha suspensa encerra quem ainda estava entrando**, e nunca quem já terminou de entrar (`session_step`).
- **`store_password` cancela os links que dependem da senha antiga:** recuperação e troca de e-mail. Convites e avisos não. Um tipo novo de link entra na [tabela](docs/ACCOUNT_SECURITY.md#que-links-cada-mudança-inutiliza).
- A API aceita convites só por `accept_invitation`, que aplica o teto. Não devolva a ela o `finish_acceptance`.
- O limite por origem usa só a ponta da conexão, fica desligado e ignora o loopback.

### Quarentena e senhas muito usadas (entrega 4.2.6)

- **O banco restaurado não dá `CONNECT` à API, ao worker nem ao backup.** Só `ops.quarantine release` devolve esse acesso, na mesma transação da revisão. Não crie rota, tarefa ou opção que o faça.
- **O que não foi confirmado fica desativado.** Com a origem aberta, só o que é igual a hoje pode ser confirmado. Sem ela, exija `--without-reference` e três confirmações separadas: o vínculo, o e-mail e o segundo fator. Uma nunca responde pela outra.
- **A liberação nunca remove nem reativa um segundo fator.** Não recomende um backup mais antigo para contornar uma suspensão.
- Um comando novo de `ops` que altere dados chama `refuse_quarantined` depois de `server.confirm`.
- **Uma prova de identidade nova** (outro fator, outro tipo de link) precisa ser tratada em `_close_old_proofs` e, se puder mudar depois do backup, em `_adopt_today`, com um caso em `test_quarantine.py`.
- `known_passwords.txt` é gerado. Não o edite; palavras do projeto vão em `common_passwords.txt`.

### Gestão de acesso (entrega 4.4)

- **Implementada em 24/12/2026 e validada só com dados fictícios.** Funcionamento e regras em [docs/TEAM.md](docs/TEAM.md).
- **O que amplia ou retira um acesso pede a senha recente; o que só contém um problema, não.** Encerrar sessões e cancelar um convite são desse segundo tipo, de propósito.
- **Toda mudança na equipe passa por `administering`**, em `app/access/team.py`: espera a vez da empresa, relê o perfil de quem pediu e só então decide. Não leia a permissão antes da trava.
- **A `versao` vem da tela e volta em cada mudança.** Não a leia de novo no servidor para "corrigir" um 409: a decisão foi tomada sobre dados antigos.
- **Ninguém altera o próprio vínculo**, e nenhuma resposta diz que a pessoa participa de outra empresa, nem por uma contagem.
- **O e-mail de uma pessoa só muda pela sessão dela**, com o endereço novo comprovado. Não acrescente um campo de e-mail na gestão.
- **Gerente e vendedor ativos têm uma unidade ativa** (`keep_a_unit`, conferido no fim da transação). Comandos locais, sem pessoa no contexto, ficam de fora.
- Na página, uma mudança sem resposta não é sucesso e nunca se repete sozinha.

### Ainda não confirmado

- No PDV: se um login de vendedor preenche o campo desde o início, o tempo útil para oferecer um produto e a notificação na tela do caixa a partir de uma venda real.
- Renovação do acesso testada; o sucesso de uma consulta REST anterior não comprova esse requisito.
- Persistência segura de tokens e dados do cliente.
- No acesso: outros navegadores além do Chrome, leitor de tela e gerenciadores de senha.
- O login junto com o Bling e a OpenAI reais: só foi validado com os dois simulados.
- Totais em períodos longos e respostas do modelo a perguntas variadas.
- Banco com volume real, backup fora deste computador e Azure.

As configurações REST anteriores usavam `bling_base_url` e `bling_access_token`. Confira o estado atual de `app/config.py` antes de orientar mudanças. A existência dessas configurações não significa que elas sejam a autenticação adequada para o MCP.

## 6. Objetivo atual: entrega 5

A entrega 1 (base validada e testes automáticos) foi aceita pelo usuário em 22 de dezembro de 2026 e está na `main`. A entrega 2 (prova de viabilidade no Frente de Caixa) foi aceita em 23 de dezembro de 2026, com validação parcial. A entrega 3 (banco de dados e ambiente reproduzível) foi aceita no mesmo dia, pelo PR 9.

A entrega 4 (login, cadastro e permissões) foi aceita em 24 de dezembro de 2026. Os PRs 10 a 20 estão na `main`, com as migrações até a `0020`. O PR 20 traz as correções da revisão final, e as evidências estão em [docs/TESTING.md](docs/TESTING.md#recuperação).

**A entrega 5 (interface e perfil) foi autorizada inteira em 24 de dezembro de 2026** e sai em quatro PRs empilhados, um por etapa. O aceite e o merge são do usuário. O estado de cada etapa está no [roadmap](docs/ROADMAP.md#5-interface-moderna-e-perfil-pessoal).

Decisões do usuário para a entrega 5:

- **O produto se chama Teseu** nas páginas, nos e-mails e no aplicativo autenticador. Repositório, banco, cookie, variáveis e componentes internos continuam `bling-ai`.
- Símbolo Fio de Ariadne, DM Sans, #008266 no claro e #49D4AB no escuro. Tema inicial claro. Não invente cores nem peças: o guia está em [docs/design/README.md](docs/design/README.md).
- HTML, CSS e JavaScript sem framework, com a política de conteúdo intacta.
- Preferências guardadas na conta. Sessões identificadas por um apelido que a própria pessoa escreve.
- **Nenhuma rota da própria conta aceita dizer de quem é a mudança:** a pessoa vem do código da sessão, dentro do banco. O apelido termina com a sessão e nunca autoriza nada; não crie um identificador permanente de aparelho.
- O tema da conta e o do navegador ficam separados. Só `theme.js` grava no navegador, e só palavras de tema.
- O seletor de unidade espera a entrega 6. Até lá, as unidades aparecem só como informação.
- Nada de botões para o que ainda não existe: biblioteca, alertas, histórico, anexos ou sugestões.
- **Uma falha tem dois textos:** `message` vai para o log, com a etapa e o código; `shown` é o que a pessoa lê. Não mostre códigos, nomes de variáveis ou de protocolos na página.
- "Tentar de novo" é sempre um clique, e só aparece quando repetir pode dar certo. Nada é reenviado sozinho quando a rede volta.
- Leitor de tela real e Chrome de um vendedor ainda não foram testados (DT-42 e DT-43). Não os descreva como validados.

**O aceite não libera dados reais.** Continuam no caminho a DT-27 (backup) e a DT-41 (quem perde todas as provas), e antes da hospedagem a DT-39 e a DT-40.

Decisões do usuário para a entrega 4, de 23 de dezembro de 2026, que continuam valendo:

- **Login próprio no FastAPI**, com bibliotecas consolidadas e módulo substituível. Senhas com Argon2id, no mínimo 15 caracteres e recusa das comuns. Sessões no PostgreSQL, com identificador opaco e só o hash guardado. Nenhuma primitiva criptográfica própria.
- **Convites** por link individual, de uso único e consumido só ao confirmar. São enviados só ao e-mail convidado.
- **Recuperação de senha** só pelo e-mail comprovado da própria pessoa, sem contornar o segundo fator. Ninguém entrega nem vê o link de outra pessoa.
- **Sessões** de até 12 h; inatividade de 30 min, ou 60 min para vendedores, configuráveis. Consultas automáticas não prolongam. Operações sensíveis pedem nova autenticação.
- **Segundo fator** obrigatório para proprietário, administrador e gerente; opcional para vendedores.
- **Até a entrega 6**, uma instalação atende uma empresa do Bling, indicada no servidor. Pedidos ficam bloqueados para gerentes e vendedores até existir o vínculo entre unidade e loja.
- **Administrador:** consulta unidades e estoque de toda a empresa e define onde gerentes e vendedores atuam. Criar, editar e desativar unidades é só do proprietário.
- **Convites:** as nove regras da 4.1 estão em [docs/ACCESS.md](docs/ACCESS.md#regras-da-entrega-41). Prazos de 24 h para o primeiro proprietário e 72 h para os demais. Permissões adicionais não vêm no convite. Quem volta à empresa precisa de um convite novo.
- **Só pessoas fictícias** até haver segurança, recuperação e backup externo cifrado.

Dados de referência do Bling, para a entrega 6:

- Servidor MCP oficial: `https://mcp.bling.com.br/mcp`, por Streamable HTTP.
- Autorização: OAuth com PKCE e registro dinâmico de cliente público.
- Callback local: `http://127.0.0.1:8000/auth/bling/callback`. Deve corresponder ao endereço que a aplicação recebe.

Orientações:

1. Baseie nomes, parâmetros, filtros e paginação no esquema retornado pelo servidor. A documentação pública cita ferramentas, mas não publica seus esquemas.
2. Permita na aplicação somente a ferramenta de leitura necessária.
3. Uma consulta não abre o navegador. Se faltar autorização, a resposta indica como reconectar por `POST /auth/bling/connect`.
4. Documente qual data do pedido o filtro representa.
5. Calcule totais em código, com `Decimal`, percorrendo todas as páginas do período. Uma falha depois da primeira página devolve `completo` falso; não apresente um resultado parcial como total.

### Contratos lidos no catálogo real em 22 de dezembro de 2026

| Ferramenta | Parâmetros relevantes | O que o contrato afirma |
| --- | --- | --- |
| `listSalesOrders` | `dataInicial`, `dataFinal`, `idsSituacoes`, `pagina`, `limite`, `fields`, `buscar_tudo` | Uma página por chamada; `limite` máximo de 100; `has_more` no campo `_meta` indica continuação |
| `getSalesOrder` | `idPedidoVenda` (obrigatório) | Um pedido pelo ID interno, não pelo número visível |
| `listStatusModules` | nenhum | Lista módulos; sem filtro ou paginação declarados |
| `listStatusModuleTransitions` e `listStatusModuleActions` | `idModuloSistema` (obrigatório) | Transições e ações de um módulo; sem paginação declarada |

- Nenhuma dessas ferramentas publica esquema de saída. Na resposta real, `listSalesOrders` devolve um bloco de texto com um JSON (`_meta.has_more` e `data`) seguido de `---` e uma nota; leia só o JSON inicial.
- `dataInicial` e `dataFinal` são descritos só como “Data inicial” e “Data final”, separados dos filtros de alteração e de data prevista. A aplicação assume a data do pedido (campo `data`). No teste real, todos os pedidos vieram com `data` dentro do intervalo, com os dois limites incluídos.
- `READ_TOOLS`, em `app/bling_mcp.py`, é a lista das ferramentas que a aplicação pode executar. Hoje contém `listSalesOrders`, `getSalesOrder`, `listStatusModules` e `listStatusModuleTransitions`.
- A listagem não pede o contato do pedido. `getSalesOrder` não permite escolher campos, então a aplicação descarta contato, etiqueta, observações, parcelas e vendedor antes de responder.
- O MCP não tem ferramenta equivalente à consulta REST de situações de um módulo. O catálogo reúne as situações de origem e destino das transições do módulo de pedidos de venda, localizado por nome em `listStatusModules`. **Pendência:** situações sem transições não aparecem; trate um ID ausente como desconhecido, sem supor o nome. Em uma amostra real de dezembro de 2026, todas as situações usadas nos pedidos estavam no catálogo.
- Datas não preenchidas vêm como `0000-00-00`; trate como ausentes, não como datas válidas.
- Pedido inexistente: `getSalesOrder` responde com `is_error` e `RESOURCE_NOT_FOUND` no texto; a API devolve 404.

Antes do uso contínuo, implemente persistência segura dos tokens e do registro do cliente, valide a renovação de acesso e trate a revogação.

## 7. Regras de negócio

A IA interpreta a pergunta, mas os critérios dos indicadores devem ser consistentes. Não invente definições para terminar uma implementação.

### Confirmadas pelo usuário em 22 de dezembro de 2026

- **Indicador:** total de pedidos de venda. Não é valor faturado nem recebido.
- **Situações:** entram só os pedidos **Atendidos**. A situação é localizada pelo nome no catálogo da conta, sem ID fixo.
- **Cancelados e em devolução:** fora do total, assim como as demais situações.
- **Lojas:** visão consolidada, com todas somadas.
- **Data:** data do pedido, campo `data`, com os dois limites incluídos.
- **Valor:** campo `total` do Bling, o valor final do pedido. Desconto e frete não são recalculados.

### Ainda pendentes

- **Pedidos em aberto:** quais situações formam esse grupo.
- **Períodos e fuso:** definir “hoje”, “esta semana” e “este mês”, com os limites de datas e o fuso da empresa. `America/Sao_Paulo` é a referência local a validar.

Registre essas decisões quando forem tomadas e use os mesmos critérios em todas as ferramentas e respostas. Não proponha fine-tuning para resolver uma definição de negócio pendente.

## 8. Evolução e critérios de qualidade

A sequência de trabalho é a do [docs/ROADMAP.md](docs/ROADMAP.md). Execute só a entrega ou o tópico pedido.

### Critérios de qualidade das respostas

- Use dados retornados pelo Bling; não invente pedidos, situações ou valores.
- Percorra todas as páginas necessárias antes de declarar um total completo.
- Faça cálculos em código, com tratamento monetário adequado, por exemplo `Decimal`. Não delegue a soma de uma lista extensa ao modelo.
- Informe o período e os critérios usados em um total. Sinalize respostas parciais e falhas na obtenção dos dados.
- Se faltar informação para uma consulta precisa, faça uma pergunta curta ao usuário.
- Considere falhas de autenticação, expiração, revogação, indisponibilidade, limites de requisição e ausência de resultados.
- Restrinja as ferramentas executáveis de acordo com o escopo de consulta; descrevê-las como leitura no prompt não substitui o controle na aplicação.

## 9. Credenciais e dados da empresa

- Use `.env` e mecanismos apropriados de configuração para os segredos locais. Mantenha `.env`, `.venv/`, `__pycache__/` e arquivos `.pyc` fora do Git.
- Não peça que o usuário cole access tokens, refresh tokens, client secrets, cookies ou códigos reais de autorização no chat.
- Não inclua esses valores em exemplos, logs, saídas de terminal, respostas HTTP, commits ou documentação.
- Para inspecionar configuração, prefira nomes das variáveis, código de carregamento e mensagens de erro sem valores secretos.
- Não reutilize automaticamente no projeto tokens de outro cliente, do Codex ou dos testes REST. A conexão MCP deve seguir sua própria autorização.
- Exemplos e dados de avaliação públicos devem ser sintéticos ou anonimizados. Evite identificadores e dados reais de clientes e pedidos quando não forem necessários.
- O login da aplicação e a autorização do Bling são separados: um diz quem é a pessoa, e a outra, o que a aplicação pode ler. A aplicação continua escutando só em `127.0.0.1`.
- Uma ferramenta nova do Bling só entra em `READ_TOOLS` se for de leitura e necessária. Uma rota nova precisa ser incluída em `app/route_rules.py` e em `PUBLIC_API`, em `tests/test_app.py`.
- Peça e devolva só os campos necessários. Descarte dados pessoais antes de a resposta sair da camada de vendas.

### Tokens e custos

- Resolva em código o que for determinístico: datas, filtros, somas e textos padronizados.
- Envie ao modelo só o necessário para interpretar a pergunta. Não envie pedidos, catálogos nem históricos inteiros.
- Reaproveite o resultado já consultado. A paginação e o total na página não passam de novo pelo modelo.
- Toda chamada paga nova precisa de limite de uso e registro de consumo. Isso ainda falta no chat atual (DT-04).
- Testes e CI nunca fazem chamadas pagas.

## 10. Verificação, Git e documentação

- Confirme o comportamento com verificações proporcionais à mudança. Não crie testes apenas para repetir getters, setters ou detalhes triviais da implementação.
- Ao autenticar o MCP, faça uma verificação real de ponta a ponta. Um teste com callback fictício ou um import bem-sucedido não substitui essa evidência.
- Nas funcionalidades do MVP, priorize testes dos critérios de negócio, totais, paginação, permissões e falhas relevantes.
- Diferencie claramente “código revisado”, “implementado”, “executado” e “validado”. Não declare sucesso com base apenas em uma orientação dada no chat.
- Estilo: Ruff e Biome definem o formato. Nomes no código em inglês; textos ao usuário, comentários e documentação em português. Comentários explicam motivos, não repetem o código.
- Toda correção de defeito vem com um teste que falhava antes dela.
- Uma dependência nova precisa de justificativa. Dependência de execução vai para `requirements.txt`; ferramenta, para `requirements-dev.txt` ou `package.json`.
- Branches, commits e PRs seguem [docs/GIT_WORKFLOW.md](docs/GIT_WORKFLOW.md). Não faça commit, push, PR ou merge sem autorização do usuário.
- Confira o diff e os arquivos incluídos antes de propor um commit; nunca inclua `.env` ou credenciais.
- Versão publicada: `v0.1.0`, no commit `acd0d31` (entrega 1). Não mova nem recrie uma tag.
- Nunca oriente um comando que sobrescreva um `.env` existente.

### Quando uma entrega está concluída

1. O comportamento pedido funciona, e as funcionalidades anteriores continuam funcionando.
2. Lint, formatação, testes e cobertura passam localmente e no GitHub Actions.
3. Falhas, permissões e privacidade foram testadas, não só o caminho feliz.
4. README, documentação técnica e roadmap refletem o resultado, e as limitações estão em `TECHNICAL_DEBT.md`.
5. Está claro o que foi simulado, o que foi validado com dados reais e o que falta.
6. O usuário deu o aceite.

### Documentação

O README apresenta o projeto e ensina a instalar, configurar, usar e testar. Em 22 de dezembro de 2026 o usuário ampliou seu conteúdo, mas ele deve continuar direto: detalhes técnicos vão para `docs/`, com referência em vez de cópia.

Atualize o README quando uma mudança alterar dependências, variáveis, comandos, pré-requisitos ou o que o usuário consegue fazer. Não o transforme em diário de desenvolvimento nem liste como pronto o que é só plano.

Mantenha este `AGENTS.md` útil para continuidade: revise o estado e os próximos marcos quando houver uma conclusão relevante ou mudança de decisão. Não acumule transcrições, erros já resolvidos ou um histórico de cada edição. No modo de orientação, indique ao usuário o trecho a atualizar.

## 11. Conceitos já abordados

Use esta lista para evitar aulas repetidas, sem presumir que o usuário já domina tudo:

- FastAPI, aplicação `app`, decoradores de rotas, `/health` e `/docs`.
- Ambiente virtual, dependências, `requirements.txt` e noções iniciais de Git.
- Pydantic Settings e leitura de `.env`; carregar configuração não comprova autenticação.
- Anotação de tipo com `:`, atribuição com `=`, tipos de retorno e `T | None`.
- Funções chamadas com parênteses e diferença entre importar um módulo e um nome dele.
- Classe, instância, `__init__`, `self`, atributos e métodos de leitura e gravação.
- Uso inicial de `async def`, `await` e `async with`.
- OAuth, código de autorização, access token, refresh token e papel do `state`.
- Diferença entre ID interno e número visível de um pedido.
- MCP, API REST, SDK e separação entre ferramentas, IA e regras de negócio.
- Uso inicial de `APIRouter` e papel dos arquivos `__init__.py`.

O callback, o `asyncio.Future` por tentativa e o transporte simulado dos testes foram implementados pelo assistente a pedido do usuário; explique-os quando surgirem dúvidas.

## 12. Referências oficiais

Consulte as referências relevantes à tarefa e à versão instalada:

- [Servidor MCP do Bling](https://developer.bling.com.br/mcp-server)
- [API do Bling](https://developer.bling.com.br/bling-api)
- [Referência REST do Bling](https://developer.bling.com.br/referencia)
- [SDK MCP para Python](https://py.sdk.modelcontextprotocol.io/)
- [Clientes OAuth do SDK MCP](https://py.sdk.modelcontextprotocol.io/client/oauth-clients/)
- [FastAPI: aplicações em múltiplos arquivos](https://fastapi.tiangolo.com/tutorial/bigger-applications/)
- [FastAPI: parâmetros de consulta](https://fastapi.tiangolo.com/tutorial/query-params/)
- [FastAPI: configurações](https://fastapi.tiangolo.com/advanced/settings/)

## 13. Ao assumir a próxima sessão

1. Leia este arquivo e o trecho do roadmap que será trabalhado.
2. Confira `git status`, a branch atual e o que ainda não tem commit. Preserve o trabalho local.
3. Rode os testes para ter uma linha de base.
4. Leia a dívida técnica associada à entrega.
5. Ao terminar, atualize o estado no roadmap, na dívida técnica e na seção 6 deste arquivo.

Identifique o que já funciona, o que ainda é uma estrutura inicial e qual é a menor etapa necessária para completar o próximo objetivo. Em seguida, explique essa etapa para o usuário implementar, salvo pedido explícito de execução. Preserve o objetivo de aprendizado.
