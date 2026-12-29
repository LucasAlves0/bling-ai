# Recomendações aprendidas com as vendas

O Teseu pode contar as vendas passadas, apontar produtos que saem juntos e, **só depois de uma pessoa conferir**, transformar um par em regra de [sugestão](OFFERS.md). Entrega 15, em revisão. Validada **só com vendas inventadas**.

- **Não é IA.** São contagens com frações exatas, em `app/learning/`.
- **Está desligado.** Exige `PDV_LEARNED=true` no servidor, que não inicia assim em produção.
- **Ainda não há de onde ler as vendas passadas.** Só a fonte simulada existe ([por quê](#de-onde-vêm-as-vendas)). Sem uma fonte, a tela explica, e nada pode ser analisado.
- **As regras escritas à mão não dependem disto.** Com o recurso desligado, elas funcionam como antes.

| Passo | Quem | O que acontece |
| --- | --- | --- |
| 1. Analisar | Quem tem a curadoria pede; o worker faz | As vendas viram cestas, e as cestas viram pares com as contas à vista |
| 2. Decidir | Curadoria | Cada par é aceito, corrigido ou rejeitado. Nada entra em vigor |
| 3. Publicar | Curadoria | Os aceitos com compatibilidade **confirmada** viram regras, todos juntos |
| 4. Voltar atrás | Curadoria | As regras aprendidas saem de vigor na hora. As manuais ficam |

## De onde vêm as vendas

`app/learning/history.py` diz o que uma fonte precisa entregar: pedidos com itens, situação, dia, o que voltou e **que período ela garante ter inteiro**. Nenhuma fonte real serve hoje:

- a lista de pedidos do Bling não traz os itens, e as ferramentas de produto não foram lidas em uma conta real (DT-49);
- ela não separa as lojas (DT-45);
- as [vendas acompanhadas](POS_EVENTS.md) só cobrem o tempo em que o Teseu estava ligado, e são apagadas após 90 dias.

**Nenhum dado de quem comprou entra na conta.** O contrato não tem um campo para isso, e uma fonte que o receba precisa descartá-lo antes.

## Que vendas contam

Uma cesta é o conjunto de produtos diferentes que ficaram com o cliente em um pedido.

| Situação | O que acontece |
| --- | --- |
| Situação que a [regra da empresa](RULES.md) não soma, como cancelado | O pedido fica fora |
| Item devolvido inteiro | O item sai. Se nada restou, o pedido também |
| O mesmo produto em duas linhas, ou o mesmo pedido em duas páginas | Conta uma vez |
| Mais de 30 produtos diferentes | Fica fora: parece reposição, e não uma compra |
| Item sem produto, quantidade estranha, devolução não informada, situação que a conta não lista ou loja ausente em uma análise por unidade | Fica fora como **dúvida** |

**Se mais de 5% dos pedidos têm dúvida, não há resultado.** Também não há se o período não estiver inteiro, se um pedido vier de dois jeitos ou se a conexão, a regra ou a unidade mudar durante a leitura. O motivo aparece na tela.

Por unidade, só entram as lojas do Bling [ligadas](LINKS.md) a ela.

## As contas

São 270 cestas: 90 têm X, 45 têm Y e 45 têm os dois.

| Medida | Conta | Neste exemplo |
| --- | --- | --- |
| Frequência (suporte) | Cestas com os dois ÷ todas | 45 ÷ 270 = 1/6 |
| Confiança de X → Y | Cestas com os dois ÷ cestas com X | 45 ÷ 90 = 1/2 |
| Popularidade de Y | Cestas com Y ÷ todas | 45 ÷ 270 = 1/6 |
| Lift | Confiança ÷ popularidade de Y | 1/2 ÷ 1/6 = 3 |

Y sai 3 vezes mais com X do que em geral. **Um lift de 1 é o acaso:** um produto que todos levam tem confiança alta com qualquer coisa, e não é uma recomendação. Y → X é outro par, com outra confiança (1).

Um par só aparece se passar de todos os mínimos:

| Critério | Valor | Para quê |
| --- | --- | --- |
| Janela | 180 dias, até 2 ou 3 dias atrás | Os últimos dias ainda mudam. A data é a de UTC, por isso a folga |
| Cestas na descoberta | 200 | Com poucas vendas, a resposta é "poucas vendas" |
| Cestas com os dois | 10 | Não se apoiar em coincidência |
| Confiança | 10% | |
| Lift | 1,5 | |
| Semanas diferentes com o par | 4 | Uma promoção de uma semana não é um hábito |
| Última venda de cada produto | Há no máximo 45 dias | Não sugerir o que saiu de linha |

A lista traz até 200 pares, os de maior lift. Se mais passaram, a tela diz quantos.

**Estes números são de piloto**, escolhidos para vendas inventadas. Os da loja são uma [decisão](#decisões-que-faltam).

**Os pares são descobertos nos primeiros 3/4 da janela.** O último quarto só confere: a tela mostra as mesmas contas nos dois, lado a lado. Se o lift some no fim, o par provavelmente era acaso ou estação. Isso não o retira da lista: quem decide é a pessoa.

**O que as contas não dizem:** que Y serve em X, que uma venda causou a outra ou que o par dá lucro. A margem aparece sempre como desconhecida, porque ninguém a informa ao Teseu.

## Decidir e publicar

- **Aceitar** exige um título. **Rejeitar** exige o motivo.
- **Só entra em vigor o que tem compatibilidade confirmada, com a evidência escrita.** Vender junto não prova que serve. Um par aceito sem isso espera.
- **Corrigir é decidir de novo.** Cada decisão é uma linha nova, e nenhuma é alterada: o banco recusa.
- **Vale a decisão mais nova sobre os dois produtos**, na mesma unidade e conexão, mesmo que ela esteja em outra análise. Se ela rejeitou o par, ou retirou a confirmação, nenhuma publicação o leva, nem uma antiga.
- **Uma aprovação superada não é publicada.** Se outra decisão também aceitou o par, com outro título, evidência ou limites, publicar pela análise antiga é recusado: publique pela mais nova, ou decida de novo na antiga. A única exceção é pedir para [voltar a uma publicação](#voltar-atrás). O banco confere o mesmo, e só aceita uma decisão superada se ela esteve na publicação restaurada.
- **Publicar leva exatamente as decisões que a tela mostrava.** Se alguém mudou uma delas, ou publicou antes, a segunda pessoa é recusada e vê a situação atual. Vale também para uma mudança feita enquanto o Bling responde.
- **Os produtos são procurados de novo no Bling.** Um que saiu do cadastro impede a publicação inteira.
- **Uma regra escrita à mão nunca é trocada.** Com o mesmo par na mesma unidade, a publicação é recusada e diz qual é.
- **Uma publicação substitui a anterior de uma vez.** Ou todas as regras mudam, ou nenhuma.

As regras publicadas são regras de sugestão comuns: a mesma conferência de estoque, unidade, pessoa e computador, e o limite de uma sugestão por venda. A lista as marca como "Aprendida". Elas podem ser pausadas e arquivadas uma a uma, e só mudam por outra publicação. **Uma que alguém pausou ou arquivou volta pausada** na publicação seguinte: quem publica outro par não a solta sem querer. "Retomar" a traz de volta.

### Voltar atrás

| Como | Efeito |
| --- | --- |
| **Tirar de vigor** | Arquiva todas as regras da publicação em vigor, mesmo as pausadas. Funciona com o recurso desligado |
| **Voltar a esta**, em uma publicação anterior | Cria uma nova com as mesmas decisões. Os títulos e limites são os daquela época. É recusada se, depois, alguém rejeitou um dos pares ou retirou a confirmação |
| Desligar `PDV_LEARNED` e reiniciar | O caixa e a simulação ignoram as regras aprendidas, sem apagar nada |

Ao tirar de vigor, pausar ou arquivar, uma sugestão que já estava na tela some na leitura seguinte. **Ao só desligar a chave, não:** nenhuma nova nasce, e a que já estava na tela dura até vencer, em até 5 minutos. Para conter algo na hora, tire de vigor.

## Limites e guarda

- Uma análise por vez em cada empresa, e 20 em 24 horas.
- Uma análise que um worker abandonou volta em 20 minutos, até 3 vezes.
- **Só contagens ficam no banco:** nenhum pedido, cliente, valor ou loja de um pedido. Uma análise é apagada após 90 dias, menos aquela em que alguém decidiu sobre algum par: a decisão explica uma regra, ou impede que um par recusado volte.
- A trilha administrativa guarda quem pediu, decidiu, publicou e reverteu.
- No banco, as tabelas seguem o isolamento por empresa, e só funções próprias as mudam (`0063`).
- **Depois do primeiro uso, o banco não volta para antes da `0063`.** A trilha já guarda as ações dela, e a volta é desfeita inteira. Desfazer é restaurar um [backup](BACKUP.md).

**Tempo medido** da conta, sem banco e sem Bling, em um computador comum, com pedidos inventados: 5 mil pedidos em 0,1 s, 20 mil em 0,6 s e 100 mil, que é o limite, em 4 s. Roda fora do caminho das sugestões. Ler as páginas do Bling levará muito mais, e não foi medido.

## Experimento

Observar que alguém comprou depois da sugestão [não prova que ela causou a compra](OFFERS.md#como-os-resultados-são-contados). Para saber, é preciso um grupo que não a recebe. **Nenhum experimento está ligado, e nenhum cliente ou vendedor participa de um.** O que existe é o método, ensaiado com uma loja inventada (`app/learning/experiment.py`), que a tela mostra com esse aviso.

| Escolha | Como | Por quê |
| --- | --- | --- |
| Quem é sorteado | A pessoa naquela semana, e não cada venda | Quem viu a sugestão se lembra dela na venda seguinte |
| Como | Uma conta fixa sobre um identificador | O grupo é sempre o mesmo, e ninguém escolhe |
| Quem é contado | Toda venda em que a regra serviria, tendo visto a oferta ou não | Contar só quem viu escolheria as vendas mais longas |
| O que é medido | Vendas finalizadas em que Y entrou depois e não voltou | Uma venda cancelada ou devolvida não é um ganho |
| Margem adicional | Só se toda compra mantida a informar. Senão, "desconhecida" | Não inventar |

O resultado é um intervalo de 95%, ou nenhum:

| Resultado | Quando |
| --- | --- |
| Amostra insuficiente | Menos de 30 blocos por grupo, ou de 50 compras somadas |
| Inconclusivo | O intervalo inclui o zero |
| Mais ou menos compras | O intervalo inteiro está de um lado |

Em 200 lojas inventadas por caso: sem efeito nenhum, o método afirmou um em 10 (5%, o esperado). Com um efeito de 6 pontos, encontrou-o em 198. São 12 pessoas por 12 semanas, com 25 oportunidades cada: **a loja real pode levar meses para ter essa amostra, ou não a ter.**

**Para fazer um de verdade falta**, além das decisões abaixo: guardar as oportunidades do grupo que não recebe, sem avisar ninguém; a devolução, que os avisos do caixa não trazem; e a autorização de quem vai participar.

## Decisões que faltam

Nenhuma delas foi tomada. Até lá, vale o comportamento seguro da última coluna.

| Decisão | Até lá |
| --- | --- |
| Janela, mínimos e limites da loja | Os números de piloto, só com vendas inventadas |
| O que fazer quando a fonte não sabe se houve devolução | Conta como dúvida |
| Usar a margem, e de onde ela viria | Desconhecida, e nunca estimada |
| Quem confirma a compatibilidade e que evidência basta | Quem tem a curadoria escreve a evidência |
| De quanto em quanto tempo analisar e revisar | Só quando alguém pede |
| Tamanho e duração do grupo de controle, e a regra para parar | Nenhum experimento |

## Ver funcionando

Na [demonstração](DEMO.md), entre como Ana e abra **Sugestões**. Os testes estão em `tests/test_learning.py` e `tests/integration/test_recommendations.py`.
