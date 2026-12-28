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

A tela diz qual destes motivos vale: Bling desconectado, avisos desligados, período que começa antes da conexão atual, tempo em que o Teseu não acompanhou a loja, procura por vendas sem aviso atrasada ou cortada, vendas sem confirmação, regras de negócio que mudaram no meio ou mais de 20 mil vendas.

### Quanto do período foi acompanhado

Uma procura que terminou há um minuto não diz nada sobre os dias de antes: ela só volta até ontem. Por isso o Teseu guarda [os intervalos realmente cobertos](POS_EVENTS.md#até-onde-se-procurou), e compara cada período pedido com eles.

| `cobertura` | Quer dizer | O que a tela mostra |
| --- | --- | --- |
| `completa` | Os intervalos cobrem o período inteiro, até o último instante | Zero é zero |
| `parcial` | Há buracos | "Incompleto", e de quando a quando cada buraco foi (`lacunas`) |
| `nenhuma` | Nada do período foi coberto | Sem vendas conhecidas, "Sem dados" no lugar de zero |

- **Nenhum intervalo é pequeno demais para aparecer.** A procura se repete a cada 10 minutos, mais ou menos, e só prova o que veio antes de ela começar. Por isso, com a loja funcionando bem, quase sempre faltam os últimos minutos: a cobertura é `parcial`, os indicadores de venda dizem "Incompleto", e a tela mostra desde que horas ("até agora, ainda sem conferência").
- **Uma venda com um aviso ainda não lido está sem confirmação**, e sai das somas até ser lida.
- **"As regras mudaram"** aparece também quando todas as vendas foram lidas com a mesma regra, se ela já não é a que vale.
- **Oportunidades são vendas**, e não decisões: três avisos da mesma venda contam uma.
- **Enquanto falta alguma coisa, nenhum indicador de venda é "Fato"**, nem "Sem confirmação: 0": uma venda que ninguém viu também pode estar sem confirmação.
- **Passado e atraso são avisos diferentes.** Até 1 hora sem prova no fim, a tela diz que o fim ainda não foi conferido. Um buraco no meio, ou um fim maior do que isso, é dito como tempo em que o Teseu não acompanhou a loja. Se a última procura terminou há mais de 1 hora, há também o aviso de atraso. A hora escolhe o texto: ela nunca esconde o intervalo.
- **Um buraco não some.** Se a loja ficou parada por mais tempo do que a procura alcança, as vendas daqueles dias não são buscadas depois, e o período continua incompleto enquanto as incluir.
- O período usa a data em que o Teseu soube da venda. Uma venda feita durante uma queda e encontrada depois conta na hora em que foi encontrada. A tela diz isso quando há um buraco.
- Sem intervalo guardado, o tempo aparece como não acompanhado. Vale para tudo o que é anterior à migração `0058`.

## Saúde

`GET /painel/saude`, para proprietário e administrador, na última hora, em 24 horas ou em 7 dias. **Nada é consultado fora do banco.** Do worker, que atende todas as empresas, saem só o horário do último sinal e duas respostas, sim ou não: se há uma tarefa atrasada e se alguma andou nos últimos dois minutos. O resto é da própria empresa, em contagens e tempos. Nenhum pedido, nome, identificador, texto ou mensagem de erro.

| Situação | Quer dizer |
| --- | --- |
| Funcionando | Há movimento, sem atraso nem falhas demais |
| Com problemas | Espera de mais de 2 minutos, três ou mais avisos na terceira tentativa, ou falhas em pelo menos 3 casos e 10% do total |
| Parado | Ninguém está trabalhando nisso: worker sem sinal há 1 minuto, ou com sinal e nenhuma tarefa andando; vendas esperando avaliação há mais de 2 minutos e nenhuma avaliada desde então; Bling sem acesso ou conexão trocada |
| Sem movimento | Está pronto, e nada chegou. Pode ser só falta de vendas |
| Desligado | Alguém o desligou, ou este servidor não o oferece |

- **Uma sugestão que faltou por culpa do serviço** é contada por venda, uma vez, com o motivo: sem consulta de estoque, saldo desconhecido ou antigo, conexão que mudou ou ausente. O saldo desconhecido é recusado regra por regra, e a decisão termina como "nenhuma regra".
- **Um arquivo recusado porque a análise falhou** conta como falha. Um arquivo com problema, não.
- O que espera conta mesmo se chegou antes do período, nos avisos, nos arquivos e nas sugestões: é o mais antigo que mostra uma fila parada.
- **Sinal de vida não é progresso.** O sinal só prova que o processo existe. O estado vem da idade do que espera e do que terminou desde então.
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

## Alertas

Um alerta diz que **algo aconteceu na loja** e pede atenção de quem a acompanha. Uma sugestão de venda é outra coisa: fala com o vendedor, no caixa. As duas não dividem regras, filas nem telas.

| Tipo | Vale quando |
| --- | --- |
| Venda nova | A venda foi confirmada pelo Bling e está aberta ou finalizada |
| Venda cancelada | As regras de negócio dizem que a situação é de cancelamento |
| Venda de valor alto | O total passa do mínimo escolhido |
| Pedido parado | Está aberto, sem mudança há mais do que os minutos escolhidos, e o Bling o confirmou na última meia hora |

- **Tudo começa desligado.** O proprietário grava uma versão, simula, ativa, e só então liga os alertas da empresa.
- **A simulação é uma estimativa.** Conta as vendas dos últimos 7 dias que se encaixam como estão hoje. Não refaz o passado e não cria nada.
- **Editar cria outra versão.** A anterior continua em vigor até a nova ser simulada e ativada.
- **Religar não traz nada de volta.** Cada ativação começa um tempo novo, e o que aconteceu antes dela nunca aparece.
- **Tudo é conferido de novo a cada leitura:** empresa ligada, versão em vigor, prazo, conexão com o Bling, situação da venda, perfil e unidade. Quem perde o acesso deixa de ver na leitura seguinte.
- **Uma venda gera no máximo um alerta por regra.** Um pedido que andou e parou de novo é outro caso.
- **Nada some em silêncio.** O que cai no intervalo da regra é contado no alerta anterior da mesma unidade. O que passa de 60 por hora na empresa aparece como uma quantidade.
- **Cada venda de um grupo é conferida sozinha**, a cada leitura. Se a primeira deixa de valer, a seguinte passa a representar as que restaram, sem criar outro alerta. Se uma mudou de unidade, ela sai da conta desta e aparece na outra: a quantidade nunca inclui o que a pessoa não alcança.
- Marcar como visto vale para todas as que o grupo contava naquele momento.
- Um alerta vale por 24 horas e é apagado depois de 30 dias. O limite é de 20 regras por empresa.
- O worker avalia a cada 15 segundos, só com o que já está no banco. A tela aberta se atualiza a cada minuto, sem prolongar a sessão.

**Não há envio para fora do Teseu**, por e-mail, celular ou notificação do computador. É preciso abrir a tela.

Quatro tipos pedidos estão bloqueados, e a tela explica: estoque baixo (DT-49), metas, queda de vendas e alertas por horário. Falta uma fonte comprovada ou uma decisão do proprietário, e nenhuma foi suposta.

## Controles

`GET /painel/controles`, para o proprietário e o administrador: o que está ligado, quantas sessões estão abertas e quantas mudanças a trilha registrou. A trilha completa continua em Administração.

| Controle | O que para na hora |
| --- | --- |
| Conexão com o Bling | Consultas, avisos que esperavam e as ligações de lojas e pessoas |
| Avisos de venda do Bling | A chegada de vendas novas; sobra a conferência periódica |
| Sugestões de venda | A avaliação e as sugestões na tela dos vendedores |
| Assistente e modelos | Respostas em andamento, de todas as conversas |
| Alertas da loja | A lista de todos e a criação de novos |

- **Nenhuma permissão nova.** Cada botão usa a rota que já existia, com a conferência, a trilha e a senha recente dela. O administrador pode desconectar o Bling, como já podia; os outros quatro são só do proprietário.
- **Desligar cancela o que esperava, e ligar de novo começa do zero.** Um teste liga os cinco, deixa algo de cada um em andamento, desliga e religa: nada antigo volta.
- Só contagens: nenhum nome, conversa, chave ou segredo. Senhas erradas pertencem à conta da pessoa e aparecem no perfil dela.
- **Ninguém lê a conversa de outra pessoa, nem o proprietário.** Uma [proposta de política](decisions/0003-leitura-de-conversas.md) espera a decisão dele, e nada foi habilitado.

## O que o painel não mostra

| Pedido no roadmap | Por que ainda não |
| --- | --- |
| Metas | Nenhuma política foi definida. Um valor inventado pareceria uma cobrança |
| Devoluções | Falta decidir como elas entram na conta |
| Vendas causadas pelas sugestões | O Teseu só observa. Provar a causa exige um experimento |
| "Hoje", "esta semana" e "este mês" | O fuso e os limites desses períodos ainda não foram decididos |
