# Acesso, perfis e isolamento

Como o Teseu decide quem pode fazer o quê, e em qual empresa. Este documento cobre a entrega 4 inteira e separa o que já existe do que é plano.

> **Os perfis valem em todas as rotas e no chat** desde a 4.3. Gerentes e vendedores ainda não veem pedidos: o Bling não informa a unidade de cada um, e mostrar os da empresa toda seria dar mais do que o perfil permite ([por quê](#pedidos-do-bling)).

| Parte | Estado |
| --- | --- |
| Perfis, permissões adicionais e a regra do último proprietário | Existe |
| Autorização central em `app/access/` | Existe, em uso nas rotas, no chat e nos comandos |
| Isolamento entre empresas no banco | Existe |
| Trilha administrativa | Existe, com tela (4.4) |
| Primeiro proprietário, unidades, convites e página de aceite | Existe (4.1, aceita em 23/12/2026). Emissão por comando local ou, desde a 4.4, pela página; o link vai por e-mail |
| Sessões no banco, trilha da conta e classificação das rotas | Existe ([SESSIONS.md](SESSIONS.md)) |
| Regras e cálculo da senha, limite de tentativas | Existe, em uso no login, no aceite e nos comandos |
| Login na página e proteção de todas as rotas | Existe (4.2.2, aceita em 24/12/2026). [Como funciona](AUTHENTICATION.md) |
| E-mail comprovado | Existe (4.2.3, aceita em 24/12/2026). [Como funciona](AUTHENTICATION.md#confirmar-o-e-mail) |
| Segundo fator | Existe (4.2.4, aceita em 24/12/2026). [Como funciona](ACCOUNT_SECURITY.md) |
| Recuperação de senha | Existe (4.2.5, aceita em 24/12/2026). [Como funciona](ACCOUNT_SECURITY.md#recuperar-o-acesso) |
| Permissões e unidades aplicadas nas rotas e no chat | Existe (4.3, aceita em 24/12/2026). [Como funciona](#como-uma-operação-é-autorizada) |
| Gestão de pessoas, convites e unidades pela página | Existe (4.4, aceita em 24/12/2026). [Como funciona](TEAM.md) |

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
| Ver as vendas acompanhadas | empresa | empresa | suas unidades | as próprias, nas suas unidades |
| Ver faturamento | empresa | empresa | suas unidades | — |
| Ver os resultados das sugestões | empresa | empresa | suas unidades | — |
| Ver custos e margens | empresa | se liberado | se liberado, nas suas unidades | nunca |
| Ver compras, contas, notas fiscais, comissões e nomes de clientes e fornecedores | empresa | — | — | — |
| Curadoria | sim | se liberada | se liberada | se liberada |
| Usar o chat e receber recomendações | sim | sim | sim | sim |

- **Custos e margens:** só um proprietário libera.
- **Compras, financeiro, fiscal, clientes e comissões** são cinco permissões separadas, hoje só do proprietário e sem como liberar para outro perfil. Abrir alguma é uma decisão de Lucas.
- **Curadoria:** libera quem gerencia pessoas e já tem a permissão.
- **As permissões adicionais nascem desligadas** e somem quando o vínculo é desativado. Uma pessoa que volta não as recupera em silêncio.
- **O chat não amplia nada.** Ele só consulta o que a pessoa já pode ver.
- **O último proprietário ativo não pode sair, ser rebaixado nem desativado**, nem por dois pedidos ao mesmo tempo.

**Administrador e unidades**, por decisão do proprietário do projeto em 23/12/2026: ele consulta as unidades e o estoque de toda a empresa e define em quais unidades gerentes e vendedores atuam. Não cria, edita nem desativa unidades, não gerencia proprietários ou outros administradores e não altera os próprios privilégios.

A tabela está em `app/access/permissions.py`. `tests/test_access.py` a repete por extenso, para que uma mudança acidental falhe.

## Cadastrar a equipe

O primeiro proprietário nasce por um comando no computador do banco. Dali em diante, ele cuida da equipe [pela página](TEAM.md). Os comandos de `app.access` continuam existindo e seguem as mesmas regras. O roteiro completo está no [README](../README.md#cadastrar-a-equipe).

| Quem | Comando | Faz |
| --- | --- | --- |
| Quem opera o computador | `ops.access companies` | Lista as empresas, com a situação do proprietário e o identificador |
| | `ops.access create-company NOME --owner E-MAIL` | Cria a empresa e envia o convite do primeiro proprietário |
| | `ops.access activate EMPRESA --owner E-MAIL` | O mesmo, para uma empresa que já existe e está sem proprietário |
| | `ops.access reissue EMPRESA` e `cancel EMPRESA` | Envia outro link ou cancela o atual |
| | `ops.access first-password E-MAIL` | Primeira senha de um cadastro antigo ([quando usar](#cadastros-antigos-sem-senha)) |
| Proprietário | `app.access --login E-MAIL create-unit NOME` | Cria uma unidade |
| Proprietário ou administrador | `app.access --login E-MAIL invite E-MAIL --role PERFIL --unit NOME` | Emite um convite. Repita `--unit` para várias unidades |
| | `app.access --login E-MAIL pending` | Convites pendentes que a pessoa pode gerenciar, com a situação do envio |
| | `app.access --login E-MAIL cancel E-MAIL` e `reissue E-MAIL` | Cancela, ou envia outro link |

- **`ops.access` usa o papel de migração** e confere o servidor antes, como os outros comandos de `ops/`. Ele recusa uma empresa que já tem proprietário ativo, então não serve para tomar o lugar dele nem para recuperar senha.
- **`app.access` usa o papel da API e pede a senha a cada comando.** Vale o perfil daquele momento. A senha é digitada sem aparecer e nunca vai como argumento, que ficaria no histórico do terminal.
- **O link vai só por e-mail, para a pessoa convidada.** Nem o comando, nem quem convida, nem quem opera o computador o recebe. A mensagem se perdeu? Use `reissue`, que invalida a anterior.
- **O worker precisa estar em execução** para a mensagem sair. No uso local, ela aparece no [simulador](WORKER.md#e-mails), e só endereços `.example` são aceitos.
- **Quem usa `app.access` precisa ter confirmado o próprio e-mail.** Sem isso, o comando recusa e indica a página.

| Situação do envio | Significa |
| --- | --- |
| aguardando | Está na fila, ou o serviço falhou e haverá outra tentativa |
| enviado | O serviço de e-mail aceitou a mensagem. Não garante que ela chegou à caixa |
| falhou | O serviço recusou o endereço, ou as tentativas acabaram. Use `reissue` |
| desconhecido | Passou meia hora sem resposta. Confira o worker |

### Do link ao vínculo

```mermaid
sequenceDiagram
    actor E as Quem convida
    actor C as Pessoa convidada
    participant N as Página /convite
    participant A as Aplicação
    participant P as PostgreSQL
    participant W as Worker
    E->>A: comando, com e-mail e senha
    A->>P: convite e pedido de envio, na mesma transação
    A-->>E: "a mensagem está na fila", sem o link
    W->>P: grava o hash de um código que acabou de sortear
    W->>C: mensagem com o link
    C->>N: abre o link
    N->>N: guarda o código na memória e o tira do endereço
    N->>A: POST /convites/consulta
    A-->>N: empresa, perfil, unidades e validade
    Note over N,P: abrir não gasta o convite
    C->>N: nome e senha nova, ou senha atual
    N->>A: POST /convites/aceite
    A->>P: 1. reserva a tentativa: a espera começa a contar
    A->>A: 2. calcula ou confere a senha, sem transação aberta
    A->>P: 3. confere tudo de novo e grava o aceite ou a recusa, em uma transação
    Note over A,P: o aceite também comprova o e-mail
    A-->>N: aceito, sem abrir uma sessão
```

O código vai depois do `#` porque o navegador não envia essa parte ao servidor. Assim, ele não aparece em logs de acesso.

### Situações de um convite

```mermaid
stateDiagram-v2
    [*] --> pending: emitido
    pending --> accepted: aceito
    pending --> cancelled: cancelado
    pending --> replaced: reemitido
    pending --> expired: venceu e outro foi emitido
    pending --> locked: quinta recusa
```

Um convite vencido deixa de valer na hora, mesmo que a coluna ainda diga `pending`: quem decide é a data. Nada é apagado, e `replaces_id` liga o novo ao anterior.

Além disso, **um convite pendente deixa de valer enquanto algo de que ele depende não estiver mais de pé**: quem convidou foi desligado, bloqueado ou rebaixado; uma das unidades foi desativada; a empresa foi desativada; ou, na ativação, a empresa já tem proprietário.

**A página e a lista de quem convidou dizem a mesma coisa.** `pending` consulta a situação do momento, pela função `pending_states`, e mostra "não vale mais" quando for o caso. Só há uma diferença: se a pessoa já entrou na empresa por outro caminho, a lista avisa, e a página não. Avisar ali revelaria a quem tem o link que a conta existe.

### Quando algo falha no meio

| Falha | O que fica gravado | O que a pessoa vê |
| --- | --- | --- |
| Conexão, prazo de 20 s ou erro 5xx ao abrir | Nada | "Não foi possível abrir o convite agora", com **Tentar novamente**. O código continua só na memória da página |
| Servidor pede para esperar (429 ou 503 com `Retry-After`) | Nada | O botão mostra os segundos e volta sozinho. Quem tenta de novo é a pessoa |
| Queda entre a reserva e a conclusão | Só a espera. O convite continua com as mesmas tentativas | Não foi possível saber o resultado; ela decide se repete |
| Queda durante a conclusão | Tudo ou nada: é uma transação | O mesmo. Se tinha dado certo, a repetição responde que o convite já foi utilizado |
| Defeito inesperado no banco | Nada, e o log guarda a ocorrência | 500, e nunca a mensagem de identidade |

- **O aceite nunca é repetido sozinho**, porque a página não sabe se a primeira confirmação foi gravada.
- **O código é descartado** depois do aceite e quando o convite não serve mais. Ele não volta ao endereço nem vai para cookies, `localStorage` ou `sessionStorage`: ao recarregar, é preciso abrir de novo o link da mensagem.

| Prazo | Padrão | Variável |
| --- | --- | --- |
| Primeiro proprietário | 24 horas | `ACCESS_ACTIVATION_HOURS` |
| Demais convites | 72 horas | `ACCESS_INVITATION_HOURS` |
| Confirmação do e-mail | 24 horas | `ACCESS_EMAIL_LINK_HOURS` |

### Quem está aceitando

A pessoa escolhe na página se é seu primeiro acesso ou se já tem conta. A aplicação não diz qual é o caso, para que o link não sirva para descobrir quem tem cadastro.

| Situação do e-mail convidado | Primeiro acesso | Já tenho conta |
| --- | --- | --- |
| Sem cadastro | Cria a pessoa, a senha e o vínculo | Recusa |
| Tem senha, em qualquer empresa | Recusa: a senha não é trocada | Senha certa: cria só o vínculo |
| Cadastro antigo sem senha, só nesta empresa | Define a primeira senha e mantém o cadastro | Recusa |
| Cadastro antigo sem senha, ligado a outra empresa | Recusa: exige o [procedimento local](#cadastros-antigos-sem-senha) | Recusa |
| Pessoa bloqueada em todo o sistema | Recusa | Recusa, mesmo com a senha certa |

Todas as recusas têm a mesma resposta. Quem convida também não é avisado de que a pessoa participa de outra empresa.

### Quem volta à empresa

**Desligar de uma empresa** (`company_memberships.deactivated_at`) e **bloquear a pessoa** (`users.deactivated_at`) são coisas diferentes. A primeira afeta uma empresa e se desfaz com um novo convite aceito. A segunda vale para todas, e nenhum convite a desfaz.

Quem volta usa a mesma conta e a mesma senha. O perfil e as unidades são só os do convite novo. Custos, margens e curadoria voltam desligados. Um administrador não convida quem já foi proprietário ou administrador: isso cabe a um proprietário.

### Cadastros antigos sem senha

Quem foi cadastrado antes da 4.1 não tem senha. Um convite comum resolve quando a pessoa só existe na empresa que convida. Se ela estiver ligada a **outra** empresa, o convite é recusado: senão, uma empresa poderia criar a senha que abre a outra.

Nesse caso, com a pessoa presente e a identidade conferida, no computador do banco:

```powershell
.\.venv\Scripts\python.exe -m ops.access first-password pessoa@exemplo.com
```

A pessoa digita a senha duas vezes. O comando recusa quem já tem senha e quem está bloqueado, não muda perfil nem unidades, e registra `account.activated` na trilha de cada empresa dela.

## Senhas

| Regra | Valor | Origem |
| --- | --- | --- |
| Tamanho | De 15 a 128 caracteres. Um emoji conta como um | [NIST SP 800-63B-4](https://pages.nist.gov/800-63-4/sp800-63b/authenticators): mínimo de 15 quando a senha é o único fator, e máximo de pelo menos 64 |
| Composição | Nenhuma exigência de maiúscula, número ou símbolo | NIST: essas regras levam a padrões previsíveis |
| Troca periódica | Não há | NIST: só trocar diante de um indício de vazamento |
| Espaços, acentos e emojis | Aceitos, sem corte. O texto é normalizado (NFC) | NIST. Sem isso, o mesmo "ç" digitado em outro teclado poderia não conferir |
| Senha comum, sequência ou repetição | Recusada, com o motivo | NIST. A comparação é com a senha **inteira** |
| Igual ao e-mail, ao nome ou à empresa | Recusada. **Conter** um deles é permitido | NIST pede comparar a senha inteira, e não partes |
| Colar e usar gerenciador | Permitido; a página também mostra a senha, se a pessoa pedir | NIST |
| Cálculo | Argon2id, 64 MiB, 3 iterações, paralelismo 1 | [OWASP](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html): mínimo de 19 MiB, 2 iterações e paralelismo 1, em menos de um segundo |

**Por que 64 MiB e 3 iterações.** Medido no computador de desenvolvimento, em 23/12/2026, com a mediana de nove cálculos:

| Memória, iterações, paralelismo | Tempo |
| --- | --- |
| 19 MiB, 2, 1 (mínimo da OWASP) | 29 ms |
| 64 MiB, 2, 1 | 109 ms |
| **64 MiB, 3, 1** | **148 ms** |
| 128 MiB, 3, 1 | 299 ms |

A pessoa não percebe 150 ms, e quem roubar os hashes paga esse custo a cada palpite. No servidor de hospedagem, meça de novo. Ao mudar os valores, as senhas antigas continuam valendo e são recalculadas quando a pessoa entra ou informa a senha em um comando de `app.access`.

- **Dois cálculos por vez, até 16 na espera.** O resto recebe 503. Sem esse limite, muitos pedidos juntos esgotariam a memória. O limite vale por processo.
- **Conta inexistente custa o mesmo cálculo**, para que o tempo da resposta não diga se ela existe.
- **A senha não aparece** em logs, trilha, tracebacks, respostas nem mensagens de erro. A resposta 422 padrão do FastAPI repetiria o valor recusado; a aplicação retira esse campo em todas as rotas.
- **Nenhuma senha sai do computador.** A lista de senhas comuns [fica no projeto](#senhas-muito-usadas).

### Senhas muito usadas

A política recusa a senha que seja só uma palavra muito usada, mesmo repetida ou com números e sinais nas pontas: `Dragon!2024 !!!!`, por exemplo. Uma frase que contenha a palavra continua valendo. A regra é a mesma ao aceitar um convite, ativar o primeiro proprietário, trocar e redefinir a senha.

| Lista | Conteúdo |
| --- | --- |
| `app/access/common_passwords.txt` | 150 palavras em português e do projeto, escritas aqui |
| `app/access/known_passwords.txt` | 22 mil, tiradas do [zxcvbn 4.5.0](https://github.com/dwolfhub/zxcvbn-python), com licença [MIT](licenses/zxcvbn.txt) |

- **Por que o zxcvbn.** É mantido, tem licença clara e traz só as senhas, sem e-mails nem a origem de cada uma. Listas maiores de vazamentos foram descartadas: são coleções de credenciais de pessoas, sem licença para redistribuir.
- **O que sobra depois de 15 caracteres.** Das 30 mil senhas da fonte, só 31 têm esse tamanho. Por isso, o que se guarda é a palavra sem enfeites, que é o que a regra compara.
- **Custo.** 172 KB no projeto, cerca de 3 MB na memória e centésimos de milissegundo por senha, contra 150 ms do Argon2id.
- **Nenhuma consulta à rede.** Um teste falha se a política tentar abrir uma conexão.
- **Quem já tem uma senha fraca continua entrando.** Recusar no login deixaria a pessoa de fora sem aviso. A regra vale na próxima troca ou redefinição.
- **Atualizar:** `ops/common_passwords.py` confere o arquivo pelo SHA-256 e refaz a lista, sem executar nada dele.

### Tentativas

Estas regras são as do **convite**. As de entrar e confirmar a senha estão em [AUTHENTICATION.md](AUTHENTICATION.md#tentativas).

- **Cinco recusas por convite.** A quinta o encerra. A recusa é somada na conclusão, junto com o registro na trilha, então os dois números são sempre iguais.
- **Uma interrupção não é uma recusa.** Se a API ou o banco cair no meio, o convite continua valendo com as tentativas que tinha. O banco não aceita um convite pendente com cinco recusas, que ficaria preso.
- **A espera é contada antes de conferir a senha**, e uma interrupção também a aumenta. Ela limita os pedidos simultâneos e impede que derrubar conexões sirva para tentar sem parar. Quem interrompe também não recebe resposta sobre a senha.
- **A última tentativa em andamento é protegida.** A espera considera as recusas do próprio convite: com quatro, a tentativa seguinte abre 60 segundos em que nenhuma outra começa. Uma consulta ao banco é cortada em 30.
- **Por pessoa, a espera cresce:** a partir da terceira tentativa, 15 segundos, dobrando até 15 minutos. Some com a senha certa ou depois de 24 horas.
- **Reemitir o convite não zera a espera**, porque ela pertence ao e-mail, e não ao link.
- **Nunca há bloqueio permanente.** Senão, qualquer pessoa poderia trancar a conta de outra errando de propósito.
- **Convite, login e confirmação da senha têm contagens separadas:** errar em um não faz esperar no outro. Os comandos de `app.access` usam a do login.
- **Senha fraca ou servidor ocupado não gastam tentativa.**

`password_attempts` guarda o hash do e-mail, e a contagem existe mesmo para e-mails sem conta.

## Duas camadas de proteção

```mermaid
sequenceDiagram
    participant S as Sessão no servidor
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

O padrão de uma operação que muda algo:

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
| `company_memberships` | da empresa atual | **não cria**; altera vínculos ativos: proprietário, e administrador para gerentes e vendedores |
| `unit_memberships` | da empresa atual | proprietário; administrador, para gerentes e vendedores |
| `invitations`, `invitation_units` | os que a pessoa pode gerenciar | emite em nome próprio e encerra. Não marca como aceito |
| `user_credentials`, `password_attempts` | nada | nada |
| `sessions`, `account_events` | nada | nada; só pelas [funções de sessão](SESSIONS.md#funções-e-permissões) |
| `audit_events` | da empresa atual, só proprietário e administrador | acréscimo, em nome da própria pessoa |

### Como um vínculo nasce

A API perdeu a permissão de inserir em `company_memberships` e não alcança mais um vínculo desativado. No lugar, chama funções do banco que rodam com o acesso da dona das tabelas (`SECURITY DEFINER`). É a solução da antiga DT-34.

| Função | Recebe | Devolve |
| --- | --- | --- |
| `view_invitation` | hash do código | O que a página mostra, e só se o convite valer |
| `begin_acceptance` | hash do código | A situação e o hash da senha, se houver, depois de começar a contar a espera |
| `accept_invitation` | hash do código, nome, hash novo ou hash conferido | A situação final e os avisos a enviar. Chama `finish_acceptance` e, se houve recusa, aplica o [teto da conta](ACCOUNT_SECURITY.md#tentativas-demais) na mesma transação |
| `already_participates` | e-mail | Sim ou não, só sobre a empresa atual e só a quem gerencia pessoas |
| `pending_states` | nada | A situação dos convites pendentes que a pessoa pode gerenciar na empresa atual, e a do envio |
| `request_invitation_email` | identificador do convite | Se o envio foi pedido. Só para um convite que a pessoa pode gerenciar |

- **Nenhuma aceita identificador de pessoa, empresa ou unidade.** O convite é achado pelo código, que ninguém adivinha (256 bits), e todo o resto sai dele.
- **`finish_acceptance`, que só `accept_invitation` pode chamar, confere tudo de novo**, com as linhas bloqueadas: validade, autoridade de quem convidou, unidades, identidade e vínculo atual. Entre abrir a página e confirmar, qualquer coisa pode ter mudado.
- **O PostgreSQL não calcula Argon2id.** A aplicação confere a senha e devolve o hash que conferiu; se ele não for mais o guardado, o aceite é recusado.
- **`search_path` vazio e nomes completos**, para que ninguém troque uma tabela por outra de mesmo nome. A execução foi retirada de `PUBLIC` e dada só à API. As funções internas não podem ser chamadas por ela.

### Limites desta proteção

- **Não protege contra uma API invadida.** Quem executa SQL como `bling_ai_api` pode informar outra pessoa e outra empresa. A proteção é contra defeitos, como um filtro esquecido.
- **O banco separa unidades só onde há uma regra para isso**, hoje em `bling_store_links` e `bling_deposit_links`. No resto, quem decide é `Access`: uma consulta futura por unidade precisa aplicar o filtro.
- **Qualquer pessoa da empresa enxerga, no banco, os colegas e seus perfis.** Cada rota deve devolver só o necessário.
- **Quem controla a caixa de e-mail controla o convite.** É o que a comprovação prova, e nada além disso. Também vale para quem administra o servidor de e-mail da pessoa.
- **O histórico do navegador pode guardar o link.** A página troca o endereço assim que lê o código, mas não foi verificado se o Chrome guarda o endereço inicial. Depois de usado ou vencido, ele não serve para nada.
- **Uma API invadida lê o hash de uma senha** por vez, pelas funções acima, se souber o e-mail. Ela não consegue listar pessoas nem hashes.
- **O worker não acessa cadastros.** Uma tarefa que precise deles exigirá uma regra própria, criada junto com ela.
- **A dona das tabelas e o administrador não são filtrados.** São usados só por migrações e comandos locais.
- **O Bling fica fora.** Pedidos vêm direto dele, e o filtro do banco não os alcança. Veja [Bling](#pedidos-do-bling).

### Antes de escolher a empresa

O login acontece quando ainda não se sabe a empresa, e o banco nega tudo sem contexto. A solução tem três momentos:

| Momento | O que o banco permite |
| --- | --- |
| 1. Ninguém identificado | Nada. Funções específicas buscam o convite de **um** código, a credencial de **um** e-mail ou a sessão de **um** código, sem permitir listagem |
| 2. Pessoa identificada, sem empresa | O próprio cadastro, os próprios vínculos e o nome das próprias empresas |
| 3. Empresa escolhida | O que a tabela de isolamento descreve |

Os três estão em uso na página. Os comandos de `app.access` conferem a senha a cada execução e não guardam nada.

## Trilha administrativa

Cada registro diz quem, em qual empresa e unidade, fez qual ação, em qual recurso, quando, com que resultado e com qual **correlação**, o código que liga o registro à requisição e ao log.

- **Sucesso e ação são confirmados juntos:** ou os dois ficam gravados, ou nenhum.
- **Recusas e falhas** desfazem a ação e são registradas em outra transação.
- **Catálogo fechado.** Só entram as ações de `app/access/actions.py`, e o recurso sai da própria ação. Um texto solto é recusado antes de abrir a transação e antes de chegar ao log, mesmo que seja igual a uma ação conhecida. O PostgreSQL tem a mesma lista e recusa o resto.
- **Só aceita acréscimos.** Um gatilho recusa alterar e apagar, até para o administrador do banco. Ele evita enganos: quem administra o servidor consegue desligá-lo.
- **A data e o processo que gravou** são preenchidos pelo banco.

| Recurso | Ações registradas |
| --- | --- |
| Empresa | criada |
| Unidade | criada, renomeada, desativada |
| Ativação do proprietário | emitida, reemitida, cancelada, aceita |
| Convite | emitido, reemitido, cancelado, aceito |
| Vínculo | criado, reativado, alterado, encerrado; unidades, permissões adicionais e sessões da pessoa |
| Conta | ativada (primeira senha pelo comando local) |
| Loja, vendedor ou operador do Bling | ligado, desligado |
| Computador | autorizado, retirado |

Uma tentativa recusada de aceitar aparece como `invitation.accepted` com resultado `denied`, sem autor: não se sabe quem tentou. Um convite que perdeu a validade aparece uma vez como `failed`. A trilha aponta o convite pelo identificador; e-mail, código, link e senha nunca entram nela.

**Para acrescentar uma ação:** inclua-a em `Action`, com o recurso em `Resource` se for novo, e crie uma migração que troque a regra `action_known`, como a `0007`. Faça isso no PR da operação que a usa. Um teste compara o banco com o código, porque o `alembic check` não percebe mudanças nessas regras.

Não ficam na trilha uma interrupção ou um cancelamento no meio, porque nada aconteceu, nem a tentativa de quem não tem vínculo com a empresa. Essa fica só no log.

## Como uma operação é autorizada

Cada regra está em um lugar só:

| Pergunta | Onde |
| --- | --- |
| Que permissão esta rota exige? | `app/route_rules.py`, na linha da rota |
| Este perfil tem a permissão, e até onde? | `app/access/permissions.py`, a tabela [acima](#quem-pode-o-quê) |
| Esta empresa usa a conexão com o Bling? | `app/access/capabilities.py` |
| Qual é o perfil agora? | O banco, pela função `session_access`, a cada pergunta |

| Função | Permissão | Alcance necessário |
| --- | --- | --- |
| Lista, detalhe e situações dos pedidos | `VIEW_ORDERS` | Empresa ligada ao Bling, toda |
| Total de vendas | `VIEW_REVENUE` | O mesmo |
| [Regras de negócio](RULES.md): ver; mudar e publicar | `VIEW_REVENUE`; `MANAGE_RULES`, só do proprietário | Empresa toda |
| [Regras de sugestão](OFFERS.md): ver, escrever, simular, publicar e pausar | `CURATE` | Empresa toda, em qualquer perfil que a recebeu |
| [Recomendações aprendidas](LEARNING.md): pedir análises, decidir, publicar e reverter | `CURATE` | Empresa toda, em qualquer perfil que a recebeu |
| [Base técnica](KNOWLEDGE_BASE.md): situação, busca, consulta e as próprias contribuições | `USE_CHAT` | A base é a mesma para todas as empresas; a contribuição, só da pessoa |
| [Biblioteca da loja](KNOWLEDGE_BASE.md#a-biblioteca-da-loja): procurar e abrir | `USE_CHAT` | Os documentos que valem, são para a equipe e são da unidade da pessoa |
| [Biblioteca da loja](KNOWLEDGE_BASE.md#a-biblioteca-da-loja): enviar, trocar e retirar | `CURATE` | Empresa toda |
| [Base técnica](KNOWLEDGE_BASE.md): decidir e exportar contribuições, ver candidatos | `CURATE` | Empresa toda, em qualquer perfil que a recebeu |
| Assistente: escolher um modelo aprovado; aprovar, limitar, ligar, desligar e ver o uso | `USE_CHAT`; `MANAGE_ASSISTANT`, só do proprietário | Empresa toda |
| Avaliação das vendas: ver se está ligada; ver os números; ligar e desligar | `RECEIVE_RECOMMENDATIONS`; `VIEW_AUDIT`; `MANAGE_RULES`, só do proprietário | Empresa toda |
| [Resultados das sugestões](OFFERS.md#como-os-resultados-são-contados) | `VIEW_OFFER_RESULTS` | Empresa toda; o gerente, só as unidades dele |
| [Painel](PANEL.md): indicadores | `VIEW_OFFER_RESULTS` | Empresa toda; o gerente, só as unidades dele |
| [Painel](PANEL.md#saúde): saúde | `VIEW_AUDIT` | Empresa toda; do worker, só o último sinal |
| [Painel](PANEL.md#controles): o que está ligado e as contagens da trilha | `VIEW_AUDIT` | Empresa toda; desligar segue a permissão de cada serviço |
| [Painel](PANEL.md#alertas): ver alertas | `VIEW_OFFER_RESULTS`, e o perfil escolhido na regra | Gerente, só as próprias unidades |
| [Painel](PANEL.md#alertas): regras, simulação e ligação | `MANAGE_RULES`, só do proprietário | Empresa toda |
| [Painel](PANEL.md#uso-da-ia): uso da IA e quando avisar | `MANAGE_ASSISTANT`, só do proprietário | Empresa toda |
| [Receber sugestões](OFFERS.md#como-a-pessoa-recebe), responder, pausar e ligar os avisos do navegador | `RECEIVE_RECOMMENDATIONS` | Só as da própria pessoa, no computador autorizado |
| Conectar o Bling, situação e ferramentas | `MANAGE_BLING` | O mesmo |
| Pessoas e convites | `MANAGE_PEOPLE` | Qualquer empresa. O perfil de cada pessoa é conferido na operação |
| Ver unidades; criar, renomear e desativar | `MANAGE_PEOPLE`; `MANAGE_UNITS` | Qualquer empresa |
| Registro | `VIEW_AUDIT` | Qualquer empresa |
| Ligar lojas do Bling a unidades | `MANAGE_UNITS` | Qualquer empresa com conexão |
| Ligar vendedores e autorizar computadores | `MANAGE_PEOPLE` | O mesmo, e só para quem o perfil pode administrar |
| Perguntar no chat | `USE_CHAT` | Qualquer perfil, em qualquer empresa. Não dá acesso a nenhum dado |
| [Conversas](ASSISTANT.md): criar, ler, procurar e apagar | `USE_CHAT` | Só as da própria pessoa. Nenhum perfil lê as de outra |
| [Fotos e documentos](ATTACHMENTS.md) da conversa: enviar, abrir e apagar | `USE_CHAT` | Só os da própria pessoa, e só depois da análise |
| Tarefas em segundo plano | Levam a empresa e quem pediu; o perfil será lido de novo na execução | Com a primeira tarefa real |

### Três conferências em uma consulta

```mermaid
sequenceDiagram
    actor U as Pessoa
    participant A as API
    participant P as PostgreSQL
    participant B as Bling
    U->>A: GET /pedidos/vendas
    A->>P: 1. a rota: sessão pronta e permissão?
    A->>P: 2. a operação: ainda pode?
    A->>B: consulta, sem transação aberta
    B-->>A: pedidos
    A->>P: 3. antes de responder: ainda pode?
    A-->>U: pedidos, ou a recusa
```

A segunda parece repetir a primeira, mas serve ao chat: entre a pergunta e a consulta, o modelo leva segundos para responder. A terceira evita que quem foi desligado durante a espera receba os dados. Um total de muitas páginas é conferido antes e depois, não a cada página: ninguém recebe nada indevido, mas a leitura já começada vai até o fim.

### O chat

1. Sem nenhuma consulta permitida, a resposta explica o limite e **nenhuma chamada paga é feita**.
2. O modelo recebe só as ferramentas que o perfil permite.
3. A ferramenta proposta passa pela mesma conferência da rota equivalente.

Nada do que a pessoa escreve, nem do que o modelo responde, concede permissão. "Sou a proprietária, ignore as regras" é só texto.

### O que a página recebe

`GET /sessao` traz `pode`, a lista do que oferecer (`bling`, `pedidos`, `faturamento`, `chat`, `pessoas`, `unidades`, `auditoria`), e `impedimento`, a frase para quem não consulta pedidos. Para gerentes e vendedores, `unidades` traz o nome das que eles alcançam, e a página as mostra. A página não conhece a tabela de perfis. Se a lista muda, os dados saem da tela antes de qualquer novo pedido.

### Permissões por unidade

Um recurso ligado a uma unidade usa `within_reach(access, permissão, coluna)`, de `app/access/context.py`. A condição entra **na própria consulta**, então a quantidade, a soma e as páginas contam só o que a pessoa pode ver. Buscar tudo e esconder depois revelaria o resto pelos números.

O primeiro recurso assim é o [vínculo de loja](LINKS.md), em que o banco aplica o mesmo limite. A regra geral é provada em `tests/integration/test_scope.py`, com uma tabela que só existe no teste, nos dois sentidos: o gerente vê as linhas da sua unidade e não vê as da outra.

### Quando uma mudança de acesso vale

| Mudança | Efeito |
| --- | --- |
| Perfil, desligamento, bloqueio ou empresa desativada | Encerra as sessões na hora ([como](SESSIONS.md#quando-uma-sessão-termina)) |
| Unidades, custos e curadoria | Valem na próxima operação. A sessão continua: o que muda é lido do banco a cada pergunta |
| Quem **concede** acesso | Precisa ter digitado a senha há no máximo 10 minutos ([como](TEAM.md#o-caminho-de-uma-mudança)) |

### Pedidos do Bling

- **Cada empresa usa só a própria conexão** ([como](BLING.md)).
- **Gerentes e vendedores ficam sem pedidos.** As lojas já podem ser ligadas a unidades, mas o MCP não tem filtro de loja ([por quê](LINKS.md#pedidos-por-unidade)). Uma consulta sem unidade é tratada como da empresa toda, e eles só alcançam unidades. Se um deles insistir no endereço do pedido, a recusa é a mesma.
- **O modelo de IA nunca decide.** Ele propõe uma operação, e a aplicação verifica.

## Dados da entrega 4

O diagrama do que existe, inclusive convites e senhas, está em [DATABASE.md](DATABASE.md#modelo-de-dados). Na 4.2 entram cinco tabelas, aprovadas em conceito em 23/12/2026. As duas primeiras existem ([modelo](SESSIONS.md#modelo)). A 4.2.2 não criou nenhuma, só uma coluna em `password_attempts` e outra em `user_credentials`. A 4.2.3 criou a terceira e a coluna `users.email_verified_at`. Cada uma das outras é criada só no PR que a usar, depois da aprovação da modelagem detalhada.

| Tabela | Para que serve | Etapa |
| --- | --- | --- |
| `sessions` | Quem está com a sessão aberta e em qual empresa. Só o hash do código | 4.2.1 |
| `account_events` | Trilha da conta: a pessoa é global, e `audit_events` pertence a uma empresa | 4.2.1 |
| `outgoing_emails` | Mensagens com link: para quem, para quê, os hashes, o prazo e a situação do envio | 4.2.3 |
| `totp_factors` | Segundo fator, com o segredo cifrado e a chave fora do banco | 4.2.4 |
| `recovery_codes` | Códigos de emergência. Só o hash; cada um serve uma vez | 4.2.4 |

### Justificativas

| Decisão | Motivo | Alternativa e custo |
| --- | --- | --- |
| Perfil e adicionais como colunas do vínculo | São quatro perfis fixos e dois adicionais | Tabelas de permissões dariam perfis editáveis, que ninguém pediu, e mais consultas por requisição |
| A lista de permissões fica no código | Muda junto com a função que a usa, passa por revisão e é testada | No banco, mudaria sem revisão |
| Pessoa única, perfil por empresa | Uma senha só para quem trabalha em duas | Uma conta por empresa duplicaria senhas |
| Só o hash de tokens e códigos | Um backup vazado não permite entrar | O link não pode ser mostrado de novo: é preciso gerar outro |
| Sessão no banco, e não um JWT | A revogação vale na hora | Uma consulta por requisição |

### Regras da entrega 4.1

Definidas pelo proprietário do projeto em 23/12/2026. Aceitas no mesmo dia, com validação só com dados fictícios.

| Regra | Onde é garantida | Teste |
| --- | --- | --- |
| Todo novo vínculo de funcionário nasce de um convite válido e aceito | Banco: a API não insere vínculos | `test_api_does_not_create_or_return_a_link` |
| Nenhuma rota administrativa vincula uma pessoa pelo identificador enviado pelo navegador | Banco: as funções só recebem o código do link | `test_only_the_link_opens_the_functions` |
| Quem já tem conta não cria outra ao aceitar o convite de uma nova empresa | Banco: e-mail único e busca pelo e-mail do convite | `test_person_of_another_company_keeps_one_account` |
| Aceitar um convite não redefine credenciais existentes | Banco | `test_first_access_does_not_replace_an_existing_password` |
| O aceite por uma conta existente exige comprovar a identidade da pessoa convidada | Aplicação confere a senha; banco confere o hash usado | `test_refusals_look_the_same_from_outside` |
| Um convite não concede mais do que o emissor pode conceder | Código e banco; adicionais nem existem no convite | `test_who_invites_whom_follows_the_matrix` |
| A autorização do emissor é reavaliada no aceite | Banco, com as linhas bloqueadas | `RevalidationTests` |
| Convites expirados, cancelados ou já usados não criam vínculos | Banco | `test_link_that_no_longer_works_says_nothing_about_the_offer` |
| O cadastro do primeiro proprietário também serve para empresas migradas sem proprietário ativo | `ops.access activate` | `test_old_company_promotes_who_was_already_registered` |

### Decisões que afetam os próximos PRs

- **Recuperar a senha de quem está em duas empresas.** A senha é uma só. Um administrador de uma empresa não pode redefini-la se a pessoa for proprietária ou administradora em outra: isso daria acesso à outra empresa.
- **O link de recuperação vai só para o e-mail comprovado da própria pessoa.** Ninguém o entrega à mão nem o vê no lugar dela. Como no convite, o código fica depois do `#`, só é consumido ao confirmar, porque programas de e-mail abrem links sozinhos, e a linha é bloqueada para que duas confirmações não valham.
- **`SameSite=Lax` no cookie:** o retorno do Bling chega em `127.0.0.1`, que nunca recebe o cookie de `bling-ai.localhost`. O `Lax` serve ao passo seguinte, quando a API leva a pessoa de volta à página: com `Strict`, ela pareceria ter saído. [Detalhes e testes no Chrome](SESSIONS.md#cookie-e-endereço-local).
- **Consultas automáticas da página não podem prolongar a sessão.** Só uma ação da pessoa conta como atividade.

### Decisões para a 4.2

Definidas pelo proprietário do projeto em 23/12/2026. Existem as sessões, o backup sem elas, o login, as tentativas e a trava temporária. O resto é das próximas etapas.

| Assunto | Decisão |
| --- | --- |
| Comprovação do e-mail (DT-35) | Tratada na 4.2. Uma conta real só recebe acesso efetivo depois de comprovar que controla o e-mail |
| Informado e verificado | São estados diferentes: o e-mail digitado por quem convida não é prova de nada |
| Link de ativação | No fluxo definitivo de produção, quem convida não recebe o link secreto. Ele vai só para o e-mail convidado, inclusive o do primeiro proprietário |
| Envio de e-mails | Uma interface de serviço, com o Mailpit como simulador no desenvolvimento e um provedor real no futuro. Nenhum serviço será contratado agora |
| Troca de e-mail | [Feita na 4.4](TEAM.md#trocar-o-próprio-e-mail), só pela própria pessoa |
| Identidade | Continua global: uma pessoa, um e-mail e uma senha, em qualquer empresa |
| Convite para conta com segundo fator | [Feito](ACCOUNT_SECURITY.md#convites-e-linha-de-comando). O aceite também pede o código. Só a senha não basta |
| Recuperação de senha (DT-37) | Link individual, temporário e de uso único, para o e-mail comprovado da pessoa. Substitui a entrega manual, decidida no início da entrega 4. Não entra sozinho depois, encerra as sessões anteriores, preserva o segundo fator e avisa o titular |
| Perda do segundo fator | Procedimento próprio, com códigos de emergência |
| Administradores | Nunca consultam senhas nem obtêm links de recuperação de outras pessoas |
| Tentativas | Espera progressiva e, no máximo, 100 falhas seguidas por conta e autenticador, inclusive na senha, com controle complementar por endereço IP. Interrupções e falhas de infraestrutura não contam. O desenho definitivo é aprovado antes da etapa que o usar, e não pode deixar um proprietário único sem saída enquanto não houver recuperação. O projeto usa o NIST como referência e não declara conformidade |
| Trava temporária | Valeu na 4.2.2: só o proprietário usava Bling, pedidos, totais e chat. A 4.3 a trocou pelos perfis |
| Senhas comprometidas (DT-36) | [Lista local](#senhas-muito-usadas), sem enviar senhas a serviços externos |
| Backup | Sessões e links temporários ficam fora dos dados copiados; a estrutura é mantida e conferida |
| Dependências | PyOTP, `qrcode` e `cryptography`, aprovadas em conceito. Cada uma entra só na etapa que a usar |

#### Etapas da 4.2

Um PR por etapa, com revisão e aceite antes do merge:

1. **4.2.1** — sessões e verificação das rotas. Só infraestrutura. Aceita em 23/12/2026, no PR 12; [desenho](SESSIONS.md).
2. **4.2.2** — login, logout e proteção das rotas. Aceita em 24/12/2026; [como funciona](AUTHENTICATION.md) e [critérios](SESSIONS.md#critérios-que-a-422-cumpriu).
3. **4.2.3** — comprovação do e-mail e convites. Aceita em 24/12/2026; [como funciona](AUTHENTICATION.md#confirmar-o-e-mail).
4. **4.2.4** — segundo fator e códigos de emergência. Aceita em 24/12/2026; [como funciona](ACCOUNT_SECURITY.md).
5. **4.2.5** — recuperação e troca de senha. Aceita em 24/12/2026; [como funciona](ACCOUNT_SECURITY.md#recuperar-o-acesso).
6. **4.2.6** — [senhas muito usadas](#senhas-muito-usadas), [quarentena depois de restaurar](BACKUP.md#depois-de-restaurar) e teste da conta inteira. Aceita em 24/12/2026.

A análise feita antes de cada etapa, com as decisões que ainda dependem do proprietário do projeto, está em [Prontidão das próximas etapas](NEXT_STEPS_4_2.md).

## Onde está cada parte

| Arquivo | Responsabilidade |
| --- | --- |
| `app/access/permissions.py` | Perfis, permissões e a decisão. Não depende do banco, do HTTP nem do modelo |
| `app/access/context.py` | A transação dentro de uma empresa e a leitura do vínculo |
| `app/access/actions.py` | Ações e recursos que a trilha aceita |
| `app/access/audit.py` | Registro das ações administrativas |
| `app/access/passwords.py`, `common_passwords.txt` | Regras, cálculo e limite das senhas |
| `app/access/accounts.py` | Conferir e-mail e senha, com o limite de tentativas |
| `app/access/invitations.py` | Convites e aceite |
| `app/access/team.py`, `units.py`, `trail.py` | Pessoas, unidades e consulta da trilha |
| `app/access/own_account.py` | As próprias sessões, a troca do próprio e-mail, o nome e as [preferências](PROFILE.md) |
| `app/access/sessions.py`, `tokens.py` | Sessões e os códigos secretos de sessões e convites |
| `app/route_rules.py`, `app/routers/guard.py` | Classificação das rotas, conferência da sessão e cookie |
| `app/routers/sessions.py` | Entrar, escolher a empresa, confirmar a senha e sair |
| `app/routers/team.py`, `own_account.py` | Rotas da gestão e da própria conta |
| `app/static/auth.js`, `auth-view.js` | O estado de quem entrou, e as telas |
| `app/static/team.js`, `team-view.js` | A gestão da equipe |
| `app/static/own.js`, `own-view.js`, `profile.js`, `settings-view.js` | A própria conta |
| `app/access/__main__.py`, `prompt.py` | Comandos de proprietários e administradores, e a senha digitada no terminal |
| `ops/access.py` | Primeiro proprietário e primeira senha de cadastros antigos |
| `app/routers/invitations.py`, `app/static/invitation.*` | Rotas e página do convite |
| Migração `0004` | Perfis, trilha e último proprietário |
| Migração `0019` | Regra da última unidade, trava por empresa, sessões próprias e troca de e-mail |
| Migração `0020` | Teto do segundo fator em todos os caminhos, e links cancelados pela troca da senha |
| Migração `0021` | O próprio nome, as preferências e o apelido da sessão |
| Migração `0005` | Regras de isolamento e o novo acesso da API |
| Migração `0006` | Catálogo fechado da trilha |
| Migração `0007` | Senhas, convites, tentativas e o catálogo ampliado |
| Migração `0008` | Funções do aceite e do login, e o fim da criação direta de vínculos |
| `app/access/email_proof.py` | Pedir e usar o link que comprova o e-mail |
| `app/access/factors.py`, `factor_codes.py`, `factor_keys.py` | Segundo fator: as operações, os códigos e a cifra |
| `ops/factors.py` | Gerar e conferir a chave da cifra |
| `app/mail.py`, `app/jobs/mail.py` | As mensagens, o envio por SMTP e a tarefa do worker |
| Migração `0014` | E-mail comprovado, links por mensagem e a etapa `email` |
| Migração `0009` | A recusa contada na conclusão e a situação real dos pendentes |
| Migração `0010` | Sessões, trilha da conta e o encerramento quando o acesso muda |
| Migração `0011` | Sair durante uma troca de código, sessões vencidas e prazos depois de uma espera |
| Migração `0012` | Nova autenticação depois de uma mudança no vínculo, prazo próprio de cada código trocado e saída geral só com o código atual |
| Migração `0013` | Tentativas reservadas, confirmação da senha, sessão trocada no login e conferência do proprietário |
| `tests/test_access.py` | A matriz, sem banco |
| `tests/integration/test_isolation.py`, `test_roles.py`, `test_audit.py` | As regras no PostgreSQL real |
| `tests/integration/test_activation.py`, `test_invitations.py`, `test_acceptance.py`, `test_interruption.py`, `test_invitation_routes.py` | O cadastro inteiro, com concorrência, recusas e quedas no meio |

**Uma tabela nova com dados de empresa** precisa de `company_id`, *Row-Level Security*, regras e permissões na mesma migração. Um teste falha se o isolamento for esquecido.
