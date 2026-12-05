# Bling AI

Projeto de estudo e portfólio para desenvolver um assistente de IA integrado ao ERP Bling, com foco inicial em consultas de pedidos de venda, situações e totais por período.

## Estado atual

A estrutura inicial da API está funcionando localmente. Esta versão disponibiliza:

- Uma aplicação FastAPI com o título **Bling AI API**.
- A rota **GET /health**, que responde com o status da aplicação.
- A documentação interativa em **/docs**.

A consulta ao Bling já foi validada manualmente no Postman. A integração pelo backend será a próxima entrega.

## Stack

| Tecnologia | Papel no projeto | Situação |
| --- | --- | --- |
| Python 3.12 | Linguagem do backend | Em uso |
| FastAPI | Construção da API e documentação interativa | Em uso |
| HTTPX | Chamadas HTTP à API do Bling | Integração a implementar |
| Pydantic Settings | Leitura e validação das configurações | Uso a implementar |
| PostgreSQL | Persistência de dados da aplicação | Planejado |
| OpenAI API e SDK oficial | Interpretação das perguntas e uso de ferramentas pelo assistente | Planejado |
| Docker | Empacotamento da aplicação | Planejado |
| Azure | Hospedagem da aplicação e dos serviços | Planejado |

## Pré-requisitos

- Python 3.12 instalado. O ambiente inicial utiliza a versão 3.12.3.
- PowerShell para executar os comandos abaixo no Windows.
- O arquivo **requirements.txt** com as dependências do projeto.

## Executar localmente no Windows

Clone ou baixe o repositório e abra o PowerShell na raiz do projeto, na pasta que contém **app** e **requirements.txt**.

### 1. Criar o ambiente virtual

```powershell
py -3.12 -m venv .venv
```

Se o ambiente virtual já existir, siga para a instalação das dependências.

### 2. Instalar as dependências

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Os comandos utilizam diretamente os executáveis do ambiente virtual, dispensando sua ativação no PowerShell.

### 3. Iniciar a API

```powershell
.\.venv\Scripts\fastapi.exe dev app/main.py
```

Após iniciar o servidor, utilize os endereços de teste da próxima seção.

Mantenha o terminal aberto durante o uso. Para encerrar o servidor, pressione **Ctrl+C**.

Esse comando inicia o servidor em modo de desenvolvimento local.

## Testar a aplicação

### Health check

No navegador ou no Postman, envie uma requisição **GET** para:

[http://127.0.0.1:8000/health](http://127.0.0.1:8000/health)

Resultado esperado: **HTTP 200 OK**, com a resposta:

```json
{
  "status": "ok"
}
```

Essa rota confirma que a aplicação está respondendo a requisições HTTP. Nesta versão, ela não verifica serviços externos.

### Documentação interativa

Acesse [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs).

A página deve exibir o título **Bling AI API** e a operação **GET /health**, que também pode ser testada pela própria interface.

## Organização inicial

| Caminho | Responsabilidade |
| --- | --- |
| app/main.py | Criação da aplicação e definição da primeira rota |
| app/__init__.py | Identificação do pacote Python da aplicação |
| requirements.txt | Dependências e versões do ambiente |
| .gitignore | Regras para excluir arquivos locais do versionamento |
| README.md | Apresentação e instruções do projeto |

## Próxima entrega

Implementar a consulta de um pedido do Bling pelo backend, utilizando HTTPX, com configuração do acesso e tratamento dos principais erros da integração.

As entregas seguintes ampliarão as consultas para filtros por período e situação, consolidação de valores e, posteriormente, interação por chat com IA.

## Credenciais e dados

Tokens, senhas e credenciais devem permanecer fora do código versionado. As configurações locais serão mantidas em variáveis de ambiente ou em um arquivo **.env** ignorado pelo Git.

Dados usados em exemplos públicos ou testes automatizados devem ser fictícios, sem registros reais de clientes ou pedidos.

## Referências

- [Tutorial oficial do FastAPI](https://fastapi.tiangolo.com/tutorial/first-steps/)
- [Documentação do HTTPX](https://www.python-httpx.org/)
- [Documentação da API do Bling](https://developer.bling.com.br/)

