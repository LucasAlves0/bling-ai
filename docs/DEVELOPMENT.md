# Ambiente de desenvolvimento e aprendizado

Contexto de referência de 24/12/2026. Confira as dependências, a branch e os arquivos atuais antes de executar.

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

O papel de cada arquivo de `app/` está em [docs/ARCHITECTURE.md](ARCHITECTURE.md#componentes). Fora dele:

| Caminho | Responsabilidade |
| --- | --- |
| `tests/` | Testes locais com dados fictícios, sem rede; os da interface ficam em `tests/ui/` |
| `tests/integration/` | Testes com PostgreSQL real, em um banco descartável |
| `compose.yaml` | PostgreSQL e simulador de e-mail locais |
| `Dockerfile`, `compose.homologation.yaml` | A imagem da aplicação e a [homologação local](HOMOLOGATION.md), só com dados fictícios |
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

Use somente quando forem relevantes à etapa e oriente o usuário a executá-los ou, quando houver autorização explícita, execute apenas os pertinentes em ambiente seguro:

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

# Primeiro proprietário e convites (docs/ACCESS.md)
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

As demais verificações estão em [docs/TESTING.md](TESTING.md). Não é necessário ativar o ambiente virtual para executar esses comandos. Não sugira alterar a política de execução do PowerShell apenas para usar a `.venv`.

Endereços locais já utilizados:

- Interface e API: `http://bling-ai.localhost:8000`. O PowerShell não resolve esse nome; o `curl.exe`, sim
- Documentação interativa: `http://bling-ai.localhost:8000/docs`, desligada em produção
- Em `http://127.0.0.1:8000` só funcionam `/health`, `/ready` e o callback do Bling. As páginas levam ao endereço novo, e o resto responde 421

## Histórico de validações iniciais

Os itens abaixo registram o que foi confirmado na conversa de origem. Revalide apenas o necessário para a tarefa atual, considerando que o código pode ter evoluído.

### Confirmado pelo usuário

- Ambiente virtual e dependências iniciais preparados.
- FastAPI com aplicação chamada `app` e título orientado como `Bling AI API`.
- `GET /health` funcionando, com retorno `{"status":"OK"}`.
- Acesso à documentação em `/docs` funcionando.
- Repositório Git iniciado na branch `main` e primeiro commit enviado ao GitHub. O repositório é [LucasAlves0/bling-ai](https://github.com/LucasAlves0/bling-ai).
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
- Naquele momento, os tokens e o registro do cliente ficavam em memória. A autorização cifrada no banco (6.2) só foi testada com o Bling simulado.
- O consentimento inclui escrita (`bling:read bling:write`), porque o SDK adota o escopo exigido pelo servidor. A restrição a consultas é responsabilidade da aplicação.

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
