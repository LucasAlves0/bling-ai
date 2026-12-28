# Sessões e classificação das rotas

O que é uma sessão no banco, quanto ela dura, quando termina e como as rotas são classificadas. A infraestrutura é da entrega 4.2.1; as rotas que a usam, da 4.2.2, estão em [AUTHENTICATION.md](AUTHENTICATION.md). Tudo de 23/12/2026, validado só com dados fictícios.

## Como funciona

```mermaid
sequenceDiagram
    actor U as Pessoa
    participant A as API
    participant P as PostgreSQL
    Note over U,P: Abrir
    U->>A: e-mail e senha
    A->>P: begin_sign_in: reserva a tentativa e devolve o hash da senha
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
| `email` | Senha conferida, e-mail ainda não comprovado | 4.2.3 |
| `second_factor`, `enrollment` | Falta o segundo fator, ou cadastrá-lo | 4.2.4 |
| `company` | Senha conferida, sem empresa escolhida | 4.2.1 |
| `ready` | Nenhuma pendência e vínculo ativo | 4.2.1 |

```mermaid
stateDiagram-v2
    [*] --> Email: senha certa, e-mail não comprovado
    Email --> Pendente: comprova, código novo
    Email --> Pronta: comprova, uma empresa
    Email --> Fator: comprova, e tem ou precisa do segundo fator
    Fator --> Pendente: código certo, código novo
    Fator --> Pronta: código certo, uma empresa
    Email --> Encerrada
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

**A etapa `email` nem mostra nome, empresas ou perfil.** Até ali, só se sabe que alguém conhece uma senha. A tabela `sessions` guarda a empresa única da pessoa, mas `read_session` não a devolve, e a rota responde só o e-mail e a situação do envio.

### Prazos

| Configuração | Padrão | Limites |
| --- | --- | --- |
| `ACCESS_SESSION_HOURS` | 12 h | 1 a 12 |
| `ACCESS_IDLE_MINUTES` | 30 min | 5 a 60 |
| `ACCESS_SELLER_IDLE_MINUTES` | 60 min | 5 a 60 |

- **Prazo total:** conta de quando a conferência da senha começou. Usar, trocar de empresa ou trocar de código não o recomeça. O banco recusa mais de 12 h, mesmo com a configuração errada.
- **Inatividade:** vale o perfil atual na empresa escolhida. Sem empresa, 30 min. O banco nunca aceita mais de 60.
- **O que conta como atividade:** só uma ação da pessoa. O que a página consulta sozinha está marcado na [tabela de rotas](#classificação-das-rotas).
- **A atividade é gravada no máximo uma vez por minuto**, inclusive com requisições simultâneas: só grava quem ainda encontra o horário que leu. As outras podem esperar a primeira terminar, mas não gravam. A sessão pode, então, vencer até um minuto antes. Trocar de empresa sempre grava.
- **O prazo é conferido depois de qualquer espera.** Se ele vencer enquanto a requisição aguarda uma trava, a resposta é `expired`.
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
| Quem administra encerra as sessões de alguém | As da pessoa **naquela** empresa e as que ainda não escolheram empresa |
| A pessoa encerra uma sessão, em Configurações, Segurança | Aquela |
| A pessoa troca o próprio e-mail | Todas as dela, menos a atual |
| Unidades ou permissões adicionais alteradas | Nenhuma: `Access` lê os valores atuais a cada operação |

- **Um gatilho encerra na mesma transação da mudança.** Ou as duas coisas ficam gravadas, ou nenhuma. Vale também para mudanças feitas à mão no banco.
- **Conferir o vínculo a cada leitura também é feito, mas não basta.** Sem encerrar, desligar e recontratar alguém no mesmo dia ressuscitaria a sessão antiga.
- **As sessões sem empresa também caem**, porque são de antes da mudança e poderiam escolher aquela empresa depois.
- **Outra empresa não é afetada.** Uma sessão aberta em B continua em B, mas precisa de um [novo login](#entrar-em-uma-empresa-depois-de-uma-mudança) para ir a A.
- **Ativar, trocar ou desativar o segundo fator** encerra as outras sessões da pessoa e mantém a que fez a mudança.
- **Redefinir a senha** encerra todas as sessões da pessoa, e **trocá-la já dentro**, todas menos a atual. As duas usam a mesma função interna, `end_sessions`.

## Sair

| Situação | Ainda dá acesso? | Sair responde | O que fica gravado |
| --- | --- | --- | --- |
| Ativa | Sim | `closed` | `signed_out` e o registro `session.closed` |
| Vencida por inatividade | Não | `expired` | `idle`, sem registro de saída |
| Vencida pelo prazo total | Não | `expired` | Nada: o prazo sozinho basta |
| Encerrada antes, pela pessoa ou por uma mudança no acesso | Não | `ended` | Nada muda, nem o motivo original |
| Inexistente | Não | `none` | Nada |

- **Sair nunca renova nem reabre uma sessão.** Repetir o pedido não cria outro registro.
- **Sair de todas** conta só as que ainda valiam. As vencidas ficam com o próprio motivo. Exige uma sessão válida: sem ela, há uma recusa explícita, porque "0 encerradas" pareceria um sucesso.
- **Uma mudança no acesso** também não registra como revogada uma sessão que já tinha vencido. O gatilho não conhece a configuração da aplicação, então cada sessão guarda, em `idle_minutes`, o limite que valia quando ela entrou na empresa. Esse valor só decide o motivo gravado; quem decide se a sessão vale é a configuração atual.

### Sair em uma aba enquanto outra troca de empresa

As abas dividem o mesmo cookie. Se uma troca de empresa, o código muda, e o pedido de saída da outra pode chegar com o código anterior. Apagar o cookie não bastaria: a sessão continuaria aberta no servidor.

```mermaid
sequenceDiagram
    participant A as Aba 1
    participant B as Aba 2
    participant P as PostgreSQL
    A->>P: trocar de empresa, com o código 1
    B->>P: sair, com o código 1
    Note over P: a saída encontra a sessão e espera a troca
    P-->>A: código 2
    P-->>B: closed: a mesma sessão, já com o código 2
    A->>P: qualquer uso do código 2
    P-->>A: ended
```

**A sessão guarda o hash dos últimos códigos trocados, cada um com a hora da própria troca.** Durante dois minutos, um deles serve **só para encerrar aquela sessão**. Não lê dados, não escolhe empresa, não prolonga nada e não começa uma saída geral.

| Escolha | Motivo |
| --- | --- |
| Dois minutos | Cobre com folga uma requisição em andamento. Depois disso, um código antigo que alguém tenha copiado não faz nada |
| Prazo por código | Com uma só data, cada troca nova prolongava os anteriores: um código trocado havia 4 minutos e meio ainda encerrava a sessão |
| Até cinco códigos | Trocas seguidas podem acontecer antes de a saída chegar. Os vencidos saem da lista na troca seguinte |
| Duas listas na própria sessão, `retired_token_hashes` e `retired_at` | Some junto com a sessão, inclusive na restauração de um backup. Uma tabela teria limpeza, permissões e travas próprias para no máximo cinco linhas |

| Alternativa | Por que não |
| --- | --- |
| Aceitar o identificador da sessão no pedido de saída | Ele aparece em logs. Quem o visse encerraria a sessão de outra pessoa |
| Uma parte do código que nunca muda, só para sair | Resolve sem janela de tempo, mas um código copiado poderia encerrar a sessão durante as 12 horas |
| Não trocar o código ao mudar de empresa | Perderia a proteção contra um código copiado antes |

**O risco que sobra:** quem copiou o código pode encerrar a sessão da pessoa nesses dois minutos. É um incômodo, não um acesso.

### Sair de todas exige o código atual

Encerrar as sessões dos outros aparelhos é um pedido mais forte, então um código já trocado não basta.

| Quando o pedido chega | Resposta |
| --- | --- |
| Com o código atual | Encerra todas e diz quantas |
| Com o código atual, enquanto outra aba troca de empresa | Encerra todas. O código é conferido **antes** de esperar a trava, e daí em diante vale o identificador da sessão |
| Com um código trocado há pouco | Recusa explícita (`CodeReplaced`). **Nada** é encerrado, nem a própria sessão |
| Sem sessão válida | Recusa explícita (`SessionIncomplete`) |

**O custo para a pessoa:** se outra aba terminou de trocar de empresa um instante antes, ela precisa pedir de novo. O navegador já tem o código novo, então a segunda tentativa funciona. A resposta nunca parece um sucesso.

## Entrar em uma empresa depois de uma mudança

**A regra:** para usar uma empresa, a senha precisa ter sido conferida **depois** da última mudança do vínculo com ela. Sem isso, uma sessão aberta em B entraria em A logo depois de uma recontratação ou promoção em A.

| O que acontece em A | Sessão em A | Sessão em B, usada em B | A sessão de B tenta ir para A |
| --- | --- | --- | --- |
| Promoção, inclusive para administrador | Encerrada | Continua | Pede nova autenticação |
| Rebaixamento | Encerrada | Continua | Pede nova autenticação |
| Desligamento | Encerrada | Continua | Recusa, igual à de uma empresa que não existe |
| Recontratação | Encerrada | Continua | Pede nova autenticação |
| Primeiro vínculo em A | — | Continua | Pede nova autenticação |
| Empresa desativada e reativada | Encerrada | Continua | Permite: nada mudou sobre a pessoa |
| Bloqueio e desbloqueio da pessoa | Encerrada | Encerrada | Não se aplica: todas caíram |
| Unidades ou permissões adicionais | Continua | Continua | Permite |

```mermaid
sequenceDiagram
    participant S as Sessão de Fábio, em B
    participant P as PostgreSQL
    participant H as Administração de A
    Note over S: senha conferida às 9h00
    H->>P: 10h00: Fábio vira administrador em A
    P->>P: access_since de A = 10h00
    S->>P: 10h05: quero ir para A
    P-->>S: reauthenticate: 9h00 não é depois de 10h00
    Note over S: continua em B, com o mesmo código
    S->>P: 10h06: novo login
    P-->>S: A liberada
```

### `access_since`

| | `access_since` | `updated_at` |
| --- | --- | --- |
| O que diz | Desde quando uma senha conferida vale para este acesso | Quando alguém editou a linha |
| Quem preenche | Só o gatilho `mark_access_change` | O código que faz a edição |
| Uma permissão adicional muda? | Continua igual | Muda |
| Uma alteração à mão no banco | Preenchido do mesmo jeito | Pode ficar esquecido |

- **Muda em:** criação, perfil diferente, desligamento, reativação e sessões encerradas por quem administra. `role = role` não conta. No último caso o acesso é o mesmo, mas uma sessão aberta em outra empresa não pode trazer a pessoa de volta sem a senha.
- **Ninguém escolhe o valor.** A API não tem permissão na coluna. Para quem tem, o gatilho ignora uma data menor e troca uma maior pela de agora: ela só avança.
- **O horário é o de depois da espera.** `now()` é o começo da transação. Se ela esperasse uma trava, um login feito nesse intervalo pareceria mais novo que a mudança. O gatilho usa `clock_timestamp()`, e o PostgreSQL só o executa depois de obter a linha.

### Quando a senha foi conferida

`password_confirmed_at` guarda o instante em que a conferência **começou**, devolvido por `begin_sign_in`. Antes, guardava o da gravação da sessão, e um login demorado parecia posterior a uma promoção feita no meio dele.

- **Mudança durante o login:** a sessão abre, mas sem aquela empresa, mesmo que seja a única. Escolhê-la pede nova autenticação.
- **Horários iguais:** nova autenticação. Não há como saber o que veio antes, e errar para esse lado custa só um login.
- **Um horário no futuro** é recusado pelo banco.
- **O limite dessa comparação:** a mudança é datada quando a linha é alterada, e não quando a transação termina. Uma senha digitada nesse intervalo, de milissegundos nas operações da aplicação, vale para o perfil novo.

### A resposta `reauthenticate`

- **Não muda a sessão:** empresa, código, prazos e atividade continuam iguais. A tentativa fica na trilha, como recusada.
- **Só aparece para quem tem um vínculo ativo** na empresa pedida. Desligado, empresa alheia, desativada ou inexistente continuam com a mesma recusa de antes.
- **`session_step` repete a comparação** a cada leitura, para o dia em que o gatilho de revogação falhar.
- **Senha suspensa encerra quem ainda estava entrando.** Nas etapas `second_factor` e `enrollment`, sem o segundo fator apresentado, a etapa passa a ser `ended`. Quem já tinha terminado de entrar continua ([motivo](ACCOUNT_SECURITY.md#tentativas-demais)).
- **Senha digitada no aceite do convite:** não atualiza nenhuma sessão, porque a página do convite não recebe nenhuma. No futuro, poderá abrir uma **nova**, depois do e-mail comprovado e do segundo fator, quando exigidos.
- **Segundo fator:** a mesma comparação vale para `factor_confirmed_at`, se a empresa de destino exigir o fator. [Exemplos](ACCOUNT_SECURITY.md#obrigação-da-conta-e-sessões-já-abertas).
- **Custos e curadoria** não pedem isto a quem os recebe: são lidos a cada operação e valem na hora. A senha recente é exigida de quem concede ([regras](ACCESS.md#quando-uma-mudança-de-acesso-vale)).

### Vínculos que já existiam

A migração `0012` preenche todos com o instante dela. O banco não sabe quando cada um mudou: `updated_at` também muda em outras edições, e usar `created_at` afirmaria que nada mudou desde então.

**O efeito: atualizar encerra todas as sessões abertas**, com o motivo `access_changed`, e cada pessoa entra de novo. As que já tinham vencido continuam registradas como vencidas. Aplique a migração com a API parada.

| Alternativa | Por que não |
| --- | --- |
| Uma data muito antiga | Deixaria uma sessão antiga entrar em um vínculo que mudou ontem |
| Marcar, em cada sessão aberta, as empresas bloqueadas | Dependeria de alcançar todas as sessões, e não cobriria o primeiro vínculo |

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
        integer epoch "trocas de empresa; só um gatilho muda"
        timestamptz created_at
        timestamptz expires_at "até 12 h depois"
        timestamptz last_activity_at
        timestamptz password_confirmed_at "início da conferência"
        timestamptz ended_at "vazio enquanto aberta"
        varchar end_reason "signed_out, all_signed_out, access_changed, idle"
        bytea[] retired_token_hashes "até 5, só para sair"
        timestamptz[] retired_at "a hora de cada um"
        smallint idle_minutes "limite ao entrar na empresa"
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
| Mais de cinco códigos anteriores, ou um código sem a hora da troca | Regra `CHECK` |

Há um índice nas sessões abertas por pessoa, usado pelos gatilhos, outro no prazo, usado pela limpeza, e outro nos códigos anteriores, usado ao sair. `last_activity_at` não tem índice, porque muda com frequência.

**Limpeza:** cada login apaga até 100 sessões vencidas há mais de 24 h. Não depende de agendador. Sem logins, as linhas ficam, mas já não valem nada.

### Trilha da conta

`account_events` é separada de `audit_events` porque a pessoa é global: antes de escolher uma empresa não haveria onde registrar, e uma empresa não pode ver a atividade da pessoa em outra.

| Ação | Quando |
| --- | --- |
| `session.opened` | Login ou confirmação da senha. `denied` se a senha foi recusada |
| `session.company_chosen` | Escolha ou troca de empresa. `denied` se a empresa for recusada |
| `session.closed`, `session.all_closed` | A pessoa saiu de uma sessão que ainda valia, ou de todas |
| `session.revoked` | Encerrada por uma mudança no acesso. A correlação é a mesma do registro na trilha administrativa |

- **Não há campo** para nome, e-mail, endereço de rede, navegador ou texto livre. Código, hash e senha nunca entram.
- **Só aceita acréscimos**, com o mesmo gatilho de `audit_events`. A API não lê, não altera e não apaga; só acrescenta, por meio das funções. O administrador do banco consegue desligar o gatilho (DT-33).
- **Apagar uma sessão não apaga a trilha:** `session_id` não é uma chave estrangeira.
- **Uma operação desfeita não deixa registro:** a trilha é gravada na mesma transação.
- **Vencimentos não são registrados**, porque dariam volume sem informação nova. A senha errada para um e-mail sem conta fica só no log e em `password_attempts`: não há pessoa a quem ligar o registro.
- **Retenção:** ainda sem prazo (DT-33). Nenhuma tela mostra esta trilha; a da página é a [administrativa](TEAM.md#registro).

## Funções e permissões

A API não tem **nenhuma** permissão nas duas tabelas. Ela só chama as funções abaixo, que rodam com o acesso da dona (`SECURITY DEFINER`), com `search_path` vazio e execução retirada de `PUBLIC`:

| Função | Recebe | Devolve |
| --- | --- | --- |
| `open_session` | E-mail, hash da senha **já conferida**, hash renovado, hora da conferência, hash do código, hash do código que o navegador já tinha, se ele ainda precisa valer, empresa desejada, horas e limites de inatividade | Etapa; nada, se a senha ou a conta mudou |
| `read_session` | Hash do código, se conta como atividade, limites de inatividade | Etapa, sessão, pessoa, empresa, contagem, perfil e prazo |
| `choose_company` | Hash do código atual e do novo, empresa | `ready`, `refused`, `reauthenticate` ou o motivo de a sessão não valer |
| `close_session` | Hash do código, atual ou recém-trocado, e limites de inatividade | `closed`, `expired`, `ended` ou `none` |
| `close_all_sessions` | Hash do código **atual** e os mesmos limites | A etapa de quem pediu, ou `replaced`, e quantas foram encerradas |
| `begin_sign_in` | E-mail | A espera, ou o hash guardado e a hora da reserva |
| `begin_reauthentication` | Hash do código | O mesmo, para quem está naquela sessão, e o e-mail dela |
| `refuse_password` | Uso, e-mail e a hora da reserva | A nova espera, e se passou de 100 recusas |
| `own_sessions` | Hash do código | As sessões abertas da pessoa, com o [apelido](PROFILE.md#o-apelido-identifica-a-sessão-e-não-o-aparelho) e sem código nem hash |
| `label_session` | Hash do código e o apelido | A etapa. Só muda a sessão que pede, se estiver `ready` |
| `close_own_session` | Hash do código e o identificador de outra sessão da mesma pessoa | `closed` ou `gone`, a mesma resposta para uma sessão alheia |
| `close_member_sessions` | Pessoa. A empresa e quem pede vêm do contexto da transação | Quantas foram encerradas nesta empresa |
| `session_holds` | Sessão e contagem | Se ela ainda é a da pessoa e da empresa desta transação |
| `session_access` | Sessão, pessoa, empresa e contagem | Perfil, adicionais e unidades ativas; tudo vazio se a sessão não estiver pronta nessa empresa |

- **`open_session` exige o hash da senha conferida.** Uma rota com defeito não abre uma sessão só com o e-mail de alguém.
- **`choose_company` é a única que recebe uma empresa do navegador.** Empresa alheia, desativada e inexistente têm a mesma resposta.
- **`session_to_leave` é o único lugar que aceita um código já trocado**. `close_all_sessions` só a usa para explicar a recusa.
- **Internas, sem acesso para ninguém:** `session_step`, `session_is_idle`, `session_to_leave`, `end_sessions`, `record_account_event`, `revoke_sessions`, `mark_access_change`, `reserve_password` e `clear_password_refusals`.
- **Row-Level Security sem nenhuma regra:** se uma migração futura conceder leitura à API por engano, ela verá zero linhas.
- **Worker:** nada. **Backup:** lê, porque o `pg_dump` exige isso mesmo sem copiar os dados.

**Limite que permanece:** quem controlar a API executa essas funções e pode informar outra pessoa a `company_transaction` ([detalhes](ACCESS.md#limites-desta-proteção)).

## Em que empresa a aba está

O cookie é do navegador inteiro; o que uma aba mostra, só dela. Antes, uma aba parada na empresa A escrevia na empresa B assim que outra aba entrava em B, porque o cookie já era o da nova. E voltar a A devolvia a autorização a tudo o que tinha começado antes da ida.

- **A sessão conta as trocas de empresa** em `sessions.epoch`. Só um gatilho o muda, sempre para cima. Ir e voltar são duas trocas.
- **`GET /sessao` devolve um `contexto`**: um resumo da sessão, da pessoa, da empresa e dessa contagem. Não é um segredo nem um código de acesso, e sozinho não abre nada.
- **A aba o apresenta em cada pedido**, no cabeçalho `Teseu-Contexto`. O guard compara antes da permissão, da consulta e de qualquer efeito. Diferente ou ausente: 409, `contexto_mudou`, e a página pergunta de novo onde está.
- **Cada transação confere outra vez**, na mesma consulta que lê o vínculo (`session_holds`, em `load_access`). Vale para o que demora: uma resposta sendo escrita, uma consulta ao Bling ou uma conexão que esperava o retorno.
- **A página recusa o que é de outra geração**, e não só de outra empresa: ir a B e voltar a A, ou sair e entrar de novo, deixa a pessoa e a empresa iguais. Vale para a resposta, a recusa, a queda da conexão, a transmissão no meio e o envio de um arquivo (`holdContext`, em `app/static/http.js`). O servidor pode ter feito o que foi pedido; por isso a página diz para conferir, e não que falhou.
- **Uma sessão nova na mesma empresa também é outra geração**, como ao confirmar a senha. O pedido que esperava a senha é repetido na sessão nova. O que estava a caminho é descartado, e a página diz de novo em qual computador está.
- **O que espera a pessoa ou o navegador confere de novo antes de agir.** Um pedido novo leva a geração de agora, e por isso passaria pela conferência do servidor. É o caso da permissão de avisos ([como](OFFERS.md#avisos-do-navegador)).
- Avisar as outras abas pelo navegador continua, para a tela mudar logo. **A segurança não depende desse aviso.**

**Rotas sem contexto** são três, cada uma com o motivo em `app/route_rules.py`: `GET /sessao`, que o informa; o conteúdo de um arquivo próprio, que o navegador abre por um link; e a confirmação de um aviso do navegador, que não tem aba. As duas últimas só alcançam o que é da pessoa na empresa atual.

**Onde fica o corte.** A conferência vale para o instante em que é feita, no começo de cada transação. Uma troca confirmada depois dele não desfaz a transação curta que já começou: é como se ela tivesse terminado antes da troca. Nenhuma transação fica aberta durante uma consulta externa, e a conferência se repete depois dela. O que já foi mostrado ou enviado ao Bling não volta.

**Isto não é a aprovação da empresa.** Desligar o assistente ou um modelo é outra contagem, da empresa ([como](ASSISTANT.md#quem-decide-o-quê)). As duas são conferidas.

| O que não acompanha a troca | Por quê |
| --- | --- |
| Analisar um arquivo enviado, avaliar uma venda | Trabalho da empresa, autorizado quando foi pedido. O worker confere a empresa, e o resultado só aparece para quem tem acesso a ela |
| Fechar um gasto, devolver uma vaga de resposta | Encerra o que já aconteceu. Sem isso, a empresa ficaria com uma reserva presa |
| Uma página aberta antes da atualização para esta versão | Não manda o contexto e recebe 409 até ser recarregada |

## Concorrência

Toda função trava as linhas na **mesma ordem**: pessoa, vínculos, empresas, sessões e, por último, tentativas e credencial. É a ordem do aceite de convites. Duas operações que seguem a mesma ordem esperam uma pela outra; em ordens diferentes, cada uma poderia ficar esperando a outra para sempre.

| Ao mesmo tempo | O que acontece |
| --- | --- |
| Duas trocas com o mesmo código | Uma vence. A outra não encontra mais o código |
| Escolher a empresa e ser desligado dela | Se o desligamento vier antes, a escolha encontra a sessão encerrada. Se vier depois, ele encerra a sessão que acabou de entrar |
| Login e bloqueio da conta, troca de senha ou desligamento | O login espera e confere tudo de novo |
| Senha em conferência e promoção | A sessão abre sem aquela empresa |
| Sessão antiga de B indo para A e promoção em A | A escolha espera, compara as datas e pede nova autenticação |
| Sair e escolher a empresa | Se a saída vier antes, a escolha encontra a sessão encerrada. Se vier depois, encerra a sessão com o código novo |
| Sair em duas abas | Uma encerra. A outra responde `ended`, sem um segundo registro |
| Sair e ser desligado | Vale o primeiro. O motivo gravado não muda |
| Sair de todas e uma troca de código | A sessão com o código novo também é encerrada. Se a troca terminou antes do pedido, recusa explícita |
| Sair de todas e um login | Se o login terminar antes, é encerrado. Se tiver de esperar a saída, abre depois dela e continua |
| Inatividade vencida e um clique | Vale o que foi gravado primeiro |
| Duas requisições gravando a atividade | Só uma grava |
| Prazo vencido durante a espera | `expired` |
| Revogação durante uma consulta | A consulta em andamento termina. A próxima é recusada |
| Troca de empresa, inclusive de ida e volta, durante uma resposta ou consulta | Nada é mostrado nem guardado. O gasto já feito é fechado |
| Perfil alterado depois da conferência e antes da consulta | `company_transaction` lê o vínculo de novo e usa o atual |

`tests/integration/test_session_concurrency.py` executa cada caso com uma conexão parada de verdade em uma trava, e não por sorte. Um deles usa outro processo, com configuração e conexões próprias.

Ler uma sessão não espera nenhuma trava, a não ser no instante de gravar a atividade ou a inatividade.

## Cookie e endereço local

`__Host-sessao`, com `Secure`, `HttpOnly`, `SameSite=Lax`, `Path=/`, sem `Domain` e sem data.

| Atributo | O que faz |
| --- | --- |
| `__Host-` | Prefixo do nome. O navegador recusa o cookie se faltar `Secure` ou `Path=/`, ou se houver `Domain`. **Não exige** `HttpOnly` nem `SameSite` |
| `Secure` | Só viaja por HTTPS. O Chrome abre exceção para `localhost`, nomes `.localhost` e `127.0.0.1` |
| `HttpOnly` | Configuração à parte: o JavaScript da página não o lê |
| `SameSite=Lax` | Configuração à parte: não acompanha ações, imagens nem formulários `POST` de outros sites. Acompanha a navegação até **o mesmo host** que criou o cookie |
| Sem data | É descartado ao fechar o Chrome, a não ser que ele esteja configurado para continuar de onde parou |

**A volta do Bling tem dois passos, e só o segundo leva o cookie:**

1. O Bling redireciona para `http://127.0.0.1:8000/auth/bling/callback`. É outro host, então o cookie de `bling-ai.localhost` **não vai**, seja qual for o `SameSite`. A tentativa é reconhecida pelo `state`, no servidor.
2. A API redireciona para `http://bling-ai.localhost:8000`. É o host do cookie, e a navegação começou em outro site: com `Lax` ele vai; com `Strict` não iria, e a pessoa pareceria ter saído.

**Origem, host e porta.** A origem reúne esquema, host e porta: `http://bling-ai.localhost:8000`. Cookies ignoram a porta e olham só o host. Por isso, outro programa em `127.0.0.1:3000` receberia um cookie criado em `127.0.0.1:8000`.

A página abre em **`http://bling-ai.localhost:8000`**, sem mudar o Windows. A API continua escutando só em `127.0.0.1`.

| Teste no Chrome 159 para Windows, em 23/12/2026 | Resultado |
| --- | --- |
| Cookie em `http://bling-ai.localhost:8000` | Aceito, e reenviado nas requisições seguintes |
| Sem `Secure`, com `Domain` ou com outro `Path` | Recusado |
| Leitura por JavaScript | Não aparece |
| Enviado a `127.0.0.1`, `localhost`, outro nome `.localhost` ou `sub.bling-ai.localhost` | Não |
| Enviado a **outra porta** de `bling-ai.localhost` | **Sim** (DT-39) |
| Ação, imagem ou formulário de outro site | Sem cookie |
| Navegação de outro site até `bling-ai.localhost` | Com cookie |
| Volta em cadeia, passo 1: outro site redireciona para `127.0.0.1` | Sem cookie |
| Volta em cadeia, passo 2: `127.0.0.1` redireciona para `bling-ai.localhost` | Com cookie em `Lax`; sem cookie em `Strict` |
| Remoção sem os mesmos atributos | **Não apaga.** Com eles, apaga |
| Fechar e reabrir o Chrome | Descartado |

Foram usados servidores e dados fictícios, em um perfil temporário. Outros navegadores não foram testados.

**Ações com sessão precisam provar a origem.** O navegador envia `Sec-Fetch-Site`, que a página não consegue mudar, e só `same-origin` é aceito. Sem ele, `Origin` precisa ser igual ao endereço da aplicação. Sem os dois, 403. Quem não tem cookie, como o PowerShell, segue como antes.

## Classificação das rotas

A tabela diz quem pode usar cada rota, e o `SessionGuard` a aplica a cada requisição, como dependência global. [O caminho de uma requisição](AUTHENTICATION.md#quem-alcança-cada-rota).

| Classe | Rotas |
| --- | --- |
| Pública | `/`, `/convite`, `/confirmar-email`, `/novo-email`, `/static`, `/health`, `/ready`, `/convites/consulta`, `/convites/aceite`, `/auth/bling/callback`, `POST /sessao` |
| Empresa: com a [permissão da rota](ACCESS.md#como-uma-operação-é-autorizada) | `/auth/bling/connect`, `/auth/bling/cancel`, `/auth/bling/disconnect`, `/auth/bling/status`\*, `/auth/bling/tools`, `/integracoes`\*, `/integracoes/bling/verificacao`, `/pedidos/vendas`, `/pedidos/vendas/situacoes`\*, `/pedidos/vendas/total`, `/pedidos/vendas/{id_pedido}`, `/chat`, `/equipe/*` |
| Entrada: só nas etapas que a regra lista | `GET /sessao`\* (todas); `/sessao/fator` (`second_factor`); `/sessao/fator/cadastro` e `/ativacao` (`enrollment`, `ready`); `/sessao/fator/codigos` e `/remocao` (`ready`); `/sessao/fator/codigos/guardados` (`company`, `ready`); `/sessao/email/envio` e `/sessao/email/confirmacao` (`email`); `/sessao/empresa`, `/sessao/confirmacao`\*\*, `/sessao/abertas` e `/sessao/novo-email` (`company`, `ready`) |
| Saída | `/sessao/saida`, `/sessao/saida-geral` |
| Desenvolvimento | `/docs`, `/docs/oauth2-redirect`, `/redoc`, `/openapi.json`. Não existem em produção |
| Sessão pronta | Nenhuma ainda |

\* A página chama sozinha, então não prolonga a sessão.
\*\* Também não prolonga: uma senha errada não pode dar mais tempo.

**Para criar uma rota:** acrescente-a em `app/route_rules.py`, com a classe e o motivo. Uma rota da empresa diz também a permissão. Uma rota da entrada também lista as etapas em que serve, para que uma etapa nova não ganhe acesso a nada por engano. Sem isso, a API não inicia e diz qual rota falta.

| Também impede o início | Por quê |
| --- | --- |
| Classificação de uma rota que não existe mais | A tabela deixaria de ser confiável |
| Duas rotas com o mesmo método e caminho, inclusive `HEAD` | Uma esconderia a outra |
| Uma regra de `HEAD` para uma rota que também atende `GET` | É a mesma função: não pode ter duas classificações |
| A mesma rota incluída em dois caminhos | A conferência não saberia qual regra usar |
| `add_route` que exija sessão | Não passa pelas dependências do FastAPI |
| Uma rota de saída que não seja `POST` | A origem só é conferida em ações |
| Aplicação montada, exceto a pasta `app/static` | Responde sozinha por tudo abaixo dela |
| WebSocket, rota por domínio, `app.frontend()` ou tipo desconhecido | Sem tratamento definido |

### A classe da saída

`SessionGuard` lê a sessão antes de liberar uma rota, e `read_session` não reconhece um código já trocado. Com a classe "qualquer sessão", a saída que chegasse durante uma troca de empresa receberia 401 **sem alcançar** a função que saberia encerrá-la. Isso foi reproduzido: 401, e a sessão continuava aberta.

A classe `leaving` resolve sem tornar a rota pública:

| Controle | Quem garante |
| --- | --- |
| Classificação explícita | `app/route_rules.py`; a API não inicia sem ela |
| Só `POST` | Conferido ao iniciar |
| Origem comprovada, contra CSRF | `SameOriginMiddleware`, em toda ação que traga o cookie |
| Banco disponível | `SessionGuard`: 503, e nunca um sucesso falso |
| Nenhuma identidade | `SessionGuard` não preenche `request.state.session`, então a rota não alcança dados de uma empresa |
| O código vale para sair | `close_session` ou `close_all_sessions`, no banco |

**`HEAD`** pede só os cabeçalhos de uma página. A conferência usa exatamente o método verificado ao iniciar, sem converter um no outro:

| Como a rota foi criada | Regra de `HEAD` |
| --- | --- |
| `GET` pelos routers do FastAPI | Não existe: a resposta é 405 |
| `GET` por `add_route`, como a documentação da API | A de `GET`. O Starlette acrescenta `HEAD` sozinho |
| `GET` e `HEAD` na mesma rota | A de `GET` |
| `HEAD` em uma rota separada | A própria, com uma linha `HEAD /caminho` na tabela |

- **Por que uma tabela, se há uma dependência global?** Nos testes com o FastAPI 0.165, a dependência não alcançou a documentação, rotas avulsas nem aplicações montadas. A tabela acusa essas rotas ao iniciar.
- **Por que reconhecer a rota pelo objeto?** Em routers aninhados, o FastAPI mostra o caminho sem o prefixo.
- **Um nome interno do FastAPI é usado**, em `_hidden_routes`: as páginas de `app.frontend()` não aparecem em `app.routes`, e não há forma pública de listá-las. O resto usa `iter_route_contexts`, que é público. Se o nome mudar, a API deixa de iniciar, e um teste acusa a incompatibilidade.
- **Fora da verificação:** middlewares, tratadores de erro e rotas criadas depois do início. Estas últimas são recusadas pelo `SessionGuard`.

### Critérios que a 4.2.2 cumpriu

Definidos na 4.2.1, antes da implementação. "Navegador" é a página real no Chrome, com um banco descartável.

| Critério | Onde é demonstrado |
| --- | --- |
| Toda rota protegida: 401 sem sessão, 403 para os demais perfis, 503 sem o banco | `RealRoutesTests` em `tests/test_guard.py`; `ProtectionTests` em `tests/integration/test_session_routes.py`; navegador |
| Entrar encerra a sessão anterior daquele navegador e entrega um código novo | `ReplacementTests`, `EnteringTests` |
| Um endereço só, e páginas de `127.0.0.1` levadas para ele | `HttpSecurityTests` em `tests/test_app.py` |
| Conexão com o Bling presa à sessão, com cada exigência testada contra o Bling simulado | `ConnectionOwnerTests` em `tests/test_mcp_flow.py` e em `tests/integration/test_session_routes.py`; navegador |
| Documentação desligada em produção | `tests/test_route_rules.py` |
| Tentativas limitadas, sem trancar um proprietário único | `AttemptTests` em `tests/integration/test_sign_in.py` |
| Cookie das rotas reais; várias abas; saída atrasada que não apaga um login posterior | Navegador; `tests/ui/auth.test.mjs`, com as respostas nas duas ordens |
| Teste integrado de rota, guard, cookie, troca de código e banco | `LeavingTests` em `tests/integration/test_session_routes.py` |

## Limitações

| Limitação | Consequência |
| --- | --- |
| Resposta da troca de empresa perdida na rede | O navegador fica com o código anterior, e ninguém recebe o novo. Por dois minutos ainda dá para sair. Depois, a sessão fica sem uso e vence por inatividade |
| Dois logins da mesma pessoa enquanto o custo do Argon2 é atualizado | O segundo pode ser recusado uma vez. Repetir resolve |
| Mudar o perfil derruba a sessão no meio do trabalho | Raro e intencional |
| Uma transação a mais por requisição | De 3 a 7 ms neste computador. Veja [Desempenho](#desempenho) |
| Outro programa que use `bling-ai.localhost` neste computador | Receberia o cookie, em qualquer porta (DT-39) |
| Um banco restaurado pode ter vínculos e senhas antigos | [Quarentena](BACKUP.md#depois-de-restaurar): o banco restaurado recusa a aplicação até a revisão terminar |

## Desempenho

Medido em 23/12/2026, no computador de desenvolvimento, com o banco no Docker para Windows e dados sintéticos. Medianas em milissegundos; entre parênteses, o valor que 95% das vezes não foi ultrapassado:

| Operação | 100 sessões | 10 mil | 100 mil |
| --- | --- | --- | --- |
| Transação simples (`SELECT 1`) | 3,1 (3,7) | 6,3 (7,3) | 3,2 (3,9) |
| Conferir a sessão | 3,6 (5,3) | 7,0 (8,4) | 3,7 (4,9) |
| Conferir e gravar a atividade | 5,9 (6,2) | 9,3 (10,8) | 5,9 (6,3) |
| Entrar, com o Argon2id | 26,6 (28,3) | 45,2 (53,1) | 26,6 (55,6) |
| Escolher a empresa | 4,8 (5,4) | 9,2 (11,3) | 5,1 (6,0) |
| Sair | 5,3 (6,6) | 8,6 (10,0) | 4,9 (5,7) |
| Sair de todas, com 5 abertas | 6,6 (8,3) | 10,8 (12,0) | 7,6 (10,8) |
| Listar pedidos, com o Bling simulado | 6,5 (9,5) | 9,4 (10,6) | 8,8 (10,4) |
| A mesma rota, sem a proteção | 1,0 (1,7) | 1,3 (2,0) | 1,2 (1,8) |

- **O tempo não cresce com a tabela.** As diferenças entre colunas são da máquina, que alternou entre dois ritmos durante a medição: a transação simples variou junto.
- **Conferir a sessão custa cerca de 0,5 ms** além de uma transação vazia. O resto dos 3 a 7 ms é o preço de qualquer transação neste ambiente.
- **Dez pedidos ao mesmo tempo:** de 200 a 370 por segundo, com o processo da API usando um núcleo inteiro. As cinco conexões bastaram. O limite foi o processador, não o banco.
- **Dois logins ao mesmo tempo:** cerca de 30 por segundo. É o teto dos dois cálculos de senha.
- **Memória:** a API ficou em 145 MB. **Espaço:** 100 mil sessões ocupam 17 MB, e os índices, mais 14 MB.

**Um problema encontrado pela medição.** A limpeza que acompanha cada login comparava o prazo com `clock_timestamp()`, e o PostgreSQL não usa um índice nesse caso: cada login lia a tabela inteira. Com o horário em uma variável, usa:

| Sessões guardadas | Antes | Depois |
| --- | --- | --- |
| 100 | 0,6 ms | 0,6 ms |
| 10 mil | 1,7 ms | 0,9 ms |
| 100 mil | 10,2 ms | 1,1 ms |

**Índices.** Os três usados ao entrar, conferir e encerrar apareceram nos planos. O dos códigos trocados só serve a uma saída durante uma troca, e não foi usado nesta medição.

**Consulta a observar:** a limpeza de `password_attempts` não tem índice. Com 100 mil e-mails diferentes tentados no mesmo dia, cada tentativa passa de 2,7 para 9,8 ms; com um índice, 2,6 ms. Em uma loja a tabela tem poucas linhas, então ele não foi criado.

**O que a medição não diz:** foram um computador e um processo, sem rede entre a API e o banco. Meça de novo na hospedagem.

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
