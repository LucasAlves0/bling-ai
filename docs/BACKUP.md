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

Cria um banco `bling_ai_restore_…`, restaura e confere os registros de cada tabela, colunas, chaves, restrições, índices, funções, gatilhos, sequências, donos, permissões e as regras de isolamento entre empresas. Qualquer diferença é listada pelo nome. A API entra nele com as mesmas senhas. Quando não precisar mais dele:

```powershell
.\.venv\Scripts\python.exe -m ops.backup discard NOME_DO_BANCO
```

**O `banco.dump` contém todos os dados, sem cifra.** A pasta `backups/` e os arquivos `.dump` ficam fora do Git, mas a proteção do computador é sua. Uma cópia só neste computador não protege contra a perda dele.

**As sessões e os links enviados por e-mail não são copiados.** As tabelas voltam vazias: todos entram de novo, e os links antigos não valem. Senão, uma sessão encerrada ou um convite cancelado depois do backup voltaria a valer. A estrutura, as funções e as permissões delas continuam conferidas. As tarefas de envio que estavam na fila voltam, mas não encontram a mensagem e terminam sem enviar nada; as outras tarefas não são afetadas. As contagens de senhas erradas são copiadas: uma espera em andamento volta com o prazo que tinha.

Backups feitos por uma versão anterior da ferramenta não são aceitos: gere um novo depois de atualizar.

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
| Sessões na cópia | O manifesto declara que a tabela foi copiada vazia, e a restauração confere isso no banco novo. Uma sessão encontrada é um erro |
| Manifesto que esconde a falta de outros dados | Só as tabelas escritas no programa podem vir vazias. Qualquer outra declarada é recusada |
| Dados mudando durante a cópia | Cópia e conferência leem a mesma fotografia do banco |
| Ferramenta de outra versão | Usa `pg_dump` e `pg_restore` do próprio contêiner |

### O que prova a origem de um banco

O nome não prova nada: qualquer pessoa pode criar um `x_restore_1`. Ao fim da restauração, a ferramenta grava uma marca no comentário do banco, dentro do próprio servidor. `discard` só apaga se **tudo** isto for verdade:

1. O servidor é o deste projeto, é local e não é de produção.
2. O nome está no formato e não é o do banco configurado no `.env`.
3. A marca foi feita por esta ferramenta, neste servidor, para este banco. Ela guarda o número interno do banco (`oid`), então copiá-la para outro não funciona.
4. O conteúdo é o mesmo do fim da restauração, inclusive nenhuma sessão aberta. Um banco que recebeu dados novos pode ser a única cópia deles.
5. Ninguém está conectado.

Faltando qualquer uma, recusa e não apaga. Nesse caso, confira o conteúdo e, se for mesmo descartável, apague à mão com `DROP DATABASE`. É o que acontece com um banco cuja restauração foi encerrada à força, porque ele fica sem a marca.

A marca protege contra enganos, não contra quem já é administrador do servidor. Não use o banco enquanto o exclui: uma gravação entre a conferência e a exclusão não seria percebida (DT-30).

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
3. No `.env`, defina `POSTGRES_DB` com o nome do banco restaurado.
4. Volte o código para a versão da época do backup e inicie a API. `/ready` deve responder `OK`.
5. Guarde o banco com problema até conferir se algo foi gravado nele depois do backup. **O que entrou nesse intervalo não está no restaurado** e precisa ser recuperado à mão.
6. Se havia tarefas pendentes no backup, elas serão executadas. As que já tinham sido concluídas depois dele também: um efeito externo pode se repetir.

## Depois de restaurar

Um backup é uma fotografia do passado. Se alguém foi desligado ontem e o backup é de anteontem, **a restauração devolve o acesso**. O mesmo vale para uma senha que vazou e já tinha sido trocada. As sessões não voltam, mas a pessoa consegue entrar de novo.

**O backup não contém a chave que cifra o segundo fator.** Sem ela, quem tem segundo fator não entra no banco restaurado. Guarde-a [separada do backup](ACCOUNT_SECURITY.md#a-chave-que-cifra-os-segredos) e confira com `ops.factors check`.

Enquanto não há uma proteção automática, antes de usar um banco restaurado compare com o que mudou depois do backup: pessoas desligadas ou bloqueadas, perfis, senhas trocadas e convites cancelados.

**Pendência obrigatória antes de dados reais (DT-38):** um banco restaurado ficará em **quarentena**, sem aceitar logins, até um comando próprio liberá-lo. Entra na 4.2.6, a última etapa do login, porque só então existem todos os itens que ela precisa tratar. Critérios de aceite:

1. Um banco restaurado recusa logins, convites e recuperações até ser liberado, mesmo que a API seja apontada para ele.
2. A liberação é uma transação só, feita por um comando local, nunca por uma rota.
3. Ela encerra sessões e links, cancela convites pendentes e anula os códigos de emergência.
4. Todas as senhas precisam ser redefinidas pelo e-mail comprovado.
5. Vínculos e perfis são mostrados para revisão. Se o banco anterior ainda abrir, só as diferenças.
6. As trilhas são preservadas, e a restauração fica registrada.
7. Um teste restaura um backup anterior a um desligamento e prova que a pessoa não entra.

## O que foi comprovado

Em 23/12/2026, só com dados fictícios e em bancos descartáveis: restauração igual ao original, banco restaurado aceitando gravações e recusando exclusões inválidas, banco de origem intacto, recuperação depois de uma atualização que estragou dados, dois backups simultâneos, falhas em cada etapa e recusa de apagar bancos de outra origem. Com o isolamento ativo e duas empresas: todos os registros de ambas voltam, cada uma continua vendo só os seus, e as regras de proprietário e da trilha continuam valendo. Sessões abertas na origem não aparecem no banco restaurado, e a trilha da conta volta inteira. Os testes em `tests/integration/test_backup.py` repetem isso a cada mudança.

**Não comprovado:** tempo com um banco grande, recuperação em outro computador e restauração na Azure. Ainda não há agendamento, cifra nem cópia externa (DT-27).
