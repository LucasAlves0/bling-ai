# Banco de dados

PostgreSQL 18, em um contêiner. A API e o worker rodam na `.venv`, fora do Docker. Nenhuma função atual da página ou do chat depende do banco: ele é a base das próximas entregas.

## Primeira vez

É necessário o Docker Desktop aberto. No PowerShell, na raiz do projeto:

1. Gere uma senha só para este projeto. Ela usa letras, números, `-` e `_`; evite `$`, `#`, aspas e espaços, que o Docker Compose e o Python leem de formas diferentes.

   ```powershell
   .\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(24))"
   ```

2. No seu `.env`, acrescente a linha `POSTGRES_PASSWORD=` com a senha gerada. As demais variáveis de [.env.example](../.env.example) são opcionais.

3. Inicie o banco e crie as tabelas:

   ```powershell
   docker compose up -d --wait
   ```

   ```powershell
   .\.venv\Scripts\python.exe -m alembic upgrade head
   ```

4. Se quiser, crie dados fictícios (2 empresas, 5 unidades e 7 pessoas). Repetir não duplica, e o comando recusa um banco com outras empresas:

   ```powershell
   .\.venv\Scripts\python.exe -m app.database.seed
   ```

5. Inicie a API e abra <http://127.0.0.1:8000/ready>. A resposta esperada é `{"status":"OK"}`.

   ```powershell
   .\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --loop app.runtime:new_event_loop
   ```

## Dia a dia

| Para | Comando |
| --- | --- |
| Iniciar | `docker compose up -d --wait` |
| Parar, mantendo os dados | `docker compose stop` |
| Remover o contêiner, mantendo os dados | `docker compose down` |
| Ver o estado | `docker compose ps` |
| Abrir o SQL | `docker compose exec postgres psql -U bling_ai bling_ai` |

**`docker compose down -v` apaga o volume, ou seja, todos os dados.** Faça um [backup](BACKUP.md) antes.

A senha é gravada na criação do volume. Mudar o `.env` depois não a altera no banco.

## Como a aplicação se conecta

| Escolha | Motivo |
| --- | --- |
| Porta `127.0.0.1:5433` | Só esta máquina alcança o banco, e a 5432 fica livre para outro PostgreSQL |
| Imagem com versão e *digest* fixos | O mesmo conteúdo aqui e no CI |
| SQLAlchemy 2.1 assíncrono com Psycopg 3 | Consultas não bloqueiam as outras requisições; um driver só para API, migrações e fila |
| Pool de até 5 conexões, sem excedente | O servidor tem um limite; quem espera mais de 5 s recebe 503 em vez de travar |
| `pool_pre_ping` | Uma conexão perdida em um reinício do banco é trocada sem erro para o usuário |
| Limites de 30 s por consulta e 60 s por transação ociosa | Um defeito não segura bloqueios para sempre |
| `APP_ENV=production` exige `POSTGRES_SSLMODE=verify-full` | Cifrar sem conferir o servidor não protege contra um intermediário |

`GET /health` continua dizendo só que o processo está vivo. `GET /ready` diz se o banco responde, sem o motivo: ele vai para o log, sem senha nem endereço. Se o banco cair, as rotas que não dependem dele continuam, e `/ready` volta a 200 sozinho.

### Windows e o loop de eventos

O asyncio usa por padrão no Windows o `ProactorEventLoop`, que o Psycopg assíncrono não aceita. Por isso o comando tem `--loop app.runtime:new_event_loop`. A escolha vale só para o processo iniciado; mudar a política global do Python afetaria também bibliotecas que não usam o banco.

| Comando | Banco disponível | Testado em 23/12/2026 |
| --- | --- | --- |
| `uvicorn … --loop app.runtime:new_event_loop`, com ou sem `--reload` | Sim | Windows 11, Python 3.12 |
| `fastapi dev app/main.py` | Sim, porque o recarregamento já usa o loop compatível | Idem |
| `uvicorn …` sem `--loop` | Não: `/ready` responde 503, o log diz o que fazer e o resto funciona | Idem |

O loop compatível não cria subprocessos assíncronos no Windows. A aplicação não usa esse recurso.

## Modelo de dados

```mermaid
erDiagram
    companies ||--o{ units : possui
    companies ||--o{ company_memberships : tem
    users ||--o{ company_memberships : participa
    company_memberships ||--o{ unit_memberships : permite
    units ||--o{ unit_memberships : recebe

    companies {
        uuid id PK
        varchar name
        timestamptz deactivated_at "vazio = ativa"
    }
    units {
        uuid id PK
        uuid company_id FK
        varchar name "único na empresa"
        timestamptz deactivated_at
    }
    users {
        uuid id PK
        varchar email UK "minúsculo"
        varchar name
        timestamptz deactivated_at
    }
    company_memberships {
        uuid company_id PK, FK
        uuid user_id PK, FK
        timestamptz deactivated_at
    }
    unit_memberships {
        uuid unit_id PK, FK
        uuid user_id PK, FK
        uuid company_id FK "nas duas chaves"
        timestamptz deactivated_at
    }
    task_results {
        varchar task PK
        varchar key PK
        jsonb result
        timestamptz completed_at
    }
```

Todas, menos `task_results`, têm também `created_at` e `updated_at`. As tabelas da fila ficam no esquema `fila` e pertencem ao Procrastinate ([WORKER.md](WORKER.md)).

| Decisão | Motivo | Alternativa e custo |
| --- | --- | --- |
| Pessoa separada do vínculo | Quem trabalha em duas empresas tem um só e-mail e, na entrega 4, um só login | Um usuário por empresa duplicaria contas e senhas |
| Dois vínculos, com empresa e com unidade | Um proprietário pode não atuar em loja nenhuma. O perfil da entrega 4 será coluna de `company_memberships` | Só o vínculo com unidade obrigaria a criar uma unidade fictícia |
| `company_id` repetido em `unit_memberships` | Participa de duas chaves estrangeiras compostas, então o **banco** recusa ligar alguém a uma unidade de outra empresa | Conferir só no código falha em scripts e correções manuais |
| UUIDv7 como identificador | Não revela quantos registros existem e, por ser ordenado no tempo, não fragmenta o índice | Um número sequencial é menor, mas permite adivinhar os vizinhos |
| `deactivated_at` em vez de apagar | Preserva o histórico e diz quando a pessoa saiu. `ON DELETE RESTRICT` recusa apagar o que está em uso | Consultas precisam filtrar os ativos |
| E-mail em minúsculas, garantido pelo banco | `Ana@` e `ana@` seriam duas contas da mesma pessoa | A aplicação precisa converter antes de gravar |
| Datas em UTC (`timestamptz`) | Um instante não muda com o fuso. O fuso da empresa entra quando "hoje" for definido | A tela precisa converter |

**Desativar uma empresa não desativa os vínculos.** A entrega 4 deve conferir empresa, vínculo e pessoa ao autorizar.

**Ainda não existe:** senha, sessão, convite, perfil, dados do Bling e histórico. Também não há *row-level security*, que faria o banco filtrar por empresa em cada consulta: ela depende de saber quem está logado (DT-24).

## Migrações

O Alembic altera a estrutura em passos versionados, em `app/database/migrations/versions/`. Iniciar a API nunca altera tabelas.

| Para | Comando |
| --- | --- |
| Aplicar o que falta | `.\.venv\Scripts\python.exe -m alembic upgrade head` |
| Ver a versão do banco | `.\.venv\Scripts\python.exe -m alembic current` |
| Conferir se os modelos têm algo sem migração | `.\.venv\Scripts\python.exe -m alembic check` |
| Desfazer a última | `.\.venv\Scripts\python.exe -m alembic downgrade -1` |

**Criar uma migração:** altere `app/database/models.py`, gere o rascunho e revise-o antes de aplicar. O Alembic não percebe renomeações (gera apagar e criar) nem mudanças nas regras `CHECK`.

```powershell
.\.venv\Scripts\python.exe -m alembic revision --autogenerate --rev-id 0003 -m "assunto"
```

- Uma migração já publicada não é editada. Corrija com outra.
- Cada execução é uma transação: se um passo falha, nada fica pela metade.
- Duas pessoas migrando ao mesmo tempo não conflitam: a segunda espera a primeira.
- Uma alteração que não consegue o bloqueio da tabela em 10 s desiste, em vez de parar a aplicação.
- Uma coluna obrigatória em tabela com dados tem três passos: criar vazia, preencher e só então exigir.
- `downgrade` recusa apagar cadastros ou tarefas pendentes. Com dados reais, o caminho é [restaurar um backup](BACKUP.md#atualização-malsucedida).

## Problemas comuns

| Sintoma | Causa provável |
| --- | --- |
| `preencha POSTGRES_PASSWORD no .env` | A variável está vazia ou ausente |
| `/ready` responde 503 | Banco parado, senha diferente da usada na criação ou falta do `--loop`. O log da API diz se é configuração |
| `port is already allocated` | Outro programa usa a 5433. Defina `POSTGRES_PORT` no `.env` |
| `As tabelas não existem` | Falta `alembic upgrade head` |
