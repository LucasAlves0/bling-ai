# 0001 · MCP para consultas, REST só para o que ele não faz

- **Data:** 24/12/2026
- **Estado:** proposto. Vale para a implementação da entrega 6 e aguarda o aceite do proprietário.
- **Referências:** [Issue 28](https://github.com/LucasAlves0/bling-ai/issues/28), [roadmap 6.1](../ROADMAP.md#6-integração-empresarial-com-o-bling), [POS_MONITORING_RESULTS.md](../experiments/POS_MONITORING_RESULTS.md)

## Contexto

O Bling pode ser lido por dois caminhos, cada um com a própria autorização. A aplicação usa o servidor MCP oficial. O experimento do PDV usou a API REST e webhooks de um aplicativo próprio. Os dois sabem ler um pedido, e duas implementações da mesma regra acabam divergindo (DT-20).

| Operação | MCP | REST e webhooks |
| --- | --- | --- |
| Listar pedidos por período e situação | Sim, em uso. Validado com o Bling real | Existe, sem uso na aplicação |
| Detalhe de um pedido | Sim, em uso. Validado com o Bling real | Lido no experimento, com o Bling real |
| Situações | Só pelas transições (DT-09) | Consulta própria, não avaliada |
| Avisar que um pedido mudou | **Não oferece** | Webhook, observado com o Bling real |
| Filtrar pedidos por loja ou vendedor | **Não há parâmetro** em `listSalesOrders` | Não verificado |
| Dizer de que conta é a conexão | **Nenhuma ferramenta conhecida** | Não verificado |
| Criar, alterar, excluir | Oferece, e a aplicação não executa | Não usado |

## Decisão

1. **O MCP continua sendo o caminho de toda consulta** que ele atende: listagem, detalhe, situações e totais.
2. **REST e webhooks entram só para o que o MCP comprovadamente não faz.** Hoje, isso é saber que uma venda mudou, na entrega 8. Nada de REST é implementado na entrega 6.
3. **O resto da aplicação não conhece o conector.** Ele recebe `SalesOrdersPage`, `SalesStatusCatalog` e o detalhe já reduzido, de `app/sales_orders.py`. Um leitor REST terá de devolver os mesmos valores e passar pelos mesmos testes.
4. **Cada conector tem a própria autorização** (`Connector`, em `app/integrations/contracts.py`). O acesso de um nunca serve ao outro.
5. **A conta do outro lado é "não provada" até o próprio conector dizer qual é.** Nome, e-mail, loja ou um pedido parecido não provam que o MCP e a REST falam da mesma conta. Sem prova:
   - uma autorização nova é tratada como possivelmente de outra conta: ganha outra geração, e nada da anterior é reaproveitado;
   - nenhum dado de um conector pode ser cruzado com o do outro.

## Alternativas

| Alternativa | Por que não |
| --- | --- |
| Só REST | Exige cadastrar um aplicativo por empresa, refazer o que já foi validado e guardar um segredo de cliente |
| Só MCP | Não avisa sobre vendas novas: a central ao vivo da entrega 8 teria de perguntar o tempo todo, dentro de um limite que é da conta inteira |
| Os dois para tudo, com um de reserva | Duas interpretações da mesma regra, e uma falha de um viraria um número diferente no outro |

## Consequências

- O filtro de pedidos por unidade depende de algo que o MCP não oferece. Enquanto isso não mudar, gerentes e vendedores continuam sem pedidos (6.3).
- Ligar as duas conexões à mesma conta, na entrega 8, exige uma prova ou uma confirmação de quem administra a empresa.
- O experimento em `experiments/` continua separado: `app/` não importa nada dele.

## Falta provar com o Bling real

- Se o servidor MCP aceita autorizar só `bling:read` (DT-07).
- Se alguma resposta do MCP ou da REST identifica a conta de forma estável.
- Se a revogação feita aqui também vale no Bling.
