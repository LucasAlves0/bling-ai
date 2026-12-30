# Backup e recuperação

Um backup só vale depois de restaurado. Por isso, a restauração vai para um **banco novo** e termina comparando tudo com o original. O programa não tem como escrever no banco em uso.

## Fazer e testar

```powershell
.\.venv\Scripts\python.exe -m ops.backup create
```

Cria uma pasta em `backups/`, com `banco.dump`, que tem os dados, e `manifesto.json`, com contagens e resumos para a conferência. Copie sempre a pasta inteira. A API pode continuar em uso.

```powershell
.\.venv\Scripts\python.exe -m ops.backup restore backups\PASTA
```

Cria um banco `bling_ai_restore_…`, restaura e confere os registros de cada tabela, colunas, chaves, restrições, índices, funções, gatilhos, sequências, donos, permissões e as regras de isolamento entre empresas. Qualquer diferença é listada pelo nome. O banco novo fica [em quarentena](#depois-de-restaurar): a API e o worker não conseguem entrar nele. Se era só um teste e você não precisa mais dele:

```powershell
.\.venv\Scripts\python.exe -m ops.backup discard NOME_DO_BANCO
```

**O `banco.dump` contém todos os dados, sem cifra.** A pasta `backups/` e os arquivos `.dump` ficam fora do Git, mas a proteção do computador é sua. Uma cópia só neste computador não protege contra a perda dele: faça também [a cópia em outro lugar](#a-cópia-em-outro-lugar), que é cifrada.

**As sessões e os links enviados por e-mail não são copiados.** As tabelas voltam vazias: todos entram de novo, e os links antigos não valem. Senão, uma sessão encerrada ou um convite cancelado depois do backup voltaria a valer. A estrutura, as funções e as permissões delas continuam conferidas. As tarefas de envio que estavam na fila voltam, mas não encontram a mensagem e terminam sem enviar nada; as outras tarefas não são afetadas. Conversas e lembranças voltam, menos [o que já tinha sido apagado](#o-que-alguém-apagou). Os [computadores autorizados](LINKS.md#autorizar-um-computador) também voltam vazios, assim como a [fila de consultas](INTEGRATIONS.md#o-ritmo), e os vínculos com o Bling pedem nova confirmação. As contagens de senhas erradas são copiadas: uma espera em andamento volta com o prazo que tinha.

Backups feitos por uma versão anterior da ferramenta não são aceitos: gere um novo depois de atualizar.

## A cópia em outro lugar

Uma pasta de backup vira um arquivo só, cifrado, que pode sair deste computador:

```powershell
.\.venv\Scripts\python.exe -m ops.offsite new-key
```

Guarde a linha em `BACKUP_COPY_KEYS`, no `.env`, e uma cópia dela **longe do arquivo**. Sem a chave, a cópia não abre, nem para você. Depois:

```powershell
.\.venv\Scripts\python.exe -m ops.offsite seal backups\PASTA --to E:\cofre
```

| Comando | O que faz |
| --- | --- |
| `seal` | Confere o backup, cifra, relê o que gravou e só então dá o nome final ao arquivo `.selado` |
| `check` | Lê o arquivo inteiro e diz se ele abre, sem gravar os dados |
| `open` | Devolve a pasta que `ops.backup restore` usa. Ela volta **sem cifra**: apague depois |

- A cifra é AES-256-GCM, com uma chave por arquivo. Um bit trocado, um pedaço cortado, fora de ordem ou de outro arquivo: tudo é recusado, e nada fica pela metade.
- A chave não pode ser a de outro uso (`ERASURE_KEYS`, `ACCESS_FACTOR_KEYS`, `BLING_TOKEN_KEYS`). Para trocar, acrescente a nova com a versão seguinte: as cópias antigas continuam abrindo com a antiga.
- O programa recusa gravar na pasta dos backups. Ele não sabe se o destino é outro disco: isso é com você.
- São **quatro lugares**: o backup, o diário e as duas chaves. A tabela de [quem guarda o quê](HOSTING.md#quem-guarda-o-quê) diz o que se perde com cada um.

Ainda é manual. O lugar, a frequência, o prazo e quem guarda as chaves são [decisões do proprietário](HOSTING.md#decisões-do-proprietário).

## Proteções

| Risco | Proteção |
| --- | --- |
| Restaurar por cima do banco em uso | Só cria banco novo, com `_restore_` no nome; se já existir, recusa |
| Apagar o banco errado | `discard` exige as [provas abaixo](#o-que-prova-a-origem-de-um-banco) |
| Alcançar o servidor de outro projeto | Antes de qualquer operação, compara a identidade do contêiner com a do endereço configurado |
| Alcançar produção | Recusa `APP_ENV=production` e endereços que não sejam desta máquina |
| Arquivo corrompido ou trocado | Confere o SHA-256 antes de restaurar |
| Backup interrompido ou com falha | A pasta só aparece quando os dois arquivos estão completos, em uma única operação |
| Dois backups ao mesmo tempo | Cada um monta a própria pasta, com nome sorteado, e só limpa a que criou |
| Backup durante uma migração | Recusa; e uma migração espera o backup por até 10 s |
| Restauração que falha no meio | Apaga só o banco que ela mesma criou |
| Cópia só de uma parte das empresas | O papel de backup lê todas. Se deixar de ler, o PostgreSQL recusa a cópia com erro, em vez de entregar menos linhas |
| Restauração sem o isolamento | A conferência compara o filtro de cada tabela, cada regra e cada gatilho, inclusive se está ligado |
| Acessos antigos que voltariam a valer | O banco nasce [em quarentena](#depois-de-restaurar) e só abre depois da revisão |
| Conversas apagadas que voltariam com a cópia | São [apagadas de novo](#o-que-alguém-apagou) antes de o banco abrir. Sem como saber quais eram, a liberação é recusada |
| Sessões e acessos ao Bling na cópia | O manifesto declara que essas tabelas foram copiadas vazias, e a restauração confere isso no banco novo. Uma linha encontrada é um erro |
| Manifesto que esconde a falta de outros dados | Só as tabelas escritas no programa podem vir vazias. Qualquer outra declarada é recusada |
| Dados mudando durante a cópia | Cópia e conferência leem a mesma fotografia do banco |
| Ferramenta de outra versão | Usa `pg_dump` e `pg_restore` do próprio contêiner |

### O que prova a origem de um banco

O nome não prova nada: qualquer pessoa pode criar um `x_restore_1`. Ao fim da restauração, a ferramenta grava uma marca no comentário do banco, dentro do próprio servidor. `discard` só apaga se **tudo** isto for verdade:

1. O servidor é o deste projeto, é local e não é de produção.
2. O nome está no formato e não é o do banco configurado no `.env`.
3. A marca foi feita por esta ferramenta, neste servidor, para este banco. Ela guarda o número interno do banco (`oid`), então copiá-la para outro não funciona.
4. O conteúdo é o mesmo do fim da restauração, inclusive nenhuma sessão aberta. Um banco que recebeu dados novos pode ser a única cópia deles.
5. Ninguém está conectado. A porta fecha **antes** da conferência, até para o administrador, e só abre de novo se a exclusão for recusada.

Faltando qualquer uma, recusa e não apaga. Nesse caso, confira o conteúdo e, se for mesmo descartável, apague à mão com `DROP DATABASE`. É o que acontece com um banco cuja restauração foi encerrada à força, porque ele fica sem a marca.

A marca protege contra enganos, não contra quem já é administrador do servidor.

### Sequências

Uma sequência entrega o próximo número de uma tabela. No PostgreSQL ela [não obedece à fotografia nem é desfeita](https://www.postgresql.org/docs/18/functions-sequence.html) com a transação, então uma tarefa criada durante o backup fazia a conferência acusar uma diferença que não existia. Agora são três verificações:

- a **definição** (início, passo, limites e coluna dona) precisa ser igual;
- a **posição** restaurada precisa estar entre a de antes e a de depois da cópia;
- o **próximo número** precisa estar além de todos os que já existem na tabela, para a próxima inserção não falhar.

O programa é em Python porque o redirecionamento do Windows PowerShell 5.1 corrompe arquivos binários.

## Atualização malsucedida

Antes de aplicar migrações em um banco com dados, encerre a API e o worker, faça um backup e **teste a restauração**.

| O que houve | O que fazer |
| --- | --- |
| A migração parou com erro | Nada foi alterado: cada execução é uma transação. Corrija e repita |
| Terminou, mas o código novo não serve, e os dados estão certos | Volte o código e use `alembic downgrade -1`, se a migração permitir |
| Terminou e estragou ou apagou dados | Use o backup, como abaixo. Reverter não traz de volta o que foi apagado |

1. Mantenha a API e o worker parados.
2. Restaure com `ops.backup restore` e espere a confirmação de que tudo é igual.
3. Volte o código para a versão da época do backup.
4. [Revise e libere](#depois-de-restaurar) o banco. Só depois defina `POSTGRES_DB` com o nome dele e inicie a API. `/ready` deve responder `OK`.
5. Guarde o banco com problema até conferir se algo foi gravado nele depois do backup. **O que entrou nesse intervalo não está no restaurado** e precisa ser recuperado à mão.
6. Se havia tarefas pendentes no backup, elas serão executadas. As que já tinham sido concluídas depois dele também: um efeito externo pode se repetir.

## Depois de restaurar

Um backup é uma fotografia do passado. Se alguém foi desligado ontem e o backup é de anteontem, restaurar devolveria o acesso. O mesmo vale para uma senha que vazou e já tinha sido trocada. Por isso, **todo banco restaurado nasce em quarentena**.

### O que a quarentena fecha

A API, o worker e o papel de backup **não têm permissão de conexão** com esse banco. Quem recusa é o próprio PostgreSQL, desde antes de o primeiro dado entrar: não há login, convite, recuperação, consulta nem envio de e-mail, mesmo que o `.env` aponte para ele. Uma queda no meio da restauração deixa o banco fechado, e não aberto.

Só dois papéis entram: o administrador, que faz a revisão, e o de migração, porque um backup antigo pode precisar ser atualizado. `ops.provision` e `ops.access` também recusam um banco em quarentena.

### Revisar

```powershell
.\.venv\Scripts\python.exe -m ops.quarantine review NOME_DO_BANCO
```

Mostra, sem alterar nada, cada acesso que voltaria a valer: pessoa, e-mail, perfil, unidades e permissões. Quando o banco de origem ainda abre, compara com ele:

| O que aparece | Pode ser confirmado? |
| --- | --- |
| Igual a hoje | Sim |
| Igual a hoje, com outro e-mail | Sim, e o e-mail de hoje substitui o antigo |
| Hoje é diferente: perfil, unidade ou permissão | Não. A pessoa recebe um convite novo |
| Hoje não tem acesso | Não |
| Datas do e-mail e do segundo fator | Só aparecem [sem o banco de origem](#sem-o-banco-de-origem), e pedem três confirmações |
| Não conseguiria entrar | Não. O segundo fator está suspenso, ou a [chave que o abre](ACCOUNT_SECURITY.md#a-chave-que-cifra-os-segredos) não é a configurada |

A lista vem com um código, que vale só para ela. Se algo mudar antes da liberação, é preciso revisar de novo.

### Sem o banco de origem

Se ele se perdeu ou não é confiável, use `--without-reference` nos dois comandos. A ferramenta não tem como saber o que mudou depois do backup: quem saiu, quem trocou de e-mail e quem perdeu o celular. Por isso são **três perguntas diferentes** sobre cada pessoa, e uma não responde às outras:

| Pergunta | Como confirmar | Opção |
| --- | --- | --- |
| Ela ainda trabalha aqui, com este perfil? | Com quem responde pela empresa | `--keep` |
| O e-mail mostrado ainda é dela, e só ela o lê? | Com a própria pessoa, por telefone ou pessoalmente | `--confirm-email` |
| O celular cadastrado naquela data ainda é o que ela usa? | Com a própria pessoa, olhando o aplicativo | `--confirm-factor` |

```powershell
.\.venv\Scripts\python.exe -m ops.quarantine release NOME_DO_BANCO --review CÓDIGO --keep 1,3 --confirm-email 1,3 --confirm-factor 1 --without-reference
```

- **Confirme por um meio que não seja uma conta deste banco.** A conta, ou o e-mail, pode ser justamente o que foi tomado.
- **A revisão mostra a data de cada prova**, para comparar com o que a pessoa lembra. Um "sem segundo fator no backup" pode ser só o backup anterior ao cadastro: ela vai cadastrar de novo.
- **Falta uma confirmação de um acesso mantido? A liberação é recusada**, com os números. Confirmar não dá acesso a ninguém: a pessoa ainda redefine a senha pelo link e apresenta o aplicativo.
- **Na dúvida, deixe a pessoa de fora.** O endereço antigo dela para de receber links, e a senha é apagada. Ela volta por convite: para outro endereço, como pessoa nova; para o mesmo, com o segundo fator que já tinha, se ele ainda estiver com ela. Quem trabalhava em mais de uma empresa define antes uma senha, com a pessoa presente, em `ops.access first-password`.

> Antes, bastava confirmar o vínculo. Quem ainda lesse um e-mail antigo de alguém redefiniria a senha no lugar da pessoa, e quem tivesse ficado com o celular antigo passaria também pelo segundo fator.

### Liberar

```powershell
.\.venv\Scripts\python.exe -m ops.quarantine release NOME_DO_BANCO --review CÓDIGO --keep 1,3,5-8
```

Tudo acontece em uma transação. Se algo falhar, nada muda e o banco continua fechado.

| O que é tratado | Como fica |
| --- | --- |
| Acessos não confirmados | Desativados, sem unidades e sem permissões adicionais. Para voltar, só por convite |
| Senhas | Suspensas. Cada pessoa redefine a sua em "Esqueci minha senha", pelo e-mail comprovado e com o segundo fator, se tiver |
| Senha de quem não comprovou o e-mail | Apagada, porque não há para onde mandar o link. A nova é definida com a pessoa presente, em `ops.access first-password`, e ela ainda comprova o e-mail ao entrar |
| Códigos de emergência | Anulados. A pessoa gera outros depois de entrar |
| E-mail de quem não foi confirmado, sem a origem | Deixa de estar comprovado, e não recupera mais a conta. Com a origem, vale o endereço de hoje |
| Segundo fator | Com a origem aberta, vale o aparelho de hoje. Sem ela, o do backup, que precisa ser confirmado. Nunca é removido nem reativado pela ferramenta |
| Sessões e links | Apagados. Já voltam vazios |
| Conversas e lembranças apagadas depois do backup | [Apagadas de novo](#o-que-alguém-apagou). A memória volta desligada para todos |
| Conexões com o Bling | Fechadas: os acessos não vão para o backup, e a geração avança. Cada empresa conecta de novo |
| Convites pendentes | Cancelados |
| E-mails na fila | Cancelados. As outras tarefas continuam: veja o passo 6 [acima](#atualização-malsucedida) |
| Trilhas | Preservadas, com um registro da restauração em cada empresa |

Só existe este comando. Nenhuma rota, perfil ou tarefa libera um banco.

### O que alguém apagou

Uma conversa apagada ontem está no backup de anteontem. Para ela não voltar, o banco mantém um **diário de exclusões**, a tabela `erasures`, e a liberação o reaplica. Tudo acontece com o banco ainda fechado e na mesma transação que o abre: não há um momento em que alguém possa ler o que já tinha sido apagado.

- **O diário não diz o que era nem de quem.** Só o tipo, o identificador sorteado e a data. Sem texto, pessoa ou empresa.
- **Quem escreve são gatilhos**, na transação da exclusão. Valem a que a pessoa pede, a do prazo e qualquer outra. A API e o worker não leem nem alteram o diário.
- **Corrigir uma lembrança conta como apagar o texto antigo.** Se o backup é de antes da correção, a lembrança some inteira: o texto novo não está nele, e o antigo é o que a pessoa retirou.
- **Quem desligou a memória não a encontra ligada.** Ela volta desligada para todos, e cada um liga a sua.
- **Os arquivos do chat não precisam disso**, porque nenhum backup os copia.
- **A biblioteca da loja não está no diário.** Um documento retirado depois da cópia volta com ela: retire-o de novo.

De onde vem o diário:

| Situação | O que vale |
| --- | --- |
| O banco de origem ainda abre e é a continuação do que foi copiado | O diário dele, que está inteiro. Não há nada a informar |
| A origem se perdeu, e há uma cópia do diário | `--erasures ARQUIVO`. **O que foi apagado depois da cópia volta**, e a ferramenta mostra a data dela |
| Nenhum dos dois, ou um backup de antes do diário | A liberação é recusada. Só segue com `--forget-private`, que apaga **todas** as conversas e lembranças do banco restaurado. A escolha é de uma pessoa |

A cópia é um arquivo cifrado, com uma chave só para isto:

```powershell
.\.venv\Scripts\python.exe -m ops.erasures new-key
```

Guarde a linha em `ERASURE_KEYS`, no `.env`. Depois:

```powershell
.\.venv\Scripts\python.exe -m ops.erasures export
```

- Grava em `apagados/`, que fica fora do Git. `ops.erasures check ARQUIVO` confere se ele abre.
- **São três lugares diferentes:** o backup, este arquivo e a chave. Junto do backup, perder um é perder os dois.
- A cifra também recusa um arquivo alterado ou de outra instalação. Um arquivo de outro banco, ou anterior ao backup, também é recusado.
- Só o administrador do servidor local exporta e aplica.
- Faça uma cópia nova depois de cada backup e sempre que quiser encurtar o que voltaria. **Ela ainda é manual, e a frequência e o lugar são decisões do proprietário.**
- O diário não é limpo: apagar um registro antes de vencer o último backup que ainda tem aquele dado o traria de volta. O prazo dos backups [ainda não foi decidido](TECHNICAL_DEBT.md).

O que isto **não** faz: o dado continua dentro dos arquivos de backup antigos, e quem os abrir por fora da ferramenta o lê. Só apagar esses arquivos resolve. Não é, sozinho, uma prova de conformidade com a LGPD.

### Ordem das operações

1. Pare a API e o worker.
2. `ops.backup restore`, e espere a confirmação de que tudo é igual.
3. Se o backup for de uma versão anterior do banco, defina `POSTGRES_DB` com o nome do restaurado e rode `alembic upgrade head`.
4. `ops.factors check`, com o mesmo `POSTGRES_DB`, confirma que a chave do segundo fator é a certa.
5. `ops.quarantine review`. **Aqui uma pessoa decide**, e a ferramenta não decide por ela.
6. `ops.quarantine release`. Sem o banco de origem, é preciso também a [cópia do diário de exclusões](#o-que-alguém-apagou).
7. Defina `POSTGRES_DB` com o nome do banco liberado e inicie a API e o worker. O worker precisa estar ativo, porque os links de redefinição saem por ele.
8. Avise as pessoas de que todas precisam redefinir a senha, e quem administra cada empresa de que precisa conectar ao Bling de novo.

### Quando não há saída pela ferramenta

A liberação recusa uma empresa que ficaria sem proprietário, e não confirma um proprietário que não teria como entrar. Se ele for o único, estas são as opções, da melhor para a pior:

1. **Chave errada:** recupere a cópia da chave guardada fora do backup. Tudo volta a funcionar.
2. **Há outra pessoa proprietária:** confirme a que tem as provas. A outra volta depois, por convite.
3. **O banco de origem ainda abre:** compare com ele. Valem o e-mail e o aparelho de hoje.
4. **Nenhuma prova restante:** não existe comando que dê acesso. É uma decisão humana e excepcional, com a identidade conferida pessoalmente por quem responde pela empresa, e exigiria um procedimento novo, escrito e revisado antes de ser usado. O projeto não o tem, de propósito (DT-41). Há uma [proposta](decisions/0008-recuperacao-humana.md), que aguarda o proprietário.

**Não procure um backup mais antigo só porque nele o segundo fator ainda valia.** Ele foi suspenso por um motivo: o celular foi perdido, ou alguém errou o código cem vezes. Voltar para antes disso devolveria o valor justamente ao aparelho que pode estar com outra pessoa, e desfaria os outros cancelamentos desde então.

### Limites

- **A comparação é tão boa quanto a origem.** Se ela foi alterada por um invasor, use `--without-reference` e confirme por fora.
- **Sem a origem, as confirmações são de quem opera, e a ferramenta não tem como conferi-las.** Uma resposta errada devolve o valor a um endereço ou a um celular antigo. Quem trocou de aparelho depois do backup não consegue usar o novo, e fica de fora.
- **Uma pessoa deixada de fora e que tinha segundo fator não consegue voltar com o mesmo e-mail sem ele.** Convide outro endereço.
- **Quem administra o servidor pode abrir o banco à mão**, com um `GRANT`. A quarentena protege contra enganos, não contra essa pessoa.
- **O que entrou depois do backup não está no restaurado.** Pessoas convidadas nesse intervalo precisam de convite novo.

## O que foi comprovado

Em 23/12/2026, só com dados fictícios e em bancos descartáveis: restauração igual ao original, banco restaurado aceitando gravações e recusando exclusões inválidas, banco de origem intacto, recuperação depois de uma atualização que estragou dados, dois backups simultâneos, falhas em cada etapa e recusa de apagar bancos de outra origem. Com o isolamento ativo e duas empresas: todos os registros de ambas voltam, cada uma continua vendo só os seus, e as regras de proprietário e da trilha continuam valendo. Sessões abertas na origem não aparecem no banco restaurado, e a trilha da conta volta inteira. Os testes em `tests/integration/test_backup.py` repetem isso a cada mudança.

Desde a 4.2.6, também está provado que o banco restaurado recusa a API, o worker e o backup em todos os momentos da restauração; que desligamento, perfil, senha, aparelho e endereço mudados depois do backup não voltam; que a pessoa autorizada se recupera sozinha com as provas certas, e é recusada sem elas; que uma falha na liberação desfaz tudo; e que o banco de origem não muda (`tests/integration/test_quarantine.py`).

Na revisão da entrega 4, também: que sem a origem o e-mail ou o celular não confirmado impede a liberação, que o endereço de quem ficou de fora não recupera a conta, e que uma empresa criada e ainda não ativada não impede a liberação das outras.

Em 25/12/2026, também: que uma conversa e uma lembrança apagadas depois do backup não voltam, com a origem e com a cópia do diário; que sem nenhuma das duas a liberação é recusada; e que uma falha na reaplicação mantém o banco fechado (`tests/integration/test_erasures.py`). Antes disso, elas voltavam.

Em 28/12/2026, também: a volta em **outro servidor**, com outras senhas, a partir só da cópia cifrada, do diário e das chaves; e a recusa de cópias alteradas, cortadas ou de outra chave. É o [ensaio](HOMOLOGATION.md#o-ensaio), que o CI repete. E que ninguém grava em um banco enquanto ele é excluído, nem com outra exclusão ao mesmo tempo (`tests/integration/test_backup.py`).

**Não comprovado:** tempo com um banco grande, recuperação em outro computador e restauração na Azure. Ainda não há agendamento, nem um lugar externo de verdade para a cópia e o diário (DT-27).
