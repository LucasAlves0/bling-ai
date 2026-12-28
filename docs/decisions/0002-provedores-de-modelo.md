# 0002 · Dois provedores de modelo, atrás de um contrato só

- **Data:** 25/12/2026
- **Estado:** proposto. Vale para a implementação da entrega 11 e aguarda o aceite do proprietário.
- **Referências:** [Issue 77](https://github.com/LucasAlves0/bling-ai/issues/77), [contrato](../../app/assistant/contracts.py), [ASSISTANT.md](../ASSISTANT.md#provedores-de-modelo)

## Contexto

O chat usa a OpenAI. Depender de um só provedor deixa a loja sem assistente quando ele cai e impede comparar custo e qualidade.

## Decisão

1. **A aplicação fala com `Provider`**, e cada adaptador traduz para uma API. O resto não conhece o vocabulário de nenhum deles.
2. **O segundo é a Anthropic**, por HTTP direto, sem SDK novo.
3. **Nenhum adaptador repete uma chamada.** Cada um diz se a falha pode ter custado (`charged`), e quem conhece o orçamento decide.
4. **Nenhum está ligado.** Usar qualquer um depende de aprovação e orçamento do proprietário.

## O que foi comparado

| | OpenAI (Responses API) | Anthropic (Messages API) |
| --- | --- | --- |
| Texto em partes, ferramentas com esquema estrito e imagem | Sim | Sim |
| Ferramenta incompleta | O item chega inteiro | O bloco pode ficar aberto: só vale se a mensagem terminar com `tool_use` |
| Entrada que veio do cache | Já somada na entrada | Separada; o adaptador soma |
| Raciocínio conta no limite de saída | Sim | Sim. O adaptador pede esforço baixo |
| Guardar a conversa no provedor | `store: false` desliga | Não há essa opção no pedido |
| Preço e qualidade com perguntas da loja | Não medidos | Não medidos |

O Google ficou de fora por não resolver nada que a Anthropic não resolva hoje: um terceiro adaptador seria mais código para manter, sem uso. O contrato aceita um depois: a [decisão 0005](0005-gemini-e-modelos-locais.md) propõe esse adaptador.

## Consequências

- Retenção e uso dos dados dependem do contrato de cada conta, que o proprietário precisa ler antes de aprovar.
- **Os dois adaptadores só foram provados com respostas escritas à mão** a partir da documentação e do SDK (DT-51). A primeira chamada real pode mostrar diferenças.
