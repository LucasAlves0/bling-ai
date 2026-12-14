# Bling AI

Backend em desenvolvimento para um assistente de IA voltado à consulta de pedidos de venda, situações e totais por período no Bling.

## Tecnologias

- Python 3.12
- FastAPI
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
- [Health check](http://127.0.0.1:8000/health): retorna `{"status":"ok"}`.
