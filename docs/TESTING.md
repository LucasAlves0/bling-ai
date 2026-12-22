# Testes

Os testes rodam sem credenciais, sem rede e sem custo. O Bling e a OpenAI são simulados na camada HTTP, então o código dos SDKs é o real.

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
.\.venv\Scripts\python.exe -m coverage report

# Interface
npm run lint
npm run test:coverage
```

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
.\.venv-audit\Scripts\pip-audit.exe -r requirements-dev.txt --no-deps --disable-pip
npm audit
```

## O que cada arquivo cobre

| Arquivo | Escopo |
| --- | --- |
| `test_app.py` | Lista de rotas públicas, somente leitura, Host e origem, log de acesso, barreira de rede |
| `test_bling_auth.py` | Callback, `state`, `iss`, concorrência, cancelamento e tempo esgotado |
| `test_mcp_flow.py` | OAuth e sessão MCP de ponta a ponta contra o Bling simulado; logs sem segredos |
| `test_sales_orders.py` | Listagem, detalhe, situações, privacidade, renovação e revogação do acesso |
| `test_bling_failures.py` | Erros HTTP 4xx e 5xx, reconexão, consultas simultâneas, dados malformados |
| `test_sales_totals.py` | Critérios do total, `Decimal`, todas as páginas e resultado incompleto |
| `test_chat.py` | O que o modelo recebe, validação do que ele propõe e falhas do provedor |
| `test_web.py` | Arquivos servidos, cabeçalhos e ausência de credenciais no navegador |
| `ui/session.test.mjs` | Estado da interface e chamadas à API |
| `ui/app.test.mjs` | Página real em um DOM simulado (jsdom): telas, carregamento, erros e HTML hostil |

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
- Use só dados fictícios. Nunca copie uma resposta real do Bling para um teste.
- Cada teste recria o estado global da conexão no `asyncSetUp`. A suíte deve passar em qualquer ordem.
- Não há teste automático contra o Bling ou a OpenAI reais. Se um dia houver, deve ficar fora de `tests/`, exigir uma variável de ambiente explícita e nunca rodar no CI. Até lá, a validação real é manual, feita por quem tem acesso à conta.

## Criar um teste

1. Escolha a classe base: `SalesOrdersTestCase` para o Bling, `ChatTestCase` para o chat e `TotalTestCase` para totais. Todas simulam os serviços externos.
2. Descreva um comportamento no nome, não uma função.
3. Em falhas, confira também o que não pode aparecer na resposta e no log.
4. Ao corrigir um defeito, escreva antes o teste que falha.

A suíte usa `unittest`: ele já atende aos testes assíncronos, aos subtestes e ao CI. O `pytest` traria sintaxe mais curta e fixtures, mas nenhum caso atual está bloqueado sem ele. Vale reavaliar na entrega 3, quando o banco pedir fixtures por escopo.

## Cobertura

| | Antes da entrega 1 | Depois |
| --- | --- | --- |
| API, linhas e ramos | 97% | 99% |
| Interface, `session.js` (linhas) | 94% | 99% |
| Interface, `app.js` (linhas) | sem teste | 100% |

A cobertura inicial já era alta e mesmo assim havia quatro defeitos: a porcentagem mostra o que foi executado, não o que foi conferido. Por isso o CI usa **pisos**, e não metas: 95% na API e 90% das linhas na interface. Suba um piso quando a cobertura real ficar estável acima dele; não o reduza para fazer um PR passar.

Sem cobertura automática: login real no Bling, contrato real das ferramentas MCP, escolhas do modelo real e aparência da página.
