# Painel

A visão de quem acompanha a loja. Ele só lê o que o Teseu já guardou: abrir ou atualizar não consulta o Bling nem um modelo de IA. Tudo foi testado com dados fictícios.

## O que cada número diz

Nenhum número aparece sozinho. Ele vem com o critério e com uma destas marcas:

| Marca | Quer dizer |
| --- | --- |
| Fato | Contado a partir do que o Bling respondeu |
| Estimativa | Calculado por uma tabela ou suposição, e não informado por quem cobra ou vende |
| Incompleto | É o que se sabe, e a tela diz o que falta |
| Inconclusivo | Casos de menos, ou nenhum: não dá para concluir |

Sem nenhum caso, o valor é "Sem dados", e não zero.

## Indicadores da loja

`GET /painel/visao`, para as últimas 24 horas, 7 ou 30 dias. O proprietário e o administrador veem a empresa toda; o gerente, só as unidades dele; o vendedor não tem esta área. Quem decide é a regra de leitura das vendas, no banco, a mesma da [Central](OPERATIONS.md). Os filtros de unidade e vendedor só escolhem entre o que a pessoa já alcança.

| Indicador | O que entra |
| --- | --- |
| Vendas finalizadas e o valor delas | Vendas acompanhadas que as [regras da empresa](RULES.md) dão como finalizadas, sem dúvida pendente. A soma é feita no servidor, com `Decimal` |
| Valor médio por venda | O valor dividido pelas vendas que têm valor |
| Canceladas ou excluídas | Como o Bling as mostra agora. Uma venda finalizada e depois cancelada muda de lugar |
| Ainda abertas | A situação de agora |
| Sem confirmação | Última consulta sem resposta, atrasada ou com uma situação que nenhuma regra explica. Fica fora das somas |
| Sugestões vistas e peça incluída depois | A mesma conta dos [resultados](OFFERS.md#como-os-resultados-são-contados). Não prova que a sugestão foi a causa |

- **Não é o total do Bling.** Só entram as vendas que o Teseu acompanhou no caixa. O total de pedidos fica em Vendas, com o próprio critério.
- **O período usa a data em que o Teseu soube da venda.** A data do pedido não é guardada na projeção, e nenhuma outra é suposta.
- Uma conexão nova recomeça a história: os códigos podem ser de outra conta.

### Quando a conta é incompleta

A tela diz qual destes motivos vale: Bling desconectado, avisos desligados, período que começa antes da conexão atual, procura por vendas sem aviso atrasada ou cortada, vendas sem confirmação, regras de negócio que mudaram no meio ou mais de 20 mil vendas.

## O que o painel não mostra

| Pedido no roadmap | Por que ainda não |
| --- | --- |
| Metas | Nenhuma política foi definida. Um valor inventado pareceria uma cobrança |
| Devoluções | Falta decidir como elas entram na conta |
| Vendas causadas pelas sugestões | O Teseu só observa. Provar a causa exige um experimento |
| "Hoje", "esta semana" e "este mês" | O fuso e os limites desses períodos ainda não foram decididos |
