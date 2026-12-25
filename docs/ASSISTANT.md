# Assistente e conversas

Conversas privadas com o Teseu. Entrega 10, em revisão. Validada **só com dados fictícios, Bling simulado e nenhum modelo real**.

Sem um provedor de modelo aprovado pelo proprietário, o assistente com conversas fica desligado, e a página continua com o chat de uma pergunta por vez.

## De quem é uma conversa

De uma pessoa, em uma empresa. **Ninguém mais a lê:** nem o proprietário, nem o administrador, nem a mesma pessoa em outra empresa.

- Quem garante é o banco. `conversations`, `chat_questions` e `chat_answers` só mostram à API as linhas da pessoa da sessão, e toda chave leva a pessoa e a empresa.
- O worker não lê conversas. O backup, sim: ele copia o banco inteiro.
- Uma conversa de outra pessoa e uma que não existe recebem a mesma resposta.
- Quem perde o acesso à empresa deixa de ler as conversas dela na mesma hora.

## O que fica guardado

| Guardado | Nunca guardado |
| --- | --- |
| A pergunta, como foi escrita | Pedidos, produtos e saldos lidos no Bling |
| O texto da resposta que terminou | Uma resposta parada, cortada ou com falha |
| Que consulta foi feita, com quais critérios e quando | O que o provedor respondeu quando falhou |

**Reler também é um acesso.** Uma resposta com dados da loja guarda a permissão e as unidades que exigiu. Quem as perdeu vê a pergunta e um aviso, sem o texto. A busca olha só títulos e perguntas: achar uma conversa por um valor escondido já contaria.

## Cada resposta tem um estado

`escrevendo` → `concluida`, `parada`, `falhou` ou `interrompida`. Vale o que chegar primeiro, e depois disso a resposta não muda: um gatilho recusa. Só a avaliação da pessoa pode ser trocada.

- Uma resposta por conversa e duas por pessoa ao mesmo tempo.
- O mesmo pedido, repetido pela rede ou por dois cliques, é uma pergunta só.
- Cada resposta tem um prazo de 60 s, contado no banco. Se o processo cair, ela passa a valer como interrompida quando ele acaba.
- Apagar uma conversa apaga tudo na mesma transação, inclusive a resposta que estava sendo escrita. Não há lixeira.

## Limites

| O quê | Limite |
| --- | --- |
| Pergunta | 1.000 caracteres |
| Conversas por pessoa e empresa | 1.000 |
| Perguntas por conversa | 300 |
| Conversas fixadas | 20 |

## Pendente

- **Por quanto tempo guardar.** Hoje uma conversa fica até a pessoa apagar. O prazo é uma decisão do proprietário.
- Uma conversa apagada continua nos backups feitos antes, até eles vencerem.
