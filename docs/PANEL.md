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

## Saúde

`GET /painel/saude`, para proprietário e administrador, na última hora, em 24 horas ou em 7 dias. **Nada é consultado fora do banco.** Do worker, que atende todas as empresas, sai só quando ele deu o último sinal; o resto é da própria empresa, em contagens e tempos. Nenhum pedido, nome, identificador, texto ou mensagem de erro.

| Situação | Quer dizer |
| --- | --- |
| Funcionando | Há movimento, sem atraso nem falhas demais |
| Com problemas | Espera de mais de 2 minutos, três ou mais avisos na terceira tentativa, ou falhas em pelo menos 3 casos e 10% do total |
| Parado | Ninguém está trabalhando nisso: worker sem sinal há 1 minuto, Bling sem acesso ou conexão trocada |
| Sem movimento | Está pronto, e nada chegou. Pode ser só falta de vendas |
| Desligado | Alguém o desligou, ou este servidor não o oferece |

- O que espera conta mesmo se chegou antes do período: é o mais antigo que mostra uma fila parada.
- A metade mais rápida (p50) aparece sempre; o limite de 95% dos casos (p95), só com 20 medidas ou mais, junto com a quantidade.
- Os tempos medidos até hoje são de simulação. **Eles não são uma promessa de velocidade.**
- O descanso de um provedor de IA vale para o processo que o percebeu. Com mais de uma API, cada uma mostra o próprio.

**Retenção:** a saúde não guarda nada novo. Ela conta o que já existe, com os prazos de cada parte: avisos e tarefas terminadas por 30 dias, vendas e avaliações por 90. O uso de IA ainda não tem prazo.

Para manter o worker de pé e conferir a fila por um agendador, veja [WORKER.md](WORKER.md#manter-o-worker-de-pé).

## Uso da IA

`GET /painel/uso`, só para o proprietário, com o uso das últimas 24 horas, 7 ou 30 dias, por provedor, modelo, recurso e pessoa. Nenhuma pergunta nem resposta aparece. As regras de reserva e de limite estão em [ASSISTANT.md](ASSISTANT.md).

| O que aparece | O que é |
| --- | --- |
| Custo estimado | Tokens informados pelo provedor vezes a tabela de preços do Teseu. **Não é a cobrança** |
| Reservado | O máximo do que está em andamento ou terminou sem contagem |
| Sem contagem | Chamadas de que ninguém sabe o uso. Valem a reserva, e nunca zero |
| Recusadas | O provedor recusou antes de gerar. Não custam |
| Restam | O limite menos o estimado e o reservado |

- Cada estimativa diz a versão e a fonte da tabela. Uma chamada simulada usa preço inventado, e a tela avisa.
- O proprietário escolhe a partir de quanto do limite a tela avisa, entre 50% e 95%; o começo é 80%. **O aviso não impede nada.** Quem impede é o limite, no banco, antes de cada chamada.
- Os valores ficam em dólares: nenhuma regra de câmbio foi definida.
- **Não há custo por mil sugestões.** Elas saem de regras fixas, sem IA.

## O que o painel não mostra

| Pedido no roadmap | Por que ainda não |
| --- | --- |
| Metas | Nenhuma política foi definida. Um valor inventado pareceria uma cobrança |
| Devoluções | Falta decidir como elas entram na conta |
| Vendas causadas pelas sugestões | O Teseu só observa. Provar a causa exige um experimento |
| "Hoje", "esta semana" e "este mês" | O fuso e os limites desses períodos ainda não foram decididos |
