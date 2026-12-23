# Resultados do experimento no Frente de Caixa

Descrição e roteiro em [POS_MONITORING.md](POS_MONITORING.md). Há dois tipos de resultado nesta página, e um não substitui o outro:

| Origem | O que mostra | Onde |
| --- | --- | --- |
| **Real**, 23/12/2026 | Como o Bling e o Frente de Caixa se comportam | [Validação real](#validação-real-de-23122026) |
| **Simulada**, 22 e 23/12/2026 | Como o nosso programa se comporta. O Bling fictício responde em cerca de 120 ms, valor escolhido, não medido | De [O que foi verificado em simulação](#o-que-foi-verificado-em-simulação) até [Custo](#custo) |

## Conclusão

**VIÁVEL COM RESTRIÇÕES — VALIDAÇÃO PARCIAL.**

Com o Bling real, o experimento viu pedidos "Em aberto", com itens e vendedor, **antes do pagamento**, e leu cada mudança de produto em até 2 segundos, contados do horário do evento. A restrição: a venda só existe para nós depois que o Bling a salva, e nos testes controlados isso só aconteceu com o vendedor já escolhido. Se ele for escolhido no fim, a sugestão chega tarde.

| Item | Simulação | Bling real |
| --- | --- | --- |
| 2.1 Receptor | Validado | **Validado experimentalmente** |
| 2.2 Linha do tempo da venda | Validada | **Parcial:** faltam desconto, trocas, venda parada, finalização e cancelamento controlados |
| 2.3 Identificação do vendedor | Validada | **Pausada:** o vendedor vem no pedido, mas não se sabe como garantir que venha cedo |
| 2.4 Notificação | Parcial: [vista no Windows](#teste-manual-de-23122026), faltam a tela cheia e uma confirmação visual | **Pendente** de ponta a ponta |

## Validação real de 23/12/2026

### Metodologia

- Aplicativo privado e dedicado, com escopos só de leitura. O receptor ficou atrás de um túnel temporário, que expunha apenas a porta 8100; painel e autorização ficaram locais.
- **Só observação:** sem par de produtos configurado, avisos desligados, nenhum dispositivo pareado e nenhuma chamada a IA. O ritmo foi reduzido a 1 consulta por segundo.
- As ações nas vendas foram feitas por uma pessoa autorizada pela empresa, no próprio caixa, e marcadas à mão no painel. O experimento só leu.
- Junto com as vendas de teste chegaram vendas normais da loja, observadas sem intervenção. Nelas, sabemos o que chegou, mas não o que foi feito no caixa.
- Os dados ficaram em memória e foram apagados. Aqui só há contagens e tempos.

**Amostra:** 25 eventos aceitos de 7 pedidos em cerca de 25 minutos: 17 eventos de 5 vendas da loja e 8 eventos de 2 vendas de teste. As 3 mensagens recusadas foram testes nossos de assinatura.

### Cenários controlados

Cada um foi executado **uma vez**.

| Ação no caixa | Evento? | O que chegou |
| --- | --- | --- |
| Abrir a venda, sem produtos | Não | — |
| Venda 1: incluir o 1º produto, sem vendedor | Não, em mais de 50 s | — |
| Venda 1: escolher o vendedor, na aba Pagamento | Não, em ao menos 20 s | A venda também não aparecia em Pedidos de Venda |
| Venda 1: incluir o 2º produto | **Sim** | Pedido criado com os **dois** produtos e o vendedor |
| Venda 1: mudar a quantidade | **Sim** | 1 evento, mudança reconhecida |
| Venda 1: remover um produto | **Sim** | 1 evento, mudança reconhecida |
| Venda 2: escolher o vendedor e só depois incluir o 1º produto | **Sim** | Pedido criado já no 1º produto |
| Excluir o pedido (não previsto; as duas vendas) | **Sim** | Uma atualização e uma exclusão; o pedido foi encerrado |

**Não executados com o Bling real:** desconto, troca de vendedor, troca entre produtos de mesmo valor, venda parada por alguns minutos, finalização e cancelamento controlados, dois vendedores ao mesmo tempo e aviso na tela.

### Vendas da loja

- As 5 nasceram "Em aberto" e **já com vendedor**, no evento e no detalhe: 4 com um item e 1 com dois.
- Três mudaram enquanto estavam abertas: duas ganharam produtos e uma perdeu um.
- Quatro foram vistas até "Atendido", 5 s, 38 s, 3 min 56 s e 8 min 36 s depois de nascer. Isso é o tempo em que o pedido ficou aberto, **não** o tempo útil para oferecer algo.

### Tempos

| Etapa | Amostras | Mediana | Média | P95 | Máximo |
| --- | ---: | ---: | ---: | ---: | ---: |
| Do horário do evento até receber (T1 → T2) | 25 | 0,96 s | 0,98 s | 1,40 s | 1,56 s |
| Uma consulta ao detalhe | 24 | 0,43 s | 0,45 s | 0,62 s | 0,63 s |
| Do recebimento ao detalhe lido, com releituras (T2 → T4) | 21 | 0,52 s | 0,84 s | 1,87 s | 1,90 s |
| Da marcação manual até receber (T0 → T2) | 4 | 3,86 s | 3,80 s | — | 4,19 s |

- Nas 6 mudanças de produto, do horário do evento até os itens lidos passaram **0,9 a 1,9 s**.
- O Bling informa o horário em segundos inteiros: o tempo até receber pode ser até 1 s menor.
- T0 inclui o intervalo entre marcar no painel e clicar no caixa. Não mede só o Bling.
- A diferença do relógio do computador para um servidor de horário era de cerca de 0,04 s.

### Consumo

- 28 consultas ao Bling: 25 de detalhe e 3 de preparação. Média de **3,6 eventos e 3,6 consultas de detalhe por pedido**.
- Nas 7 criações e nas 6 mudanças de produto, o detalhe já estava atualizado na primeira consulta.
- Na finalização chegaram **dois eventos quase juntos**, nas 4 vendas. O detalhe não coincidia com o primeiro e coincidia com o segundo. Todas as releituras vieram daí. O experimento trata esse caso como dúvida e não avisaria.
- Nenhum tempo esgotado nem recusa por limite. Processo com até 59 MB e 17 s de CPU em 49 minutos. Tokens de IA: zero.

### Hipóteses

| | Hipótese | Situação |
| --- | --- | --- |
| H1 | O caixa gera um evento a cada mudança, antes do pagamento | **Confirmada com restrição:** vale depois que a venda é salva, para inclusão, quantidade e remoção |
| H2 | O detalhe já mostra os itens quando o evento chega | **Confirmada na amostra**, exceto na finalização |
| H3 | O vendedor está no pedido antes do pagamento | **Parcial:** estava em todos os 7 pedidos, mas a venda pode não ser salva enquanto ele não é escolhido |
| H4 | O pedido identifica o caixa ou a pessoa logada | Sem evidência; o detalhe documentado não traz esse campo |
| H5 | O aviso chega em poucos segundos | **Parcial:** até ler os itens, sim. O trecho até a tela só foi medido em simulação |
| H6 | O Chrome mostra o aviso com o caixa em primeiro plano | Não testada com o caixa |
| — | O Bling aceita retorno em `http://127.0.0.1` e um aplicativo só de leitura | **Confirmada** |

**Ainda não comprovado:**

- **O que faz o Bling salvar a venda.** As duas vendas controladas são compatíveis com "vendedor definido, mais uma ação". Cada ordem foi testada uma vez.
- **O papel da opção "Vendedor obrigatório nos pedidos de vendas".** Ela estava ligada, e isso pode explicar o comportamento, mas não foi testado com ela desligada. É uma coincidência observada, não uma causa.
- **O login de vendedor.** A [ajuda do Bling](https://ajuda.bling.com.br/hc/pt-br/articles/360035444474-Cadastrar-vendedores) diz que a venda feita no login do vendedor é atribuída a ele automaticamente. Não diz se o campo já vem preenchido no início da venda no Frente de Caixa.

### Limites da amostra

- Um dia, uma loja, um horário e 7 pedidos. Não é possível estimar frequência nem taxa de falha.
- Os eventos de uma mesma venda não são independentes, e um P95 com 21 a 25 amostras é só ordem de grandeza.
- Não apareceram eventos repetidos nem fora de ordem. Isso não prova que não ocorram: a documentação avisa que podem ocorrer.
- "Não chegou evento" vale para o tempo esperado em cada teste.
- O simulador é mais otimista que o observado: ele envia eventos de vendas ainda sem vendedor, o que não apareceu no Bling real.

## O que foi verificado em simulação

Medido em um computador com Windows 11, sobre a `main` em `f92febc` com as mudanças da branch `feat/bling-pos-monitoring-poc`.

- **Testes automáticos:** receptor, consulta, regra, pareamento, páginas e o programa inteiro em outro processo.
- **Cenários:** os 20 do simulador tiveram o resultado esperado, inclusive repetição, eventos fora de ordem, assinatura falsa, venda cancelada e troca de vendedor.
- **Navegador real, embutido no aplicativo Claude:** ensaio completo do [roteiro manual](POS_MANUAL_TEST.md), com A nesse navegador e B em um cliente HTTP. Cada teste teve o número de avisos esperado, com a página aberta e fechada, inclusive ao desligar, religar e pausar. Esse navegador bloqueia notificações, então os avisos apareceram só na página.
- **Chrome e Windows do usuário, em 23/12/2026:** a notificação **apareceu na tela, com som**, inclusive por cima do Bloco de Notas maximizado. Detalhes em [Teste manual](#teste-manual-de-23122026).

Defeitos encontrados pelos testes e corrigidos:

- um evento que já estava na fila gerava aviso depois de religar os avisos, retomar um dispositivo pausado ou parear de novo;
- a conferência da carga contava como suprimida uma desistência cujo aviso foi para a pessoa errada;
- um aviso continuava saindo depois de X ser removido, Y ser incluído, a loja mudar ou os avisos serem desligados;
- um aviso enviado sem recibo era reenviado na reconexão mesmo depois de perder a validade;
- um evento com loja diferente da do detalhe não impedia o aviso;
- um retorno de autorização com `state` errado cancelava a tentativa verdadeira;
- autorizar outra empresa mantinha a empresa, os pedidos e os pareamentos da anterior;
- um evento recebido durante a limpeza podia se perder;
- com o detalhe atrasado, o aviso podia ir ao vendedor anterior;
- com a troca de vendedor já na fila, o aviso ainda podia sair para o anterior;
- parear outra pessoa no mesmo navegador deixava ativo o pareamento anterior;
- pausar o dispositivo não cancelava um aviso ainda não entregue;
- o pareamento podia durar mais que o experimento;
- o agrupamento de eventos escondia parte da espera e perdia a marcação manual;
- cada mudança que chegava na fila provocava uma consulta a mais.

## Tempos sem carga (simulados)

Medido antes das correções de validade, em uma venda com 7 eventos no navegador embutido:

| Etapa | Tempo |
| --- | --- |
| Validar e registrar o evento | 0,1 ms (mediana) |
| Consultar o detalhe | 123 ms (mediana), quase tudo atraso fictício |
| Decidir | 0,1 ms |
| Do recebimento ao envio do aviso | 124 ms (1 amostra) |
| Do envio ao recibo do navegador | 4 ms (1 amostra) |

O tempo do Bling não aparece aqui. O valor real está em [Tempos](#tempos).

## Teste manual de 23/12/2026

Windows 11 (10.0.26300) e Chrome 159, em modo simulado. O assistente executou os cenários e **o usuário contou as notificações na tela**, sem saber antes o número esperado. O Vendedor A era a página no Chrome; o B, um cliente HTTP.

| # | Teste | Esperado para A | Resultado |
| --- | --- | ---: | --- |
| — | Aviso daqui a 10 segundos | 1 | 1 vista, com som |
| 5, 7b, 9, 10b, 10c, 10e | Duas vendas, remoção com a página aberta, troca de vendedor, religar (2) e evento novo, em sequência | 3 | 3 vistas; o registro as atribui aos testes 5, 7b e 10e |
| 6 | Página fechada e reaberta | 1 | 1 vista |
| 7a, 8, 10d, 10a | Remoção, inclusão do sugerido, pausa e controle, em sequência | 1 | 1 vista; o registro a atribui ao controle 10a |
| 11 | Bloco de Notas maximizado na frente | 1 | 1 vista, por cima da janela |
| 4 | Venda completa | 1 | O Chrome informou "exibido", mas **ninguém confirmou na tela** |
| 12 | Tela cheia | — | **Não executado** |

- B recebeu os 2 avisos esperados, um no teste 5 e um no 9.
- **A captura de tela do assistente interfere no teste:** com ela ligada, o Windows informava "ocupado" em vez de "aceita notificações". No teste 4 foi assim, e a captura não mostrou o aviso. Por isso a contagem passou a ser do usuário.
- "Exibido pelo Chrome" não basta como prova, como o teste 4 mostra.
- Um segundo perfil do Chrome e os botões do painel não foram exercitados: os cenários foram disparados pela API do painel.

## Carga simulada

Cada vendedor faz **uma** venda e tem um cliente HTTP no lugar do navegador. As ações saem a cada 3 segundos, mais rápido que um atendimento comum: inclui Z, inclui X, muda a quantidade de Z. De cada cinco vendedores:

- **três** mantêm X e esperam um aviso;
- **um** desiste: remove X em até 1 segundo. O aviso só é aceitável se tiver saído antes da remoção;
- **um** é controle: nunca inclui X e não pode receber nada.

Com 1 vendedor, só existe o primeiro tipo.

### Como cada aviso é conferido

O gerador sabe de quem é cada venda e qual cliente recebeu cada aviso. O experimento informa apenas de qual **pedido** o aviso nasceu, por uma rota que só existe no modo simulado. Um aviso é correto quando as duas pontas batem, e não mais quando "cada vendedor recebeu um".

**Prova negativa.** Com dois navegadores trocados de propósito (`--trocar`), a conferência acusou os dois avisos: a entrega correta caiu para 66,7% com 10 vendedores e 93,3% com 50. O critério antigo daria 100% nos dois casos. O CI repete essa prova com 2 vendedores.

Cada aviso recebido cai em uma só categoria, e as somas fecham: recebidos = corretos + indevidos; esperados = entregues + ausentes; desistências = suprimidas + com aviso. Uma desistência só conta como suprimida se nenhum aviso dela saiu, nem para a pessoa errada. Um teste confere essas contas em 435 combinações.

### Destino dos avisos

| Vendedores | Execuções | Esperados | Recebidos | Vínculo correto | Vendedor incorreto | Duplicados | Ausentes | Obsoletos |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 30 | 30 | 30 | 30 | 0 | 0 | 0 | 0 |
| 5 | 20 | 60 | 71 | 71 | 0 | 0 | 0 | 0 |
| 10 | 10 | 60 | 60 | 60 | 0 | 0 | 0 | 0 |
| 20 | 10 | 120 | 122 | 122 | 0 | 0 | 0 | 0 |
| 50 | 10 | 300 | 301 | 301 | 0 | 0 | 0 | 0 |
| **Total** | | **570** | **584** | **584** | **0** | **0** | **0** | **0** |

Os 14 recebidos além dos esperados são de vendas com desistência, enviados **antes** da remoção de X. Das 180 desistências, 166 foram suprimidas corretamente. Nenhum dos 180 controles recebeu aviso.

"Obsoleto" é o aviso enviado depois de o experimento confirmar o recebimento da remoção.

### Tempo da inclusão de X até o cliente simulado receber

Inclui 0,12 s de atraso fictício do Bling. Amostras coletadas: 584. Válidas: 570. Excluídas: 14, todas de vendas com desistência, que não são avisos esperados.

| Vendedores | Coletadas | Válidas | Média | Mediana | P95 | P99 | Máximo | Até 3 s |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 30 | 30 | 0,13 s | 0,13 s | 0,14 s | — | 0,15 s | 100,0% |
| 5 | 71 | 60 | 0,31 s | 0,16 s | 0,66 s | — | 0,98 s | 100,0% |
| 10 | 60 | 60 | 2,9 s | 2,5 s | 7,6 s | — | 8,1 s | 75,0% |
| 20 | 122 | 120 | 5,1 s | 3,9 s | 9,3 s | 13,1 s | 13,1 s | 40,0% |
| 50 | 301 | 300 | 12,0 s | 11,6 s | 23,6 s | 25,3 s | 28,1 s | 12,0% |

Limitações estatísticas:

- O P95 exige 20 amostras e o P99, 100; abaixo disso aparece um traço.
- As vendas de uma execução disputam a mesma fila, então as amostras não são independentes. São só 10 execuções por nível (30 com 1 vendedor e 20 com 5): leia os percentis altos como ordem de grandeza.
- Zero erros em 570 não prova taxa zero. Se as amostras fossem independentes, o limite superior de 95% seria perto de 0,5%.
- O ritmo dos eventos e o atraso do Bling são hipóteses.

### Resposta ao webhook

Medida por quem envia. O Bling espera até 5 segundos:

| Vendedores | Amostras | Média | Mediana | P95 | P99 | Máximo |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 90 | 5,5 ms | 5,0 ms | 10,0 ms | — | 15,3 ms |
| 5 | 300 | 4,8 ms | 4,1 ms | 9,8 ms | 14,9 ms | 39,8 ms |
| 10 | 300 | 4,5 ms | 3,9 ms | 9,2 ms | 13,0 ms | 18,0 ms |
| 20 | 600 | 4,6 ms | 3,9 ms | 9,4 ms | 14,3 ms | 43,4 ms |
| 50 | 1500 | 4,7 ms | 4,0 ms | 9,9 ms | 13,4 ms | 43,9 ms |

### Consultas e recursos

CPU e memória do processo do experimento, no pior caso entre as execuções:

| Vendedores | Eventos | Consultas | Consultas por venda | CPU (um núcleo) | Memória |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 90 | 90 | 3,0 | 1,1% | 65 MB |
| 5 | 300 | 296 | 3,0 | 2,0% | 66 MB |
| 10 | 300 | 266 | 2,7 | 2,5% | 67 MB |
| 20 | 600 | 379 | 1,9 | 2,6% | 69 MB |
| 50 | 1.500 | 647 | 1,3 | 3,6% | 74 MB |

O Bling fictício recusa a quarta consulta no mesmo segundo, como o real. Não houve recusa: o experimento faz no máximo 2 por segundo.

**Leitura:** o destino está certo, mas **o tempo não escala**. Com 10 vendedores vendendo ao mesmo tempo, 75% dos avisos chegam em até 3 segundos; com 50, 12%. O gargalo é o limite de consultas do Bling, não o computador. Um servidor maior não ajudaria.

### O que cada medida prova

| Nível | O que foi observado | Onde |
| --- | --- | --- |
| Recebido pelo cliente HTTP simulado | 584 avisos | Carga simulada |
| Recebido por um navegador real | 7 avisos, no ensaio do [roteiro manual](POS_MANUAL_TEST.md) | Navegador embutido no aplicativo Claude |
| Exibição confirmada por uma pessoa | 7 notificações, em simulação | [Teste manual](#teste-manual-de-23122026) no Chrome e no Windows |
| Exibição com o Bling real e o caixa em primeiro plano | **Nenhuma** | Pendente |

O recibo do gerador diz "solicitado" só para completar o fluxo. **Ele não prova exibição no Chrome.**

### Antes e depois da segunda revisão

A mesma metodologia, antes (`d59bb24`) e depois de impedir que eventos antigos gerem avisos ao religar:

| Vendedores | Esperados entregues | Mediana | P95 | P99 | Até 3 s | Consultas por venda |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 30 → 30 | 0,13 s → 0,13 s | 0,15 s → 0,14 s | — | 100% → 100% | 3,0 → 3,0 |
| 5 | 60 → 60 | 0,16 s → 0,16 s | 0,89 s → 0,66 s | — | 100% → 100% | 2,9 → 3,0 |
| 10 | 60 → 60 | 2,7 s → 2,5 s | 7,5 s → 7,6 s | — | 58% → 75% | 2,6 → 2,7 |
| 20 | 120 → 120 | 3,7 s → 3,9 s | 9,4 s → 9,3 s | 13,0 s → 13,1 s | 44% → 40% | 1,9 → 1,9 |
| 50 | 300 → 300 | 11,2 s → 11,6 s | 23,2 s → 23,6 s | 24,5 s → 25,3 s | 15% → 12% | 1,3 → 1,3 |

As diferenças são variação entre execuções: as correções não fazem consultas nem esperas. Os 58% → 75% com 10 vendedores, por exemplo, vêm de só 60 avisos que dividem a mesma fila. A carga não desliga nem religa os avisos; esse caso é coberto pelos testes automáticos.

As supressões da medição anterior (164 de 180) continuam válidas: o erro de contagem dependia de um aviso entregue à pessoa errada, e não houve nenhum.

### Correção sobre os números anteriores

Uma mensagem de acompanhamento citou 184 amostras, e a tabela publicada somava 207. O arquivo daquela medição tem 207 avisos e 207 amostras, sem exclusões (3 + 12 + 24 + 48 + 120). O 184 foi um erro de redação do assistente, sem origem nos dados. Aquela medição também usava o critério antigo, que não detectaria avisos trocados, e foi substituída por esta.

## Custo

| Recurso | Consumo |
| --- | --- |
| Tokens de IA | Zero |
| Consultas ao Bling | 1 por evento, menos com agrupamento. Até 2 novas leituras se o detalhe estiver atrasado e até 2 novas tentativas por falha. Mais 3 na preparação e 1 a cada renovação do token (6 horas) |
| Disco | Zero |
| Processo | 65 a 74 MB de memória e até 3,6% de um núcleo |

O limite diário do Bling, 120.000 requisições por conta, não preocupa: em uma conta ilustrativa, 200 pedidos por dia com 7 consultas cada somam 1.400, ou 1,2%. Na validação real foram 3,6 por pedido. O limite de 3 por segundo é o que importa, e ele é **dividido com as outras integrações da empresa**. Não encontrei na documentação uma cobrança por requisição; confirme no plano contratado. O custo de hospedagem não foi estimado: depende do serviço da entrega 16.

## Alternativas

| | A. Webhook + REST | B. Webhook + MCP | C. Webhook + consulta periódica limitada | D. Associação explícita | E. Extensão do Chrome |
| --- | --- | --- | --- | --- | --- |
| **Ideia** | A atual | Detalhe pelo MCP | A, com releitura das vendas abertas | O vendedor escolhe a sua venda na página | Ler a tela do caixa |
| **Viabilidade** | **Observada**, depois que a venda é salva | Provável; duas autorizações | Provável | Só depois que a venda é salva | Não avaliada em código |
| **Vê a venda ainda não salva** | Não | Não | Não: ela não está na lista de pedidos | Não: não há o que escolher | Em tese, sim |
| **Latência** | Real: 0,9 a 1,9 s até ler os itens | Maior: mais idas e voltas | A de A, ou até um intervalo se o evento falhar | A de A mais o tempo do vendedor | Potencialmente a menor |
| **Consultas por mudança** | 1 | 7 na simulação da aplicação | 1, mais uma por intervalo e venda aberta | 1 | 0 |
| **Escala** | Limitada por 3 por segundo | Pior: a mesma cota | Pior que A | Igual a A | Não usa a cota |
| **Custo mensal** | Um processo pequeno com HTTPS | Igual a A | Igual a A | Igual a A | Sem servidor para ler a tela; alta manutenção |
| **Manutenção** | Baixa | Média | Média | Baixa | Alta: quebra quando a tela muda |
| **Depende do Bling em** | Webhook e API documentados | Também do MCP | Webhook e API | Webhook e API | Tela sem contrato |
| **Segurança e privacidade** | Só leitura, sem dados do cliente | Consentimento MCP inclui escrita | Igual a A | Igual a A | Lê tudo o que está na tela |
| **Confiança no vendedor** | A do campo do pedido | A mesma | A mesma | **Alta: a pessoa confirma** | Sabe o computador, não a pessoa |
| **Adequação** | **Boa, se o vendedor for definido no início** | Sem vantagem sobre A | Só como reserva | Só se o vendedor do pedido não for confiável | Último recurso, com autorização |

## Decisões arquiteturais preliminares

- **Manter A (webhook e REST)** como base da entrega 8, central de vendas ao vivo. Ela não depende de saber cedo quem é o vendedor. Eventos e pareamentos devem ficar no banco da entrega 3, com parte do limite de consultas reservada ao resto da empresa.
- **Entrega 9, sugestões no balcão: condicionada** a ter o vendedor definido no início da venda. Caminhos, na ordem a investigar: login ligado ao cadastro de vendedor; hábito de escolher o vendedor antes do primeiro produto, que funcionou no teste; extensão do Chrome, só se os dois falharem.
- **D deixou de ser o plano B.** A versão anterior desta página a recomendava se o vendedor só aparecesse no pagamento. A validação mostrou que, nesse caso, pode nem haver pedido para o vendedor escolher.
- **Não desligar "Vendedor obrigatório" para contornar o problema.** A causa não está provada, a mudança valeria para a loja inteira e um pedido sem vendedor não diz a quem avisar.
- **Não seguir agora:** B gasta mais da mesma cota; C só entra se aparecerem eventos perdidos.

## Pendências

A prova de viabilidade foi aceita em 23/12/2026 com esta conclusão. **Os itens abaixo não foram testados** e continuam nas entregas [8.5](../ROADMAP.md#8-central-de-vendas-ao-vivo) (2 e 3) e [9.6](../ROADMAP.md#9-sugestões-de-venda-e-notificações-no-chrome) (1, 4 e 5).

1. **Prioritária:** com um login ligado diretamente ao cadastro de vendedor, o campo já vem preenchido, e o pedido nasce no primeiro produto?
2. **Tempo útil:** medir quanto passa entre identificar a oportunidade e o último momento em que ainda dá para oferecer o produto ao cliente. É esse tempo, não a latência, que diz se o aviso serve.
3. Repetir os cenários controlados e executar os que faltaram.
4. O aviso aparece com o Frente de Caixa em primeiro plano, a partir de uma venda real?
5. Em dois computadores, cada vendedor recebe só o seu aviso?

**Registro da validação real** — Data 23/12/2026 · Vendas observadas 7 · Relatório nesta página · Decisão: viável com restrições, validação parcial. Os processos, as portas e o túnel locais foram encerrados. A remoção do webhook e a revogação da autorização no Bling cabem ao usuário e não foram confirmadas até este registro.
