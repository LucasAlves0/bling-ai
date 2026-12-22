# Bling AI

Backend em desenvolvimento para um assistente de IA voltado à consulta de pedidos de venda, situações e totais por período no Bling.

## Tecnologias

- Python 3.12
- FastAPI
- SDK MCP para Python (`mcp` 2.3.0)
- SDK da OpenAI (`openai` 3.74.1)
- HTTPX
- Pydantic Settings

## Execução local

É necessário ter o Python 3.12 instalado.

Clone o repositório e abra o PowerShell na raiz do projeto. Execute:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\fastapi.exe dev app/main.py
```

Com o servidor em execução:

- [Documentação da API](http://127.0.0.1:8000/docs)
- [Health check](http://127.0.0.1:8000/health): retorna `{"status":"OK"}`.

## Conectar ao Bling

A aplicação é cliente do [servidor MCP oficial do Bling](https://developer.bling.com.br/mcp-server). Não é preciso cadastrar um aplicativo: basta uma conta Bling com acesso autorizado.

**O consentimento pede leitura e escrita** (`bling:read bling:write`). Prefira uma conta de teste ou com permissões restritas.

1. Pare qualquer outro servidor na porta 8000 e inicie a API sem log de acesso, para não registrar a query string do callback:

   ```powershell
   .\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-access-log
   ```

2. Em outro terminal, inicie a conexão. O navegador abre no Bling; conclua o login e o consentimento em até 5 minutos.

   ```powershell
   Invoke-RestMethod -Method Post http://127.0.0.1:8000/auth/bling/connect
   ```

3. Quando a página informar que a aba pode ser fechada, consulte o resultado:

   ```powershell
   Invoke-RestMethod http://127.0.0.1:8000/auth/bling/status | ConvertTo-Json
   ```

   O esperado é `"status": "succeeded"` com os nomes das ferramentas em `tools`. Se vier `"running"`, repita a consulta; se vier `"failed"`, veja `stage` e `message` em `error`.

Os tokens e o registro do cliente ficam só em memória. Ao encerrar o servidor, é preciso conectar de novo.

## Consultar pedidos de venda

Com a conexão ativa, `GET /pedidos/vendas` devolve uma página de pedidos do período:

```powershell
Invoke-RestMethod "http://127.0.0.1:8000/pedidos/vendas?data_inicial=2026-12-01&data_final=2026-12-07&limite=5" | ConvertTo-Json -Depth 5
```

As datas são obrigatórias, em `YYYY-MM-DD`. `limite` vai de 1 a 100 (padrão 100). Para continuar, repita a chamada com `pagina` igual ao valor de `proxima_pagina`; `null` indica que não há próxima.

Para ver um pedido, com itens e valores, use o `id` devolvido pela listagem, e não o `numero`:

```powershell
$lista = Invoke-RestMethod "http://127.0.0.1:8000/pedidos/vendas?data_inicial=2026-12-01&data_final=2026-12-07&limite=5"
Invoke-RestMethod "http://127.0.0.1:8000/pedidos/vendas/$($lista.pedidos[0].id)" | ConvertTo-Json -Depth 5
```

Para saber o nome de cada situação da conta, compare o `id` de `situacao` com o catálogo:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/pedidos/vendas/situacoes | ConvertTo-Json -Depth 5
```

Dados de contato do cliente não são devolvidos.

Se a resposta for 409 pedindo autorização, refaça a conexão. A consulta nunca abre o navegador.

## Perguntar pelo chat

`POST /chat` interpreta uma pergunta em português e lista os pedidos do período. Crie as variáveis no `.env`, como em `.env.example`; a chamada ao modelo é cobrada pela OpenAI:

- `OPENAI_API_KEY`: chave da API.
- `OPENAI_MODEL`: identificador de um modelo com suporte a ferramentas, disponível para a chave.

No Windows PowerShell 5.1, envie e leia a mensagem em UTF-8, com a conexão ao Bling ativa:

```powershell
$corpo = @{ mensagem = "Quais pedidos foram registrados entre 1 e 7 de dezembro de 2026? Mostre 5 por página." } | ConvertTo-Json
$r = Invoke-WebRequest -UseBasicParsing -Method Post http://127.0.0.1:8000/chat -ContentType "application/json" -Body ([Text.Encoding]::UTF8.GetBytes($corpo))
$chat = [Text.Encoding]::UTF8.GetString($r.RawContentStream.ToArray()) | ConvertFrom-Json
$chat.resposta
$chat.consulta | ConvertTo-Json -Depth 5
```

`consulta` tem o mesmo formato de `GET /pedidos/vendas`. Informe as datas com o ano: cada pergunta é independente, e períodos como "esta semana" ainda não são aceitos.

A OpenAI recebe só a mensagem digitada e o esquema da ferramenta, nunca os pedidos. Evite escrever dados de clientes na pergunta.

## Acentos no PowerShell

A API responde em UTF-8. O Windows PowerShell 5.1 lê o JSON com outra codificação e mostra, por exemplo, `Em digitaÃ§Ã£o`. Para conferir o texto correto, decodifique os bytes da resposta:

```powershell
$r = Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8000/pedidos/vendas/situacoes
([Text.Encoding]::UTF8.GetString($r.RawContentStream.ToArray()) | ConvertFrom-Json).situacoes
```

## Testes

Os testes usam dados fictícios e não acessam a rede:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```
