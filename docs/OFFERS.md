# Sugestões de venda

Quando uma venda tem a peça X, o Teseu pode lembrar o vendedor da peça Y. Entrega 9, em revisão. Validada **só com dados fictícios e o Bling simulado**.

Nenhuma sugestão vem da IA: a equipe escreve ou aprova as regras, e a aplicação as segue. O Teseu nunca altera a venda, e uma falha daqui não atrapalha o caixa.

## Regras

Uma regra diz: "quem leva **X** pode precisar de **Y**". Ela guarda também a compatibilidade e como foi confirmada, a unidade (ou todas), o estoque mínimo, a prioridade e o período em que vale.

| Passo | O que acontece |
| --- | --- |
| Gravar | Cria um rascunho. O servidor procura os dois produtos pelo ID no Bling e copia nome e código. Um ID inexistente ou inativo é recusado, e nenhum parecido entra no lugar |
| Simular | Mostra o que as regras fariam com uma venda inventada, e por que cada uma não serviria. Nada é consultado no Bling nem avisado |
| Publicar | Confere os produtos de novo. Exige compatibilidade **confirmada** e a evidência escrita |
| Editar | Cria outro rascunho. A versão em vigor continua valendo, e nunca é reescrita |
| Pausar e arquivar | Valem na hora, também para um aviso que ainda não saiu |

- **Quem:** o proprietário, e quem recebeu dele a permissão de curadoria. Ela vale para a empresa toda, em qualquer perfil.
- **Duas pessoas ao mesmo tempo:** cada gravação leva a revisão que a tela mostrava. A segunda é recusada e vê a situação atual.
- **Regras repetidas:** o mesmo par, na mesma unidade, só pode ser publicado uma vez.
- **Outra conexão com o Bling:** os códigos podem ser de outra conta. A regra para de valer até alguém escolher os produtos de novo.
- **Sem a consulta de produtos:** ela ainda não foi comprovada no Bling real ([PRODUCTS.md](PRODUCTS.md)). Até lá, a tela explica, e nenhuma regra pode ser escrita.

**Regras aprendidas.** Uma análise das vendas passadas pode propor pares, e uma pessoa decide cada um. Está desligado ([LEARNING.md](LEARNING.md)).

Os exemplos do repositório são inventados. As primeiras regras reais, de 10 a 20 pares, precisam vir da equipe da loja.

## Como a decisão é tomada

`app/offers/engine.py` confere, nesta ordem, e o que não se sabe **reprova**:

1. A venda está aberta, sem dúvida, em uma unidade conhecida e com todos os produtos identificados.
2. A regra não está pausada, está no período, é da conexão atual e serve para a unidade.
3. A compatibilidade está confirmada, X está na venda e Y não está.
4. O disponível de Y, somado nos depósitos da unidade, é conhecido e chega ao mínimo.

Se mais de uma servir, vale a de menor prioridade. No empate, a da unidade vem antes da geral e, depois, a criada primeiro. O resultado é sempre o mesmo, e uma venda recebe no máximo uma sugestão.

A simulação da tela usa a mesma função da avaliação real. Se fossem duas, ela não provaria nada.

## Quando uma venda é avaliada

Só quando um **aviso** do Bling termina de ser lido ([POS_EVENTS.md](POS_EVENTS.md)). Uma conferência periódica nunca cria uma sugestão, e nada de antes de ligar é avaliado.

| Modo | O que faz |
| --- | --- |
| **Desligado** | O padrão. Nada é avaliado |
| **Em silêncio** | Decide e registra o que sugeriria. Ninguém é avisado, e só quem administra a empresa vê |
| **Avisando** | A pessoa recebe. Exige também `PDV_OFFERS=true` no servidor, que não inicia assim em produção |

Só o proprietário muda o modo, na área Sugestões.

1. A decisão nasce na mesma transação que guarda a venda. Se o worker cair, ela continua esperando.
2. As regras são conferidas com o que já está no banco. Só se alguma servir o Teseu descobre a pessoa, a unidade e o computador, pelos [vínculos](LINKS.md).
3. Só então o Bling é consultado: **uma** pergunta de estoque, com todas as candidatas e só os depósitos da unidade.
4. Ao gravar, o banco confere **tudo de novo** com as linhas bloqueadas: venda, regra, conexão, pessoa, computador e modo. O que mudou durante a consulta vence.

**Uma venda recebe no máximo uma sugestão, para sempre**, mesmo com avisos repetidos, vários workers ou itens novos. O banco garante.

**Quando não sai nada, o motivo fica guardado**, sem código de produto, valor ou nome: `venda_nao_aberta`, `nenhuma_regra` (com a contagem de cada motivo), `unknown_store`, `no_computer`, `venda_mudou`, `regra_mudou`, `modo_mudou`, `regras_mudaram`, `estoque_mudou` e outros. Um aviso com mais de 5 minutos é `atrasada`. Uma falha do Bling é tentada até 3 vezes.

Na área **Sugestões**, quem administra vê os números da avaliação: como as decisões terminaram, por que as regras não serviram, os tempos e as consultas ao Bling. Só contagens: nenhum pedido, produto ou nome.

**A venda não espera por nada disto.** Ela já está guardada quando a avaliação começa, e uma falha daqui só vai para o log.

## Como a pessoa recebe

A sugestão aparece na área **Sugestões** de quem está na venda, só no computador autorizado em que essa pessoa entrou. Em qualquer outra área, um aviso no topo diz qual venda tem uma sugestão. A página pergunta a cada 10 s, e só com a aba à vista.

**Cada leitura confere tudo de novo no banco:** a venda, a regra, a conexão, o vínculo, a unidade, os depósitos dela, a sessão, o computador, a pausa e o modo. O que deixou de valer some. Se o motivo for da venda, da regra ou do estoque, a sugestão é retirada de vez e não volta, mesmo que tudo volte ao que era.

- **Um aviso novo esconde a sugestão assim que é aceito**, antes de alguém o ler. Se a leitura mostrar que nada mudou, ela volta.
- **Mudar e voltar atrás não revive nada.** Pausar e retomar a regra, desligar e ligar o modo ou publicar outra versão das regras da empresa encerra o que foi avaliado antes, mesmo que ninguém tenha olhado no meio. O que foi avaliado em silêncio nunca vira aviso.
- **Ela dura até 5 minutos depois da consulta de estoque**, que é o tempo em que o Teseu aceita aquele saldo. Se os depósitos da unidade mudarem, acaba na hora. O saldo não é consultado de novo a cada leitura da página.

**Pausar** é da própria pessoa e vale em qualquer computador. Vendas durante a pausa ficam com o motivo `pessoa_pausou` e não viram sugestão depois.

### Avisos do navegador

Servem para quem está com o Teseu em outra aba ou minimizado. **Desligados por padrão, e nunca testados com o Chrome real:** isso é da 9.6. Nos testes, o serviço de avisos é simulado.

1. A pessoa clica em **Ligar avisos** e permite no Chrome. Nada é pedido sozinho.
2. O aviso passa pelo serviço do Google, cifrado para aquele navegador, e leva **só um identificador**. Nem a venda, nem a peça, nem o nome.
3. Ao chegar, o navegador pergunta ao Teseu se ainda deve mostrar, com a sessão de quem está ali naquele momento. Outra pessoa, ninguém ou uma sugestão vencida recebem "não".
4. A notificação diz só "Há uma sugestão para uma venda em andamento", porque pode aparecer com a tela bloqueada.

| Estado | O que prova |
| --- | --- |
| `created`, `sending` | Espera a vez, ou está sendo enviado |
| `accepted` | O serviço aceitou. **Não quer dizer que chegou** |
| `received` | O navegador recebeu. **Não quer dizer que alguém viu** |
| `failed`, `expired`, `withdrawn`, `unsubscribed`, `skipped` | Não saiu, e por quê |

Chegar à página (`delivered_at`) e ficar à vista (`seen_at`) são guardados na sugestão, separados.

- **Uma falha é tentada até 3 vezes**, com 15 s entre elas, e só enquanto a sugestão vale. Uma repetição substitui a anterior no navegador.
- **Cada aviso toca uma vez.** Só o primeiro recebimento o mostra, e só pela inscrição para a qual ele foi enviado. Se a resposta do Teseu se perder nesse instante, ele não toca: a sugestão continua na página. Uma entrega exatamente única pelo serviço do Google não é prometida.
- **No máximo um aviso por minuto para cada pessoa**, contando as novas tentativas, mesmo com vários workers. As outras sugestões aparecem na página.
- **Um navegador avisa uma pessoa só.** Quando outra liga os avisos nele, a anterior deixa de receber. Retirar o computador encerra a inscrição, e ele não volta a avisar sem um novo clique.
- **Ligar e desligar valem para a sessão em que foram pedidos.** O Chrome espera a pessoa decidir, e nesse tempo ela pode ter trocado de empresa e voltado. Antes de mexer na inscrição do navegador, a página pergunta ao servidor se a sessão ainda é a mesma ([geração](SESSIONS.md#em-que-empresa-a-aba-está)). Uma permissão antiga não liga nada depois.
- **Uma mudança por vez entre as abas.** A inscrição é uma só para o navegador inteiro. Ligar e desligar esperam a vez, para a limpeza de uma aba não apagar o que a outra acabou de ligar. Um navegador sem essa trava (Web Locks) não liga avisos: a tela explica, a caixa de sugestões continua igual, e o que já estava ligado ainda pode ser desligado.
- **O endereço do navegador é cifrado** com as mesmas chaves dos acessos do Bling, e apagado ao encerrar. O Teseu só envia para `fcm.googleapis.com`.
- **Quando o navegador não pode avisar, a tela diz por quê:** servidor desligado, endereço inseguro, navegador sem suporte ou sem trava entre as abas, computador sem autorização ou permissão negada.

Para ligar em um teste com dados fictícios, gere a chave e copie a linha para o `.env`, junto com `PDV_OFFERS=true`, `PDV_PUSH=true` e `PDV_PUSH_CONTACT`. O servidor não inicia assim em produção:

```powershell
.\.venv\Scripts\python.exe -m ops.push new-key
```

Trocar a chave encerra as inscrições: cada pessoa liga de novo.

## O que a pessoa responde

Em cada sugestão há três respostas: **Já ofereci**, **Dispensar** e **Incompatível**. A página nunca supõe uma delas, e nada muda no Bling.

- **Uma vez só.** Repetir o clique não muda nada. "Já ofereci" pode ser completada por uma das outras; as outras são finais.
- **Responder retira a sugestão**, e nenhum aviso que ainda esperava sai depois.
- **Por 4 horas**, em Recentes, mesmo que a venda já tenha andado. Só quem recebeu, no mesmo computador e enquanto atuar naquela unidade. É a leitura mais restrita do que foi combinado: se a pessoa deve poder responder de outro computador dela, o proprietário decide.
- **Incompatível é um recado para rever a regra.** Ela não muda sozinha: quem cuida das regras decide.

## Como os resultados são contados

Proprietário, administrador e gerente veem os Resultados na área Sugestões. O gerente vê só as unidades dele, e o vendedor não vê os da equipe.

**Tudo é observado, e nada prova que a sugestão causou a compra.** A pessoa poderia levar a peça de qualquer jeito. Não apresente estes números como venda gerada pelo Teseu.

| Passo | O que é | Onde |
| --- | --- | --- |
| Oportunidade | Uma regra servia para a venda, com ou sem destino e estoque | Só a empresa toda: a avaliação não guarda a unidade |
| Criada | A sugestão nasceu, no modo que avisa. As decididas em silêncio são contadas à parte | `offers` |
| Chegou à página | A página da pessoa a recebeu | `delivered_at` |
| Chegou como aviso | O navegador recebeu | `offer_pushes.received_at` |
| Vista | Ficou à vista enquanto valia, ou foi respondida com a venda ainda aberta e sem a peça. **É a base das contas abaixo** | `seen_at` |
| Respondida | O que a pessoa disse. Se a venda já tinha andado e ninguém a tinha visto, é contada à parte | `offer_answers` |

Cada sugestão vista está em exatamente um destes fins, lido da venda como ela está agora:

| Fim | Entra na conta? |
| --- | --- |
| Finalizada com a peça, incluída **depois** de a sugestão ser vista | Sim, no numerador |
| Finalizada sem a peça, ou a peça entrou e saiu | Sim, só no denominador |
| A peça já estava antes de a pessoa ver | Não |
| Finalizada com a peça, sem saber quando ela entrou | Não |
| Finalizada sem a peça, mas com um item sem código no Bling | Não: aquele item pode ser ela |
| Finalizada por outro vendedor | Não |
| A venda foi para outra unidade | Não. O gerente da primeira vê só que ela mudou, e não como está |
| Ainda aberta, cancelada, excluída ou sem confirmação do Bling | Não |

- **O momento da inclusão vem dos avisos do Bling**, e não de quando o Teseu leu. Antes de a sugestão chegar à página, a peça "já estava". Entre chegar e ser vista, o momento é desconhecido, assim como quando uma conferência achou a peça sem um aviso ou quando os avisos lidos juntos são dos dois lados.
- **A conta acompanha a venda.** Uma finalizada que é cancelada depois sai dela.
- **Percentual só a partir de 20 vendas** no denominador. Antes, a tela mostra "3 de 8".
- **Período de até 30 dias.** As vendas acompanhadas são apagadas após 90 dias sem mudança, e as sugestões delas vão junto.

As regras da conta estão em `app/offers/results.py`, em um lugar só.

## Desempenho medido

Carga sintética, com 1 a 50 vendas mudando **no mesmo instante** e cada aviso enviado duas vezes. São de verdade a entrada, a fila, o worker, o banco, a conexão MCP e o limite de 3 consultas por segundo; o Bling é simulado e responde em 0,15 s. Segundos, da mudança na venda até a decisão, com um worker:

| Vendas juntas | Metade em até | 95% em até | Pior | Leituras de venda | De estoque | Sugestões | Erradas, repetidas ou perdidas |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 1,5 | – | 1,5 | 1 | 1 | 1 | 0 |
| 5 | 2,1 | – | 2,9 | 5 | 3 | 3 | 0 |
| 10 | 2,9 | – | 5,6 | 10 | 6 | 5 | 0 |
| 20 | 6,0 | 10,6 | 11,0 | 20 | 12 | 10 | 0 |
| 50 | 14,9 | 27,4 | 28,3 | 50 | 32 | 24 | 0 |

- **Quem manda no tempo é o limite do Bling.** 82 consultas a 3 por segundo são 27 s. Três workers deram o mesmo resultado (28,0 s no pior caso).
- **A avaliação em si leva menos de 1 s.** O resto é a fila das consultas, que é a mesma das pessoas usando o Teseu.
- **Não é uma promessa.** Falta medir quando o Bling real avisa, quanto demora a responder e o limite de verdade. Isso é da 9.6.
- **Nenhuma chamada de IA.**

Cada sugestão é conferida por venda, pessoa, unidade, computador e produto, contra um resultado escrito à mão. O teste troca dois destinos de propósito e um vínculo no Bling, para provar que acusaria o erro: o total continuaria certo nos dois casos.

```powershell
$env:OFFER_LOAD = "1,5,10,20,50"
```

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests/integration -p test_offer_load.py -v
```

As outras telas têm a própria medição, em [TESTING.md](TESTING.md#muitas-pessoas-ao-mesmo-tempo). Sem a variável, rodam só 1 e 5 vendas. `OFFER_LOAD_WORKERS` muda a quantidade de workers, e `OFFER_LOAD_REPORT` grava os números em um arquivo.

## Onde está

| O quê | Onde |
| --- | --- |
| Tabelas, funções e travas | Migração `0032`: `offer_rules` e `offer_rule_versions` |
| Decisões, sugestões e modo | Migração `0033`: `offer_decisions`, `offers` e `offer_settings` |
| Tempos | Migração `0034` e `app/offers/metrics.py` |
| Caixa, pausa, inscrições e avisos | Migração `0035` e `app/offers/inbox.py` |
| Respostas e momento da inclusão | Migração `0036` e `app/offers/results.py` |
| Prova da sugestão, um aviso por vez e escopo dos resultados | Migrações `0038`, `0039` e `0040` |
| Envio ao navegador | `app/offers/push.py`, com `http-ece` e `py-vapid`, e `app/static/push-worker.js` |
| Condições e escolha | `app/offers/engine.py` |
| Avaliação, no worker | `app/offers/evaluation.py` |
| Rascunho, publicação e histórico | `app/offers/rules.py` |
| Rotas | `app/routers/offer_rules.py` e `offers.py`, em `/sugestoes` |
| Tela | `app/static/offers.js`, `offer-rules.js`, `offer-checks.js`, `offer-results.js` e as `-view.js` delas; `browser-notices.js` |

O banco recusa mudar uma versão publicada, publicar sem evidência e gravar sem a curadoria, mesmo que a aplicação erre.
