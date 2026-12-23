# Backup e recuperação

Um backup só vale depois de restaurado. Por isso, a restauração vai para um **banco novo** e termina comparando tudo com o original. O programa não tem como escrever no banco em uso.

## Fazer e testar

```powershell
.\.venv\Scripts\python.exe -m ops.backup create
```

Cria dois arquivos em `backups/`: o `.dump`, com os dados, e o `.json`, com contagens e resumos para a conferência. Guarde os dois juntos. A API pode continuar em uso.

```powershell
.\.venv\Scripts\python.exe -m ops.backup restore backups\ARQUIVO.dump
```

Cria um banco `bling_ai_restore_…`, restaura e confere os registros de cada tabela, colunas, chaves, restrições, índices, funções, gatilhos e sequências. Qualquer diferença é listada pelo nome. Quando não precisar mais dele:

```powershell
.\.venv\Scripts\python.exe -m ops.backup discard NOME_DO_BANCO
```

**O `.dump` contém todos os dados, sem cifra.** A pasta `backups/` e os arquivos `.dump` ficam fora do Git, mas a proteção do computador é sua. Uma cópia só neste computador não protege contra a perda dele.

## Proteções

| Risco | Proteção |
| --- | --- |
| Restaurar por cima do banco em uso | Só cria banco novo, com `_restore_` no nome; se já existir, recusa |
| Apagar o banco errado | `discard` só aceita esse formato de nome e recusa o banco configurado no `.env` |
| Copiar o banco de outro projeto | Compara a identidade do contêiner com a do endereço configurado |
| Arquivo corrompido ou trocado | Confere o SHA-256 antes de restaurar |
| Backup interrompido | Só recebe o nome final depois de completo |
| Dados mudando durante a cópia | Cópia e conferência leem a mesma fotografia do banco |
| Ferramenta de outra versão | Usa `pg_dump` e `pg_restore` do próprio contêiner |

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

## O que foi comprovado

Em 23/12/2026, só com dados fictícios e em bancos descartáveis: restauração igual ao original, banco restaurado aceitando gravações e recusando vínculos inválidos, banco de origem intacto e recuperação depois de uma atualização que estragou dados. Os testes em `tests/integration/test_backup.py` repetem isso a cada mudança.

**Não comprovado:** tempo com um banco grande, recuperação em outro computador e restauração na Azure. Ainda não há agendamento, cifra nem cópia externa (DT-27).
