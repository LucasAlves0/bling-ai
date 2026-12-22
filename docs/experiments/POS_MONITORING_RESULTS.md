# Resultados do experimento no Frente de Caixa

Medido em 22/12/2026, em um computador com Windows 11, sobre `acd0d31` com as mudanças da branch `feat/bling-pos-monitoring-poc`. Descrição e roteiro em [POS_MONITORING.md](POS_MONITORING.md).

> **Tudo nesta página é simulação.** O Bling fictício responde em cerca de 120 ms, valor escolhido, não medido. Estes números mostram o comportamento do nosso programa, não o do Bling.

## Conclusão preliminar

O nosso lado funciona: do evento ao navegador, com o destino certo e sem repetição. **Ainda não dá para dizer se a ideia é viável**, porque as duas respostas que decidem dependem do Bling: se o evento chega antes do pagamento e se o vendedor já está no pedido nesse momento. Um artigo da ajuda do Bling, lido só no resumo da busca, sugere que o vendedor é informado no pagamento.

| Item | Estado |
| --- | --- |
| 2.1 Receptor | Implementado, aguardando validação real |
| 2.2 Ciclo de vida do pedido | Implementado, aguardando validação real |
| 2.3 Identificação do vendedor | Implementado, aguardando validação real |
| 2.4 Notificação e custo | Implementado, aguardando validação real |

## O que foi verificado

- **Testes automáticos:** receptor, consulta, regra, pareamento, páginas e o programa inteiro em outro processo.
- **Cenários:** os 16 do simulador tiveram o resultado esperado, inclusive repetição, eventos fora de ordem, assinatura falsa, venda cancelada e troca de vendedor.
- **Navegador real, embutido no aplicativo Claude:** pareamento, uma venda com 7 eventos, um único aviso ao incluir o produto X, recibo e revogação. Esse navegador bloqueia notificações, então o aviso apareceu só na página. **A notificação do Windows ainda não foi vista.**

Defeitos encontrados pelos testes e corrigidos:

- com o detalhe atrasado, o aviso podia ir ao vendedor anterior;
- com a troca de vendedor já na fila, o aviso ainda podia sair para o anterior;
- parear outra pessoa no mesmo navegador deixava ativo o pareamento anterior;
- pausar o dispositivo não cancelava um aviso ainda não entregue;
- o pareamento podia durar mais que o experimento;
- o agrupamento de eventos escondia parte da espera e perdia a marcação manual;
- cada mudança que chegava na fila provocava uma consulta a mais.

## Tempos sem carga

Uma venda, 7 eventos, no navegador embutido:

| Etapa | Tempo |
| --- | --- |
| Validar e registrar o evento | 0,1 ms (mediana) |
| Consultar o detalhe | 123 ms (mediana), quase tudo atraso fictício |
| Decidir | 0,1 ms |
| Do recebimento ao envio do aviso | 124 ms (1 amostra) |
| Do envio ao recibo do navegador | 4 ms (1 amostra) |

O tempo que o Bling leva para enviar o evento (T0 a T2) **não foi medido** e deve ser a maior parte do total.

## Carga simulada

Três execuções de cada nível, com os cinco níveis ao mesmo tempo. Cada vendedor faz **uma** venda com três ações, uma a cada 3 segundos, o que é mais rápido que um atendimento comum:

1. inclui o produto Z;
2. inclui o produto X, que deve gerar o aviso;
3. muda a quantidade de Z.

**Um em cada cinco vendedores é controle:** pula a ação 2 e não pode receber nada. Ele serve para revelar um aviso entregue à pessoa errada. Por isso os avisos esperados são menos que os vendedores:

| Vendedores | Com X (esperam aviso) | Controles | Eventos por execução | Avisos esperados em 3 execuções |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 1 | 0 | 3 | 3 |
| 5 | 4 | 1 | 14 | 12 |
| 10 | 8 | 2 | 28 | 24 |
| 20 | 16 | 4 | 56 | 48 |
| 50 | 40 | 10 | 140 | 120 |

Taxa de acerto = vendedores com X que receberam **exatamente um** aviso ÷ vendedores com X. Deu **207 de 207**. Os 51 controles receberam zero avisos, e não houve repetição.

**Da inclusão de X até o navegador receber o aviso**, medido fora do experimento, pelo gerador de carga. Inclui 0,12 s de atraso fictício do Bling:

| Vendedores | Amostras | Média | Mediana | P95 | P99 | Máximo |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 3 | 0,13 s | 0,13 s | — | — | 0,15 s |
| 5 | 12 | 0,29 s | 0,30 s | — | — | 0,53 s |
| 10 | 24 | 3,3 s | 2,5 s | 8,1 s | — | 8,1 s |
| 20 | 48 | 4,9 s | 5,4 s | 8,7 s | — | 13,1 s |
| 50 | 120 | 11,3 s | 10,6 s | 23,4 s | 24,2 s | 28,1 s |

**Resposta ao webhook**, medida por quem envia. O Bling espera até 5 segundos:

| Vendedores | Amostras | Média | Mediana | P95 | P99 | Máximo |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 9 | 7,5 ms | 7,3 ms | — | — | 12,5 ms |
| 5 | 42 | 4,7 ms | 2,9 ms | 12,3 ms | — | 18,1 ms |
| 10 | 84 | 5,2 ms | 4,2 ms | 11,8 ms | — | 17,2 ms |
| 20 | 168 | 5,2 ms | 3,9 ms | 13,4 ms | 18,6 ms | 19,5 ms |
| 50 | 420 | 5,1 ms | 3,9 ms | 12,5 ms | 17,4 ms | 22,1 ms |

O traço indica amostras insuficientes: o P95 exige 20 e o P99, 100. Mesmo acima disso, as amostras de uma execução disputam a mesma fila e não são independentes; leia os percentis altos como ordem de grandeza.

**Consultas e recursos do processo**, com o pior caso das três execuções em CPU e memória:

| Vendedores | Eventos | Consultas | Consultas por venda | CPU (um núcleo) | Memória |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 9 | 9 | 3,0 | 1,1% | 65 MB |
| 5 | 42 | 42 | 2,8 | 1,2% | 66 MB |
| 10 | 84 | 79 | 2,6 | 1,9% | 67 MB |
| 20 | 168 | 114 | 1,9 | 2,3% | 69 MB |
| 50 | 420 | 193 | 1,3 | 3,3% | 74 MB |

O Bling fictício recusa a quarta consulta no mesmo segundo, como o real. Não houve recusa: o experimento faz no máximo 2 por segundo.

**Leitura:** o gargalo é o limite de consultas do Bling, não o computador. Agrupar eventos reduz as consultas (193 para 420 eventos), mas não elimina a fila. Um servidor maior não ajudaria.

## Custo

| Recurso | Consumo |
| --- | --- |
| Tokens de IA | Zero |
| Consultas ao Bling | 1 por evento, menos com agrupamento. Até 2 novas leituras se o detalhe estiver atrasado e até 2 novas tentativas por falha. Mais 3 na preparação e 1 a cada renovação do token (6 horas) |
| Disco | Zero |
| Processo | 65 a 74 MB de memória e até 3,3% de um núcleo |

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
