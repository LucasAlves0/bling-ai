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

- **Um aviso conta uma vez** por empresa e conector, mesmo que chegue oito vezes ao mesmo tempo. Dois avisos diferentes nunca viram um, ainda que tragam os mesmos valores.
- **Um aviso vale na conexão em que chegou.** Se a empresa conectar de novo ao Bling, o que estava na fila é descartado sem nenhuma consulta: o mesmo código pode ser de outro pedido, em outra conta. O endereço também para, até o proprietário cadastrar outra vez.
- **Aviso com mais de 5 dias não entra.** O Bling insiste por até 3.
- **A limpeza roda a cada hora**, no worker, e apaga o que terminou há mais de 30 dias. O que está pendente fica. Como 30 é maior que 5, um aviso apagado não volta.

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
| `app/pos/worker.py` | Tarefas e limpeza |
| Migração `0028` | `bling_event_sources`, `bling_events` e as funções |
