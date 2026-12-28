# 0004 · Interpretação estruturada, lida duas vezes

- **Data:** 28/12/2026
- **Estado:** proposta, aguarda o aceite do proprietário. Só funciona com dados simulados
- **Referências:** Issues [#188](https://github.com/LucasAlves0/bling-ai/issues/188), [#192](https://github.com/LucasAlves0/bling-ai/issues/192) e [#193](https://github.com/LucasAlves0/bling-ai/issues/193)

## Contexto

As consultas de pedidos, totais e produtos têm poucos campos, e `heard.py` confere cada um com a mensagem. Uma análise tem muitos: operação, medida, quantidade, um ou dois períodos, códigos, referências à conversa e um prazo. Um esquema válido não prova nada: "os mais vendidos da marca X" cabe no esquema dos mais vendidos, sem a marca, e a resposta seria de outra pergunta.

## Alternativas

| Alternativa | Por que não |
| --- | --- |
| Só a saída estruturada do modelo | O esquema garante a forma. Um filtro esquecido passa, com um número certo da pergunta errada |
| Só a leitura por palavras, sem modelo | Entende pouco do que se fala. Serve para conferir, e não para conversar |
| O modelo diz quanta certeza tem | A certeza é dele, e não um fato. Não há como testar |
| Um segundo modelo confere o primeiro | Custa outra chamada, e os dois podem errar juntos |

## Decisão

1. **O contrato é fechado** (`Meaning`, em `app/assistant/meaning.py`): operações, medida, quantos, período, outro período, códigos, referência, posição e prazo. Cada campo lido guarda o pedaço da frase de onde saiu.
2. **A mensagem é lida duas vezes, sem uma leitura ver a outra.** O modelo propõe um `Meaning`; a aplicação lê outro, sem ele. `differs` diz em que campos não são iguais, e um basta para perguntar.
3. **A leitura da aplicação é de mundo fechado.** Ela tira da frase tudo o que reconhece. Se sobra uma palavra que não está na lista das que só ligam ou pedem, a frase tem uma dúvida, com a palavra. É o contrário de `heard.py`, que procura sinais de perigo: aqui, o que ninguém previu vira pergunta.
4. **O estado é um só:** confirmado, ou com dúvidas nomeadas (`Doubt`). Não há pontuação de confiança.
5. **Os nomes de tempo e o que é "mais vendido" são da empresa.** "Ontem", "semana passada" e "mês passado" só valem se a [regra](../RULES.md) disser que são os do calendário. "Mais vendidos" sem dizer por quê só vale se a regra disser se é por quantidade ou por valor. Sem isso, a aplicação pergunta.
6. **Períodos de durações diferentes não se comparam pelo total.** Só pela média por dia, e só se a pessoa pedir.

As três consultas antigas e o `POST /chat` continuam com `heard.py`. Trocar a leitura delas só depois de uma evidência igual, com os mesmos casos.

## Consequências

- Uma frase incomum custa uma pergunta a mais. Um erro de digitação também.
- A lista de palavras precisa crescer com o uso. Incluir uma que muda o sentido, como "exceto", desfaz a garantia.
- Uma correção no meio da frase ("ontem, digo, hoje") sempre vira pergunta em uma análise.
- Um produto só é dito pelo código ou por uma referência à conversa. A descrição pode ser de vários.

## O que depende do proprietário

Se "semana passada" é a do calendário, o que é "mais vendido", se a média conta os dias fechados e quem pode ver a análise. Até lá, nada é suposto: as duas primeiras são regras vazias, e a média diz que conta todos os dias.
