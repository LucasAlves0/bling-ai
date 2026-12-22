# Bling AI

Backend em desenvolvimento para um assistente de IA voltado à consulta de pedidos de venda, situações e totais por período no Bling.

## Tecnologias

- Python 3.12
- FastAPI
- SDK MCP para Python (`mcp` 2.3.0)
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

## Testes

Os testes usam dados fictícios e não acessam a rede:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```
