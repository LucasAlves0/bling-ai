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

## Atualização sozinha

A página pergunta a cada 5 segundos o que mudou, em `GET /operacoes/atualizacoes?desde=<cursor>`. Só com a área aberta e a aba à vista.

**Por que perguntar, e não uma conexão aberta (SSE).** Cada pergunta confere de novo a sessão, o perfil, as unidades e a empresa, sem um mecanismo à parte para derrubar conexões de quem perdeu o acesso. Também não prende uma conexão do banco por aba, e reiniciar a API não exige nada. O custo é até 5 segundos de atraso, pequeno perto do tempo entre o aviso e a leitura no Bling. Se um dia houver muitas abas, a troca fica atrás do mesmo cursor.

**Como nada se perde nem se repete.** Cada mudança em uma venda recebe o próximo número da empresa, na ordem em que as transações terminam. O cursor guarda três coisas:

| Parte | Se for diferente |
| --- | --- |
| O alcance: pessoa, perfil, conexão, vínculos e nomes | A lista inteira vem de novo |
| A maior versão recebida | Vêm só as vendas acima dela |
| Quais vendas estavam na tela | Vem também a relação das que devem ficar. As outras saem |

O cursor não dá acesso a nada: o que a pessoa vê é decidido de novo a cada pergunta. Um cursor inválido, de outra pessoa ou de antes de uma restauração do banco traz a lista inteira.

**Quando algo falha.** A espera cresce para 10, 20, 40 e 60 segundos, com uma variação para as abas não voltarem juntas. A tela mantém a última lista e diz desde quando está sem resposta. Uma sessão encerrada, ou outra empresa, apaga tudo na hora, e uma resposta atrasada é descartada. As perguntas automáticas não prolongam a sessão nem consultam o Bling.

**Medição**, em 24/12/2026, com 20.300 vendas guardadas, 300 na tela, um processo da API e o banco em contêiner no Windows:

| Abas perguntando ao mesmo tempo | Sem mudança, mediana | Lista inteira, mediana |
| --- | --- | --- |
| 1 | 0,1 s, 421 bytes | 0,2 s, 190 KB |
| 10 | 0,8 s | 1,2 s |
| 40 | 1,6 a 3,6 s | 3,2 a 4,0 s |

É um pior caso: abas reais não perguntam no mesmo instante. Nenhuma pergunta consultou o Bling.

## Onde está

| Lugar | O quê |
| --- | --- |
| `app/pos/operations.py` | Consulta, prazo e pedido de conferência |
| `app/routers/operations.py` | `GET /operacoes`, `GET /operacoes/atualizacoes`, `POST /operacoes/inatividade` e `POST /operacoes/{id_venda}/conferencia` |
| `app/static/operations.js`, `operations-view.js` | Filtros, contagens, atualização e tela |
| Migração `0030` | Nome da situação, prazo e as funções de leitura |
| Migração `0031` | Alcance do cursor, versão ao atender um aviso e índices |
