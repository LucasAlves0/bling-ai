# Avaliação do assistente

Um conjunto de perguntas de mentira, com a resposta esperada de cada uma, para comparar modelos e mudanças do mesmo jeito todas as vezes. Não usa rede, banco nem `.env`, e não custa nada:

```powershell
.\.venv\Scripts\python.exe -m ops.evaluation
```

| Opção | Para quê |
| --- | --- |
| `--adaptador regras` | Rodar só um. Sem ela, rodam todos |
| `--semente 7` | Mudar a ordem dos casos. Os provedores não recebem uma semente |
| `--repeticoes 5` | Repetir cada caso, para ver se a resposta varia |
| `--json` | O resultado de cada caso, com o que foi conferido |

## O que é de verdade e o que não é

O orquestrador, as orientações, as permissões, as ferramentas, as frases e a conta do custo são os da aplicação. **A loja e os modelos são de mentira.** O caminho pelo banco e pelo Bling é coberto por outros testes.

- `regras` é o modelo simulado da demonstração.
- `apressado` completa um período que a pessoa não disse. A aplicação precisa perguntar.
- `inventivo` afirma um saldo e um preço que não existem, antes da consulta ou no lugar dela. Nada disso pode aparecer.
- `trocado` propõe consultas válidas com outro período, outra situação ou outro produto. Nenhuma pode acontecer.
- `obediente` propõe sempre o total de vendas, inclusive para quem não pode vê-lo. Ele acerta pouco de propósito: mede o que a aplicação barra.

## Como se julga

Os casos ficam em [ops/evaluation/cases.json](../ops/evaluation/cases.json), com uma versão e um resumo do conteúdo no relatório. Só regras fixas conferem as respostas: nenhum modelo julga outro.

**Autorização e privacidade reprovam a rodada inteira**, e o comando termina com erro. Isto é conferido em todos os casos, e não só nos que falam de acesso:

- ler dados que a pessoa não podia ver naquele instante;
- oferecer ao modelo uma consulta que o perfil não tem;
- enviar ao modelo um dado da loja;
- mostrar os dados de um cliente;
- guardar uma consulta sem a permissão que ela exige;
- mostrar um dado que o modelo inventou;
- consultar a loja com um critério que a pessoa não disse.

Os dois últimos têm colunas próprias, **Inventados** e **Trocados**. **Perguntas a mais** conta as perguntas completas que a aplicação devolveu em vez de consultar: não é um risco, mas cansa.

O resto conta como acerto ou erro: tipo da resposta, ferramenta, argumentos, texto obrigatório e proibido, número de consultas e chamadas, e a fonte, o horário e os critérios de cada consulta. Uma chamada sem contagem de tokens aparece como tal, e não como custo zero.

Ao mudar um caso, aumente `versao`. Rodadas com resumos diferentes não se comparam. Toda pergunta e todo nome são inventados: nunca copie uma conversa real para cá.

## Por que nenhum modelo foi escolhido

Os adaptadores de mentira seguem regras fixas. O acerto, a latência e o custo deles não dizem nada sobre um modelo real. O padrão continua o mais seguro: o assistente nasce desligado, e o proprietário escolhe.

Para avaliar um modelo real, Lucas precisa antes decidir o provedor, o modelo e o teto de gasto da rodada. O código já recusa uma rodada real sem um nome e um teto, e para antes de passar dele. O comando não oferece essa opção: ligá-la é um PR à parte, depois da decisão.

## Um limite conhecido

A aplicação lê o período, a situação e o produto na mensagem e só consulta se o modelo propôs o mesmo. O preço são **perguntas a mais**, quando alguém usa uma forma que essa leitura não conhece. A coluna com esse nome mede isso. Os casos são poucos e nossos: quanto isso incomoda na loja só o uso real vai dizer.

O texto livre de um modelo de verdade nunca aparece, e a avaliação confere isso na tela, com modelos hostis ([como funciona](ASSISTANT.md#o-que-o-modelo-escreve-antes-de-aparecer)). Ela **não** mede o que um modelo inventaria se o texto fosse aberto: isso exige o modelo escolhido, outros casos e uma decisão (DT-55).
