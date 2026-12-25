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

Só o proprietário muda o modo.

1. A decisão nasce na mesma transação que guarda a venda. Se o worker cair, ela continua esperando.
2. As regras são conferidas com o que já está no banco. Só se alguma servir o Teseu descobre a pessoa, a unidade e o computador, pelos [vínculos](LINKS.md).
3. Só então o Bling é consultado: **uma** pergunta de estoque, com todas as candidatas e só os depósitos da unidade.
4. Ao gravar, o banco confere **tudo de novo** com as linhas bloqueadas: venda, regra, conexão, pessoa, computador e modo. O que mudou durante a consulta vence.

**Uma venda recebe no máximo uma sugestão, para sempre**, mesmo com avisos repetidos, vários workers ou itens novos. O banco garante.

**Quando não sai nada, o motivo fica guardado**, sem código de produto, valor ou nome: `venda_nao_aberta`, `nenhuma_regra` (com a contagem de cada motivo), `unknown_store`, `no_computer`, `venda_mudou`, `regra_mudou` e outros. Um aviso com mais de 5 minutos é `atrasada`. Uma falha do Bling é tentada até 3 vezes.

**A venda não espera por nada disto.** Ela já está guardada quando a avaliação começa, e uma falha daqui só vai para o log.

## Onde está

| O quê | Onde |
| --- | --- |
| Tabelas, funções e travas | Migração `0032`: `offer_rules` e `offer_rule_versions` |
| Decisões, sugestões e modo | Migração `0033`: `offer_decisions`, `offers` e `offer_settings` |
| Condições e escolha | `app/offers/engine.py` |
| Avaliação, no worker | `app/offers/evaluation.py` |
| Rascunho, publicação e histórico | `app/offers/rules.py` |
| Rotas | `app/routers/offer_rules.py`, em `/sugestoes/regras` |
| Tela | `app/static/offer-rules.js` e `offer-rules-view.js` |

O banco recusa mudar uma versão publicada, publicar sem evidência e gravar sem a curadoria, mesmo que a aplicação erre.
