# Vendas no caixa: avisos do Bling

Como o Teseu fica sabendo que uma venda mudou no Frente de Caixa. Entrega 8, em revisão. Validada **só com avisos simulados**: nenhum endereço foi cadastrado no Bling. A validação real é da entrega 8.5.

## Entrada

O Bling envia um aviso quando um pedido é criado, alterado ou excluído. O caminho é `POST /eventos/bling/{origem}`, separado do login das pessoas.

1. **Origem.** O identificador no endereço diz a empresa. Cada empresa tem o seu.
2. **Assinatura.** Um HMAC dos bytes recebidos, com o segredo do aplicativo do Bling. Vem antes de ler o conteúdo.
3. **Conteúdo.** Formato, versão e conta. Só pedidos de venda.
4. **Gravação.** O aviso e a tarefa dele, na mesma transação. Só então a resposta é 204.

| Resposta | Quando |
| --- | --- |
| 204 | Gravado agora, ou já estava |
| 400, 413, 415, 422 | Formato, tamanho, tipo ou assunto que não serve |
| 401 | Endereço desconhecido ou assinatura errada, sem dizer qual |
| 409 | Autêntico, mas de outra conta, de outra conexão, velho demais ou do futuro |
| 5xx | Não foi gravado. O Bling envia de novo |

**O que é guardado:** códigos do pedido, da loja, do vendedor e da situação, total e datas. Cliente e itens não. O log diz só o motivo da recusa.

## Regras

- **Um aviso conta uma vez** por conexão, mesmo que chegue oito vezes ao mesmo tempo. Outra conta pode usar o mesmo identificador, e o aviso dela é outro. Se a mesma conta conectar de novo, um reenvio é lido mais uma vez: o que a conexão anterior não terminou foi descartado com ela. Dois avisos diferentes nunca viram um, ainda que tragam os mesmos valores.
- **Um aviso vale na conexão em que chegou.** Se a empresa conectar de novo ao Bling, o que estava na fila é descartado sem nenhuma consulta: o mesmo código pode ser de outro pedido, em outra conta. O endereço também para, até o proprietário cadastrar outra vez.
- **A venda espera desde que o aviso é aceito**, e não desde que alguém começa a lê-lo. Terminar uma leitura não apaga a espera de um aviso mais novo.
- **As travas seguem uma só ordem:** conexão, venda, avisos, contador da empresa. Uma função nova que trave duas delas segue a mesma ordem, ou duas podem esperar uma pela outra.
- **Aviso com mais de 5 dias não entra.** O Bling insiste por até 3.
- **A limpeza roda a cada hora**, no worker, e apaga o que terminou há mais de 30 dias. O que está pendente fica. Como 30 é maior que 5, um aviso apagado não volta.

## O que o Teseu guarda de cada venda

O aviso só diz que algo mudou. Quem diz como a venda está é o Bling, lido depois dele pela mesma conexão da página.

| Situação | O que acontece |
| --- | --- |
| Vários avisos do mesmo pedido | Uma leitura responde a todos. A hora do primeiro fica guardada |
| Aviso atrasado ou fora de ordem | Vale o mais novo. O antigo não desfaz nada |
| Duas leituras ao mesmo tempo | Vale a que começou por último |
| A consulta ainda não mostra o que o aviso disse | Dúvida `stale_detail` e nova tentativa. Depois de 10 minutos, vale o que o Bling responde |
| O Bling não encontra o pedido | Dúvida `missing`. Só um aviso de exclusão encerra a venda |
| O Bling não responde | Dúvida `no_answer`, com espera de 5 min a 6 h. As tentativas rápidas da mesma tarefa, e as de outros avisos durante a espera, contam como uma falha só (`retry_at`). Depois de 10 falhas, só um aviso novo ou um pedido da página recomeça, com a contagem do zero |
| Dois avisos de um pedido ainda não guardado | A venda nasce antes da leitura, e os avisos são travados em ordem: um espera o outro |
| Pedido excluído | Fica excluído. Nenhum aviso ou leitura o traz de volta |
| Reconexão no meio | A resposta é descartada |

**Com uma dúvida, nada é recomendado.**

**A etapa vem das [regras da empresa](RULES.md):** situações somadas são venda finalizada; as canceladas, cancelada; as "em aberto", aberta. Uma situação que a regra não cita fica **desconhecida**. Ficar parada não termina uma venda. Enquanto o proprietário não disser quais são os pedidos em aberto, nenhuma venda aparece como aberta.

**Do cliente, nada é guardado.** Dos itens, só produto, código, descrição, quantidade e valor. As vendas saem depois de 90 dias sem mudança.

### Conferência

| Rotina do worker | Intervalo | Limite |
| --- | --- | --- |
| Reler vendas abertas, desconhecidas ou com dúvida | A cada 15 s procura as que estão na hora. Cada uma, de 15 em 15 min, por 2 dias | 5 por vez |
| Retomar avaliações de [sugestões](OFFERS.md) que ficaram pelo caminho | A cada 10 s | 20 por vez |
| Enviar [avisos ao navegador](OFFERS.md#avisos-do-navegador), se estiverem ligados | Ao criar a sugestão, e a cada 10 s | 20 por vez |
| Fazer as [análises das vendas passadas](LEARNING.md), se estiverem ligadas | A cada 30 s | 1 por vez |
| Procurar vendas que nenhum aviso contou | 10 min por empresa, ontem e hoje | 2 páginas de 100 por minuto, até a última |
| Reler uma venda que acabou de terminar | Uma vez, 6 h depois da última mudança. Um aviso sem mudança não a cancela | 5 por vez |

### Até onde se procurou

A procura guarda em que página está, continua dali e recomeça depois da última. Uma conexão nova ou 2 horas sem terminar também a fazem recomeçar. `pos_companies.covered_at` diz quando foi a última volta que terminou, e `covered_whole`, se ela chegou ao fim da lista. **Isso não prova que nada ficou de fora:**

- a lista anda enquanto é lida, e uma venda nova empurra as outras de página. A volta seguinte encontra a que foi pulada;
- ela não traz os itens. Uma troca de itens sem mudar o total, em uma venda terminada, só aparece na releitura de 6 h depois;
- com mais de 5 mil vendas em dois dias, a volta para na página 50 e se declara incompleta;
- nada anterior a ontem é procurado.

**Que tempo ficou coberto.** Uma procura que leu até a última página guarda um intervalo em `pos_covered_spans`: do começo do primeiro dia procurado (5h em UTC, para não contar um pedaço do dia anterior) até a hora em que ela *começou*. O que entrou durante a leitura é da seguinte. Se encosta no intervalo anterior, ele cresce; se não, fica um buraco, e o [painel](PANEL.md#quanto-do-período-foi-acompanhado) o mostra. Uma procura interrompida, cortada ou de uma conexão que já mudou não guarda nada. Quando a primeira procura de uma conexão nova começa, `covered_at` e `covered_whole` da anterior são apagados.

Se o Bling pedir uma pausa, a rodada para. A conferência nunca gera uma recomendação.

**As consultas dos avisos dividem o ritmo com as da página, sem uma via reservada** ([DT-19](TECHNICAL_DEBT.md)). Um total longo pede uma página de cada vez, então um aviso espera no máximo a vez de quem já está na fila. Reservar um terço do ritmo deixaria as pessoas mais lentas o dia todo por um ganho de menos de um segundo.

## O worker não é uma pessoa

Ele entra em uma empresa por vez, com `service_transaction`. O banco só aceita isso do papel do worker e responde o perfil `service`, que não administra nada. Ele lê a conexão, o acesso cifrado e as regras em vigor daquela empresa, e por isso precisa de `BLING_TOKEN_KEYS`.

## Ligar

Desligado por padrão, e **a API não inicia em produção com `PDV_EVENTS=true`** até a validação real.

```powershell
.\.venv\Scripts\python.exe -m app.access --login proprietario@loja.example register-events CONTA
```

O comando pede a senha da pessoa e o segredo do aplicativo, que fica cifrado com `BLING_TOKEN_KEYS`. `CONTA` é o `companyId` dos avisos. `remove-events` desliga.

**Quem cadastra afirma que o aplicativo dos avisos e a conexão em uso são da mesma conta.** O Teseu não consegue provar ([decisão 0001](decisions/0001-conectores-do-bling.md)).

## Código

| Arquivo | Papel |
| --- | --- |
| `app/pos/events.py` | Contrato e assinatura |
| `app/pos/intake.py` | Cadastro e entrada |
| `app/routers/events.py` | A rota |
| `app/pos/projection.py` | Leitura, dúvidas e conferência |
| `app/pos/worker.py` | Tarefas, rotinas e limpeza |
| Migração `0028` | `bling_event_sources`, `bling_events` e as funções |
| Migração `0029` | `pos_orders`, `pos_companies`, o serviço e as funções |
| Migração `0037` | Identidade por conexão, ordem das travas, espera e procura por trechos |
| Migração `0061` | Contagem das falhas, recomeço depois de desistir e releitura de 6 h |
| Migração `0058` | Os intervalos cobertos, e a prova que não passa de uma conexão para outra |
