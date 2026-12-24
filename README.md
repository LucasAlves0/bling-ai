# Bling AI

Assistente de IA para consultar informações do ERP Bling em português. Está sendo construído para uma loja de peças de eletrodomésticos e também serve como projeto de estudo em IA aplicada.

**Estado:** uso local, por uma pessoa, só para consulta. Já é possível cadastrar a equipe por convites, mas ainda não há login na página nem hospedagem. As entregas 1 a 3 do [roadmap](docs/ROADMAP.md) estão concluídas. A 4 está em andamento: os convites (4.1) estão prontos, e o login (4.2) está em construção.

## O que já faz

- Conecta uma conta do Bling por OAuth, pelo [servidor MCP oficial](https://developer.bling.com.br/mcp-server).
- Lista pedidos de venda por período, com paginação, detalhe e nome da situação.
- Calcula quantidade e valor dos pedidos atendidos em um período.
- Interpreta perguntas em português sobre pedidos e totais, com um modelo da OpenAI.
- Oferece tudo isso em uma página no navegador e em uma API.
- Cadastra empresa, unidades e equipe por convites individuais, com perfis. O cadastro ainda não dá acesso a nada: o login é a próxima etapa.

A aplicação nunca cria nem altera registros no Bling.

## Como funciona

O modelo de IA só interpreta a pergunta e propõe datas e limites. A aplicação valida a proposta, consulta o Bling, calcula e escreve a resposta. Os pedidos não são enviados à OpenAI. Detalhes em [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

**Tecnologias:** Python 3.12, FastAPI, Pydantic Settings, PostgreSQL 18, SQLAlchemy, Alembic, Procrastinate, Argon2id (`argon2-cffi`), SDK MCP (`mcp` 2.3.0), SDK da OpenAI (`openai` 3.74.1) e HTML, CSS e JavaScript sem framework.

## Instalar e executar

É necessário ter o Python 3.12. No PowerShell, na raiz do projeto:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --loop app.runtime:new_event_loop
```

Use a porta 8000: é o endereço de retorno registrado na autorização do Bling. Com o servidor em execução:

- [Interface](http://127.0.0.1:8000/)
- [Documentação da API](http://127.0.0.1:8000/docs)
- [Health check](http://127.0.0.1:8000/health)

O `--loop` só é necessário para usar o banco no Windows; sem ele, o resto funciona igual.

Não exponha a aplicação na rede: pedidos e chat ainda não exigem login.

## Configurar o modelo de IA

Só o chat precisa disto; as demais consultas funcionam sem chave. O comando abaixo cria o `.env` a partir do modelo e mantém o arquivo se ele já existir:

```powershell
if (Test-Path .env) { "O .env ja existe e foi mantido." } else { Copy-Item .env.example .env }
```

Abra o `.env` no editor e preencha as variáveis. Se o arquivo já existia, acrescente só as que faltarem, sem apagar as outras. Ele não vai para o Git.

- `OPENAI_API_KEY`: chave da API. Cada pergunta é cobrada pela OpenAI.
- `OPENAI_MODEL`: modelo com suporte a ferramentas, disponível para a chave.

Evite escrever dados de clientes nas perguntas: o texto digitado é enviado à OpenAI.

## Preparar o banco de dados

Necessário só para cadastrar a equipe: pedidos, totais e chat funcionam sem ele. Exige o Docker Desktop aberto e cinco senhas no `.env`, uma para cada papel do banco. O primeiro comando gera as linhas para você copiar, sem alterar arquivos:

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

Use só pessoas fictícias por enquanto: faltam login, recuperação de senha e backup cifrado. Com o banco preparado e a API em execução, abra outro PowerShell na raiz do projeto.

1. Crie a empresa e o link do primeiro proprietário, que vale 24 horas:

   ```powershell
   .\.venv\Scripts\python.exe -m ops.access create-company "Loja Modelo" --owner dona@demo.example
   ```

2. Abra o link no navegador, preencha o nome e crie uma senha com pelo menos 15 caracteres. Uma frase funciona bem.

3. Como proprietário, crie uma unidade e convide alguém. Os comandos pedem a senha sem mostrá-la:

   ```powershell
   .\.venv\Scripts\python.exe -m app.access --login dona@demo.example create-unit "Centro"
   ```

   ```powershell
   .\.venv\Scripts\python.exe -m app.access --login dona@demo.example invite gerente@demo.example --role gerente --unit "Centro"
   ```

4. Entregue o link à pessoa. Ele vale 72 horas, funciona uma vez e não é mostrado de novo.

Os perfis são `proprietario`, `administrador`, `gerente` e `vendedor`. Para listar, cancelar ou trocar convites, use `pending`, `cancel E-MAIL` e `reissue E-MAIL` no lugar de `invite`. Quem pode convidar quem e todos os comandos estão em [docs/ACCESS.md](docs/ACCESS.md#cadastrar-a-equipe).

## Usar

1. Abra <http://127.0.0.1:8000/> e clique em **Conectar ao Bling**. Conclua o login e o consentimento em até 5 minutos.
2. Pergunte, por exemplo, "Quais pedidos foram registrados entre 1 e 7 de dezembro de 2026?". Informe as datas com o ano.
3. Use **Próxima página**, **Ver detalhe** e **Calcular total do período**.

**O consentimento do Bling pede leitura e escrita**, embora a aplicação só consulte. Prefira uma conta com permissões restritas. A autorização fica em memória: reiniciar o servidor exige conectar de novo.

**O total** soma o campo `total` dos pedidos na situação **Atendido**, pela data do pedido, com todas as lojas juntas. Não é valor faturado nem recebido. Se uma página falhar no meio do cálculo, o resultado aparece como incompleto.

### Validar com dados reais

1. Liste um período curto na página e compare alguns pedidos, com suas situações, com o Bling.
2. Clique em **Calcular total do período** e depois pergunte "Qual o total de vendas entre …?" para as mesmas datas. Os dois resultados devem ser iguais.
3. No Bling, filtre os pedidos do mesmo período pela situação Atendido e compare quantidade e valor.

## Usar pela API

```powershell
$api = "http://127.0.0.1:8000"
Invoke-RestMethod -Method Post "$api/auth/bling/connect"    # abre o navegador
Invoke-RestMethod "$api/auth/bling/status"                  # espere "succeeded"
$periodo = "data_inicial=2026-12-01&data_final=2026-12-07"
$lista = Invoke-RestMethod "$api/pedidos/vendas?$periodo&limite=5"
$lista | ConvertTo-Json -Depth 5
Invoke-RestMethod "$api/pedidos/vendas/$($lista.pedidos[0].id)" | ConvertTo-Json -Depth 5
Invoke-RestMethod "$api/pedidos/vendas/situacoes" | ConvertTo-Json -Depth 5
Invoke-RestMethod "$api/pedidos/vendas/total?$periodo"
```

Para continuar uma listagem, repita a chamada com `pagina` igual a `proxima_pagina`. O detalhe usa o `id` da listagem, não o `numero` do pedido. Uma resposta 409 pede para conectar de novo.

O Windows PowerShell 5.1 lê o JSON com a codificação errada e mostra acentos trocados. Para perguntar pelo chat, envie e leia em UTF-8:

```powershell
$corpo = @{ mensagem = "Qual o total de vendas entre 1 e 7 de dezembro de 2026?" } | ConvertTo-Json
$r = Invoke-WebRequest -UseBasicParsing -Method Post "http://127.0.0.1:8000/chat" -ContentType "application/json" -Body ([Text.Encoding]::UTF8.GetBytes($corpo))
[Text.Encoding]::UTF8.GetString($r.RawContentStream.ToArray()) | ConvertFrom-Json | ConvertTo-Json -Depth 5
```

## Testes e qualidade

Os testes usam dados fictícios e não acessam a rede. Os de integração usam um PostgreSQL descartável, separado do seu, e têm [instruções próprias](docs/TESTING.md#integração-com-o-postgresql). Os da interface precisam do Node.js 24.15 ou mais recente.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m ruff format --check .
.\.venv\Scripts\python.exe -m coverage run -m unittest discover -s tests
.\.venv\Scripts\python.exe -m coverage report --omit="app/access/__main__.py,app/access/accounts.py,app/access/audit.py,app/access/context.py,app/access/invitations.py,app/access/units.py,app/routers/invitations.py,app/database/*,app/jobs/*,ops/*"
npm ci --ignore-scripts
npm run lint
npm run test:coverage
```

Em cada pull request e em cada push na `main`, o [GitHub Actions](.github/workflows/tests.yml) executa essas verificações e procura vulnerabilidades conhecidas nas dependências, sem usar credenciais. Mais em [docs/TESTING.md](docs/TESTING.md).

## Experimento: avisos no Frente de Caixa

Um programa separado, desligado por padrão, verifica se é possível avisar o vendedor durante a venda. Resultado até agora: **viável com restrições, com validação parcial no Bling real**. Não está pronto para uso. Veja [os resultados](docs/experiments/POS_MONITORING_RESULTS.md) e [como experimentar sem credenciais](docs/experiments/POS_MONITORING.md).

## Limitações

- Uma conta do Bling por vez, sem login na aplicação. As pessoas cadastradas ainda não conseguem entrar.
- Convites são emitidos só pelo terminal, e quem esquecer a senha não tem como recuperá-la.
- Cada pergunta é independente; "hoje" e "esta semana" ainda não funcionam.
- Pedidos são filtrados só por data. Não há consulta de produtos nem de estoque.
- O total percorre todas as páginas, então períodos longos demoram.

A lista completa está em [docs/TECHNICAL_DEBT.md](docs/TECHNICAL_DEBT.md).

## Documentação

- [Roadmap](docs/ROADMAP.md): as 17 entregas e o progresso
- [Arquitetura](docs/ARCHITECTURE.md)
- [Acesso, convites, perfis, isolamento e auditoria](docs/ACCESS.md)
- [Sessões, cookie e classificação das rotas](docs/SESSIONS.md)
- [Banco de dados](docs/DATABASE.md), [tarefas em segundo plano](docs/WORKER.md) e [backup](docs/BACKUP.md)
- [Testes](docs/TESTING.md)
- [Fluxo de Git](docs/GIT_WORKFLOW.md)
- [Dívida técnica](docs/TECHNICAL_DEBT.md)
- [Auditoria da entrega 1](docs/PROJECT_AUDIT.md)
