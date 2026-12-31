# Banco de dados

PostgreSQL 18, em um contêiner. A API e o worker rodam na `.venv`, fora do Docker. Pedidos, totais e chat não dependem dele; o cadastro de pessoas, sim.

## Primeira vez

É necessário o Docker Desktop aberto. No PowerShell, na raiz do projeto:

1. Gere as cinco senhas, uma para cada [papel](#papéis-e-permissões). O comando só mostra as linhas; não abre nem altera arquivos:

   ```powershell
   .\.venv\Scripts\python.exe -m ops.provision --senhas
   ```

2. Copie para o seu `.env` as linhas que ainda não existem nele. Se já houver `POSTGRES_PASSWORD`, mantenha a que está lá. As demais variáveis de [.env.example](../.env.example) são opcionais.

3. Inicie o banco, crie os papéis e depois as tabelas:

   ```powershell
   docker compose up -d --wait
   ```

   ```powershell
   .\.venv\Scripts\python.exe -m ops.provision
   ```

   ```powershell
   .\.venv\Scripts\python.exe -m alembic upgrade head
   ```

4. Se quiser, crie dados fictícios (2 empresas, 5 unidades e 8 pessoas, com todos os perfis). Repetir não duplica. O comando recusa um banco com outras empresas ou pessoas, um servidor que não seja local e produção:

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
| Abrir o SQL, como administrador | `docker compose exec postgres psql -U bling_ai bling_ai` |

**`docker compose down -v` apaga o volume, ou seja, todos os dados.** Faça um [backup](BACKUP.md) antes.

**Senhas:** a do administrador, `POSTGRES_PASSWORD`, é gravada na criação do volume, e mudar o `.env` depois não a altera no banco. Para trocar as outras quatro, mude o `.env` e repita `ops.provision`.

**`ops.provision` só altera o banco deste projeto.** Antes de qualquer mudança, ele compara o contêiner do projeto com o servidor de `POSTGRES_PORT` e recusa um banco com tabelas de outra aplicação. Se o seu projeto do Compose tiver outro nome, informe-o com `--project`.

**Banco criado em uma versão anterior:** acrescente as senhas que faltarem, execute `ops.provision` e depois `alembic upgrade head`, nesta ordem. Os dados continuam. Quem já tinha vínculo recebe o menor perfil, vendedor: a migração não promove ninguém.

## Papéis e permissões

Cada processo entra no banco com um papel que só faz o necessário. Assim, um defeito na API não alcança a estrutura, a fila nem outros bancos.

| Papel | Quem usa | Variável da senha | Pode |
| --- | --- | --- | --- |
| `bling_ai` (`POSTGRES_USER`) | `ops.provision`, `ops.backup restore` e `discard` | `POSTGRES_PASSWORD` | Tudo: é o administrador do servidor |
| `bling_ai_migracao` | Alembic, dados fictícios e `ops.access` | `POSTGRES_MIGRATION_PASSWORD` | É dono das tabelas e muda a estrutura deste banco. Não é filtrado por empresa |
| `bling_ai_api` | API e `app.jobs demo` | `POSTGRES_API_PASSWORD` | Cadastros da empresa atual, convites, funções [do aceite](ACCESS.md#como-um-vínculo-nasce), [das sessões](SESSIONS.md#funções-e-permissões) e [da conexão com o Bling](BLING.md#onde-o-acesso-fica) e criação de tarefas |
| `bling_ai_worker` | `app.jobs worker`, `status` e `retry` | `POSTGRES_WORKER_PASSWORD` | Execução das tarefas, duas funções para os [e-mails](WORKER.md#e-mails), uma mensagem por vez, a que [escolhe um computador](LINKS.md#para-onde-vai-um-aviso) e as dos [avisos do caixa](POS_EVENTS.md) |
| `bling_ai_backup` | `ops.backup create` | `POSTGRES_BACKUP_PASSWORD` | Ler todas as empresas, sem gravar |

Uma senha ausente nunca é substituída pela de outro papel, e senhas iguais são recusadas.

| Tabela | API | Worker | Backup | Migração |
| --- | --- | --- | --- | --- |
| `companies`, `users` | ler | — | ler | dona |
| `units`, `unit_memberships` | ler, inserir, alterar sem trocar as chaves | — | ler | dona |
| `company_memberships` | ler, alterar sem trocar as chaves; **não insere** | — | ler | dona |
| `invitations` | ler, menos as tentativas e quem aceitou; inserir; encerrar | — | ler | dona |
| `invitation_units` | ler, inserir | — | ler | dona |
| `user_credentials`, `password_attempts`, `totp_factors`, `recovery_codes`, `origin_attempts` | — | — | ler | dona |
| `sessions`, `account_events`, `outgoing_emails`, `user_preferences` | — | — | ler | dona |
| `bling_connections`, `bling_credentials` (cifrada) | ler; **grava só por funções** | ler, a empresa em que entrou; **grava só por funções** | ler | dona |
| `bling_attempts` | — | — | ler | dona |
| `bling_store_links` | ler, só as unidades que a pessoa alcança; **grava só por funções** | — | ler | dona |
| `bling_deposit_links` | ler, só as unidades que a pessoa alcança; **grava só por funções** | — | ler | dona |
| `bling_person_links` | ler; **grava só por funções** | — | ler | dona |
| `bling_health` | ler, só quem administra a empresa; **grava só por funções** | — | ler | dona |
| `business_rules` | ler as publicadas; o rascunho, só quem administra; **grava só por funções** | ler as publicadas da empresa em que entrou | ler | dona |
| `erasures`, o [diário de exclusões](BACKUP.md#o-que-alguém-apagou) | — | — | ler | dona, e gatilhos |
| `pos_covered_spans` | **só por funções** | **só por funções** | ler | dona |
| `pos_orders`, `pos_companies` | ler, só o que a pessoa alcança; **grava só por funções** | **só por funções** | ler | dona |
| `offer_rules`, `offer_rule_versions` | ler, só com a curadoria; **grava só por funções** | ler | ler | dona |
| `learning_runs`, `learning_pairs`, `learning_reviews`, `learning_publications` | ler, só com a curadoria; **grava só por funções** | **só por funções** | ler | dona |
| `learning_rules` | ler, só com a curadoria; **grava só por funções** | ler, a empresa em que entrou | ler | dona |
| `knowledge_publications`, `knowledge_entries`, `knowledge_codes` | ler, iguais para todas as empresas | incluir o conteúdo; abrir e encerrar uma publicação, **só por funções** | ler | dona |
| `knowledge_candidates` | ler, **só com a curadoria** | incluir | ler | dona |
| `knowledge_contributions`, com versões e decisões | ler as próprias ou, com a curadoria, as da empresa; **grava só por funções** | — | ler | dona |
| `library_documents`, `library_versions`, `library_passages` | ler o que vale para a equipe e as unidades da pessoa ou, com a curadoria, tudo da empresa; **grava só por funções** | **só por funções** | ler | dona |
| `library_files`, os PDFs em quarentena | — | **só por funções** | ler, para a análise continuar depois de uma restauração | dona |
| `offer_settings`, `offer_decisions`, `offers` | ler, só o que a pessoa alcança; **o modo muda só por função** | **só por funções** | ler | dona |
| `offer_preferences`, `push_subscriptions`, `offer_pushes` | **só por funções** | **só por funções** | ler | dona |
| `offer_answers` | **só por funções** | — | ler | dona |
| `conversations`, `chat_questions`, `chat_answers` | ler e gravar, **só as da própria pessoa** | — | ler | dona |
| `assistant_settings` | ler, só a da própria empresa; **grava só por função**, que exige o proprietário | — | ler | dona |
| `web_settings` | ler, só a da própria empresa; **grava só por função**, que exige o proprietário | — | ler | dona |
| `web_searches` | ler, **só o proprietário**; grava só por `reserve_web_search` e `settle_web_search`. Não guarda as palavras pesquisadas | sem acesso direto; apaga o que tem mais de 30 dias só por `forget_web_searches` | ler | dona |
| `ai_usage` | ler, **só o proprietário**; grava só por `reserve_ai_usage` e `settle_ai_usage` | só marca as sem fim conhecido, por `expire_ai_usage` | ler | dona |
| `chat_memory`, `chat_memories`, `chat_temporary_runs` | ler e gravar, **só as da própria pessoa** | — | ler; `chat_temporary_runs`, sem conteúdo | dona |
| `attachments` | ler, apagar e ligar a uma pergunta, **só os da própria pessoa**; grava só por `add_attachment` | **só por funções** | ler, sem conteúdo | dona |
| `attachment_fields` | ler e conferir, **só os da própria pessoa**; o que foi lido não muda | **só por funções** | ler, sem conteúdo | dona |
| `attachment_contents` | ler, **só os da própria pessoa e já aprovados** | **só por funções** | ler, sem conteúdo | dona |
| `bling_turns` | — | — | ler | dona |
| `bling_event_sources`, `bling_events` | **só por funções** | **só por funções** | ler | dona |
| `computers` | ler, menos o código do cookie; **grava só por funções** | — | ler | dona |
| `audit_events` | ler, inserir sem escolher data nem autor do registro | — | ler | dona |
| `task_results` | — | ler, inserir | ler | dona |
| `fila.procrastinate_jobs` | inserir e ler só a coluna `id` | ler, alterar | ler | dona |
| `fila.procrastinate_events` | inserir | ler, inserir | ler | dona |
| `fila.procrastinate_workers` | — | ler, inserir, alterar, apagar | ler | dona |
| `fila.procrastinate_periodic_defers`, `alembic_version` | — | — | ler | dona |

O acesso da API vale só para [a empresa atual](ACCESS.md#isolamento-entre-empresas). Nenhum dos quatro cria bancos ou papéis, nem lê arquivos do servidor. Só o de backup ignora o filtro por empresa (`BYPASSRLS`), porque uma cópia filtrada seria incompleta; ele não grava nada. A API e o worker também não criam tabelas, nem temporárias. `tests/integration/test_permissions.py` confere a matriz inteira e as recusas.

- **Senhas, tentativas, segundo fator, sessões, links e a trilha da conta não são lidos por consultas.** A API só as alcança por funções que tratam uma pessoa por vez.
- **O Procrastinate não precisa de administrador.** As funções dele rodam com o acesso de quem chama. A API só acrescenta tarefas, e não lê os argumentos das que existem.
- **Tabela nova nasce fechada.** Conceda o acesso na migração que a cria, como em `0005_isolamento.py`, inclusive ao worker, se uma tarefa gravar nela. Com dados de empresa, ative também o isolamento.
- **Um administrador continua existindo**, porque alguém precisa criar os papéis e restaurar. Nenhum processo contínuo usa a senha dele. Quem opera o Docker neste computador também tem esse poder.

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

`GET /health` continua dizendo só que o processo está vivo. `GET /ready` diz se o banco responde, sem o motivo: ele vai para o log, sem senha nem endereço. Se o banco cair, a página e `/health` continuam, o que exige sessão responde 503, e `/ready` volta a 200 sozinho.

### Erros sem dados

O PostgreSQL cita o valor recusado: `Key (email)=(ana@…) already exists`. Esse texto é trocado assim que o erro nasce e não chega a respostas, logs ou tracebacks. Ficam a categoria, o código do PostgreSQL (SQLSTATE), a restrição e uma **ocorrência**, que liga a resposta à linha do log.

| Situação | Resposta HTTP |
| --- | --- |
| Registro repetido, ou relacionado inexistente ou em uso | 409 |
| Campo vazio, fora da regra ou em formato inválido | 422 |
| Permissão, estrutura ou erro inesperado | 500 |
| Banco indisponível | 503 |

A resposta traz só `detail` e `ocorrencia`. O log do próprio servidor também não registra comandos recusados (`command`, no `compose.yaml`); quedas e avisos do servidor continuam lá. Para investigar, procure a ocorrência no log da API e repita a operação com dados fictícios.

### Windows e o loop de eventos

O asyncio usa por padrão no Windows o `ProactorEventLoop`, que o Psycopg assíncrono não aceita. Por isso o comando tem `--loop app.runtime:new_event_loop`. A escolha vale só para o processo iniciado; mudar a política global do Python afetaria também bibliotecas que não usam o banco.

| Comando | Banco disponível | Testado em 23/12/2026 |
| --- | --- | --- |
| `uvicorn … --loop app.runtime:new_event_loop`, com ou sem `--reload` | Sim | Windows 11, Python 3.12 |
| `fastapi dev app/main.py` | Sim, porque o recarregamento já usa o loop compatível | Idem |
| `uvicorn …` sem `--loop` | Não: `/ready` responde 503, o log diz o que fazer, e ninguém consegue entrar | Idem |

O loop compatível não cria subprocessos assíncronos no Windows. A aplicação não usa esse recurso.

## Modelo de dados

`sessions` e `account_events` têm diagrama próprio, em [SESSIONS.md](SESSIONS.md#modelo). `totp_factors` guarda a chave cifrada do segundo fator, no máximo uma ativa e uma pendente por pessoa, e `recovery_codes`, os hashes dos códigos de emergência. O motivo de cada coluna está em [ACCOUNT_SECURITY.md](ACCOUNT_SECURITY.md). As três tabelas da conexão com o Bling, no máximo uma linha por empresa e conector, estão em [BLING.md](BLING.md#onde-o-acesso-fica).

```mermaid
erDiagram
    companies ||--o{ units : possui
    companies ||--o{ company_memberships : tem
    users ||--o{ company_memberships : participa
    company_memberships ||--o{ unit_memberships : permite
    units ||--o{ unit_memberships : recebe
    users ||--o| user_credentials : "tem senha"
    users ||--o| user_preferences : prefere
    companies ||--o{ invitations : convida
    company_memberships |o--o{ invitations : "emite, se não for ativação"
    invitations |o--o| invitations : substitui
    company_memberships |o--o{ invitations : "nasce ou volta com"
    invitations ||--o{ invitation_units : oferece
    units ||--o{ invitation_units : "é oferecida"
    companies ||--o{ audit_events : registra
    company_memberships |o--o{ audit_events : "é autora"
    units |o--o{ audit_events : "onde ocorreu"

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
        varchar role "owner, admin, manager, seller"
        boolean can_view_costs "só admin e manager"
        boolean can_curate
        timestamptz access_since "última mudança de acesso"
        timestamptz deactivated_at
    }
    unit_memberships {
        uuid unit_id PK, FK
        uuid user_id PK, FK
        uuid company_id FK "nas duas chaves"
        timestamptz deactivated_at
    }
    user_credentials {
        uuid user_id PK, FK
        varchar password_hash "Argon2id"
        int consecutive_refusals "zera com a senha certa"
    }
    user_preferences {
        uuid user_id PK, FK
        varchar theme "light, dark, auto"
        boolean enter_sends
        timestamptz updated_at
    }
    invitations {
        uuid id PK
        uuid company_id FK
        varchar email "minúsculo"
        varchar role
        bytea token_hash UK "SHA-256 do código"
        uuid invited_by FK "vazio = primeiro proprietário"
        varchar status "pending, accepted, cancelled, replaced, expired, locked"
        smallint failed_attempts "recusas; até 4 enquanto pendente"
        timestamptz expires_at
        timestamptz closed_at
        uuid replaces_id FK
        uuid accepted_by FK
    }
    invitation_units {
        uuid invitation_id PK, FK
        uuid unit_id PK, FK
        uuid company_id FK "nas duas chaves"
    }
    password_attempts {
        varchar purpose PK "invitation, sign_in, reauthentication"
        bytea email_hash PK
        int failures
        timestamptz[] reserved_at "em andamento, por 30 s"
        timestamptz last_attempt_at
        timestamptz blocked_until
    }
    audit_events {
        uuid id PK
        uuid company_id FK
        uuid unit_id FK "opcional"
        uuid actor_id FK "vazio = comando local"
        varchar action "catálogo fechado"
        varchar resource_type "início da ação"
        uuid resource_id
        varchar outcome "succeeded, denied, failed"
        uuid correlation_id
        varchar recorded_by "papel do banco"
        timestamptz occurred_at
    }
    outgoing_emails {
        uuid id PK
        varchar kind "invitation, verify"
        uuid user_id FK "se for de uma conta"
        uuid invitation_id FK "se for de um convite"
        varchar email
        bytea token_hash "do último código"
        bytea previous_token_hash "do anterior"
        timestamptz expires_at
        timestamptz closed_at
        varchar close_reason "used, replaced, cancelled"
        varchar delivery "waiting, sent, failed"
    }
    task_results {
        varchar task PK
        varchar key PK
        jsonb result
        timestamptz completed_at
    }
```

As sete tabelas da base técnica têm o motivo de cada regra na migração `0064_base_de_conhecimento.py` e em [KNOWLEDGE_BASE.md](KNOWLEDGE_BASE.md). As quatro da biblioteca, na `0065_biblioteca_tecnica.py`.

`companies`, `units`, `users`, `user_credentials` e os dois vínculos têm também `created_at` e `updated_at`; `invitations`, só `created_at`. As tabelas da fila ficam no esquema `fila` e pertencem ao Procrastinate ([WORKER.md](WORKER.md)).

| Decisão | Motivo | Alternativa e custo |
| --- | --- | --- |
| Pessoa separada do vínculo | Quem trabalha em duas empresas tem um só e-mail e terá um só login | Um usuário por empresa duplicaria contas e senhas |
| Dois vínculos, com empresa e com unidade | Um proprietário pode não atuar em loja nenhuma. O perfil fica em `company_memberships` | Só o vínculo com unidade obrigaria a criar uma unidade fictícia |
| `company_id` repetido em `unit_memberships` | Participa de duas chaves estrangeiras compostas, então o **banco** recusa ligar alguém a uma unidade de outra empresa | Conferir só no código falha em scripts e correções manuais |
| UUIDv7 como identificador | Não revela quantos registros existem e, por ser ordenado no tempo, não fragmenta o índice | Um número sequencial é menor, mas permite adivinhar os vizinhos |
| `deactivated_at` em vez de apagar | Preserva o histórico e diz quando a pessoa saiu. `ON DELETE RESTRICT` recusa apagar o que está em uso | Consultas precisam filtrar os ativos |
| Senha fora de `users` | Uma listagem de pessoas nunca carrega o hash, e a permissão é outra | Uma junção a mais, só no login |
| Preferências fora de `users` | Quem administra a empresa lê `users`, e o tema de alguém não lhe diz respeito | Uma leitura a mais em `GET /sessao` |
| Convite com perfil e unidades próprios, sem criar a pessoa | Nada existe até o aceite, e quem convida não descobre se a pessoa tem conta | O perfil é copiado do convite no aceite |
| Só o hash do código de cada link | Um banco vazado não permite aceitar convites | O link não pode ser mostrado de novo. SHA-256 basta, porque o código é sorteado com 256 bits; senhas precisam de Argon2id |
| `outgoing_emails` separada dos convites, com dois hashes | A mensagem serve a convites e contas; uma repetição do envio não anula a que já chegou | Uma junção a mais para achar o convite pelo código |
| `email_verified_at` apagado por um gatilho quando o e-mail muda | A prova é daquele endereço, e não da pessoa | A troca de e-mail grava os dois juntos (`confirm_email_change`) |
| Um convite pendente por e-mail e empresa, e uma ativação por empresa | Dois índices únicos parciais: valem mesmo com dois comandos ao mesmo tempo | Um convite vencido ocupa o lugar até o próximo ser emitido |
| Recusa somada na conclusão do aceite, e não na reserva da tentativa | Uma queda no meio não gasta uma tentativa nem deixa o convite preso. Uma regra do banco impede pendente com cinco recusas | Uma coluna de tentativas em andamento exigiria um prazo e uma limpeza. A espera por e-mail já limita os pedidos simultâneos |
| Situação e datas em vez de apagar o convite | Mostra quem convidou, o que ofereceu e como terminou | A tabela só cresce |
| `access_since` no vínculo, preenchido por um gatilho | Diz desde quando a pessoa tem aquele perfil, para uma senha antiga não alcançar um acesso novo ([regra](SESSIONS.md#access_since)) | `updated_at` muda em qualquer edição e depende de quem edita |
| Tentativas em andamento em uma lista com a hora de cada uma | Uma conferência interrompida some sozinha, sem contar como erro. A lista nunca passa de três ([regra](AUTHENTICATION.md#tentativas)) | Um contador simples ficaria preso depois de uma queda; uma tabela teria travas e limpeza próprias |
| `consecutive_refusals` na credencial, e não na contagem por e-mail | A espera vence em um dia; o total de recusas seguidas, não | Uma linha a mais atualizada em cada recusa |
| E-mail em minúsculas, garantido pelo banco | `Ana@` e `ana@` seriam duas contas da mesma pessoa | A aplicação precisa converter antes de gravar |
| Datas em UTC (`timestamptz`) | Um instante não muda com o fuso. O fuso da empresa entra quando "hoje" for definido | A tela precisa converter |

**Desativar uma empresa não desativa os vínculos.** Por isso, o acesso confere a empresa, o vínculo e a pessoa.

**O último proprietário ativo não pode sair.** Um gatilho recusa rebaixar, desativar ou apagar, inclusive para o administrador. Uma empresa recém-criada fica sem proprietário até ele [aceitar o link](ACCESS.md#cadastrar-a-equipe).

**Ainda não existe:** pedidos do Bling e histórico. A modelagem do restante da entrega 4, os perfis e o filtro por empresa estão em [ACCESS.md](ACCESS.md).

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
.\.venv\Scripts\python.exe -m alembic revision --autogenerate --rev-id 0037 -m "assunto"
```

- Uma migração já publicada não é editada. Corrija com outra.
- Cada execução é uma transação: se um passo falha, nada fica pela metade.
- Duas pessoas migrando ao mesmo tempo não conflitam: a segunda espera a primeira por até 10 s.
- Uma alteração que não consegue o bloqueio da tabela em 10 s desiste, em vez de parar a aplicação.
- Uma coluna obrigatória em tabela com dados tem três passos: criar vazia, preencher e só então exigir.
- `downgrade` recusa apagar cadastros, perfis já atribuídos, senhas, convites, as trilhas administrativa e da conta, tarefas em qualquer estado e chaves de `task_results`, que impedem repetir um efeito. Reverter a `0015` é recusado se alguém já ativou o segundo fator; reverter a `0014` é recusado se alguém já comprovou o e-mail, e cancela os convites pendentes; reverter a `0013` descarta só as contagens de senhas erradas. O mesmo vale para a `0016` enquanto houver uma senha ou um aplicativo suspenso. Reverter a `0017` ou a `0019` é recusado se a trilha administrativa já tiver uma das ações que elas criaram, porque a trilha não se apaga; a `0018` não guarda dados e sempre volta. Reverter a `0020` é recusado enquanto houver uma recuperação por link suspensa. Reverter a `0021` apaga preferências e apelidos, que a pessoa escolhe de novo, e o registro das trocas de nome; os nomes ficam. Reverter a `0022` apaga os acessos ao Bling, e cada empresa conecta de novo; é recusado depois da primeira conexão registrada na trilha. Com dados reais, o caminho é [restaurar um backup](BACKUP.md#atualização-malsucedida).

## Problemas comuns

| Sintoma | Causa provável |
| --- | --- |
| `preencha POSTGRES_…_PASSWORD no .env` | A senha daquele papel está vazia ou ausente |
| `Faltam os papéis do banco`, ou `ops.provision já foi executado?` | Falta `ops.provision`, ou a senha do `.env` mudou depois dele |
| `O papel de backup precisa ser atualizado` | O banco é de uma versão anterior: repita `ops.provision` e depois a migração |
| Uma consulta da API volta vazia, sem erro | Faltou o contexto da empresa: use `company_transaction` ([ACCESS.md](ACCESS.md#como-uma-operação-é-autorizada)) |
| `permissão negada` | Falta `alembic upgrade head`, ou a migração não concedeu o acesso |
| `/ready` responde 503 | Banco parado, `ops.provision` não executado, senha diferente ou falta do `--loop`. O log da API diz se é configuração |
| `port is already allocated` | Outro programa usa a 5433. Defina `POSTGRES_PORT` no `.env` |
| `Empresa não encontrada` ou `já tem proprietário ativo`, em `ops.access` | Veja as que podem ser ativadas com `ops.access companies` |
| `Faltam tabelas ou permissões` | Falta `alembic upgrade head` |
