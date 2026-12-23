# Resultados do experimento no Frente de Caixa

Medido em 22/12/2026, em um computador com Windows 11, sobre a `main` em `f92febc` com as mudanças da branch `feat/bling-pos-monitoring-poc`. Descrição e roteiro em [POS_MONITORING.md](POS_MONITORING.md).

> **Tudo nesta página é simulação.** O Bling fictício responde em cerca de 120 ms, valor escolhido, não medido. Estes números mostram o comportamento do nosso programa, não o do Bling.

## Conclusão preliminar

Na simulação, o nosso lado entrega ao destino certo e sem repetição, mas fica lento com muitas vendas ao mesmo tempo. **Ainda não dá para dizer se a ideia é viável**, porque as duas respostas que decidem dependem do Bling: se o evento chega antes do pagamento e se o vendedor já está no pedido nesse momento. Um artigo da ajuda do Bling, lido só no resumo da busca, sugere que o vendedor é informado no pagamento.

| Item | Estado |
| --- | --- |
| 2.1 Receptor | Implementado, aguardando validação real |
| 2.2 Ciclo de vida do pedido | Implementado, aguardando validação real |
| 2.3 Identificação do vendedor | Implementado, aguardando validação real |
| 2.4 Notificação e custo | Implementado, aguardando validação real |

## O que foi verificado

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

## Tempos sem carga

Medido antes das correções de validade, em uma venda com 7 eventos no navegador embutido:

| Etapa | Tempo |
| --- | --- |
| Validar e registrar o evento | 0,1 ms (mediana) |
| Consultar o detalhe | 123 ms (mediana), quase tudo atraso fictício |
| Decidir | 0,1 ms |
| Do recebimento ao envio do aviso | 124 ms (1 amostra) |
| Do envio ao recibo do navegador | 4 ms (1 amostra) |

O tempo que o Bling leva para enviar o evento (T0 a T2) **não foi medido** e deve ser a maior parte do total.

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
| Exibição pedida ao sistema operacional | **Nenhuma.** O navegador embutido bloqueia notificações, e a página nem chega a pedir | — |
| Exibição confirmada | **Nenhuma** | Falta o teste manual no Chrome |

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

O limite diário do Bling, 120.000 requisições por conta, não preocupa: em uma conta ilustrativa, 200 pedidos por dia com 7 consultas cada somam 1.400, ou 1,2%. O limite de 3 por segundo é o que importa, e ele é **dividido com as outras integrações da empresa**. Não encontrei na documentação uma cobrança por requisição; confirme no plano contratado. O custo de hospedagem não foi estimado: depende do serviço da entrega 16.

## Alternativas

| | A. Webhook + REST | B. Webhook + MCP | C. Webhook + consulta periódica limitada | D. Associação explícita | E. Extensão do Chrome |
| --- | --- | --- | --- | --- | --- |
| **Ideia** | A atual | Detalhe pelo MCP | A, com releitura das vendas abertas | O vendedor escolhe a sua venda na página | Ler a tela do caixa |
| **Viabilidade** | Provável; depende de H1 a H3 | Provável; duas autorizações | Provável | Alta, se os eventos chegarem a tempo | Não avaliada em código |
| **Latência** | Simulada: 0,1 s além da consulta, sem fila | Maior: mais idas e voltas | A de A, ou até um intervalo se o evento falhar | A de A mais o tempo do vendedor | Potencialmente a menor |
| **Consultas por mudança** | 1 | 7 na simulação da aplicação | 1, mais uma por intervalo e venda aberta | 1 | 0 |
| **Escala** | Limitada por 3 por segundo | Pior: a mesma cota | Pior que A | Igual a A | Não usa a cota |
| **Custo mensal** | Um processo pequeno com HTTPS | Igual a A | Igual a A | Igual a A | Sem servidor para ler a tela; alta manutenção |
| **Manutenção** | Baixa | Média | Média | Baixa | Alta: quebra quando a tela muda |
| **Depende do Bling em** | Webhook e API documentados | Também do MCP | Webhook e API | Webhook e API | Tela sem contrato |
| **Segurança e privacidade** | Só leitura, sem dados do cliente | Consentimento MCP inclui escrita | Igual a A | Igual a A | Lê tudo o que está na tela |
| **Confiança no vendedor** | Depende de H3 | A mesma | A mesma | **Alta: a pessoa confirma** | Sabe o computador, não a pessoa |
| **Adequação** | Boa, se H3 se confirmar | Sem vantagem sobre A | Só como reserva | **Boa mesmo sem H3** | Último recurso, com autorização |

## Recomendação preliminar

Vale até a validação real, que pode mudá-la.

- **Entrega 8, central de vendas ao vivo:** A. Não depende de saber quem é o vendedor. Guardar eventos e pareamentos no banco da entrega 3 e reservar parte do limite de consultas para o resto da empresa.
- **Entrega 9, sugestões no balcão:** A para detectar a mudança, com **D como plano principal se o vendedor só aparecer no pagamento**. Nesse caso a página mostraria as vendas abertas da loja e a pessoa escolheria a sua.
- **Não seguir agora:** B gasta mais da mesma cota; E é frágil e lê dados demais. C só entra se a validação mostrar eventos perdidos.

## O que ainda falta saber

1. O evento chega durante a venda ou só ao finalizar? Quantos por mudança?
2. Em que momento o vendedor aparece no evento e no detalhe?
3. Quanto tempo o Bling leva para enviar o evento?
4. O detalhe já reflete a mudança quando o evento chega?
5. O Bling aceita `http://127.0.0.1` como redirecionamento?
6. O aviso aparece com o Frente de Caixa em primeiro plano?
7. Em dois computadores, cada vendedor recebe só o seu aviso?

**Registro da validação real** — Data ___ · Vendas observadas ___ · Relatório ___ · Decisão ___
