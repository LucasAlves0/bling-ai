# Consultas de vendas

O que o Teseu lê dos pedidos do Bling, como soma e o que ele se recusa a afirmar. Entregas 7.2 e 7.3. O que conta como venda está em [RULES.md](RULES.md).

Tudo passa por `app/sales_service.py`. As rotas, a tela e o chat usam as mesmas funções, então dão os mesmos números.

## Rotas

| Rota | O que devolve |
| --- | --- |
| `GET /pedidos/vendas` | Uma página de pedidos de um período, com filtro opcional por `situacoes` ou por `grupo` |
| `GET /pedidos/vendas/{id}` | Um pedido com os itens, pelo ID interno e não pelo número |
| `GET /pedidos/vendas/situacoes` | As situações da conta |
| `GET /pedidos/vendas/total` | A soma de um período |
| `GET /pedidos/vendas/comparacao` | Dois períodos escolhidos por quem pergunta, e a diferença |
| `GET /pedidos/vendas/periodos` | As datas de hoje, desta semana e deste mês, se a empresa os definiu |

## O que um total garante

- **Cálculo em `Decimal`**, de todas as páginas, com cada pedido contado uma vez.
- **Uma regra só e uma autorização só.** Se a conexão mudar no meio, nada é devolvido.
- **Ou é completo, ou diz que não é.** Um total parcial traz o motivo, quantas páginas entraram e não tem valor médio.
- **Um pedido que muda durante a soma** (outro valor, data ou situação na página seguinte) torna o total incompleto.
- **Uma situação que a conta não lista** deixa o pedido fora, e a resposta diz quantos foram.
- O valor médio é o valor dividido pela quantidade, em centavos. Sem pedidos, não existe.

## Comparar períodos

A tela sugere os dias logo antes, na mesma quantidade, e a pessoa pode mudar. É uma sugestão visível: a empresa não definiu o que é um "período equivalente".

| Caso | O que aparece |
| --- | --- |
| O outro período somou zero | A diferença em reais, sem percentual |
| O outro período somou um valor negativo | O mesmo |
| Um dos dois ficou incompleto | Os números parciais, sem diferença nem percentual |
| Durações diferentes, ou dias em comum | A comparação, com um aviso |

## Quantas vezes o Bling é chamado

Cada consulta fazia uma apresentação nova ao servidor MCP. Agora, as chamadas de uma mesma operação usam a mesma sessão (`BlingReading.kept_open`). A vez na fila, a permissão da pessoa e a autorização continuam sendo conferidas antes de cada chamada, e um acesso renovado abre outra sessão.

| Páginas de 100 pedidos | Requisições antes | Requisições agora | Tempo antes | Tempo agora |
| --- | --- | --- | --- | --- |
| 1 | 24 | 10 | 133 ms | 65 ms |
| 3 | 40 | 12 | 244 ms | 85 ms |
| 10 | 96 | 19 | 560 ms | 159 ms |

Medido em 24/12/2026 com o Bling **simulado**, sem rede: o tempo é só o do programa. No Bling real, cada chamada ainda leva o tempo da rede e respeita o [ritmo](INTEGRATIONS.md), de até 3 por segundo. Uma comparação soma as páginas dos dois períodos.

## Limites conhecidos

- O filtro por situação nunca foi observado no Bling real ([DT-48](TECHNICAL_DEBT.md)).
- Não há consulta por unidade ([DT-45](TECHNICAL_DEBT.md)).
- A paginação do Bling é por número. Se um pedido sair da lista entre duas páginas, outro pode ser pulado, e isso não tem como ser percebido.
- Os valores são mostrados em reais. O Bling não informa a moeda na lista.
- O chat não entende "hoje" ou "este mês": ele pede as datas. Os atalhos existem só na tela de Vendas.
