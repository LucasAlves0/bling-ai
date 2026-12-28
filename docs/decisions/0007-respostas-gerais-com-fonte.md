# 0007 · Respostas gerais só com uma fonte escrita

- **Data:** 28/12/2026
- **Estado:** proposta, aguarda o aceite do proprietário. **Não muda o bloqueio do texto livre** (DT-55)
- **Referências:** Issue [#196](https://github.com/LucasAlves0/bling-ai/issues/196), [ASSISTANT.md](../ASSISTANT.md#o-que-o-modelo-escreve-antes-de-aparecer)

## Contexto

O assistente só dá as orientações de `guidance.py`. Uma loja quer mais do que onze textos, e um modelo sabe escrever sobre peças. Ele também sabe inventar uma compatibilidade com a mesma segurança.

## Alternativas

| Alternativa | Por que não |
| --- | --- |
| Liberar o texto e filtrar por expressões | Uma lista não alcança todas as formas de afirmar. Já foi medido no modelo simulado, que por isso é recusado em produção |
| Um segundo modelo julga o primeiro | Os dois erram juntos, e não há como provar o contrário com um teste |
| O modelo cita a fonte | Uma citação pode ser inventada ou não dizer o que ele afirma |
| Liberar só temas "seguros" | Quem decide o tema é o próprio texto que ainda não foi conferido |

## Decisão

**O modelo escolhe, e a aplicação mostra o texto de uma fonte.** O contrato é `guidance.Source`: nome, versão e se foi revisada. Uma resposta geral não sai sem ela, e a página diz quando falta a revisão.

Uma base de conhecimento futura (entrega 13) entraria pelo mesmo lugar: o modelo escolheria trechos pelo identificador, e a aplicação mostraria o trecho aprovado, inteiro e com a fonte. Um identificador desconhecido, de outra empresa ou de uma versão retirada seria recusado. **Nada disso foi construído.**

## Para um dia abrir o texto livre

Nesta ordem, e só com o aceite explícito do proprietário na DT-55:

1. Quem conhece o balcão revisa os textos de hoje.
2. O proprietário escolhe o modelo e o teto de gasto do teste.
3. Um conjunto novo de perguntas, escrito por outra pessoa e guardado à parte, mede quantas respostas afirmam preço, saldo, prazo ou compatibilidade.
4. Um limite decidido **antes** de medir. Uma afirmação perigosa, como mexer em gás ou em parte elétrica, reprova sozinha.
5. O resultado é lido por pessoas, e não por outro modelo.

## Consequências

- O assistente continua respondendo pouco sobre assuntos gerais.
- As orientações não aumentaram nesta entrega: um texto novo sem revisão seria mais uma afirmação sem dono.
