# Sugestões de venda

Quando uma venda tem a peça X, o Teseu pode lembrar o vendedor da peça Y. Entrega 9, em revisão. Validada **só com dados fictícios e o Bling simulado**.

Nenhuma sugestão vem da IA: a equipe escreve as regras, e a aplicação as segue. O Teseu nunca altera a venda, e uma falha daqui não atrapalha o caixa.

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

**Quando não sai nada, o motivo fica guardado**, sem código de produto, valor ou nome: `venda_nao_aberta`, `nenhuma_regra` (com a contagem de cada motivo), `unknown_store`, `no_computer`, `venda_mudou`, `regra_mudou` e outros. Um aviso com mais de 5 minutos é `atrasada`. Uma falha do Bling é tentada até 3 vezes.

Na área **Sugestões**, quem administra vê os números da avaliação: como as decisões terminaram, por que as regras não serviram, os tempos e as consultas ao Bling. Só contagens: nenhum pedido, produto ou nome.

**A venda não espera por nada disto.** Ela já está guardada quando a avaliação começa, e uma falha daqui só vai para o log.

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

Sem a variável, rodam só 1 e 5 vendas. `OFFER_LOAD_WORKERS` muda a quantidade de workers, e `OFFER_LOAD_REPORT` grava os números em um arquivo.

## Onde está

| O quê | Onde |
| --- | --- |
| Tabelas, funções e travas | Migração `0032`: `offer_rules` e `offer_rule_versions` |
| Decisões, sugestões e modo | Migração `0033`: `offer_decisions`, `offers` e `offer_settings` |
| Tempos | Migração `0034` e `app/offers/metrics.py` |
| Condições e escolha | `app/offers/engine.py` |
| Avaliação, no worker | `app/offers/evaluation.py` |
| Rascunho, publicação e histórico | `app/offers/rules.py` |
| Rotas | `app/routers/offer_rules.py`, em `/sugestoes` |
| Tela | `app/static/offer-rules.js`, `offer-checks.js` e as `-view.js` delas |

O banco recusa mudar uma versão publicada, publicar sem evidência e gravar sem a curadoria, mesmo que a aplicação erre.
