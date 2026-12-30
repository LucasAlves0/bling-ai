# Produtos, preços e estoque

O que a tela **Produtos** mostra e o que falta para ela funcionar com o Bling. Entrega 7.4, em revisão. Validada **só com uma fonte simulada**.

## O que está ligado hoje

**Nada consulta produtos ou estoque no Bling.** Os contratos dessas ferramentas do MCP nunca foram lidos em uma conta real. Nome, filtros e o significado de cada saldo não podem ser supostos: "disponível" e "físico" trocados fariam alguém vender o que não existe. Enquanto isso, a tela diz que a consulta não está disponível.

O resto está pronto: a regra de quem vê o quê, os vínculos dos depósitos, o cálculo, a tela e os testes. A leitura do Bling também foi escrita, em `app/products/bling.py`, a partir da documentação pública, e **está desligada** ([o que foi preparado](BLING_MODULES.md#o-que-foi-preparado)). Falta:

1. Leia os contratos no catálogo real, com autorização do proprietário ([DT-49](TECHNICAL_DEBT.md)).
2. Siga a [conferência](BLING_MODULES.md#para-ligar-a-conferência-em-uma-conta-real), corrija o leitor no que for diferente e inclua as ferramentas em `READ_TOOLS`, se forem só de leitura.
3. Passe-a a `create_app`, em `app/main.py`.

Uma fonte marcada como simulada impede o início em produção, e a tela avisa que os dados são simulados.

## De quem é cada depósito

O proprietário liga o código do depósito a uma unidade em **Administração › Vínculos**. As regras são as [das lojas](LINKS.md#regras): código como texto, um dono só, senha recente, registro na trilha e nova confirmação depois de uma conexão nova. O Teseu não deduz nada pelo nome.

| Quem | Depósitos que entram |
| --- | --- |
| Proprietário e administrador | Todos os que o Bling listar. Os não ligados aparecem em "Sem unidade" |
| Gerente e vendedor | Só os ligados às próprias unidades |

- **O que a pessoa não alcança nem é pedido ao Bling.** Buscar tudo e esconder depois deixaria a soma contar.
- O banco repete o limite por conta própria, com *Row-Level Security* em `bling_deposit_links`.
- Os vínculos são lidos antes e depois da consulta. Se mudarem no meio, nada é mostrado.

## Saldo

| Na tela | Quer dizer |
| --- | --- |
| Um número | Saldo disponível, como o Bling o chama |
| Sem estoque disponível (0) | O Bling respondeu zero |
| Saldo negativo | O Bling respondeu um valor abaixo de zero |
| Saldo não informado | O Bling respondeu sem este saldo. Não é zero |
| Falta o saldo de algum depósito | A soma dos outros não é mostrada como total |
| Nenhum depósito ligado | Ninguém disse de qual unidade é o estoque |
| Estoque indisponível agora | Só a consulta de estoque falhou. O produto continua valendo |

- Um depósito conta uma vez. Se vier repetido com valores diferentes, nenhum dos dois vale.
- O disponível nunca é calculado a partir do físico ou do reservado.
- Um saldo informado há mais de 15 minutos aparece como antigo.

## Código e preço

- **O código é texto.** `0012`, `12` e `0012-A` são três produtos. A procura por código só traz o idêntico e avisa se houver parecidos.
- Dois produtos podem ter o mesmo código no Bling: os dois aparecem, com o ID de cada um.
- **Um preço só aparece com a origem dele.** Sem isso, a tela diz "Preço não informado". Custo não faz parte desta consulta.

## Produtos vendidos em um período

Quem usa isto é a [análise do assistente](ASSISTANT.md#análises-de-produtos).

`app/products/sold.py` lê os itens vendidos e `app/products/analysis.py` faz as contas: mais vendidos, comparação, maior alta e queda, média por dia e se o saldo dura um prazo. **Só com uma fonte simulada:** nenhuma de verdade existe.

| Por que não estas fontes | |
| --- | --- |
| A lista de pedidos do Bling | Não traz os itens. Ler um a um gastaria uma consulta por pedido |
| As vendas acompanhadas pelos avisos | Só cobrem o tempo em que o Teseu estava ligado, e um item pode mudar depois ([POS_EVENTS.md](POS_EVENTS.md)) |
| Um relatório de produtos do MCP | Nenhum teve o contrato lido em uma conta real ([DT-49](TECHNICAL_DEBT.md)) |

- **Só a empresa toda**, para quem vê o faturamento ([DT-45](TECHNICAL_DEBT.md)). Contam as situações da [regra](RULES.md) que valia no começo; se ela mudar no meio, a análise é refeita.
- **A identidade é o produto do cadastro**, e não o código. Um item sem produto fica fora e torna o período incompleto.
- **Um período incompleto não dá diferença, alta, queda, média nem duração do saldo.** Vale para uma página que falhou, um pedido que mudou no meio, uma quantidade que não se entende e mais de 50 páginas.
- Um valor que falta não é zero. Um produto fora de um período **inteiro** não vendeu, e aí é zero.
- Períodos de durações diferentes só se comparam pela média por dia, se a pessoa pedir. Ela conta todos os dias do calendário.
- Se o saldo dura o prazo é uma conta com o ritmo de um período escolhido pela pessoa. Não é previsão nem sugestão de compra.
