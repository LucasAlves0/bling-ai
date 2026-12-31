# Assistente e conversas

Conversas privadas com o Teseu. Entrega 10, em revisão. Validada **só com dados fictícios, Bling simulado e nenhum modelo real**. Os modelos reais já podem ser [ligados neste computador](#ligar-neste-computador).

Sem um provedor de modelo aprovado pelo proprietário, o assistente com conversas fica desligado, e a página continua com o chat de uma pergunta por vez.

## De quem é uma conversa

De uma pessoa, em uma empresa. **Ninguém mais a lê:** nem o proprietário, nem o administrador, nem a mesma pessoa em outra empresa.

- Quem garante é o banco. `conversations`, `chat_questions` e `chat_answers` só mostram à API as linhas da pessoa da sessão, e toda chave leva a pessoa e a empresa.
- O worker não lê conversas nem memórias. O backup, sim: ele copia o banco inteiro.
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

## Como a resposta chega

`POST /conversas/{id}/perguntas` guarda a pergunta e transmite a resposta em `text/event-stream`:

| Evento | O que traz |
| --- | --- |
| `inicio` | Os IDs da conversa, da pergunta e da resposta, e o número da tentativa |
| `texto` | Um trecho. Nada aqui é definitivo |
| `dados` | O resultado de uma consulta, para a tela. Não é guardado, e só vem junto com o `fim` |
| `fim` | Sempre o último: o estado que ficou guardado e, se algo deu errado, uma frase pronta |

- A cada segundo e antes de guardar, o banco confere de novo a sessão, o perfil, o pedido de parada e se a conversa ainda existe. Nenhuma transação fica aberta na espera.
- Sair, trocar de empresa, ser bloqueado ou perder o perfil encerra a resposta, mesmo com o modelo em silêncio.
- **Se a transmissão cair, releia a conversa.** Ela diz o que ficou guardado. Nada é gerado de novo sozinho.
- Tentar de novo é um gesto da pessoa, e só da última pergunta que falhou, foi parada ou interrompida.
- **"Gerar outra resposta"** faz outra versão de uma resposta pronta, também só da última pergunta. São até 10, e todas somam no limite de custo da pergunta.
  - Nenhuma versão é apagada nem mudada. A pessoa escolhe qual vale (`POST …/versao`), e a próxima pergunta continua dela.
  - Uma versão que falha, é parada ou cai não toma o lugar da anterior.
  - Cada versão tem a própria permissão: escolher uma que a pessoa já não pode ver mostra só o aviso.
  - Se um arquivo usado antes foi apagado, a pergunta precisa ser feita outra vez.
  - Na conversa temporária, as versões ficam só na página.
- As falhas têm uma lista fechada, em `Failure`. O texto do provedor não chega ao banco, à página nem ao log.

A área **Conversas** só aparece quando `/sessao` devolve `conversas`, isto é, com um assistente ativado.

### Quando um dado da loja pode sair

Uma resposta com dados carrega a **prova** do que foi lido (`app/assistant/proof.py`): a permissão, a conexão do Bling, as unidades da pessoa e os depósitos usados, com a data em que cada vínculo passou a valer. A prova é anotada na leitura. Nada é reconstruído depois.

1. A tabela fica retida no servidor até a resposta terminar.
2. Uma transação curta compara a prova com o banco e, se ela ainda valer, guarda a resposta. **Este é o instante que decide.**
3. `dados` e `fim` saem logo em seguida, em um envio só.

- Perder uma unidade, trocar um vínculo ou reconectar o Bling antes do passo 2 descarta a resposta inteira, **mesmo que tudo volte a ser como era**. Nada dela é guardado.
- Vale igual para a conversa temporária.
- **Limite:** uma mudança depois do passo 2 não recolhe o que já foi enviado. Ela vale para a próxima leitura: reler exige as unidades que a consulta usou.
- Reler o histórico confere quem lê, e não se o saldo ainda é o mesmo. Por isso a resposta diz a data dela.

## Quem decide o quê

O modelo escreve texto ou **propõe uma consulta**. A aplicação decide se ela acontece, faz a leitura e escreve o resultado.

1. O modelo recebe a pergunta, as anteriores da conversa e as consultas que **aquela pessoa** pode fazer. Uma consulta que ela não pode fazer nem é oferecida, e uma que não serve para aquela mensagem também não vai.
2. Ele responde a uma pergunta geral, pede um dado que falta ou propõe **uma** consulta. É uma chamada por pergunta.
3. A aplicação confere a proposta contra uma lista fechada, valida cada campo e confere de novo a permissão.
4. O resultado sai do Bling direto para a página. **O modelo nunca recebe pedidos, produtos, saldos nem totais**, nem nas perguntas seguintes.

| Consulta | O que lê | Quem pode |
| --- | --- | --- |
| `consultar_pedidos_de_venda` | Uma página de pedidos de um período | Quem vê pedidos na empresa toda |
| `calcular_total_de_vendas` | Quantidade e valor, pela regra da empresa | Quem vê faturamento na empresa toda |
| `procurar_produto` | Um produto pelo código ou pela descrição, com o estoque | Quem vê estoque, nas próprias unidades |
| `analisar_produtos` | Itens vendidos, estoque e orientação de um ou mais produtos. [Como funciona](#análises-de-produtos) | Vendas: quem vê faturamento na empresa toda. Estoque: quem vê estoque |
| `consultar_base_tecnica` | Se uma peça serve, o que a substitui e códigos de erro, na [base técnica](KNOWLEDGE_BASE.md). Só existe com a base ligada | Quem usa o assistente |
| `consultar_biblioteca` | Trechos dos documentos da [biblioteca da loja](KNOWLEDGE_BASE.md#a-biblioteca-da-loja). Só existe com a base ligada | Quem usa o assistente, com o que alcança |
| `pesquisar_na_internet` | Páginas públicas, só com palavras da própria mensagem. Desligada. [Como funciona](WEB_SEARCH.md) | Os perfis que o proprietário escolher |
| `pedir_informacao` | Nada. Faz uma pergunta pronta | Todos |

- **Nenhuma consulta altera o Bling**, e não há como o modelo criar uma nova.
- **Cada critério precisa estar escrito na pergunta.** A aplicação a lê por conta própria e compara; veja abaixo. "Hoje", "esta semana" e "este mês" usam o fuso da empresa.
- Uma consulta diz a fonte, o horário e os critérios. Um total parcial é dito parcial; o Bling fora do ar é uma falha, nunca um zero.
- Uma resposta geral traz o aviso de que não foi conferida na loja. Ela não vale como prova de que uma peça serve em um aparelho: isso só a [base técnica](KNOWLEDGE_BASE.md) responde.
- O catálogo real ainda não foi comprovado (DT-49). Sem ele, a consulta de produto não é oferecida.

### A proposta precisa bater com a pergunta

Um modelo pode propor uma consulta válida que ninguém pediu: janeiro no lugar de dezembro, motor no lugar de borracha. O número viria certo, e a resposta estaria errada. Por isso `app/assistant/heard.py` lê a mensagem sem o modelo, e a consulta só acontece se as duas leituras forem iguais.

| Critério | O que vale |
| --- | --- |
| Período | Dia, mês e ano, em número ou por extenso, um mês, um ano ou um intervalo. Um pedaço que falta só vem da consulta que a pergunta continua |
| "Hoje", "esta semana", "este mês" | Só se foram ditos, e sem outro tempo na frase. "Ontem", "semana passada", "desde" e "quinzena" não têm regra: a aplicação pergunta |
| Situação, página e quantidade | Só o que foi dito. "Sem os cancelados", "incluindo os cancelados" ou duas situações juntas viram pergunta |
| Lista ou total | O que foi pedido. Quem pediu a lista não recebe um total, e o contrário |
| Unidade | O nome dito, mesmo que o modelo o tenha ignorado |
| Código | Igual, com zeros e hifens. Um número curto sozinho pode ser uma quantidade, e só vale depois de "código" ou "peça" |
| Descrição | Cada palavra foi escrita pela pessoa ou conferida por ela em um arquivo |

- **O período só vale se for tudo o que a frase diz sobre tempo.** A aplicação tira o período e lê o que sobrou. Se ainda houver algo de tempo, ela pergunta, e nada é consultado:

  | Sobrou | Exemplo |
  | --- | --- |
  | Outro período | "hoje e em 2025", "em 2026 e em janeiro" |
  | Um dia da semana, por extenso ou não | "hoje e sexta", "em 2026. E as de sexta?", "e 6ª", "ter e qui" |
  | Uma ponta aberta | "desde o ano de 2026", "até agora", "a partir de" |
  | Uma exclusão | "em 2026 menos o Natal", "sem contar", "fora" |
  | Uma comparação, ou uma divisão por partes | "contra 2025", "mês a mês" |
  | Parte do dia, do mês ou do ano, ou uma data comemorativa | "hoje à tarde", "início deste mês", "dia das mães" |
  | Uma palavra desconhecida ao lado da data, ou um "no" desconhecido | "tirante 2026", "em 2026 na Copa" |

- Uma data que não existe ou uma correção que não fecha também viram pergunta. **Nenhum desses casos ganhou uma regra:** só o proprietário pode dizer o que significam. Em "de 1 a 7, quer dizer, de 1 a 8", vale o que veio depois.
- **Uma correção só muda o que ela corrige.** Em "os cancelados de janeiro, quer dizer, de fevereiro", a situação continua. "Dia 7, digo, 8" vira pergunta: o 8 pode ser um dia ou uma quantidade.
- Uma continuação que fala de outro momento, como "e depois?" ou "e na sexta?", não aproveita o período anterior.
- **"Segunda", "quarta", "quinta" e "sexta" são dias**, menos em "segunda página", "segunda vez" e poucas outras (`_OTHER_SENSE`). Por isso "hoje é sexta, quanto vendemos?" e "a segunda loja hoje" também viram pergunta: sem o acento, a primeira é igual a "hoje e sexta".
- **Limite:** a leitura é por palavras. Um acontecimento que ela não conhece, dito em outra frase ("Vendas em 2026. Só a liquidação."), ainda pode passar. A resposta sempre mostra o período usado.
- **O custo desta escolha é uma pergunta a mais** quando alguém usa uma forma que a leitura não conhece. O contrário seria um total do período errado.
- `POST /chat` usa a mesma leitura.

### Análises de produtos

Mais vendidos, comparação de dois períodos, maior alta ou queda, média por dia, estoque, se ele dura um prazo e para que serve a peça. Uma pergunta pode juntar várias: "os 5 mais vendidos ontem e o estoque de cada um".

**Medidas só com fontes simuladas.** Sem uma fonte de itens vendidos, essas operações não são oferecidas. A do Bling só entra com `pedidos` em `BLING_READS`, e nenhuma conta real a conferiu ([DT-49](TECHNICAL_DEBT.md)).

1. **Uma chamada ao modelo.** Ele propõe a análise inteira, e não vê nenhum resultado.
2. A aplicação [lê a frase de novo](decisions/0004-interpretacao-estruturada.md). Um campo diferente ou uma palavra desconhecida vira pergunta.
3. `planning.py` monta um plano fechado: identificar os produtos, ler as vendas, calcular e ler o estoque de quem o cálculo apontou. Nenhum passo cria outro.
4. `analysis.py` faz as leituras, sem transação aberta na espera, e escreve a resposta.

| Limite | Quanto |
| --- | --- |
| Chamadas ao modelo | 1. O limite de custo por pergunta vale igual |
| Páginas de vendas | 60 somadas, 50 por período |
| Tempo do plano | 25 s |
| Produtos em uma lista | 20 |
| Códigos ditos | 5 |

- **A prova junta tudo o que foi usado:** cada permissão, a conexão, as unidades, os depósitos e a versão da regra. Se um deles mudar até a entrega, mesmo que volte, nada aparece. Reler exige todas as permissões.
- **Uma regra só, do plano à resposta.** O período ("semana passada") e a medida do ranking saem da mesma versão que soma as vendas. Se outra for publicada no meio, mesmo com o conteúdo igual ao de antes, a análise para e pede a pergunta de novo. Vale também para o total e para os pedidos de um grupo. Se a regra muda enquanto uma pergunta do Teseu espera a resposta, as datas de "semana passada" são pedidas de novo.
- **Um produto citado só é procurado na conta em que ele foi listado**, pela identidade ou pelo código da consulta anterior. A conexão esperada é conferida antes de cada consulta sair, e não só quando o plano é montado: em outra conta, a mesma identidade pode ser outra peça.
- **Uma parte que falta não vira conclusão.** Um período incompleto dá uma lista chamada de parcial, sem alta, queda, média ou duração.
- A resposta não sugere comprar. Ela diz a conta e o período do ritmo.

**O que uma pergunta aproveita da análise anterior.** "O segundo", "aqueles três", "o que teve a maior queda", "quanto temos dele" e "e na semana passada?":

- A conversa guarda as identidades dos produtos da lista, na ordem dela, o período e a medida. Nunca nomes, números ou saldos.
- **Um ID guardado não prova nada.** O produto é procurado de novo no cadastro. Se saiu dele, ou se a conexão mudou, a aplicação pede o código.
- "E na semana passada?" **refaz a conta** no outro período, e "De onde veio" diz o que foi aproveitado.
- "Dele" com mais de um candidato vira pergunta, e uma posição que não existe também.
- Na conversa temporária, os critérios voltam pela página. Eles passam pelas mesmas conferências, e um valor fora do formato é ignorado.

### Outros módulos do Bling

`consultar_bling` responde sobre contas a pagar e a receber, caixa, notas fiscais, compras, fornecedores, propostas, contatos e cadastros. **Está desligada**: ela só existe com `ASSISTANT_ENABLED` e com o tipo de dado em `BLING_READS` ([detalhes](BLING_MODULES.md#o-leitor-dos-outros-módulos)).

- **O modelo propõe só o assunto e o período.** Situação, dias de estoque e nome vêm da leitura que a aplicação faz da mensagem, e uma palavra que ela não entendeu vira pergunta, nunca um filtro ignorado.
- **Vai ao modelo só o assunto lido**, e não os 26: uma pergunta comum não paga por eles.
- **Uma data dita em uma lista sem período** (categorias, depósitos, vendedores) vira pergunta, assim como dois critérios que não combinam: "vencidas emitidas em novembro".
- **Sem uma situação, as contas não têm um total único**: cada situação traz a sua soma, para o que já foi pago não parecer devido.
- "E as canceladas?" depois das contas fala das contas, e não das vendas. "Todas" apaga a situação anterior.
- **O modelo não recebe a resposta.** A aplicação consulta, soma e escreve. A tabela aparece e não fica guardada; o texto guardado não traz nome de cliente.
- **As permissões de todas as partes são conferidas antes de cada página lida.** "Vendas x recebimentos" exige ver faturamento e financeiro, e a resposta some para quem perder uma delas.

| Pergunta | Como é calculada |
| --- | --- |
| O que preciso comprar | Vendido por dia no período × dias que a pessoa disse − saldo disponível. Quem não tem saldo conhecido é contado à parte, e nunca como zero |
| O que vende bem e está acabando | Os mais vendidos cujo saldo dura menos do que os dias pedidos |
| Compras pendentes | Pedidos em uma situação que a conta chama de aberta, com os atrasados contados |
| Maiores fornecedores | Soma dos pedidos de compra não cancelados, por fornecedor |
| Vendas x recebimentos | Dois totais lado a lado. A diferença **não** é o que falta receber, e a resposta diz isso |
| Notas que pedem atenção | Pendentes, rejeitadas, denegadas e sem retorno, nas três listas |

### O que o modelo escreve antes de aparecer

O modelo não tem os dados da loja, mas pode inventá-los. As orientações pedem que não, e isso não basta. Reconhecer a invenção também não: sempre haverá um jeito novo de escrevê-la.

**De um modelo de verdade, nenhum texto aparece.** Nem um trecho, nem para uma saudação. O texto é descartado sem ser lido, então não há uma regra para enganar. O que chega à tela e ao histórico vem de três lugares, todos da aplicação:

| O modelo | O que a pessoa vê |
| --- | --- |
| Propõe uma consulta, e ela [bate com a pergunta](#a-proposta-precisa-bater-com-a-pergunta) | A frase e os dados montados pelo código, com o que a consulta devolveu |
| Escolhe um tema de orientação (`orientar`) | Um dos textos escritos em `app/assistant/guidance.py`, sem preço, saldo, prazo ou "serve" |
| Não faz nenhum dos dois | "Não consultei os dados da loja…", ou um pedido para refazer a pergunta |

- **Uma orientação diz a fonte** e que ainda não foi revisada por quem conhece o assunto. O caminho para outras fontes está na [decisão 0007](decisions/0007-respostas-gerais-com-fonte.md).
- **Vale para tudo:** conversa guardada, temporária, memória, outro modelo depois de uma falha e transmissão aos poucos.
- **O histórico não leva invenção adiante:** só entram nele frases da aplicação.
- **O preço:** um modelo de verdade não conversa livremente. As orientações são poucas e fixas, e quem conhece o balcão precisa revisar os textos. Abrir o texto livre exige outra prova, com o modelo escolhido, e uma decisão do proprietário (DT-55).
- **O que isto não garante:** que o modelo escolha a melhor consulta ou o melhor tema. Ele pode errar a escolha, mas não o dado.

**O modelo simulado da demonstração** ainda mostra o próprio texto, que é fixo e nosso. Ele passa por regras (`app/assistant/speech.py`), que não são uma garantia:

- **A pergunta fala da loja:** nenhum trecho aparece enquanto o modelo escreve. Se ele propõe a consulta, o texto é descartado. Se não propõe, só passa o que for pergunta ou recusa. O resto dá lugar a uma frase da aplicação: "Não consultei os dados da loja…".
- **Pergunta se uma peça serve:** o texto espera o fim, e só passa se orientar sem dizer "sim" ou "não".
- **Outras perguntas:** o texto continua chegando aos poucos, agora frase por frase. Ele para na primeira que afirmar preço, saldo, vendas ou compatibilidade.

A última depende de uma lista de expressões, e uma afirmação escrita de outro jeito passaria. Por isso ela só vale para o simulado, que a produção recusa.

O assistente é ligado na criação da aplicação, em `create_app`. O simulado e, por enquanto, o real são recusados em produção.

## O que uma pergunta aproveita da anterior

"E os cancelados?", "e na outra unidade?", "e esse código?". O modelo só diz que a pergunta **continua** a anterior. Quem completa o que falta é a aplicação, com os critérios guardados na conversa.

- **São critérios, e não dados:** período, situações, unidade, código ou descrição, versão da regra e conta do Bling usada.
- **O que a pessoa disse agora vence.** O que foi aproveitado aparece em "De onde veio".
- Sem uma consulta anterior clara, a aplicação pergunta. O ano ou o mês só é aproveitado se a consulta anterior couber inteira nele.
- Uma palavra nova na pergunta impede o aproveitamento do produto: em "e o motor?", o produto anterior não vale.
- **O acesso é conferido de novo, sempre.** Se a pessoa perdeu os dados da consulta anterior, o Teseu diz isso e pede a pergunta inteira.
- O nome da unidade precisa estar na mensagem. "Outra" só vale quando há exatamente uma outra. Uma unidade que a pessoa não alcança é tratada como inexistente.
- Se a regra da empresa mudou, a resposta avisa. Se a conta do Bling mudou, o código é pedido de novo.
- Tudo fica no banco, com a conversa: sobrevive a um reinício e some quando ela é apagada. Outra conversa começa do zero.

**Isto não é memória.** Nada passa de uma conversa para outra.

## Memória

Três coisas diferentes, que nunca se misturam:

| O quê | De onde vem | Quem lê |
| --- | --- | --- |
| Histórico | As próprias conversas | Só a pessoa |
| **Memória** | Só o que a pessoa escreveu e mandou guardar | Só a pessoa, naquela empresa |
| Conhecimento da loja | Entrega 13, com aprovação | Ainda não existe |

- **Começa desligada**, em Configurações → Memória. O Teseu não deduz nem guarda nada sozinho, e uma conversa nunca vira memória.
- Até 30 itens, de 200 caracteres. Cada um diz de onde veio, e pode ser corrigido ou apagado.
- Senhas, chaves, documentos, contatos e números longos são recusados, sem repetir o que foi escrito. O filtro ajuda, mas não reconhece tudo: um nome de cliente passa.
- O modelo a recebe como preferência, depois das regras. Ela não dá acesso a nada: toda consulta passa pelas mesmas permissões.
- **Desligar, corrigir ou apagar interrompe as respostas que estavam sendo escritas.** Desligar não apaga.
- A resposta avisa quando a memória foi enviada ao modelo.

## Conversa temporária

- **O texto não é guardado:** nem a pergunta, nem a resposta, nem no log. Um teste procura em todas as tabelas. Ela existe só na página, e some ao sair, atualizar ou abrir outra.
- Não usa a memória e não aparece no histórico.
- O banco guarda só um número de controle enquanto a resposta é escrita, para parar, conferir o acesso e contar no limite de respostas ao mesmo tempo. Ele some no fim.
- **Prazo e parada valem até a entrega.** A instrução que entrega a resposta é a mesma que confere os dois, como na conversa guardada. Uma resposta que vence ou é parada no último instante não aparece.
- **O provedor do modelo recebe o texto**, como em qualquer conversa. O que ele guarda depende do contrato com ele.
- A página devolve as trocas anteriores a cada pergunta, até seis. Por isso elas são tratadas como texto da pessoa: servem de contexto e não provam nada.

## Por quanto tempo

Uma conversa fica até a pessoa apagar. Com `CHAT_RETENTION_DAYS` (30 a 3650), o worker apaga uma vez por dia as que estão sem perguntas novas há mais tempo que isso, inclusive fixadas e arquivadas. **O padrão é não apagar, porque o prazo é uma decisão do proprietário, ainda não tomada.**

O worker faz isso por uma função que só apaga: ele continua sem ler conversas. A memória não tem prazo.

## Provedores de modelo

O assistente fala com um contrato (`app/assistant/contracts.py`), e não com uma empresa. Há adaptadores para a OpenAI, a Anthropic e o Google Gemini, em `app/assistant/providers/`, e um provedor simulado. **Nenhum dos três reais está ligado nem respondeu a uma pergunta.** Os dois primeiros [podem ser ligados](#ligar-neste-computador); o do Google ficou de fora até ser autorizado. Motivos em [decisions/0002](decisions/0002-provedores-de-modelo.md) e [decisions/0005](decisions/0005-gemini-e-modelos-locais.md), que também avalia um modelo local.

- Cada chamada tem um prazo só, desde a conexão, e nunca é repetida pelo adaptador.
- Uma proposta de consulta só vale se a resposta terminou inteira.
- Uma recusa vira um código de `Fault`. O texto do provedor não é lido, porque pode repetir a pergunta.
- `charged` diz se a falha pode ter custado: `False` só quando o provedor recusou antes de gerar. Na dúvida, `None`.
- Uma contagem que o provedor não informou é desconhecida, e nunca zero.

### Ligar neste computador

Tudo começa desligado, e uma chave sozinha não liga nada. São três decisões, nesta ordem:

| Quem | Onde | O que |
| --- | --- | --- |
| Quem opera o servidor | `.env` | `ASSISTANT_ENABLED=true` e a chave de um provedor: `ASSISTANT_ANTHROPIC_KEY` ou `ASSISTANT_OPENAI_KEY`. Reinicie a API |
| O proprietário da empresa | Administração > Assistente | Aprova os modelos, escolhe os limites de gasto e liga |
| O proprietário da empresa | Na mesma tela, se houver um buscador | A [pesquisa na internet](WEB_SEARCH.md#ligar-e-desligar) |

- **Antes, experimente com as lojas inventadas:** a [demonstração](DEMO.md#com-um-modelo-de-verdade) aceita um modelo real sem `.env` e sem nenhum dado da loja.
- Use uma chave só para isto, com um limite de gasto também no painel do provedor. O limite do Teseu é uma estimativa (DT-04).
- **Em produção a API não inicia com ele ligado.** Falta a validação real (DT-04, DT-51).
- Vão para o provedor escolhido a pergunta, a conversa, as preferências que a pessoa pediu para lembrar e os dados que ela conferiu em um anexo. O resultado das consultas, não.
- O texto que o modelo escreve sozinho [continua sem aparecer](#o-que-o-modelo-escreve-antes-de-aparecer).
- **Com a conta do Bling conectada, a lista de pedidos e o total de vendas já respondem com dados reais.** Cadastro, itens vendidos e os outros módulos seguem `BLING_READS`. A base técnica e a busca por significado seguem `KNOWLEDGE_`.
- Para desligar tudo, tire `ASSISTANT_ENABLED` e reinicie. Na empresa, "Desligar agora" vale na hora.

A montagem fica em `app/assistant/assembly.py`. O endereço de cada provedor é fixo no código: uma variável do ambiente não leva a chave a outro lugar.

## Qual modelo responde

**Sem uma decisão do proprietário, o assistente está desligado.** Em Administração > Assistente, só ele aprova modelos, escolhe a ordem e liga ou desliga. O catálogo fica no código (`app/assistant/catalog.py`): um modelo novo entra por um PR, com as capacidades conferidas na documentação do provedor.

Um modelo só aparece para a equipe quando três coisas valem: está no catálogo e em uso, a empresa o aprovou, e o servidor tem o provedor dele. A escolha é sempre a mesma para a mesma situação (`app/assistant/routing.py`):

| Modo | Quem responde | Se ele falhar |
| --- | --- | --- |
| Automático | O primeiro da ordem do proprietário que consegue o que a pergunta exige | O próximo da lista, se o proprietário deixou e se o primeiro recusou **antes** de gerar |
| Escolhido pela pessoa | Só o escolhido | Uma explicação. Nunca a resposta de outro |

- **Outro modelo nunca é tentado quando a falha pode já ter custado:** depois do primeiro trecho, de um corte, de um prazo vencido ou de uma proposta de consulta. Aí quem decide é a pessoa, em "Tentar de novo".
- O substituto recebe a mesma pergunta que o primeiro receberia, e nada a mais.
- **Cada pergunta guarda a aprovação que valia quando ela começou** (`app/assistant/fence.py`). O banco conta quantas vezes o assistente foi desligado e cada modelo, retirado. Se um número mudou, a pergunta antiga acabou, **mesmo que tudo tenha sido religado antes de o modelo responder**.
- A conferência acontece na reserva do gasto, depois do modelo, antes de cada chamada ao Bling e na transação que aceita a resposta. Vale igual para a conversa guardada, a temporária e `POST /chat`.
- **Limite:** uma chamada que já saiu para o provedor não volta, e o que ela custou continua na conta.
- Desligar interrompe, na mesma transação, tudo o que estiver sendo escrito na empresa, inclusive nas conversas temporárias. Não pede a senha recente: contém um problema. Aprovar ou ligar pede.
- Uma pergunta que se sabe que ninguém vai responder é recusada antes de ser guardada, e o texto volta para a caixa.
- Cada resposta diz qual modelo a escreveu, em `detail`. **No modo automático, também diz quem foi pulado e por quê:** não lê imagens, a conversa não cabe, passaria do limite por pergunta, está instável ou recusou sem responder.
- Um modelo escolhido que não cabe na conversa ou no limite é recusado com uma frase. Ele não é trocado.
- As tentativas de uma pergunta somam no mesmo limite de custo e no mesmo prazo, de 30 segundos.
- A lista da equipe avisa quando um modelo aprovado está sem configuração no servidor, saiu de uso ou está instável.
- As razões estão na [decisão 0006](decisions/0006-roteamento-contexto-e-cache.md).

## Orçamento

**Nenhuma chamada sai sem uma reserva no banco.** O proprietário define cinco limites em Administração > Assistente: por pergunta, por pessoa e por empresa em 24 horas, por empresa em 30 dias, e perguntas por minuto de cada pessoa. Sem os cinco, o assistente não liga.

1. **Reserva**, antes da chamada, pelo pior caso: cada byte do texto como um token, mais uma folga, e a resposta no tamanho máximo. O banco trava a linha da empresa, soma tudo e só então concede. Cinquenta pedidos juntos são somados um por um, com qualquer número de processos.
2. **Acerto**, depois, com os tokens que o provedor informou e o preço do catálogo. Ele passa pela mesma trava, e a reserva seguinte já soma o valor certo.
3. Sem uma contagem, ou se o processo cair, a chamada fica **sem fim conhecido e continua valendo a reserva inteira**. O worker marca as que passaram do prazo. Uma contagem que chega depois ainda entra, uma vez só.

| Situação em `ai_usage` | Quanto conta |
| --- | --- |
| `reserved` e `unknown` | A reserva inteira |
| `settled` | A estimativa |
| `released`, recusada antes de gerar | Zero |

- **O limite por pergunta soma a pergunta inteira:** todas as tentativas e todos os modelos chamados por ela, por mais tempo que passe. Em `ai_usage`, `origin_id` é a pergunta, `attempt_id`, a tentativa, e `id`, a chamada. Uma pergunta nova tem o próprio limite.
- Em uma conversa temporária, quem diz que é a mesma pergunta é a página, pela `chave`. Sem ela, valem só os limites por pessoa e por empresa.
- **Um uso acima da reserva é guardado inteiro**, marcado como `over_reserve`, e ocupa o limite das próximas chamadas. A chamada que passou não volta.
- **Uma contagem impossível não vale como conta:** número negativo, cache maior que a entrada ou zero depois de um texto. A reserva fica no lugar, marcada como `inconsistent`. As duas marcas aparecem no consumo e no painel.
- **O valor é uma estimativa, e nunca a cobrança.** Ela só aparece no painel do provedor. Defina também um limite lá.
- O preço vem da documentação de cada provedor, com data e versão, em `app/assistant/catalog.py`. Sem um preço conferido, o modelo não é usado. Um preço novo é uma versão nova, e as chamadas antigas guardam a delas.
- `ai_usage` não guarda pergunta, resposta nem título. Apagar uma conversa não apaga o que ela gastou. Só o proprietário lê o uso.
- `POST /chat` entra no mesmo orçamento: exige o assistente ligado e o modelo de `OPENAI_MODEL` aprovado, não repete chamadas e limita a saída a 2.000 tokens.
- Depois de três falhas seguidas, um provedor descansa um minuto. Isso vale por processo: é uma economia, e não um limite.
- **Não há cache de respostas.** Uma pergunta geral quase nunca se repete igual, e a resposta depende da memória, da conversa e das permissões da pessoa. O risco de mostrar a resposta de alguém a outra pessoa não compensa.
- O contexto já é seletivo: vão as últimas trocas, até 6.000 caracteres, e o resultado de uma consulta nunca volta. O título é feito sem um modelo.

**Decisão pendente do proprietário:** os valores dos limites. Até lá, nada é chamado.

## Limites

| O quê | Limite |
| --- | --- |
| Pergunta | 1.000 caracteres |
| Conversas por pessoa e empresa | 1.000 |
| Perguntas por conversa | 300 |
| Conversas fixadas | 20 |

Os limites de conversas e de fixadas valem com várias abas e vários processos ao mesmo tempo. Criar e fixar esperam a vez na lista **daquela pessoa naquela empresa** (`_hold_the_list`); ninguém mais espera. A ordem das travas é sempre lista, conversa e lugar de resposta.

## Pendente

- **O prazo de guarda**, que é uma decisão do proprietário. Quando houver um, a tela precisa informá-lo antes de ele valer.
- O que foi apagado continua nos backups feitos antes, até eles vencerem. Ao restaurar um deles, o que já tinha sido apagado [é apagado de novo](BACKUP.md#o-que-alguém-apagou) antes de alguém entrar.
