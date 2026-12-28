# 0005 · Gemini como terceiro provedor, e o que falta para um modelo local

- **Data:** 28/12/2026
- **Estado:** proposta, aguarda o aceite do proprietário. **Nada foi ligado, chamado ou instalado**
- **Referências:** [Issue 198](https://github.com/LucasAlves0/bling-ai/issues/198), [decisão 0002](0002-provedores-de-modelo.md), que deixou o Google de fora por falta de uso

## Gemini

`app/assistant/providers/gemini.py` traduz o mesmo contrato, por HTTP direto e sem SDK. O contrato não precisou mudar. O que mudou foi a leitura dos eventos, que agora é uma só para os adaptadores por HTTP.

Fatos lidos na documentação pública em 28/12/2026. O endereço `ai.google.dev` já redireciona para `aistudio.google.com`, e as páginas não dizem quando foram atualizadas.

| Assunto | O que a documentação diz | O que o adaptador faz |
| --- | --- | --- |
| Versão | `v1beta` nos exemplos de `streamGenerateContent`, com `alt=sse` | Fixa a versão no endereço |
| Chave | No cabeçalho `x-goog-api-key` ou no endereço | Só no cabeçalho: um endereço aparece em registros |
| Esquema das ferramentas | `parameters` aceita um subconjunto: um tipo só e `nullable`. Não diz se listas de tipos valem em `parametersJsonSchema` | Traduz para o subconjunto. Um termo sem tradução é um erro, e um teste passa todas as consultas |
| Ferramentas em paralelo | Podem vir várias, e não há como desligar | Entrega todas, e a aplicação recusa a resposta |
| Fim da resposta | Só o `finishReason` do último pedaço. Não há marca final | Sem um motivo, a resposta foi cortada. Com um desconhecido, não vale |
| Bloqueio | `promptFeedback.blockReason`, sem candidatos | Recusa |
| Consumo | O total inclui o raciocínio, cobrado como saída | Saída é o total menos a entrada. Se a conta não fecha, o consumo é desconhecido |
| Registro dos pedidos | `store` vale mais que a configuração do projeto. O padrão não é dito | Sempre `false` |
| Raciocínio | `thinkingLevel` a partir do Gemini 3 | `LOW`, sem trazer os pensamentos |

**Não está na documentação lida:** se um pedido recusado é cobrado e o formato do erro desta API. O adaptador trata uma recusa por HTTP como os outros: antes de gerar, sem custo; 500 e 504, com custo em dúvida.

| Modelo no catálogo | Entrada | Saída | Do cache |
| --- | --- | --- | --- |
| `gemini-helium` | US$ 1,50 (reservado a 1,875) | US$ 7,50 | US$ 0,075 |
| `gemini-3.5-flash-lite` | US$ 0,30 | US$ 2,50 | US$ 0,03 |

Por milhão de tokens, no plano pago. A partir de 12/01/2027, gravar no cache do Gemini 4 custa 1,25 vez a entrada, e a reserva já usa esse valor. Os 3.6 e 3.8 Flash ficaram de fora: o preço deles dobra em 01/01/2027. Os dois do catálogo estão como estáveis, com ferramentas e imagens.

**No plano gratuito, o Google usa as perguntas para melhorar os produtos, e pessoas podem lê-las.** Só o plano pago serve, e a aplicação não consegue conferir qual é o da chave: quem cria a conta precisa garantir.

## Modelos locais

**Conclusão: o contrato aceita um, e nenhum foi escolhido.** Não há número medido aqui.

| Pergunta | Resposta |
| --- | --- |
| Precisa de outro contrato? | Não. Um servidor local por HTTP seria mais um adaptador, com endereço fixo em `127.0.0.1` |
| Quanto de memória? | Só os pesos: parâmetros × bits ÷ 8. Um modelo de 8 bilhões em 4 bits ocupa cerca de 4 GB, e um de 30 bilhões, cerca de 15 GB. O contexto e o sistema somam a isso |
| Quanto custa? | Zero por token, mas não de graça: máquina, energia e manutenção. O `ledger` aceita preço zero, e os limites por pergunta e por minuto continuam valendo |
| Os dados ficam na loja? | Só se o servidor não tiver outra saída. É uma vantagem real para a privacidade |
| As garantias mudam? | Não. A proposta é conferida igual, e o texto livre continua retido ([DT-55](../TECHNICAL_DEBT.md)) |
| Aguenta várias pessoas? | Desconhecido. Um processo costuma atender poucas por vez, e a fila contaria no prazo de 30 s |

O que mediria a viabilidade, com autorização:

1. escolher um modelo com licença para uso comercial e ferramentas, e conferir a origem dos pesos;
2. rodar a [avaliação](../EVALUATION.md), sem mudar os casos, e exigir zero bloqueios;
3. medir o tempo até a proposta com 1, 5 e 10 perguntas juntas, no computador que ficaria na loja;
4. comparar com a fatura de um provedor remoto no mesmo volume.

## O que depende do proprietário

Se o Google entra, em que conta e com que orçamento. Se vale medir um modelo local, e em que computador.
