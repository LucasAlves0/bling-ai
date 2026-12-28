# 0006 · Roteamento por regras, contexto por necessidade e nenhum cache de respostas

- **Data:** 28/12/2026
- **Estado:** proposta, aguarda o aceite do proprietário. Só foi medida com modelos simulados
- **Referências:** Issues [#199](https://github.com/LucasAlves0/bling-ai/issues/199) e [#200](https://github.com/LucasAlves0/bling-ai/issues/200)

## Roteamento

A ordem é a do proprietário, e só um motivo de uma lista fechada pula um modelo: capacidade, tamanho da conversa, limite de custo por pergunta, provedor instável ou recusa antes de gerar. A resposta guarda a versão da regra e quem foi pulado.

| Alternativa | Por que não |
| --- | --- |
| Escolher o modelo pela dificuldade da pergunta | Alguém precisaria medir a dificuldade: outra chamada, ou um palpite. E não há uma medida real de qualidade por modelo |
| O mais barato primeiro | A ordem é uma decisão de negócio. O proprietário já a faz |
| Tentar outro modelo sempre que um falha | Depois de um trecho ou de um prazo vencido, a primeira chamada pode ter sido cobrada |

## O que vai para o modelo

- **Consultas:** vai só a que a aplicação aceitaria para aquela mensagem. É a mesma leitura que depois recusaria a proposta, e não um palpite. Na dúvida, vão todas.
- **Histórico:** seis trocas e 6.000 caracteres, como antes. Uma consulta vira uma linha com os critérios, e agora só a última, a única que pode ser continuada.
- **Resumo por um modelo:** não. Ele custaria uma chamada, poderia errar um critério, e a aplicação já completa o que falta com o que está guardado.

## Cache

| O quê | Decisão |
| --- | --- |
| Respostas e resultados do ERP | **Não guardar.** O saldo e o acesso mudam, e uma chave que esquecesse a unidade, a regra ou a conexão mostraria o dado a quem não pode vê-lo |
| Conversa temporária | **Não guardar**, em nenhuma camada |
| Aprovação, regras e permissões | **Não guardar.** São lidas do banco a cada passo: é isso que faz uma revogação valer na hora |
| Esquemas das consultas e catálogo | Já ficam no código, na memória do processo. Montá-los custa menos de um milissegundo |
| Cache de prompt do provedor | **Não ligar.** O adaptador já conta os tokens dele quando o provedor informa. Vale medir com o modelo escolhido: o começo do texto precisa ser igual entre perguntas, e a retenção depende do contrato |

O ganho de um cache de respostas também seria pequeno: a mesma pergunta quase nunca se repete com o mesmo acesso, a mesma regra e o mesmo instante.

## Consequências

- Uma forma que a leitura não reconhece como análise deixa o modelo sem essa consulta. Ela já viraria uma pergunta antes.
- Outro modelo só é tentado se ainda houver 5 dos 30 segundos de todas as tentativas.
