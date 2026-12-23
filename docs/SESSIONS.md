# Sessões e classificação das rotas

Desenho técnico da entrega 4.2.1, como foi implementado em 23/12/2026. Validado só com dados fictícios.

> **As rotas continuam sem proteção.** Esta etapa entrega a infraestrutura. Não há login na página, nenhuma rota cria uma sessão, e quem alcança a porta ainda lê os pedidos (DT-01). Isso muda na 4.2.2.

| Em uso | Pronto e testado, mas desligado até a 4.2.2 |
| --- | --- |
| Tabelas `sessions` e `account_events`, funções e gatilhos | Conferência da sessão nas rotas (`SessionGuard`) |
| Classificação das rotas: a API não inicia com uma rota esquecida | Criação e remoção do cookie |
| Backup sem os dados das sessões | — |
| Origem com esquema, endereço e porta | Exigência de origem quando houver cookie |

## Como funciona

```mermaid
sequenceDiagram
    actor U as Pessoa
    participant A as API
    participant P as PostgreSQL
    Note over U,P: Abrir (a rota só existe na 4.2.2)
    U->>A: e-mail e senha
    A->>P: begin_sign_in: conta a tentativa e devolve o hash da senha
    A->>A: confere com Argon2id, sem transação aberta
    A->>A: sorteia 32 bytes: o código da sessão
    A->>P: open_session, com o SHA-256 do código
    P-->>A: company ou ready
    A-->>U: cookie com o código
    Note over U,P: Usar
    U->>A: requisição com o cookie
    A->>P: read_session, com o SHA-256 do código
    P->>P: encerrada? vencida? parada? vínculo ativo?
    P-->>A: etapa, pessoa e empresa
    A->>P: company_transaction, como já existia
```

| Escolha | Motivo | Alternativa e custo |
| --- | --- | --- |
| Código opaco, sem nenhum significado | Encerrar uma sessão vale na requisição seguinte | Um JWT evitaria uma consulta, mas continuaria valendo até vencer |
| Só o SHA-256 do código no banco | O código tem 256 bits aleatórios, então ninguém o adivinha. Um backup vazado não permite entrar | Argon2id custaria cerca de 150 ms por requisição, e só faz falta em senhas |
| Nada na memória da API | Vários processos funcionam sem combinar nada | Um cache pouparia consultas, mas atrasaria revogações |
| Etapa calculada, e não guardada | Uma coluna "pronta" poderia continuar assim depois de um desligamento | Cada leitura refaz a conta |
| Regra no banco | Uma só regra, na mesma transação que lê os fatos | PL/pgSQL é mais difícil de depurar; os testes usam o PostgreSQL real |

## Estados

| Etapa | De que fatos sai | Desde |
| --- | --- | --- |
| `none` | Nenhuma linha com aquele hash | 4.2.1 |
| `ended` | `ended_at` preenchido, ou pessoa, vínculo ou empresa inativos | 4.2.1 |
| `expired` | Passou de `expires_at`, ou inatividade | 4.2.1 |
| `email`, `second_factor`, `enrollment` | Falta comprovar o e-mail, o segundo fator ou cadastrá-lo | 4.2.3 e 4.2.4 |
| `company` | Senha conferida, sem empresa escolhida | 4.2.1 |
| `ready` | Nenhuma pendência e vínculo ativo | 4.2.1 |

```mermaid
stateDiagram-v2
    [*] --> Pendente: senha certa, várias empresas
    [*] --> Pronta: senha certa, uma empresa
    Pendente --> Pronta: escolhe a empresa, código novo
    Pronta --> Pronta: troca de empresa, código novo
    Pendente --> Encerrada
    Pronta --> Encerrada
    Encerrada --> [*]: apagada depois
    note right of Encerrada
      sair, prazo, inatividade,
      perfil ou vínculo alterado
    end note
```

**Uma sessão incompleta nunca alcança dados de uma empresa.** Só `ready` produz uma `Identity`, e sem ela `company_transaction` não abre. O Python já conhece as etapas futuras, e um valor desconhecido vira `none`. Quem não tem nenhuma empresa ativa entra, mas nunca passa de `company`.

### Prazos

| Configuração | Padrão | Limites |
| --- | --- | --- |
| `ACCESS_SESSION_HOURS` | 12 h | 1 a 12 |
| `ACCESS_IDLE_MINUTES` | 30 min | 5 a 60 |
| `ACCESS_SELLER_IDLE_MINUTES` | 60 min | 5 a 60 |

- **Prazo total:** conta do login. Usar, trocar de empresa ou trocar de código não o recomeça. O banco recusa mais de 12 h, mesmo com a configuração errada.
- **Inatividade:** vale o perfil atual na empresa escolhida. Sem empresa, 30 min. O banco nunca aceita mais de 60.
- **O que conta como atividade:** só uma ação da pessoa. O que a página consulta sozinha está marcado na [tabela de rotas](#classificação-das-rotas).
- **A atividade é gravada no máximo uma vez por minuto**, para não escrever a cada clique. A sessão pode, então, ficar inativa até um minuto antes.
- **Relógio:** só o do PostgreSQL (`clock_timestamp()`), em UTC (`timestamptz`). Os processos da API não comparam horários entre si, e o fuso da empresa não interfere. Se o relógio do servidor do banco for alterado, os prazos mudam junto.
- **Todos os processos precisam da mesma configuração.**

## Quando uma sessão termina

| O que acontece | Sessões encerradas |
| --- | --- |
| A pessoa sai | Aquela |
| A pessoa sai de todas | Todas as dela, em qualquer empresa |
| Promoção, rebaixamento, desligamento ou recontratação | As da pessoa **naquela** empresa e as que ainda não escolheram empresa |
| Empresa desativada | As de todos naquela empresa |
| Pessoa bloqueada | Todas as dela |
| Unidades ou permissões adicionais alteradas | Nenhuma: `Access` lê os valores atuais a cada operação |

- **Um gatilho encerra na mesma transação da mudança.** Ou as duas coisas ficam gravadas, ou nenhuma. Vale também para mudanças feitas à mão no banco.
- **Conferir o vínculo a cada leitura também é feito, mas não basta.** Sem encerrar, desligar e recontratar alguém no mesmo dia ressuscitaria a sessão antiga.
- **As sessões sem empresa também caem**, porque são de antes da mudança e poderiam escolher aquela empresa depois.
- **Outra empresa não é afetada.** Uma sessão aberta em B continua. Se a pessoa for recontratada em A, ela pode trocar para A nessa sessão: o que vale é o vínculo de agora.
- **Trocar ou recuperar a senha** (4.2.4 e 4.2.5) usará a mesma função interna, `end_sessions`, que já encerra todas as sessões de alguém.

## Modelo

```mermaid
erDiagram
    users ||--o{ sessions : abre
    users ||--o{ account_events : gera
    company_memberships |o--o{ sessions : "empresa escolhida"

    sessions {
        uuid id PK "aparece em logs e na trilha"
        bytea token_hash UK "SHA-256, 32 bytes"
        uuid user_id FK
        uuid company_id FK "vazio até escolher"
        timestamptz created_at
        timestamptz expires_at "até 12 h depois"
        timestamptz last_activity_at
        timestamptz password_confirmed_at
        timestamptz ended_at "vazio enquanto aberta"
        varchar end_reason "signed_out, all_signed_out, access_changed, idle"
    }
    account_events {
        uuid id PK
        uuid user_id FK
        varchar action "catálogo fechado"
        varchar outcome "succeeded, denied, failed"
        uuid session_id "sem chave estrangeira"
        uuid correlation_id
        varchar recorded_by "papel do banco"
        timestamptz occurred_at
    }
```

| O banco recusa | Como |
| --- | --- |
| Sessão em uma empresa em que a pessoa nunca teve vínculo | Chave composta para `company_memberships` |
| Dois donos para o mesmo código | Índice único |
| O código no lugar do hash | O campo só aceita 32 bytes |
| Encerrada sem motivo, ou com motivo e aberta | Regra `CHECK` |
| Prazo acima de 12 h, ou atividade fora dele | Regra `CHECK` |

Há um índice nas sessões abertas por pessoa, usado pelos gatilhos, e outro no prazo, usado pela limpeza. `last_activity_at` não tem índice, porque muda com frequência.

**Limpeza:** cada login apaga até 100 sessões vencidas há mais de 24 h. Não depende de agendador. Sem logins, as linhas ficam, mas já não valem nada.

### Trilha da conta

`account_events` é separada de `audit_events` porque a pessoa é global: antes de escolher uma empresa não haveria onde registrar, e uma empresa não pode ver a atividade da pessoa em outra.

| Ação | Quando |
| --- | --- |
| `session.opened` | Login |
| `session.company_chosen` | Escolha ou troca de empresa. `denied` se a empresa for recusada |
| `session.closed`, `session.all_closed` | A pessoa saiu de uma ou de todas |
| `session.revoked` | Encerrada por uma mudança no acesso. A correlação é a mesma do registro na trilha administrativa |

- **Não há campo** para nome, e-mail, endereço de rede, navegador ou texto livre. Código, hash e senha nunca entram.
- **Só aceita acréscimos**, com o mesmo gatilho de `audit_events`. A API não lê, não altera e não apaga; só acrescenta, por meio das funções. O administrador do banco consegue desligar o gatilho (DT-33).
- **Apagar uma sessão não apaga a trilha:** `session_id` não é uma chave estrangeira.
- **Vencimentos não são registrados**, porque dariam volume sem informação nova. A senha errada fica no log e em `password_attempts`.
- **Retenção:** ainda sem prazo (DT-33). Nenhuma tela mostra esta trilha.

## Funções e permissões

A API não tem **nenhuma** permissão nas duas tabelas. Ela só chama as funções abaixo, que rodam com o acesso da dona (`SECURITY DEFINER`), com `search_path` vazio e execução retirada de `PUBLIC`:

| Função | Recebe | Devolve |
| --- | --- | --- |
| `open_session` | E-mail, hash da senha **já conferida**, hash renovado, hash do código, horas | Etapa; nada, se a senha ou a conta mudou |
| `read_session` | Hash do código, se conta como atividade, limites de inatividade | Etapa, sessão, pessoa, empresa e prazo |
| `choose_company` | Hash do código atual e do novo, empresa | `ready`, `refused` ou o motivo de a sessão não valer |
| `close_session` | Hash do código | Se havia uma sessão aberta |
| `close_all_sessions` | Hash do código | Quantas foram encerradas |

- **`open_session` exige o hash da senha conferida.** Uma rota com defeito não abre uma sessão só com o e-mail de alguém.
- **`choose_company` é a única que recebe uma empresa do navegador.** Empresa alheia, desativada e inexistente têm a mesma resposta.
- **Internas, sem acesso para ninguém:** `session_step`, `end_sessions`, `record_account_event` e `revoke_sessions`.
- **Row-Level Security sem nenhuma regra:** se uma migração futura conceder leitura à API por engano, ela verá zero linhas.
- **Worker:** nada. **Backup:** lê, porque o `pg_dump` exige isso mesmo sem copiar os dados.

**Limite que permanece:** quem controlar a API executa essas funções e pode informar outra pessoa a `company_transaction` ([detalhes](ACCESS.md#limites-desta-proteção)).

## Concorrência

Toda função trava as linhas na **mesma ordem**: pessoa, vínculos, empresas e, por último, sessões. É a ordem do aceite de convites. Duas operações que seguem a mesma ordem esperam uma pela outra; em ordens diferentes, cada uma poderia ficar esperando a outra para sempre.

| Ao mesmo tempo | O que acontece |
| --- | --- |
| Duas trocas com o mesmo código | Uma vence. A outra não encontra mais o código |
| Escolher a empresa e ser desligado dela | Se o desligamento vier antes, a escolha encontra a sessão encerrada. Se vier depois, ele encerra a sessão que acabou de entrar |
| Login e bloqueio da conta, troca de senha ou desligamento | O login espera e confere tudo de novo |
| Sair e escolher a empresa | Se a saída vier antes, a escolha encontra a sessão encerrada |
| Sair de todas e um login ou uma troca de código | A sessão nova também é encerrada |
| Inatividade vencida e um clique | Vale o que foi gravado primeiro |
| Revogação durante uma consulta | A consulta em andamento termina. A próxima é recusada |
| Perfil alterado depois da conferência e antes da consulta | `company_transaction` lê o vínculo de novo e usa o atual |

`tests/integration/test_session_concurrency.py` executa cada caso com uma conexão parada de verdade em uma trava, e não por sorte. Um deles usa outro processo, com configuração e conexões próprias.

Ler uma sessão não espera nenhuma trava, a não ser no instante de gravar a atividade ou a inatividade.

## Cookie e endereço local

`__Host-sessao`, com `Secure`, `HttpOnly`, `SameSite=Lax`, `Path=/`, sem `Domain` e sem data.

| Atributo | O que faz |
| --- | --- |
| `__Host-` | O navegador recusa o cookie sem `Secure`, com `Domain` ou com outro `Path` |
| `Secure` | Só viaja por HTTPS. O Chrome abre exceção para `localhost` e `127.0.0.1` |
| `HttpOnly` | O JavaScript da página não o lê |
| `SameSite=Lax` | Não acompanha ações, imagens nem formulários `POST` de outros sites. Acompanha a navegação até a página, como na volta do Bling |
| Sem data | É descartado ao fechar o Chrome, a não ser que ele esteja configurado para continuar de onde parou |

**Origem, host e porta.** A origem reúne esquema, host e porta: `http://bling-ai.localhost:8000`. Cookies ignoram a porta e olham só o host. Por isso, outro programa em `127.0.0.1:3000` receberia um cookie criado em `127.0.0.1:8000`.

A partir da 4.2.2, a página abrirá em **`http://bling-ai.localhost:8000`**, sem mudar o Windows. A API continua escutando só em `127.0.0.1`.

| Teste no Chrome 159 para Windows, em 23/12/2026 | Resultado |
| --- | --- |
| Cookie em `http://bling-ai.localhost:8000` | Aceito, e reenviado nas requisições seguintes |
| Sem `Secure`, com `Domain` ou com outro `Path` | Recusado |
| Leitura por JavaScript | Não aparece |
| Enviado a `127.0.0.1`, `localhost`, outro nome `.localhost` ou `sub.bling-ai.localhost` | Não |
| Enviado a **outra porta** de `bling-ai.localhost` | **Sim** (DT-39) |
| Ação, imagem ou formulário de outro site | Sem cookie |
| Volta por navegação, como a do Bling | Com cookie |
| Remoção sem os mesmos atributos | **Não apaga.** Com eles, apaga |
| Fechar e reabrir o Chrome | Descartado |

Foram usados servidores e dados fictícios, em um perfil temporário. Outros navegadores não foram testados.

**Ações com sessão precisam provar a origem.** O navegador envia `Sec-Fetch-Site`, que a página não consegue mudar, e só `same-origin` é aceito. Sem ele, `Origin` precisa ser igual ao endereço da aplicação. Sem os dois, 403. Quem não tem cookie, como o PowerShell, segue como antes.

## Classificação das rotas

**Classificar não é proteger.** A tabela diz quem *poderá* usar cada rota. A proteção existe quando o `SessionGuard` for ligado, na 4.2.2, usando esta mesma tabela.

| Classe | Rotas |
| --- | --- |
| Pública | `/`, `/convite`, `/static`, `/health`, `/ready`, `/convites/consulta`, `/convites/aceite`, `/auth/bling/callback` |
| Comercial | `/auth/bling/connect`, `/auth/bling/status`\*, `/auth/bling/tools`, `/pedidos/vendas`, `/pedidos/vendas/situacoes`\*, `/pedidos/vendas/total`, `/pedidos/vendas/{id_pedido}`, `/chat` |
| Desenvolvimento | `/docs`, `/docs/oauth2-redirect`, `/redoc`, `/openapi.json` |
| Qualquer sessão; sessão pronta | Nenhuma ainda. Servirão para sair e para a própria conta |

\* A página chama sozinha, então não prolonga a sessão.

**Para criar uma rota:** acrescente-a em `app/route_rules.py`, com a classe e o motivo. Sem isso, a API não inicia e diz qual rota falta.

| Também impede o início | Por quê |
| --- | --- |
| Classificação de uma rota que não existe mais | A tabela deixaria de ser confiável |
| Duas rotas com o mesmo método e caminho | Uma esconderia a outra |
| A mesma rota incluída em dois caminhos | A conferência não saberia qual regra usar |
| `add_route` que exija sessão | Não passa pelas dependências do FastAPI |
| Aplicação montada, exceto a pasta `app/static` | Responde sozinha por tudo abaixo dela |
| WebSocket, rota por domínio, `app.frontend()` ou tipo desconhecido | Sem tratamento definido |

- **Por que uma tabela, e não uma dependência global?** Nos testes com o FastAPI 0.165, a dependência global não alcançou a documentação, rotas avulsas nem aplicações montadas.
- **Por que reconhecer a rota pelo objeto?** Em routers aninhados, o FastAPI mostra o caminho sem o prefixo.
- **Um nome interno do FastAPI é usado**, em `_hidden_routes`: as páginas de `app.frontend()` não aparecem em `app.routes`, e não há forma pública de listá-las. O resto usa `iter_route_contexts`, que é público. Se o nome mudar, a API deixa de iniciar, e um teste acusa a incompatibilidade.
- **Fora da verificação:** middlewares, tratadores de erro e rotas criadas depois do início. Estas últimas são recusadas pelo `SessionGuard`.

## O que a 4.2.2 precisa garantir

### Conexão com o Bling

Hoje, qualquer pessoa que alcance a porta inicia a conexão, e a tentativa fica na memória, identificada só pelo `state`. O retorno do Bling chega em `127.0.0.1`, **sem o cookie**, que pertence a `bling-ai.localhost`. Por isso o vínculo com a pessoa é guardado no servidor, e não lido do retorno.

```mermaid
sequenceDiagram
    actor U as Proprietário
    participant A as API
    participant T as Tentativa, em memória
    participant P as PostgreSQL
    participant B as Bling
    U->>A: POST /auth/bling/connect, com a sessão
    A->>P: sessão pronta, proprietário e empresa configurada?
    A->>T: guarda state, sessão, pessoa e empresa
    A->>B: abre a autorização, com PKCE
    B-->>A: callback em 127.0.0.1: code e state, sem cookie
    A->>T: o state é o desta tentativa?
    A->>P: a mesma sessão ainda vale, com a mesma pessoa, empresa e perfil?
    A->>B: só então troca o code pelos tokens
    A->>P: confere de novo antes de aceitar a conexão
    A-->>U: redireciona para bling-ai.localhost
```

| Exigência | Como será garantida |
| --- | --- |
| Tentativa ligada a sessão, pessoa e empresa | `AuthorizationAttempt` guarda os três identificadores ao iniciar. Usa o `id` da sessão, porque o código pode mudar no meio |
| `state` e proteções do SDK | Continuam: `state` de uso único comparado em tempo constante, PKCE e a validação de `state` e `iss` pelo SDK |
| Sessão encerrada ou vencida durante a autorização | Conferida em `wait_for_authorization`, **antes** de o SDK trocar o código, e outra vez antes de marcar sucesso. Se não valer, `_discard_authorization` descarta os tokens |
| Perfil alterado no meio | O gatilho encerra a sessão, então a conferência anterior já recusa |
| Conexão de outra pessoa | O retorno nunca define quem é a pessoa: ela vem da tentativa. O Bling não informa à aplicação qual conta foi escolhida na tela dele; a página deve pedir que o proprietário confira |
| Compatibilidade com o Bling | O endereço de retorno registrado não muda. Em `127.0.0.1` continuam só o callback, `/health` e `/ready` |

- **Será preciso uma função nova no banco**, que confira uma sessão pelo `id` e o perfil de proprietário, em uma migração da 4.2.2. As funções atuais só aceitam o código.
- **Limites que continuam:** uma tentativa por processo, perdida se a API reiniciar, e tokens em memória (DT-02, DT-03). Com mais de um processo, o retorno pode cair no processo errado. Na hospedagem, a tentativa também precisará ficar presa ao navegador que a iniciou (DT-12).

### Critérios de aceite

1. `SessionGuard` instalado como dependência global, com a regra do proprietário ativo da empresa configurada. O teste `NotYetProtectedTests` passa a exigir o contrário.
2. Todas as rotas comerciais respondem 401 sem sessão e 403 para os demais perfis. Banco fora do ar responde 503, nunca acesso.
3. O login encerra a sessão anterior daquele navegador e sempre entrega um código novo. Sair apaga o cookie, mesmo que o código já tenha mudado em outra aba.
4. `bling-ai.localhost` aceito em `ALLOWED_HOSTS` e em `ACCESS_PUBLIC_URL`, e páginas abertas em `127.0.0.1` levadas para ele.
5. As exigências da conexão com o Bling, cada uma com um teste contra o Bling simulado.
6. Documentação da API desligada em produção.
7. Desenho das tentativas de login aprovado antes, com o teto de 100 falhas seguidas e sem trancar um proprietário único.
8. Cookie conferido no Chrome a partir das rotas reais.

## Limitações

| Limitação | Consequência |
| --- | --- |
| Sair com um código já trocado em outra aba | Não encerra a sessão, e a função responde que não havia nenhuma. A 4.2.2 apaga o cookie, que é o mesmo nas duas abas |
| Dois logins da mesma pessoa enquanto o custo do Argon2 é atualizado | O segundo pode ser recusado uma vez. Repetir resolve |
| Mudar o perfil derruba a sessão no meio do trabalho | Raro e intencional |
| A origem compara o esquema que a API recebe | Na hospedagem, o proxy precisa informar que a conexão é HTTPS, ou as ações da própria página serão recusadas |
| Uma consulta a mais por requisição | Veja a medição em [TESTING.md](TESTING.md#sessões) |
| Um banco restaurado pode ter vínculos e senhas antigos | [Quarentena](BACKUP.md#depois-de-restaurar), obrigatória antes de dados reais (DT-38) |

## Validar localmente

Usa um banco descartável, na porta 55432, e não lê o `.env`. Com o Docker Desktop aberto, na raiz do projeto:

```powershell
docker compose --env-file tests/integration/banco.env -p bling-ai-test up -d --wait
```

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests/integration -p "test_session*.py" -v
```

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_[rg]*.py" -v
```

```powershell
docker compose --env-file tests/integration/banco.env -p bling-ai-test down -v
```

O `-v` do último comando apaga só o volume de `bling-ai-test`. Para ver a verificação das rotas, comente uma linha de `RULES` em `app/route_rules.py` e tente iniciar a API: ela deve recusar e dizer qual rota falta. Desfaça em seguida.

## Conceitos

| Conceito | Explicação |
| --- | --- |
| Autenticação e autorização | A primeira responde quem é a pessoa; a segunda, o que ela pode fazer. Uma sessão pronta prova só a primeira |
| Sessão opaca | O cookie leva um número sem significado. Tudo o que ele representa fica no servidor |
| Rotação | Trocar o código e manter a sessão. Quem tiver copiado o anterior fica com um número inútil |
| Fixação de sessão | Alguém faz a vítima entrar usando um código que já conhece. Aqui, o servidor só aceita códigos que ele criou, e cria outro a cada login |
| Condição de corrida | Duas operações corretas que, ao mesmo tempo, dão um resultado errado |
| Impasse (*deadlock*) | Cada operação espera a trava da outra. A ordem única evita |
| Gatilho | Código que o banco executa quando uma linha muda, não importa quem a mudou |
| `SECURITY DEFINER` | Função que roda com o acesso de quem a criou. Permite uma operação sem dar acesso à tabela |
| Falhar fechado | Na dúvida, negar: rota desconhecida, etapa desconhecida ou banco fora do ar |

## Fontes

- NIST SP 800-63B-4, [sessões](https://pages.nist.gov/800-63-4/sp800-63b/session/). É referência; o projeto não declara conformidade.
- OWASP, [sessões](https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html) e [CSRF](https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html).
- [RFC 6265, seção 8.5](https://datatracker.ietf.org/doc/html/rfc6265): cookies não são separados por porta.
- PostgreSQL 18, [funções `SECURITY DEFINER`](https://www.postgresql.org/docs/18/sql-createfunction.html) e [travas](https://www.postgresql.org/docs/18/explicit-locking.html).
