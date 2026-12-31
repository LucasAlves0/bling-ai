<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/design/brand/teseu-escuro.svg">
  <img src="docs/design/brand/teseu-claro.svg" alt="Teseu" width="260">
</picture>

# Teseu

O repositório se chama `bling-ai`; Teseu é o nome do produto.

Assistente de IA para consultar informações do ERP Bling em português. Está sendo construído para uma loja de peças de eletrodomésticos e também serve como projeto de estudo em IA aplicada.

**Estado:** uso local, só para consulta e só com pessoas fictícias. As entregas 1 a 5 do [roadmap](docs/ROADMAP.md) estão aceitas e integradas. As entregas 6 a 12 e a 14 estão implementadas e em revisão, só com o Bling e os modelos de IA simulados: veja-as na [demonstração local](docs/DEMO.md). A entrega 5 foi validada com dados fictícios; ainda faltam testes com leitor de tela real, computador de um vendedor e celular físico.

## O que já faz

- Conecta uma conta do Bling por OAuth, pelo [servidor MCP oficial](https://developer.bling.com.br/mcp-server).
- Lista pedidos de venda por período, com paginação, detalhe e nome da situação.
- Calcula quantidade e valor dos pedidos atendidos em um período.
- Interpreta perguntas em português sobre pedidos e totais, com um modelo da OpenAI. As mesmas consultas podem ser feitas por data, sem a IA.
- Oferece tudo isso em uma página no navegador e em uma API, só para quem entrou.
- Cadastra empresa, unidades e equipe por convites individuais, enviados por e-mail, com perfis.
- Tem login próprio, com segundo fator, recuperação de senha, troca de empresa e saída de todos os aparelhos.
- Conecta uma conta do Bling por empresa, com o acesso cifrado, e mostra a situação da integração.
- Guarda as regras de cálculo em versões e compara períodos.
- Acompanha as vendas do caixa e sugere uma peça que costuma faltar, por regras da equipe e sem IA. **Desligado por padrão:** só foi testado com avisos simulados.
- Mostra produtos e estoque por unidade. **Ainda sem ligação com o Bling:** só com um catálogo simulado.
- Permite ao proprietário e aos administradores cuidar de pessoas, convites e unidades pela página, com registro do que foi feito.

A aplicação nunca cria nem altera registros no Bling.

## Como funciona

O modelo de IA só interpreta a pergunta e propõe datas e limites. A aplicação valida a proposta, consulta o Bling, calcula e escreve a resposta. Os pedidos não são enviados à OpenAI. Detalhes em [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

**Tecnologias:** Python 3.12, FastAPI, Pydantic Settings, PostgreSQL 18, SQLAlchemy, Alembic, Procrastinate, Argon2id (`argon2-cffi`), PyOTP, SDK MCP (`mcp` 2.3.0), SDK da OpenAI (`openai` 3.74.1) e HTML, CSS e JavaScript sem framework.

## Instalar e executar

É necessário ter o Python 3.12. No PowerShell, na raiz do projeto:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --loop app.runtime:new_event_loop
```

Use a porta 8000: é o endereço de retorno registrado na autorização do Bling. Com o servidor em execução:

- [Interface](http://bling-ai.localhost:8000/)
- [Documentação da API](http://bling-ai.localhost:8000/docs)
- [Health check](http://127.0.0.1:8000/health)

O nome `bling-ai.localhost` já aponta para este computador, sem configurar nada no Windows. [Por que esse endereço](docs/AUTHENTICATION.md#o-endereço).

O `--loop` é necessário no Windows: sem ele, a API não alcança o banco, e ninguém entra. Para usar a página, siga também os três próximos passos: banco, equipe e, se quiser o chat, o modelo.

Não exponha a aplicação na rede: ela ainda não tem HTTPS nem limite por endereço.

## Configurar o modelo de IA

Só o chat precisa da chave; as demais consultas funcionam sem ela. O comando abaixo cria o `.env` a partir do modelo e mantém o arquivo se ele já existir:

```powershell
if (Test-Path .env) { "O .env ja existe e foi mantido." } else { Copy-Item .env.example .env }
```

Abra o `.env` no editor e preencha as variáveis. Se o arquivo já existia, acrescente só as que faltarem, sem apagar as outras. Ele não vai para o Git.

- `OPENAI_API_KEY`: chave da API. Cada pergunta é cobrada pela OpenAI.
- `OPENAI_MODEL`: o nome de um modelo do [catálogo](app/assistant/catalog.py), com preço conferido, como `gpt-6-luna`. Fora dele, a pergunta é recusada.

A chave não basta: o proprietário também aprova o modelo, define os [limites de uso](docs/ASSISTANT.md#orçamento) e liga o assistente em Administração > Assistente.

Evite escrever dados de clientes nas perguntas: o texto digitado é enviado à OpenAI.

## Preparar o banco de dados

Necessário para entrar. Exige o Docker Desktop aberto e cinco senhas no `.env`, uma para cada papel do banco. O primeiro comando gera as linhas para você copiar, sem alterar arquivos:

```powershell
.\.venv\Scripts\python.exe -m ops.provision --senhas
```

Depois de salvar o `.env`:

```powershell
docker compose up -d --wait
.\.venv\Scripts\python.exe -m ops.provision
.\.venv\Scripts\python.exe -m alembic upgrade head
```

Repita os dois últimos comandos, nesta ordem, sempre que atualizar o projeto com um banco já criado.

Com a API em execução, <http://127.0.0.1:8000/ready> responde `OK` quando o banco está acessível. O passo a passo está em [docs/DATABASE.md](docs/DATABASE.md), as tarefas em segundo plano em [docs/WORKER.md](docs/WORKER.md), e o backup em [docs/BACKUP.md](docs/BACKUP.md).

## Cadastrar a equipe

Use só pessoas fictícias por enquanto: falta o backup externo cifrado. Os e-mails vão para um simulador deste computador, que só aceita endereços terminados em `.example`.

Proprietários, administradores e gerentes usam um segundo fator: um aplicativo autenticador no celular. O segredo dele é cifrado com uma chave sua. Gere a linha, coloque-a em `ACCESS_FACTOR_KEYS`, no `.env`, guarde uma cópia em outro lugar e reinicie a API:

```powershell
.\.venv\Scripts\python.exe -m ops.factors new-key
```

Com o banco preparado e a API em execução, abra outro PowerShell na raiz do projeto e deixe nele o worker, que envia as mensagens:

```powershell
.\.venv\Scripts\python.exe -m app.jobs worker
```

Em um terceiro PowerShell:

1. Crie a empresa e o convite do primeiro proprietário, que vale 24 horas:

   ```powershell
   .\.venv\Scripts\python.exe -m ops.access create-company "Loja Modelo" --owner dona@demo.example
   ```

2. Abra a caixa do simulador, em <http://127.0.0.1:8025>, e o link da mensagem. Preencha o nome e crie uma senha com pelo menos 15 caracteres. Uma frase funciona bem. Depois, entre na [página](http://bling-ai.localhost:8000/), cadastre o segundo fator e guarde os códigos de emergência.

3. Na página, abra **Administração**. Em **Unidades**, crie uma. Em **Pessoas**, convide alguém, com o perfil e a unidade. Se a senha foi digitada há mais de 10 minutos, a página pede de novo, com o código do aplicativo.

4. A pessoa recebe o link no simulador. Ele vale 72 horas e funciona uma vez. Em **Convites**, dá para acompanhar o envio, reenviar e cancelar, mas nunca ver o link.

Nome, tema, Enviar com Enter e sessões abertas ficam em **Configurações**, no menu da conta, e acompanham a pessoa em qualquer aparelho.

O mesmo cadastro da equipe pode ser feito pelo terminal, com `python -m app.access`. Os comandos, e quem pode convidar quem, estão em [docs/ACCESS.md](docs/ACCESS.md#cadastrar-a-equipe).

## Preparar a conexão com o Bling

O acesso de cada empresa ao Bling fica no banco, cifrado com outra chave sua. Gere a linha, coloque-a em `BLING_TOKEN_KEYS`, no `.env`, guarde uma cópia em outro lugar e reinicie a API:

```powershell
.\.venv\Scripts\python.exe -m ops.bling new-key
```

Não use a mesma chave do segundo fator. Trocar, conferir e o que fazer se ela se perder estão em [docs/BLING.md](docs/BLING.md#a-chave).

## Usar

1. Abra <http://bling-ai.localhost:8000/> e entre como proprietário. São dois acessos diferentes: este, da aplicação, e o do Bling, no próximo passo.
2. Clique em **Conectar ao Bling** e depois em **Abrir o Bling**. Conclua o login e o consentimento em até 5 minutos, na outra aba. Cada empresa conecta a sua conta, e **Cancelar** desiste da tentativa.
3. Pergunte, por exemplo, "Quais pedidos foram registrados entre 1 e 7 de dezembro de 2026?". Informe as datas com o ano.
4. Use **Próxima página**, **Ver detalhe** e **Calcular total do período**.
5. Em **Vendas**, a mesma consulta é feita pelas datas, sem passar pela IA e sem custo.
6. Para sair, abra o menu com o seu nome, na lateral. A sessão também termina depois de 30 minutos sem uso, ou 60 para vendedores, e no máximo em 12 horas.

**A aplicação pede só leitura ao Bling.** Isso ainda não foi provado com o Bling real: se ele não oferecer, a conexão falha com um aviso, e a saída está em [docs/BLING.md](docs/BLING.md#só-leitura). Prefira uma conta com permissões restritas. Reiniciar o servidor não exige conectar de novo. Para encerrar o acesso, veja [como desconectar](docs/BLING.md#desconectar).

**O total** soma o campo `total` dos pedidos na situação **Atendido**, pela data do pedido, com todas as lojas juntas. Não é valor faturado nem recebido. Se uma página falhar no meio do cálculo, o resultado aparece como incompleto.

### Validar com dados reais

1. Liste um período curto na página e compare alguns pedidos, com suas situações, com o Bling.
2. Clique em **Calcular total do período** e depois pergunte "Qual o total de vendas entre …?" para as mesmas datas. Os dois resultados devem ser iguais.
3. No Bling, filtre os pedidos do mesmo período pela situação Atendido e compare quantidade e valor.

## Usar pela API

Entre pela página e abra <http://bling-ai.localhost:8000/docs> no mesmo navegador. Execute `GET /sessao`, copie o valor de `contexto` e cole em **Authorize**: ele diz em que empresa você está, e sem ele as rotas respondem 409. Copie de novo depois de trocar de empresa. O **Try it out** de cada rota usa a sua sessão. A ordem é a mesma da página: `POST /auth/bling/connect`, `GET /auth/bling/status` até `succeeded`, e as consultas.

Para continuar uma listagem, repita a chamada com `pagina` igual a `proxima_pagina`. O detalhe usa o `id` da listagem, não o `numero` do pedido. As respostas 401 e 403 dizem o que falta na sua sessão; 409 pede para conectar de novo ao Bling.

Não há acesso por token para programas. Um script precisaria do cookie da sua sessão, que vale como a senha: não o copie para arquivos nem comandos. Sem ele, o PowerShell só recebe a recusa:

```powershell
curl.exe -s "http://bling-ai.localhost:8000/pedidos/vendas?data_inicial=2026-12-01&data_final=2026-12-07"
```

## Testes e qualidade

Os testes usam dados fictícios e não acessam a rede. Os de integração usam um PostgreSQL descartável, separado do seu, e têm [instruções próprias](docs/TESTING.md#integração-com-o-postgresql). Os da interface precisam do Node.js 24.15 ou mais recente.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m ruff format --check .
.\.venv\Scripts\python.exe -m coverage run -m unittest discover -s tests
.\.venv\Scripts\python.exe -m coverage report --omit="app/access/__main__.py,app/access/accounts.py,app/access/audit.py,app/access/computers.py,app/access/context.py,app/access/email_proof.py,app/access/factors.py,app/access/invitations.py,app/access/links.py,app/access/origins.py,app/access/own_account.py,app/access/recovery.py,app/access/sessions.py,app/access/team.py,app/access/trail.py,app/access/units.py,app/assistant/context.py,app/assistant/conversations.py,app/assistant/ledger.py,app/assistant/memory.py,app/assistant/retention.py,app/assistant/settings.py,app/assistant/streaming.py,app/assistant/temporary.py,app/assistant/usage.py,app/attachments/cleaning.py,app/attachments/processing.py,app/attachments/store.py,app/attachments/windows_job.py,app/business_rules/versions.py,app/database/*,app/insights/alerts.py,app/insights/controls.py,app/insights/health.py,app/insights/overview.py,app/insights/spending.py,app/integrations/destination.py,app/integrations/storage.py,app/jobs/*,app/offers/evaluation.py,app/offers/inbox.py,app/offers/metrics.py,app/offers/rules.py,app/offers/settings.py,app/pos/intake.py,app/pos/operations.py,app/pos/projection.py,app/pos/worker.py,app/routers/alerts.py,app/routers/assistant.py,app/routers/attachments.py,app/routers/conversations.py,app/routers/invitations.py,app/routers/links.py,app/routers/memory.py,app/routers/offer_rules.py,app/routers/operations.py,app/routers/own_account.py,app/routers/panel.py,app/routers/passwords.py,app/routers/sessions.py,app/routers/team.py,ops/*"
npm ci --ignore-scripts
npm run lint
npm run test:coverage
```

Em cada pull request e em cada push na `main`, o [GitHub Actions](.github/workflows/tests.yml) executa essas verificações e procura vulnerabilidades conhecidas nas dependências, sem usar credenciais. Mais em [docs/TESTING.md](docs/TESTING.md).

## Experimento: avisos no Frente de Caixa

Um programa separado, desligado por padrão, verifica se é possível avisar o vendedor durante a venda. Resultado até agora: **viável com restrições, com validação parcial no Bling real**. Não está pronto para uso. Veja [os resultados](docs/experiments/POS_MONITORING_RESULTS.md) e [como experimentar sem credenciais](docs/experiments/POS_MONITORING.md).

## Limitações

- Só proprietários e administradores consultam pedidos. Gerentes e vendedores dependem de um filtro de loja que o Bling não oferece por este caminho.
- Uma conta do Bling por empresa.
- Quem perder o celular e todos os códigos de emergência não tem como recuperar a conta.
- Cada pergunta é independente; "hoje" e "esta semana" ainda não funcionam.
- Produtos, estoque, vendas do caixa e sugestões ainda não foram validados com o Bling real. O [roteiro](docs/REAL_VALIDATION.md) está pronto e não foi executado.
- O total percorre todas as páginas, então períodos longos demoram.

A lista completa está em [docs/TECHNICAL_DEBT.md](docs/TECHNICAL_DEBT.md).

## Documentação

- [Visão do produto](docs/PRODUCT.md) e [regras de negócio](docs/BUSINESS_RULES.md)
- [Colaboração](docs/COLLABORATION.md), [gestão de tarefas](docs/TASK_MANAGEMENT.md) e [instruções dos agentes](AGENTS.md)
- [Ambiente de desenvolvimento](docs/DEVELOPMENT.md) e [proteções de implementação](docs/IMPLEMENTATION_GUARDS.md)
- [Base técnica: compatibilidade, equivalências e contribuições](docs/KNOWLEDGE_BASE.md)
- [Pesquisa na internet pelo assistente](docs/WEB_SEARCH.md)

- [Roadmap](docs/ROADMAP.md): as 17 entregas e o progresso
- [Arquitetura](docs/ARCHITECTURE.md)
- [Conexão com o Bling](docs/BLING.md) e [módulos do Bling](docs/BLING_MODULES.md): o que está ligado, o que falta e a ordem
- [Vínculos com o Bling e computadores](docs/LINKS.md)
- [Situação das integrações, falhas e ritmo](docs/INTEGRATIONS.md)
- [Acesso, convites, perfis, isolamento e auditoria](docs/ACCESS.md)
- [Gestão da equipe, das próprias sessões e do próprio e-mail](docs/TEAM.md)
- [Entrada, saída e proteção das rotas](docs/AUTHENTICATION.md)
- [Sessões, cookie e classificação das rotas](docs/SESSIONS.md)
- [Regras de cálculo](docs/RULES.md), [pedidos e totais](docs/SALES.md) e [produtos e estoque](docs/PRODUCTS.md)
- [Avisos do caixa](docs/POS_EVENTS.md), [Central de Operações](docs/OPERATIONS.md) e [sugestões de venda](docs/OFFERS.md), escritas à mão ou [aprendidas com as vendas](docs/LEARNING.md)
- [Demonstração local](docs/DEMO.md) e [roteiro da validação na loja](docs/REAL_VALIDATION.md)
- [Banco de dados](docs/DATABASE.md), [tarefas em segundo plano](docs/WORKER.md) e [backup](docs/BACKUP.md)
- [Homologação local e ensaio de recuperação](docs/HOMOLOGATION.md) e [o que decidir para hospedar](docs/HOSTING.md)
- [Testes](docs/TESTING.md)
- [Fluxo de Git](docs/GIT_WORKFLOW.md)
- [Perfil, preferências e apelido da sessão](docs/PROFILE.md)
- [Interface](docs/INTERFACE.md) e [sistema visual](docs/design/README.md)
- [Dívida técnica](docs/TECHNICAL_DEBT.md) e [o que tem prova e o que falta para homologar](docs/READINESS.md)
- [Auditoria da entrega 1](docs/PROJECT_AUDIT.md)
