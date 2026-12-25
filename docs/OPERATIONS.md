# Central de Operações

A área **Operações** mostra as vendas que o Bling registrou no caixa. Entrega 8, em revisão. Validada **só com dados fictícios e o Bling simulado**.

Ela lê o que o worker já guardou ([POS_EVENTS.md](POS_EVENTS.md)). Abrir, filtrar ou atualizar a tela não consulta o Bling. Os números daqui são operacionais: o total de vendas da empresa continua em Vendas, com as [regras de negócio](BUSINESS_RULES.md).

## Quem vê o quê

| Perfil | Vendas |
| --- | --- |
| Proprietário e administrador | Todas da empresa, inclusive as sem unidade ou vendedor |
| Gerente | Todas das lojas ligadas às unidades dele |
| Vendedor | Só as próprias, nas unidades dele. O código do Bling precisa estar ligado a ele |

Quem decide é a regra de leitura de `pos_orders`, no banco. Uma venda sem loja informada, ou de uma loja que ninguém ligou, só aparece para quem administra a empresa. Quando a empresa conecta de novo ao Bling, as vendas da conexão anterior saem da tela: os códigos podem ser de outra conta.

O gerente não lê os vínculos dos outros. A função `pos_sale_places` diz a unidade e o vendedor só das vendas que a pessoa já vê.

## O que a tela diz

- **Quais vendas:** as que mudaram nas últimas 24 horas, e as abertas ou sem regra por até 2 dias. No máximo 300; se houver mais, a tela avisa.
- **Etapa:** aberta, finalizada, cancelada, excluída ou sem regra. Vem das regras da empresa. Enquanto o proprietário não disser quais situações são de pedidos em aberto, nenhuma venda aparece como aberta, e a tela explica.
- **Parada:** aberta ou sem regra, e sem mudança há 20 minutos. O proprietário muda o prazo, de 5 a 480. É só tempo: a etapa continua a mesma, e nada é dado como terminado.
- **Vendedor:** a pessoa ligada, "sem vendedor" (o Bling disse que não há), "não informado" (o Bling não disse) ou um código que ninguém ligou.
- **Dúvidas:** o Bling não respondeu, não encontrou o pedido ou ainda não mostra a mudança avisada.
- **Datas:** cada uma diz de onde veio, de um aviso ou de uma conferência. O tempo é contado pelo relógio do servidor.
- **Avisos:** desligados, à espera de um novo cadastro ou com fila. A tela nunca se diz em tempo real.

**Conferir de novo no Bling** pede ao worker uma leitura daquela venda, no máximo uma a cada 30 segundos.

Contagens e filtros são feitos na página, sobre o que ela já recebeu. Cliente, observações e parcelas não são lidos nem guardados.

## Onde está

| Lugar | O quê |
| --- | --- |
| `app/pos/operations.py` | Consulta, prazo e pedido de conferência |
| `app/routers/operations.py` | `GET /operacoes`, `POST /operacoes/inatividade` e `POST /operacoes/{id_venda}/conferencia` |
| `app/static/operations.js`, `operations-view.js` | Filtros, contagens e tela |
| Migração `0030` | Nome da situação, prazo e as funções de leitura |
