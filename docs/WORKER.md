# Tarefas em segundo plano

Um processo separado, o worker, executa tarefas guardadas em uma fila no PostgreSQL. A API pode reiniciar sem perder tarefas, e uma tarefa demorada não prende uma requisição.

A tarefa `acesso.email` envia convites e confirmações, e `pdv.evento` trata os [avisos do caixa](POS_EVENTS.md). As outras duas, `demo.evento` e `demo.arquivo`, são **fictícias**, para validar e estudar a fila. Nada está ligado à IA nem ao experimento do PDV. De hora em hora, o worker também apaga o que terminou há mais de 30 dias, na fila e no registro de uso da [pesquisa na internet](WEB_SEARCH.md#por-quanto-tempo-cada-coisa-fica).

## Experimentar

Com o [banco pronto](DATABASE.md#primeira-vez), deixe o worker em um terminal. `Ctrl+C` encerra, esperando até 20 s pelas tarefas em andamento.

```powershell
.\.venv\Scripts\python.exe -m app.jobs worker
```

Em outro terminal:

| Para | Comando, depois de `.\.venv\Scripts\python.exe -m app.jobs` |
| --- | --- |
| Uma tarefa curta | `demo evento` |
| Falhar duas vezes e dar certo na terceira | `demo evento --falhas 2` |
| Falhar de vez, sem repetir | `demo evento --invalido` |
| Uma tarefa de 20 s, para interromper no meio | `demo arquivo --paginas 20 --segundos 1` |
| Repetir a mesma chave e ver um só resultado | `demo evento --chave teste-1`, duas vezes |
| Ver totais e as últimas tarefas | `status` ou `status 12` |
| Repetir uma tarefa que falhou de vez | `retry 12` |

Para ver a recuperação, inicie a tarefa de 20 s e **feche a janela** do worker no meio. Abra outro: em cerca de 45 s ele devolve a tarefa à fila e a conclui.

## Manter o worker de pé

```powershell
.\.venv\Scripts\python.exe -m app.jobs supervise
```

É o mesmo worker, com alguém que o recomeça se ele cair. A espera entre uma tentativa e outra cresce, e depois de cinco quedas seguidas ele desiste e mostra o motivo: repetir não corrige uma senha errada. `Ctrl+C` encerra os dois.

| Situação | O que acontece, no Windows e no Linux |
| --- | --- |
| O worker cai | Outro começa, e a tarefa interrompida volta à fila |
| Pedem para parar | O worker termina o que faz, em até 20 s, e o supervisor sai depois dele |
| O worker não termina | 35 s depois do pedido, ele é encerrado à força, e a tarefa volta à fila |
| O supervisor é morto à força | O worker percebe, termina o que faz e sai. Não fica um worker sem dono |

### Um worker vivo que não trabalha

Só é recomeçado quem está **comprovadamente** preso. Há dois casos:

| O que travou | Como se sabe | O que acontece |
| --- | --- | --- |
| O laço de eventos: um cálculo sem `await`, uma chamada que bloqueia | O worker manda um sinal ao supervisor a cada 5 s, de dentro do laço. Faltou por 120 s | Encerrado à força: quem não gira não consegue atender a um pedido |
| A fila: o laço gira, e nenhuma tarefa começa | Há tarefa na hora há mais de 120 s, há lugar livre para ela, e nenhuma começou nesse tempo. O worker confere no banco, e só conclui na terceira vez seguida | Ele mesmo termina, com o código 70, depois de esperar as tarefas em andamento |

- **Uma tarefa longa não é uma trava.** Enquanto ela usa `await`, o sinal continua. Com todos os lugares ocupados, a fila está cheia, e não presa. Com o banco fora do ar, nada é concluído.
- **Não vira uma tempestade.** As esperas são as mesmas, de 1 a 16 s. Quem travou só recomeça a contagem depois de meia hora de trabalho, então a sexta trava seguida encerra o supervisor, com o motivo.
- A tarefa interrompida volta à fila, como em qualquer queda, e a chave dela impede o efeito repetido.
- Um computador que dormiu não conta como silêncio.
- Uma rotina periódica (procurar vendas, avaliar, limpar) que passa de 5 minutos é interrompida e tentada na volta seguinte. Antes, uma volta presa impedia todas as outras.
- Sem o supervisor, o worker com a fila presa também sai com 70, e ninguém o recomeça.

**De fora do processo**, `python -m app.jobs.alive` sai com 0 se algum worker deu sinal ao banco há menos de um minuto, e com erro se não. É leve, para ser repetido: não carrega as tarefas. A [imagem](HOMOLOGATION.md#os-serviços) o usa como verificação de saúde. Ele diz que alguém trabalha, e não que a fila anda; para a fila, use `app.jobs check`.

`check` serve a um agendador, como o do Windows. Ele termina com erro se nenhum worker está em execução, se uma tarefa espera há mais de cinco minutos ou se alguma falhou de vez em 24 horas. Ele mostra só quantidades.

## Estados

```mermaid
stateDiagram-v2
    [*] --> todo: enqueue
    todo --> doing: worker pega
    doing --> succeeded: efeito gravado
    doing --> todo: falha temporária, com espera
    doing --> todo: worker encerrado ou morto
    doing --> failed: falha permanente ou 5 execuções
    failed --> todo: retry manual
```

A espera entre tentativas é de cerca de 2, 4, 8 e 16 s, com uma parte sorteada para as tarefas não voltarem juntas.

## Garantias

**A entrega é ao menos uma vez.** Se o worker cair depois de fazer o trabalho e antes de registrar o fim, a tarefa volta. Nenhuma fila evita isso sozinha; quem evita o efeito repetido é a tarefa.

Cada tarefa tem uma **chave**, como o número de um evento. O efeito e a linha de `task_results` com essa chave são gravados na **mesma transação**: ou os dois existem, ou nenhum. Na segunda vez a chave já existe e nada é repetido, mesmo com duas execuções simultâneas.

| Situação | O que acontece |
| --- | --- |
| Quem enfileira desfaz a transação | A tarefa não existe: ela entra na mesma transação |
| Mesma chave já esperando | A segunda é ignorada |
| Mesma chave depois de concluída | Executa e percebe que já foi feita |
| Tarefa passa do tempo limite, ou cancela a si mesma | É interrompida e conta como falha temporária |
| Worker recebe pedido de parada | Não pega novas e espera as atuais; a que passar do prazo volta à fila |
| Worker morre | Sem sinal de vida por 30 s, a tarefa volta e gasta uma tentativa |
| Banco cai | O worker espera e retoma sozinho |
| Banco cai na hora de registrar o fim | Um minuto depois do tempo limite da tarefa, ela volta à fila; a chave evita repetir o efeito |
| Falta uma tabela ou permissão | O worker encerra e diz o que executar: insistir não resolveria |
| `retry` com uma igual já esperando | Avisa e não faz nada: a que espera fará o trabalho |

**A garantia vale só para efeitos no nosso banco.** Um e-mail ou uma chamada externa pode se repetir; nesse caso, o serviço de destino precisa aceitar uma chave de repetição. Um sistema externo também não é desfeito com a transação.

## E-mails

Sem o worker em execução, nenhum convite nem confirmação sai: o pedido fica na fila e é enviado quando ele voltar.

No uso local, as mensagens vão para um simulador, o [Mailpit](https://github.com/axllent/mailpit) (licença MIT), que sobe com `docker compose up -d --wait`. Ele não entrega nada a ninguém. Veja-as em <http://127.0.0.1:8025>. Essa caixa serve ao desenvolvimento: quem a abre alcança os links de todas as pessoas fictícias.

```mermaid
sequenceDiagram
    participant Q as Quem pede
    participant P as PostgreSQL
    participant W as Worker
    participant E as Servidor de e-mail
    Q->>P: linha em outgoing_emails e tarefa, na mesma transação
    W->>P: pega a tarefa: só o identificador da mensagem
    W->>W: sorteia o código
    W->>P: prepare_email: ainda vale? grava o hash e devolve o endereço
    W->>E: envia, sem transação aberta
    W->>P: record_delivery: enviado
```

| Situação | O que acontece |
| --- | --- |
| Serviço fora do ar | Repete por cerca de 15 minutos, em 8 tentativas. Depois, "falhou" |
| Serviço recusa o endereço | "falhou" na hora: repetir não resolve |
| Queda **antes** de enviar | A tarefa volta e envia |
| Queda **depois** de enviar e antes de anotar | A mensagem pode chegar duas vezes. Os dois últimos códigos valem até um ser usado; os mais antigos, não |
| Troca de e-mail para um endereço que já é de outra conta | Nada é enviado, e ninguém é avisado disso |
| Convite cancelado, trocado ou aceito, e-mail alterado ou perda da permissão de quem convidou | A tarefa atrasada percebe e não envia |
| Worker sem configuração de e-mail válida | Não inicia, e diz o que corrigir |

- **O código nunca é gravado legível.** Só existe na memória do worker e na mensagem. A fila e os logs têm só identificadores.
- **Fora de produção**, só o simulador, em `127.0.0.1`, e só endereços terminados em `.example`. Um endereço real digitado por engano é recusado.
- **Em produção**, o simulador é recusado: são exigidos servidor, criptografia, usuário, senha e um remetente real. Nenhum provedor foi contratado nem testado.
- **Avisos de segurança** usam a mesma tabela e o mesmo envio, mas não têm link nem contam nos limites. São pedidos na mesma transação da mudança que anunciam.
- **Limites:** uma confirmação por minuto e dez por dia para cada endereço, somando os convites, e cem convites por dia para cada empresa.

As variáveis `MAIL_…` estão no `.env.example`. A tarefa não usa `idempotent_task`, porque um envio não pode ser desfeito com a transação: quem decide se ela ainda vale é `prepare_email`.

## Criar uma tarefa

```python
@idempotent_task(queue, "vendas.evento", timeout=30, effect=save_sale)
async def read_sale(*, attempt: int, sale_id: str) -> dict:
    sale = await fetch_sale(sale_id)  # consulta e calcula; pode ser repetida
    return {"total": str(sale.total)}
```

- A função **calcula** e pode repetir. `effect` **grava**, dentro da transação.
- Lance `PermanentFailure` quando tentar de novo não resolve.
- Enfileire com `enqueue(session, queue, "vendas.evento", chave, sale_id=…)`.
- Argumentos ficam gravados na fila: envie identificadores, nunca conteúdo nem dados pessoais. Os logs mostram nome, número, tentativa e tipo do erro, sem argumentos nem mensagem.
- Registre a função em `_queue`, em `app/jobs/__main__.py`.
- Se `effect` grava em uma tabela nova para o worker, [conceda o acesso](DATABASE.md#papéis-e-permissões) em uma migração.

Use `async` com pausas reais. Um cálculo longo sem `await` impede o worker de avisar que está vivo: outro pode assumir a tarefa, e em dois minutos o supervisor o encerra.

## Por que o Procrastinate

| Opção | A favor | Contra |
| --- | --- | --- |
| **Procrastinate 3.12** (escolhido) | Fila no próprio PostgreSQL, com o mesmo driver; a tarefa entra na transação de quem a cria; publicado desde 2019, com 10 versões no último ano | Recuperação de tarefas abandonadas, parada no Windows e volta após queda do banco ficaram por nossa conta |
| PgQueuer 2.4 | Também no PostgreSQL e assíncrono; muito ativo | Mais novo (2024), com 22 versões no último ano |
| Celery 5.7 | O mais usado, com muito material | Pede RabbitMQ ou Redis; não tem suporte oficial ao Windows |
| Dramatiq 2.2, RQ e ARQ | Simples e maduros | Pedem RabbitMQ ou Redis |
| Tabela e código próprios | Nenhuma dependência | Concorrência e aviso de tarefa nova são fáceis de errar |

Um segundo serviço significaria mais um item para instalar, proteger e copiar no backup. Além disso, gravar no banco e enfileirar deixariam de ser uma operação só. O volume esperado, de uma loja, não justifica esse custo. Se um dia justificar, as tarefas dependem só de `idempotent_task` e `enqueue`.

Versões e datas conferidas no PyPI em 23/12/2026.

## Atualizar a biblioteca

O esquema da fila é uma cópia fixa em `app/database/migrations/sql/`. Se uma versão nova do Procrastinate mudar o esquema, um teste falha. Nesse caso, crie uma migração com os arquivos que a biblioteca publica em `procrastinate/sql/migrations`, e não altere a `0002`.
