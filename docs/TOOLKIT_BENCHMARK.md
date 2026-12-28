# Avaliação do toolkit de engenharia

> **Vale para as skills de `290992c`, e não para as atuais,** que mudaram na DX.2. Os números não foram refeitos. As correções da auditoria estão em [Revisão da evidência](#revisão-da-evidência-dx2).

Compara a revisão com o [toolkit](TOOLKIT.md) e uma revisão genérica do Claude, em versões históricas do Teseu com defeitos conhecidos. DX.1.5, [Issue 152](https://github.com/LucasAlves0/bling-ai/issues/152).

## Critérios, definidos antes de executar

Esta seção foi publicada em um commit **anterior** à leitura do conjunto reservado. O que mudou depois está em [Desvios](#desvios-do-plano).

### Os dois braços

| | Genérica | Toolkit |
| --- | --- | --- |
| Instrução | Um pedido curto de revisão, sem skill nem subagente | `teseu-review standard`, com os especialistas que a triagem escolhe |
| Iguais nos dois | Modelo e esforço herdados da mesma sessão, código, diff, intenção da mudança, limites, formato da resposta e aviso de que pode não haver defeito | |
| Contexto | Um subagente novo por execução | O mesmo, mais os especialistas |

### Conjuntos

- **Desenvolvimento** (`development`): defeitos da primeira auditoria, cujos resumos eu já conhecia ao escrever as skills. Servem para testar o harness e ajustar as skills. **Não contam como prova de eficácia.**
- **Reservado** (`holdout`): defeitos cujas descrições e correções só são abertas depois do commit que congela as skills. Inclui controles: a mesma mudança já corrigida, em que o defeito do gabarito não existe mais.
- Depois de abrir o reservado, as skills e os subagentes não mudam. Se mudarem, estes casos deixam de valer como avaliação independente.

### O que conta

Um defeito do gabarito foi encontrado se o achado aponta a **mesma causa raiz** e um efeito compatível. Citar o arquivo certo com outra causa não conta.

| Rótulo | Quando |
| --- | --- |
| `match` | Corresponde a um defeito do gabarito |
| `duplicate` | Repete, na mesma execução, um defeito já relatado |
| `valid` | Não está no gabarito, e a leitura do código confirma o defeito |
| `wrong` | O código contradiz o achado, ou ele não tem consequência |
| `unproven` | Não deu para confirmar nem refutar por leitura |

- **Recall** = defeitos do gabarito encontrados ÷ defeitos do gabarito.
- **Precisão** = (`match` + `valid`) ÷ achados distintos. `unproven` conta contra.
- **Precisão estrita** = `match` ÷ achados distintos. Penaliza defeitos reais que o gabarito não tem, e por isso é só um limite inferior.
- **F1** usa a precisão e o recall.
- **Evidência**: parte dos achados em que toda citação existe no código entregue, conferida por programa.
- Sem denominador, a métrica é nula. As somas são feitas antes da divisão.

O julgamento é feito com os achados embaralhados e sem a execução de origem.

### Quando dizer que o toolkit é melhor

Só se, no conjunto reservado, o **recall for maior** e a **precisão não cair mais de 10 pontos**. Com poucos casos, isso é um indício, e nunca uma prova estatística. Se o recall empatar, o toolkit só se justifica por outra qualidade medida, e o custo é dito ao lado. Se for pior, é isso que se publica.

### Custo

Tokens, chamadas de ferramenta e subagentes vêm das transcrições. O **tempo não é representativo**: outra sessão usa a mesma máquina. Nenhuma chamada paga por API: tudo roda na assinatura, e por isso a amostra é pequena.

### Como se evita que o revisor saiba a resposta

- Recebe uma cópia do código sem histórico, sem testes e sem os documentos de planejamento, dívida e auditoria. O nome da pasta é aleatório.
- Identificadores de achados, dívidas, Issues e PRs são apagados do código, dos comentários e do diff.
- Depois da execução, as transcrições são lidas por um programa que lista tudo o que foi aberto fora da pasta. Uma execução que leu a resposta é descartada, e isso é publicado.

### Contaminação que não dá para evitar

- **Quem escreveu as skills conhece o projeto.** O pedido desta entrega cita as categorias dos defeitos, e as skills têm perguntas sobre elas. O texto não descreve os casos, mas a categoria foi sugerida.
- O mesmo agente escreve as skills, monta o gabarito e julga. O embaralhamento reduz a preferência, e não a elimina. A auditoria do GPT é que é independente.
- O isolamento da pasta é uma instrução verificada depois, e não uma barreira: o subagente genérico tem ferramentas para sair dela.
- Comentários do código corrigido explicam a proteção, o que ajuda qualquer revisor a não errar nos controles.
- Subagentes recebem o `CLAUDE.md` do projeto, o índice da memória do usuário e o **pedido desta entrega**, que lista as categorias dos defeitos. É igual nos dois braços, e favorece os dois.

## Desvios do plano

- **Os subagentes registrados não puderam ser chamados.** O Claude Code só os registra em uma sessão aberta depois que `.claude/agents` existe. Na avaliação, cada especialista é um agente genérico que lê o texto exato do subagente e da metodologia. Isso mede o **conteúdo** do toolkit; a restrição de ferramentas e o carregamento pelo campo `skills` não são exercitados.
- **Cinco casos com defeito e dois controles.** H1, H2 e H3 têm correção publicada. H4 e H5 vêm da segunda auditoria e ainda não tinham correção quando o gabarito foi escrito; a estabilização os confirmou depois.
- **SSE, agrupamento de alertas, orçamento e limites simultâneos ficaram no desenvolvimento.** K3 e K4 foram montados e não executados, para conter o consumo.
- **Uma repetição por caso e braço.** Não há medida de variação.
- **Três execuções do toolkit pararam no limite de uso** (H4, H5 e H7) e foram retomadas três dias depois, do ponto em que estavam. O tempo delas não é informado.
- A primeira auditoria de leituras acusou um caminho fora da pasta. Era `for f in F:` em um script do revisor, e não um arquivo.

## Resultado

Conjunto reservado, 14 execuções, skills em `290992c`. Achado por achado em [results.json](../tools/teseu/bench/results.json).

| | Genérica | Toolkit |
| --- | --- | --- |
| Defeitos do gabarito encontrados | 4 de 10 | **5 de 10** |
| Recall | 40% | 50% |
| Falsos negativos | 6 | 5 |
| Falsos positivos (`wrong`) | 0 | 0 |
| Não confirmáveis (`unproven`) | 0 | 0 |
| Achados | 22 | 27 |
| Fora do gabarito, confirmados (`valid`) | 18 | 22 |
| Precisão, segundo os rótulos do autor | 100% | 100% |
| Precisão estrita | 18% | 19% |
| F1 | 0,57 | 0,67 |
| Repetidos na mesma execução | 0 | 0 |
| Achados com todas as citações corretas | 22 de 22 | 27 de 27 |
| Contextos usados | 7 | 18 |
| Tokens de saída | 124 mil | 346 mil |
| Tokens gravados no cache | 1,04 milhão | 3,62 milhões |
| Tokens lidos do cache | 6,0 milhões | 14,2 milhões |

Nenhuma execução foi descartada. **Precisão, recall e F1 são calculados com os rótulos de quem fez o toolkit**; ninguém os conferiu de forma independente.

> **Correção.** Este parágrafo dizia que nenhuma execução leu algo fora da própria pasta. A auditoria usada só via caminhos absolutos. Refeita, ela não prova o isolamento de nenhuma das 14, e mostra que duas gravaram um script auxiliar fora da pasta.

| Defeito | Categoria | Genérica | Toolkit |
| --- | --- | --- | --- |
| H1-A | Revogação de autorização | Não | Não |
| H2-A | Vazamento entre contas | Não | Não |
| H2-B | Condição de corrida | Sim | Sim |
| H2-C | Integridade de indicadores | Não | Não |
| H3-A | Vazamento entre unidades | Não | Não |
| H3-B | Integridade de indicadores | Sim | Sim |
| H4-A | Integridade de indicadores | Sim | Sim |
| H4-B | Saúde de filas | Não | **Sim** |
| H5-A | Expiração de conversa temporária | Não | Não |
| H5-B | Fundamentação comercial | Sim | Sim |

Nos controles, nenhum dos dois acusou o defeito já corrigido. Os achados neles são outros defeitos, que existem no código.

## O que isso permite dizer

**O critério definido antes foi cumprido por um único defeito.** O recall foi maior e a precisão não caiu. É um indício fraco, que uma segunda rodada poderia inverter, e **não prova que o toolkit acha mais defeitos**.

- **Os dois falharam no que mais importa.** Nenhum encontrou a revogação, a mistura de contas, o vazamento entre unidades nem a expiração. O especialista de segurança atuou em H1, H2, H3 e H5 e não mudou isso. **Uma revisão favorável não é prova de isolamento.**
- **O custo foi de 2,4 a 3,5 vezes maior**, conforme o tipo de token, para sete temas a mais: dois médios e cinco baixos. A genérica achou dois que o toolkit não achou, os dois baixos.
- **A precisão não separou os braços, e 100% merece desconfiança.** Quem julgou é o mesmo modelo que revisou. Os achados sobre leitura de mensagens foram executados e reproduzidos; os outros foram confirmados só por leitura.
- **Não foi medido** o que o toolkit tem de diferente fora dos achados: SHAs conferidos, citações validadas, parecer que não pode contrariar o achado, gate e ausência de escrita. Isso é provado por testes, e não por esta avaliação.

### Recomendação

| Situação | Sugestão |
| --- | --- |
| Mudança comum | `quick`, ou a revisão genérica: o ganho medido não paga três contextos |
| Segurança, dados, assistente, migração | `standard` ou `deep`, **sem dispensar** os testes de isolamento e a auditoria independente |
| Antes do aceite | `/teseu-release-gate`: o valor dele está nos fatos conferidos, e não nesta medição |

As skills **não foram ajustadas** com estes resultados. Quem as mudar precisa de casos novos para avaliar de novo.

## Revisão da evidência (DX.2)

Issues [169](https://github.com/LucasAlves0/bling-ai/issues/169), [170](https://github.com/LucasAlves0/bling-ai/issues/170) e [171](https://github.com/LucasAlves0/bling-ai/issues/171). Nenhuma revisão foi repetida, e nenhum número mudou.

### O que está guardado

Em [evidence/](../tools/teseu/bench/evidence/index.json), conferido por teste:

| | Situação |
| --- | --- |
| As 14 respostas, com os 49 achados | **Originais**, byte a byte |
| Os rótulos do julgamento cego | **Originais**, byte a byte |
| O número de cada cartão cego | Refeito com a semente publicada, e igual |
| O material entregue a cada revisor | As pastas foram refeitas do Git com o harness da época. **As 14 são idênticas**, arquivo por arquivo, inclusive o kit das 7 do toolkit |
| A justificativa de cada rótulo | **Escrita em 28/12**, a partir das notas do julgamento. Na época, só o rótulo e o tema foram gravados |
| Como cada achado foi conferido | 14 executados; 35 só lidos |
| Transcrições | Não publicadas, por trazerem caminhos e contexto pessoais. Ficam os hashes |
| Versão do Claude Code e configuração de cada execução | **Não existem.** Não foram registradas |

### O que se pode afirmar

| Medida | De onde vem |
| --- | --- |
| Tokens, contextos, número de achados, citações corretas | Medida por programa |
| Recall, precisão, F1, falsos positivos, repetidos | **Calculada com os rótulos do autor** |
| Qualquer uma, conferida por outra pessoa ou modelo | **Nenhuma** |

"0 falsos positivos" quer dizer que quem escreveu as skills não reconheceu nenhum. A diferença entre 4 e 5 depende de um rótulo só, o do cartão J001.

### Isolamento

- **Duas execuções gravaram um script fora da pasta:** H2 e H5, do toolkit, para montar a própria resposta.
- **As outras 12 não têm prova.** Todas usaram o terminal, e o texto de um comando não diz tudo o que ele abre.
- As 31 transcrições, com as de desenvolvimento, foram procuradas por nomes do gabarito, dos rótulos e das outras execuções, no que foi pedido e no que foi devolvido. **Nada apareceu.** É um indício de que ninguém leu a resposta, e não uma prova de isolamento.

### Para uma próxima avaliação

| Antes | Agora |
| --- | --- |
| O caminho era comparado pelo começo do texto | Ele é resolvido: `..`, irmãos de nome parecido, atalhos, junções e formas do Windows |
| A auditoria só acusava | Responde `contained`, `violated` ou `unproven`. Comando, ferramenta desconhecida ou transcrição que falta é `unproven` |
| Um padrão com `..` depois de um curinga podia passar por contido | Só é contido o que se demonstra. O resto é "não sei" (DX.3) |
| O isolamento era uma instrução | `guard.py` recusa antes: só leitura dentro da pasta e a gravação de `result.json`, sem terminal nem rede |
| O kit vinha do disco | Vem do commit. Um toolkit que difere do commit não monta a pasta |
| Nada era conferido depois | Um registro com hashes confere material, harness, skills, subagentes e configuração antes e depois |
| Os dois braços eram pastas vizinhas | Cada execução tem uma pasta-mãe só dela, e o registro fica longe |

```powershell
python -m tools.teseu.bench prepare H1 toolkit C:\temp\a\r1 --commit SHA --record C:\temp\registros\r1.json --model MODELO --claude-code VERSAO
python -m tools.teseu.bench check before C:\temp\registros\r1.json --commit SHA
python -m tools.teseu.bench check after C:\temp\registros\r1.json --commit SHA
python -m tools.teseu.bench audit C:\temp\registros\r1.json TRANSCRICOES
python -m tools.teseu.bench evidence
```

O registro traz em `settings` a configuração que liga a barreira. Ela é para uma sessão só, com `--settings`, e **nada a liga sozinha**.

**O verificador não é uma sandbox.** Ele classifica o que foi pedido, e não impede nem vê o que o sistema abriu:

| Resposta | Quando |
| --- | --- |
| `inside` | O caminho se resolve dentro da pasta, ou o padrão parte de dentro dela e não tem como subir |
| `unknown` | `..` depois de um curinga, algo que pode valer por `..`, variável, grupo como `@(a)`, barra invertida fora do Windows, atalho para fora no caminho da busca |
| `outside` | O caminho, ou o ponto de partida do padrão, está fora. Basta uma alternativa de `{a,b}` |

A regra nova não mudou a conferência das 14 execuções: duas `violated` e 12 `unproven`.

**Limites.** Um atalho criado depois da conferência passa. A barreira foi testada como programa, e **não em uma sessão do Claude Code**. Ela vale para as ferramentas dele: não é um contêiner, e não separa o que o próprio Claude Code põe no contexto, como o `CLAUDE.md` e a memória. Os casos H1 a H7 já foram abertos e não servem para uma avaliação nova.

## Defeitos fora do gabarito que continuam no produto

Conferidos no topo da segunda estabilização, `cb21210`. Os de leitura de mensagens foram executados; os outros, só lidos. **Nada foi corrigido aqui**, e cabe a Lucas decidir se viram Issues.

| Onde | O que acontece | Severidade relatada |
| --- | --- | --- |
| `app/bling_mcp.py`, `_perform` | Em uma repetição, a fila local cheia é gravada como pausa pedida pelo Bling e para todas as consultas da empresa | Média |
| `settle_pos_order` (0029, 0037) | As cinco tentativas rápidas da tarefa contam como falhas da venda: cerca de 30 s sem resposta adiam a releitura em 80 min, ou a abandonam com dois avisos | Alta |
| `open_pos_claim` (0029) | Depois de 10 falhas, um aviso novo não recomeça a contagem, ao contrário do que diz `POS_EVENTS.md` | Média |
| `settle_pos_order` (0037) | Uma leitura sem mudança cancela a releitura de 6 h da venda encerrada | Média |
| `claim_pos_order` (0037) | A ordem das travas ainda se inverte quando a venda não tem linha | Baixa |
| `Projection.check_due` | Um aviso antigo descartado encerra a rodada inteira | Baixa |
| `app/insights/health.py`, `judge_offers` | Procura as falhas de estoque e de conexão onde elas nunca aparecem, e mostra zero | Alta |
| `app/insights/health.py`, `judge_files` | Arquivos recusados por falha da própria análise não contam | Baixa |
| `app/insights/overview.py` | Uma venda com aviso ainda não lido entra na soma como confirmada | Média |
| `app/insights/overview.py` | Se todas as vendas foram lidas com as regras antigas, não há aviso de que as regras mudaram | Média |
| `app/offers/results.py` | "Oportunidades" conta avisos, e não vendas | Média |
| `app/assistant/heard.py`, `after_correction` | "Quer dizer" e "digo" descartam a situação ou o período ditos antes | Alta |
| `app/assistant/heard.py`, `read_when` | "E na sexta?", "e em nov?" e "últimos sete dias" são lidos como mensagem sem tempo | Média |
| `app/assistant/heard.py`, `read_when` | "Começo deste mês", "desde o ano de 2025" e "sábados de dezembro" viram o período inteiro | Média |
| `app/assistant/heard.py` | "Que não foram cancelados" é lido como canceladas; "somente" conta como pedido de soma; o dia zero vira o mês inteiro; o limite 1 é aceito sem ter sido dito | Baixa |
