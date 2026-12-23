# Acesso, perfis e isolamento

Como o Bling AI decide quem pode fazer o quê, e em qual empresa. Este documento cobre a entrega 4 inteira e separa o que já existe do que é plano.

> **As rotas atuais ainda não têm login.** A base descrita aqui está pronta e testada, mas nenhuma rota, o chat ou o worker a usa. Até a entrega 4.2, a proteção continua sendo escutar só em `127.0.0.1` (DT-01).

| Parte | Estado |
| --- | --- |
| Perfis, permissões adicionais e a regra do último proprietário | Existe |
| Autorização central em `app/access/` | Existe, sem uso pelas rotas |
| Isolamento entre empresas no banco | Existe |
| Trilha administrativa | Existe, sem tela |
| Convites e ativação do proprietário | 4.1 |
| Senha, sessão, segundo fator e recuperação | 4.2 |
| Permissões aplicadas nas rotas e no chat | 4.2 e 4.3 |
| Telas de gestão de pessoas | 4.4 |

## Quem pode o quê

O perfil pertence ao **vínculo** entre a pessoa e a empresa. A mesma pessoa pode ser gerente em uma e vendedora em outra. O que não está na tabela é negado.

| Permissão | Proprietário | Administrador | Gerente | Vendedor |
| --- | --- | --- | --- | --- |
| Gerenciar pessoas e as unidades em que atuam | todas | gerentes e vendedores | — | — |
| Criar, editar e desativar unidades | sim | — | — | — |
| Gerenciar a conexão com o Bling | sim | sim | — | — |
| Ver a trilha administrativa | sim | sim | — | — |
| Ver pedidos | empresa | empresa | suas unidades | suas unidades |
| Ver estoque | empresa | empresa | suas unidades | suas unidades |
| Ver faturamento | empresa | empresa | suas unidades | — |
| Ver custos e margens | empresa | se liberado | se liberado, nas suas unidades | nunca |
| Curadoria | sim | se liberada | se liberada | se liberada |
| Usar o chat e receber recomendações | sim | sim | sim | sim |

- **Custos e margens:** só um proprietário libera.
- **Curadoria:** libera quem gerencia pessoas e já tem a permissão.
- **As permissões adicionais nascem desligadas** e somem quando o vínculo é desativado. Uma pessoa que volta não as recupera em silêncio.
- **O chat não amplia nada.** Ele só poderá consultar o que a pessoa já pode ver.
- **O último proprietário ativo não pode sair, ser rebaixado nem desativado**, nem por dois pedidos ao mesmo tempo.

**Administrador e unidades**, por decisão do proprietário do projeto em 23/12/2026: ele consulta as unidades e o estoque de toda a empresa e define em quais unidades gerentes e vendedores atuam. Não cria, edita nem desativa unidades, não gerencia proprietários ou outros administradores e não altera os próprios privilégios. A consulta de estoque ainda não existe; é da entrega 7.

A tabela está em `app/access/permissions.py`. `tests/test_access.py` a repete por extenso, para que uma mudança acidental falhe.

## Como uma operação é autorizada

```mermaid
sequenceDiagram
    participant S as Sessão no servidor (4.2)
    participant A as app/access
    participant P as PostgreSQL
    S->>A: pessoa e empresa escolhida
    A->>P: abre a transação e informa o contexto
    P->>P: vínculo, pessoa e empresa estão ativos?
    P-->>A: perfil, unidades e adicionais, ou nada
    A->>A: a permissão existe? vale para esta unidade?
    A->>P: consulta ou alteração
    P->>P: filtra de novo, linha por linha
    A->>P: registra na trilha e confirma tudo junto
```

São duas camadas, com papéis diferentes:

1. **O código decide.** `Access.require(...)` responde se a pessoa pode fazer a operação. É ele que entende permissões, unidades e regras do negócio.
2. **O banco limita o estrago.** Mesmo que uma consulta esqueça o filtro, só aparecem linhas da empresa atual.

A empresa vem da sessão guardada no servidor, nunca de um campo, cabeçalho ou endereço enviado pelo navegador. Um identificador de outra empresa responde como inexistente, sem dizer que ele existe.

Uso previsto, já coberto pelos testes:

```python
async with audited(database, identity, Action.UNIT_RENAMED, unit_id) as operation:
    operation.access.require(Permission.MANAGE_UNITS)
    ...  # consultas com operation.session
```

## Isolamento entre empresas

O PostgreSQL chama isto de [*Row-Level Security*](https://www.postgresql.org/docs/18/ddl-rowsecurity.html): cada tabela tem uma regra que decide quais linhas aparecem.

- **O contexto dura uma transação.** Confirmar, desfazer, falhar ou cancelar o apaga. Por isso, a conexão que volta ao pool não leva a empresa anterior para a próxima requisição.
- **Sem contexto, nada aparece.** Esquecer de informá-lo devolve zero linhas, e não todas.
- **O banco não acredita na aplicação às cegas.** A cada comando, confere se o vínculo existe e se vínculo, pessoa e empresa estão ativos. Uma revogação vale já no comando seguinte.
- **A gravação também é conferida.** Criar um registro em outra empresa é recusado, e uma alteração sem filtro só alcança a própria.
- **As regras de perfil valem no banco.** Um administrador não cria nem altera proprietários e outros administradores, mesmo por SQL. Um teste compara o banco com o código para cada par de perfis.

| Tabela | A API lê | A API grava |
| --- | --- | --- |
| `companies` | a empresa atual | — |
| `users` | pessoas com vínculo na empresa atual | — |
| `units` | da empresa atual | proprietário |
| `company_memberships`, `unit_memberships` | da empresa atual | proprietário; administrador, para gerentes e vendedores |
| `audit_events` | da empresa atual, só proprietário e administrador | acréscimo, em nome da própria pessoa |

### Limites desta proteção

- **Não protege contra uma API invadida.** Quem executa SQL como `bling_ai_api` pode informar outra pessoa e outra empresa. A proteção é contra defeitos, como um filtro esquecido.
- **O banco separa empresas, não unidades.** O acesso por unidade é decidido em `Access`; uma consulta futura por unidade precisa aplicar esse filtro.
- **Qualquer pessoa da empresa enxerga, no banco, os colegas e seus perfis.** Cada rota deve devolver só o necessário.
- **Vincular exige conhecer o identificador da pessoa.** O banco aceita que um proprietário vincule qualquer identificador existente, e isso revelaria nome e e-mail. Nenhuma rota faz isso; na 4.1, o vínculo só poderá nascer de um convite aceito.
- **O worker não acessa cadastros.** Uma tarefa que precise deles exigirá uma regra própria, criada junto com ela.
- **A dona das tabelas e o administrador não são filtrados.** São usados só por migrações e comandos locais.
- **O Bling fica fora.** Pedidos vêm direto dele, e o filtro do banco não os alcança. Veja [Bling](#bling-até-a-entrega-6).

### Antes de escolher a empresa

O login acontece quando ainda não se sabe a empresa, e o banco nega tudo sem contexto. A solução tem três momentos:

| Momento | O que o banco permite |
| --- | --- |
| 1. Ninguém identificado | Nada. Na 4.2, funções específicas buscarão a credencial de **um** e-mail ou a sessão de **um** identificador, sem permitir listagem |
| 2. Pessoa identificada, sem empresa | O próprio cadastro, os próprios vínculos e o nome das próprias empresas |
| 3. Empresa escolhida | O que a tabela de isolamento descreve |

Os momentos 2 e 3 existem e estão testados. O 1 depende das credenciais. Não há login provisório: os testes informam a pessoa diretamente à camada de acesso, e nenhuma rota faz isso.

## Trilha administrativa

Cada registro diz quem, em qual empresa e unidade, fez qual ação, em qual recurso, quando, com que resultado e com qual **correlação**, o código que liga o registro à requisição e ao log.

- **Sucesso e ação são confirmados juntos:** ou os dois ficam gravados, ou nenhum.
- **Recusas e falhas** desfazem a ação e são registradas em outra transação.
- **Catálogo fechado.** Só entram as ações de `app/access/actions.py`, e o recurso sai da própria ação. Um texto solto é recusado antes de abrir a transação e antes de chegar ao log, mesmo que seja igual a uma ação conhecida. O PostgreSQL tem a mesma lista e recusa o resto.
- **Só aceita acréscimos.** Um gatilho recusa alterar e apagar, até para o administrador do banco. Ele evita enganos: quem administra o servidor consegue desligá-lo.
- **A data e o processo que gravou** são preenchidos pelo banco.

**Para acrescentar uma ação:** inclua-a em `Action`, com o recurso em `Resource` se for novo, e crie uma migração que troque a regra `action_known`, como a `0006`. Faça isso no PR da operação que a usa. Hoje há três, sobre unidades. Um teste compara o banco com o código, porque o `alembic check` não percebe mudanças nessas regras.

Não ficam na trilha um cancelamento no meio, porque nada aconteceu, nem a tentativa de quem não tem vínculo com a empresa. Essa fica só no log.

## Como as funções atuais receberão a proteção

Nada desta seção existe ainda.

| Função | O que muda | Entrega |
| --- | --- | --- |
| Todas as rotas | Exigem sessão por padrão, e um teste falha se uma rota não declarar sua permissão. Ficam públicas só a página, `/health`, `/ready` e o login | 4.2 |
| Requisições de outros sites | Sem origem declarada, passam a ser recusadas quando houver cookie | 4.2 |
| `/pedidos/vendas` e detalhe | `VIEW_ORDERS` na empresa toda | 4.3 |
| Total de vendas | `VIEW_REVENUE` na empresa toda | 4.3 |
| Chat | `USE_CHAT` para perguntar. A ferramenta proposta exige a mesma permissão da rota equivalente, **antes** de consultar o Bling | 4.3 |
| Conectar o Bling e ver as ferramentas | `MANAGE_BLING` | 4.3 |
| Tarefas em segundo plano | Levam a empresa e quem pediu; o perfil é lido de novo na execução, porque pode ter mudado | Com a primeira tarefa real |

### Bling até a entrega 6

- **Uma instalação atende uma empresa**, indicada na configuração do servidor. A sessão de outra empresa nunca usa a conexão e, na dúvida, a consulta é recusada.
- **Gerentes e vendedores ficam sem pedidos** até as unidades estarem ligadas às lojas do Bling. Já funciona assim em `Access`: uma consulta que não informa a unidade é tratada como da empresa toda, e eles só alcançam unidades.
- **O modelo de IA nunca decide.** Ele propõe uma operação, e a aplicação verifica.

## Dados da entrega 4

O diagrama do que existe está em [DATABASE.md](DATABASE.md#modelo-de-dados). O restante, abaixo, é plano: os nomes podem mudar, e cada tabela será criada só no PR que a usar.

```mermaid
erDiagram
    users ||--o| user_credentials : "4.1"
    users ||--o{ sessions : "4.2"
    users ||--o{ access_recoveries : "4.2"
    users ||--o| totp_factors : "4.2"
    users ||--o{ recovery_codes : "4.2"
    companies ||--o{ invitations : "4.1"
    invitations ||--o{ invitation_units : "4.1"
    units ||--o{ invitation_units : "4.1"
    companies |o--o{ sessions : "empresa escolhida"

    user_credentials {
        uuid user_id PK, FK
        text password_hash "Argon2id"
        timestamptz changed_at
    }
    invitations {
        uuid id PK
        uuid company_id FK
        bytea token_hash UK
        varchar email "minúsculo"
        varchar role
        uuid invited_by FK
        timestamptz expires_at
        timestamptz accepted_at
        timestamptz cancelled_at
    }
    invitation_units {
        uuid invitation_id PK, FK
        uuid unit_id PK, FK
        uuid company_id FK "nas duas chaves"
    }
    sessions {
        bytea token_hash PK
        uuid user_id FK
        uuid company_id FK "vazio até escolher"
        timestamptz last_activity_at
        timestamptz expires_at
        timestamptz reauthenticated_at
        timestamptz revoked_at
    }
    access_recoveries {
        uuid id PK
        uuid user_id FK
        bytea token_hash UK
        uuid created_by FK
        timestamptz expires_at
        timestamptz used_at
        timestamptz cancelled_at
    }
    totp_factors {
        uuid user_id PK, FK
        bytea secret "cifrado"
        smallint key_version
        bigint last_used_step
        timestamptz confirmed_at
    }
    recovery_codes {
        uuid user_id PK, FK
        bytea code_hash PK
        timestamptz used_at
    }
    login_attempts {
        bytea subject_hash PK "conta ou origem"
        int failures
        timestamptz blocked_until
    }
```

| Tabela | Regras e índices | Ciclo de vida |
| --- | --- | --- |
| `user_credentials` | Uma por pessoa. Separada de `users` para que uma listagem de pessoas nunca carregue o hash | Nasce ao aceitar o convite; muda na troca ou recuperação da senha |
| `invitations` | Hash do token único; um pendente por e-mail e empresa (índice único parcial) | Pendente → aceito, cancelado ou expirado. O registro fica |
| `invitation_units` | Chave composta com a empresa: o banco recusa uma unidade de outra | Acompanha o convite |
| `sessions` | Índice pela pessoa, para encerrar todas, e pelo prazo, para a limpeza | Até sair, expirar, ficar inativa ou ser revogada; apagada depois |
| `access_recoveries` | Hash do token único; uma pendente por pessoa | Pendente → usada, cancelada ou expirada |
| `totp_factors` | Segredo cifrado, com a versão da chave; o último intervalo usado impede repetir um código | Só vale depois de confirmado |
| `recovery_codes` | Só o hash; cada código serve uma vez | Todos são trocados ao gerar novos |
| `login_attempts` | Não diz se a conta existe | Apagada depois do período |

### Justificativas

| Decisão | Motivo | Alternativa e custo |
| --- | --- | --- |
| Perfil e adicionais como colunas do vínculo | São quatro perfis fixos e dois adicionais | Tabelas de permissões dariam perfis editáveis, que ninguém pediu, e mais consultas por requisição |
| A lista de permissões fica no código | Muda junto com a função que a usa, passa por revisão e é testada | No banco, mudaria sem revisão |
| Pessoa única, perfil por empresa | Uma senha só para quem trabalha em duas | Uma conta por empresa duplicaria senhas |
| Só o hash de tokens e códigos | Um backup vazado não permite entrar | O link não pode ser mostrado de novo: é preciso gerar outro |
| Sessão no banco, e não um JWT | A revogação vale na hora | Uma consulta por requisição |

### Regras da entrega 4.1

Definidas pelo proprietário do projeto em 23/12/2026. **Nenhuma está implementada.**

| Regra | O que ela impede |
| --- | --- |
| Todo novo vínculo de funcionário nasce de um convite válido e aceito | Alguém entrar em uma empresa sem saber |
| Nenhuma rota administrativa vincula uma pessoa pelo identificador enviado pelo navegador | Descobrir nome e e-mail de pessoas de outra empresa (DT-34) |
| Quem já tem conta não cria outra ao aceitar o convite de uma nova empresa | Duas contas e duas senhas para a mesma pessoa |
| Aceitar um convite não redefine credenciais existentes | Um convite virar um meio de tomar a conta de alguém |
| O aceite por uma conta existente exige comprovar a identidade da pessoa convidada | Quem encontrar o link entrar no lugar dela |
| Um convite não concede mais do que o emissor pode conceder | Um administrador convidar um proprietário, ou liberar custos |
| A autorização do emissor é reavaliada no aceite | Um convite antigo valer depois que o emissor foi rebaixado ou saiu |
| Convites expirados, cancelados ou já usados não criam vínculos | Reaproveitar um link |
| O cadastro do primeiro proprietário também serve para empresas migradas sem proprietário ativo | Uma empresa anterior aos perfis ficar sem ninguém que a administre, já que a migração só cria vendedores |

A DT-34 deve ser resolvida nessa entrega. O banco também precisa mudar: hoje a API pode inserir em `company_memberships` diretamente, dentro das regras de perfil. Com os convites, só o aceite deve criar um vínculo.

### Decisões que afetam os próximos PRs

- **Recuperar a senha de quem está em duas empresas.** A senha é uma só. Um administrador de uma empresa não pode redefini-la se a pessoa for proprietária ou administradora em outra: isso daria acesso à outra empresa.
- **Um link só é consumido ao confirmar**, e não ao abrir. Aplicativos de mensagem abrem links para mostrar a prévia.
- **Duas confirmações ao mesmo tempo:** a primeira grava com a condição "ainda não usado" e a segunda não encontra a linha.
- **`SameSite=Lax` no cookie:** com `Strict`, o retorno do login do Bling chegaria sem a sessão. O prefixo `__Host-` e o cookie `Secure` em `127.0.0.1` precisam ser confirmados no Chrome para Windows antes da 4.2.
- **Consultas automáticas da página não podem prolongar a sessão.** Só uma ação da pessoa conta como atividade.

## Onde está cada parte

| Arquivo | Responsabilidade |
| --- | --- |
| `app/access/permissions.py` | Perfis, permissões e a decisão. Não depende do banco, do HTTP nem do modelo |
| `app/access/context.py` | A transação dentro de uma empresa e a leitura do vínculo |
| `app/access/actions.py` | Ações e recursos que a trilha aceita |
| `app/access/audit.py` | Registro das ações administrativas |
| Migração `0004` | Perfis, trilha e último proprietário |
| Migração `0005` | Regras de isolamento e o novo acesso da API |
| Migração `0006` | Catálogo fechado da trilha |
| `tests/test_access.py` | A matriz, sem banco |
| `tests/integration/test_isolation.py`, `test_roles.py`, `test_audit.py` | As regras no PostgreSQL real |

**Uma tabela nova com dados de empresa** precisa de `company_id`, *Row-Level Security*, regras e permissões na mesma migração. Um teste falha se o isolamento for esquecido.
