# Prontidão para homologar

O que já tem prova, o que só vale com simulação, o que está bloqueado e o que depende de uma pessoa. Cada linha aponta o teste que a sustenta, na `main` com as quatro entregas da megaentrega de dezembro de 2026 juntas (PRs 219 a 222).

**Nada aqui é aceite.** Não houve Bling real, modelo real, dado da empresa nem servidor contratado. As caixas do [ROADMAP](ROADMAP.md) são do proprietário.

## Como ler

| Palavra | O que quer dizer |
| --- | --- |
| **Provado** | Um teste passa pelo código, pelo PostgreSQL e pelas permissões de verdade, e nada importante foi simulado |
| **Simulado** | O nosso lado é de verdade, e o de fora (Bling, modelo, analisador, Google) é inventado |
| **Bloqueado** | Fica desligado até existir algo que ainda falta |
| **Pessoa** | Só uma pessoa decide ou confere |

Todo o código desta página está **implementado e integrado** à `main`. Integrado não é aceito, e **nenhuma linha está homologada com dados reais**.

## Entregas 6 a 16

| Entrega | Critério de aceite | Situação | Prova | O que falta |
| --- | --- | --- | --- | --- |
| 6 | O proprietário conecta uma vez, acompanha e revoga | Simulado | `test_bling_journey.py`, `test_connection_doubts.py`, `test_bling_health.py` | Conta real e a [decisão 0001](decisions/0001-conectores-do-bling.md) |
| 7 | O gestor reproduz os números no Bling | **Bloqueado** | `test_analysis_proof.py`, `test_rules_storage.py`: a conta é exata sobre dados inventados | Conferir com o ERP real. Contratos de produto e estoque (DT-49) e loja (DT-45) |
| 7 | O vendedor consulta uma peça na unidade dele | Simulado | `test_store_journey.py`, `test_deposits.py` | A mesma DT-49 |
| 8 | Avisos repetidos, atrasados e cancelamentos preservam os totais | Simulado | `test_pos_guarantees.py`, `test_pos_projection.py`, `test_operations_updates.py` | A [8.5](REAL_VALIDATION.md#85--vendas) na loja |
| 9 | A sugestão chega uma vez, à pessoa certa, sem modelo | Simulado | `test_offer_proof.py`, `test_offer_timeline.py`, `test_offer_load.py` | A [9.6](REAL_VALIDATION.md#96--avisos) na loja, e os pares da equipe |
| 10 | O vendedor retoma a conversa sem repetir filtros | Simulado | `test_conversations.py`, `test_answers_about_the_store.py`, `test_memory.py` | Modelo real. Prazo das conversas |
| 11 | O administrador compara provedores com custo e qualidade | **Bloqueado** | `test_ai_budget.py`, `test_question_cost.py` e a [avaliação](EVALUATION.md) com regras | Orçamento aprovado e uma medida com provedor real (DT-04, DT-51) |
| 12 | O vendedor envia uma foto ou PDF, confere e apaga | **Bloqueado** | `test_attachments.py`, `test_attachment_lifecycle.py`, `test_attachment_data.py` | Análise e isolamento na máquina da hospedagem (DT-52), leitor de imagens (DT-53) |
| 13 | Uma pergunta sobre uma peça traz prova, pede o que falta ou diz que não sabe | Simulado, e desligado | `test_knowledge_intake.py`, `test_knowledge_journey.py`, `test_contributions.py`, `test_knowledge_quality.py` | Registros verificados por uma pessoa, uma chave de publicação e um modelo real ([como ligar](KNOWLEDGE_BASE.md#ligar)) |
| 14 | O proprietário vê falhas e gastos, e interrompe | Simulado | `test_overview.py`, `test_alerts.py`, `test_controls.py`, `test_off_means_off.py` | Metas, devoluções e limites de gasto |
| 15 | A gerência revisa pares e mede o resultado | Simulado, e desligado | `test_recommendations.py`, `test_learning.py`, `learning.test.mjs` | Uma fonte real das vendas passadas (DT-57, DT-49) e as [decisões que faltam](LEARNING.md#decisões-que-faltam). Nenhum experimento está ligado |
| 16.1 | Ambientes separados e empacotados | Simulado, em contêineres neste computador e na CI | `test_homologation.py` e o [ensaio](HOMOLOGATION.md#o-ensaio) | [Hospedagem](HOSTING.md), HTTPS e orçamento |
| 16.2 | Isolamento, retenção e credenciais | Provado, menos os prazos e o limite entre unidades (DT-32) | A tabela abaixo | Os prazos que ninguém decidiu |
| 16.3 | Jornada, carga e falhas | Simulado | `test_whole_teseu.py`, `test_readiness.py`, `test_sustained_load.py` | Repetir na hospedagem |
| 16.4 | Publicar, restaurar e voltar | Simulado | O ensaio, `test_backup.py`, `test_offsite.py` | Um ensaio no servidor escolhido. Lugar externo da cópia, chaves e perda aceitável |


## Para começar a homologação local (13.5)

O código da Frente A está integrado, testado com dados inventados e desligado por padrão. A homologação local pode começar com a [demonstração](DEMO.md). O que só o proprietário faz ou decide, e o que cada item destrava:

| Item | Sem ele | Quem e como |
| --- | --- | --- |
| Conectar a conta do Bling neste computador, em pessoa | Tudo do Bling continua simulado | Proprietário. Antes de guardar um dado real valem a DT-27 e a DT-41. Depois, a [conferência](BLING_MODULES.md#para-ligar-a-conferência-em-uma-conta-real) e o lote de até 30 produtos |
| Credencial de um modelo | O assistente responde com regras, e não com um modelo | Proprietário. Primeiro a [comparação](EVALUATION.md#a-comparação-autorizada), depois a [demonstração](DEMO.md#com-um-modelo-de-verdade) e, por fim, [este computador](ASSISTANT.md#ligar-neste-computador). Texto livre continua bloqueado (DT-55) |
| Quem opera o buscador | A pesquisa na internet não responde | Proprietário. O SearXNG local basta para experimentar, já [ligado à demonstração](DEMO.md#com-a-internet) |
| Autorizar os anexos em uma máquina Linux | Fotos e PDFs continuam desligados | Proprietário (DT-52). Para a homologação, [o Docker deste computador serve](ATTACHMENTS.md#neste-computador-com-o-wsl2). Depois da autorização, falta um PR para o worker usar o leitor e o analisador |
| Registros verificados por uma pessoa, e a chave de publicação | A base técnica responde que não sabe | Proprietário e revisores que ele autorizar, na base privada |

Nenhum deles impede de percorrer as telas, os perfis e os fluxos com dados fictícios.

## O que foi tentado de propósito

| Situação | O que se espera | Prova |
| --- | --- | --- |
| A pessoa é desligada com a resposta começada, um arquivo em análise e uma venda na fila | Nenhum dado chega, toda rota responde `401`, a venda entra e a sugestão não nasce | `test_readiness.py` |
| O banco derruba todas as conexões nesse mesmo instante | Ninguém precisa entrar de novo, nada se perde nem se repete | `test_readiness.py` |
| A queda pega a resposta no meio de uma conferência de acesso | A resposta falha inteira, sem entregar dados, com o gasto acertado. A pessoa pergunta de novo | `test_readiness.py` |
| A pessoa troca de empresa no meio da resposta | Os dados da primeira não chegam | `test_whole_teseu.py` |
| Duas lojas com os mesmos códigos e números | Cada uma só vê o que é dela | `test_whole_teseu.py` |
| Uma consulta direta ao banco pedindo outra empresa, ou o que é de outro papel | O banco recusa | `test_isolation.py`, `test_permissions.py` |
| Uma consulta direta pedindo outra unidade da mesma empresa | O banco recusa nas tabelas que têm regra própria. Nas demais, **o limite é do código** (DT-32) | `test_links.py`, `test_scope.py` |
| Aviso repetido, fora de ordem, ou o worker cai no meio | Um resultado só | `test_pos_guarantees.py`, `test_processes.py` |
| Provedor fora do ar, orçamento no limite | O próximo da lista, ou a recusa. Nunca acima do limite | `test_whole_teseu.py`, `test_ai_budget.py` |
| Um controle é desligado | O que já estava em andamento também para | `test_off_means_off.py`, `test_controls.py` |
| Uma chave de modelo ou um buscador, sem ligar o assistente | Nada liga, e nada sai | `test_assistant_assembly.py`, `test_default_installation.py` |
| Instalação sem nenhuma configuração | Assistente, Bling, produtos, anexos, vendas, sugestões, avisos e recomendações aprendidas desligados | `test_default_installation.py` |
| Produção com vendas ao vivo, sugestões, recomendações aprendidas ou o assistente ligados | A API não inicia | `test_default_installation.py` |
| Um par aprendido é superado, recusado ou perde a confirmação antes de publicar | A publicação é recusada, na aplicação e no banco | `test_recommendations.py` |
| O servidor é destruído e volta de um backup cifrado | O conteúdo confere, o que foi apagado não volta e uma cópia alterada é recusada | [Ensaio](HOMOLOGATION.md#o-ensaio) |
| Uma versão que não inicia | É percebida, e a anterior volta a atender | [Ensaio](HOMOLOGATION.md#o-ensaio) |

Nos dois casos de `test_readiness.py`, os logs não têm a pergunta, o texto do arquivo, os códigos das sessões, a senha nem o segredo dos avisos. A pasta temporária termina vazia.

**Um gasto que ninguém consegue acertar vale a reserva inteira.** É o que acontece quando a pessoa é desligada no meio da resposta: o painel mostra o máximo possível, e não zero ([motivo](ASSISTANT.md#orçamento)).

## Leitura de arquivos em um contêiner (DT-52)

O [processo isolado](ATTACHMENTS.md#o-que-o-processo-isolado-não-pode-fazer) roda com o usuário do worker. A recomendação para a hospedagem é um contêiner só para ele, e `tests/integration/test_reader_container.py` mostra que isso funciona com o leitor atual, sem mudar o que ele devolve, inclusive os pontos da imagem e a cópia limpa do PDF.

| Tentativa de um programa no lugar do leitor | Resultado |
| --- | --- |
| Descobrir quem é | Usuário sem privilégios, sem nenhuma capacidade |
| Gravar | Só em `/dev/shm`, que some com o contêiner |
| Achar uma senha | Só há as variáveis da imagem do Python |
| Sair para a rede | Só existe a interface local |
| Criar processos sem parar | Para antes de oito |
| Usar 3 GB, com limite de 1 GB | Encerrado |
| Nunca terminar | Encerrado no prazo, sem deixar contêiner |

Esse leitor já existe [como um serviço](ATTACHMENTS.md#o-leitor-em-um-contêiner-só-dele), que não precisa de ninguém com o controle do Docker. `tests/integration/test_reader_service.py` tira uma parede de cada vez e mostra que ele não inicia sem nenhuma delas.

O analisador de ameaças é o ClamAV, gratuito e na própria máquina, e [o caminho inteiro foi medido](ATTACHMENTS.md#o-caminho-inteiro-medido) com ele.

**Nada disso está ligado à aplicação nem fecha a DT-52.** Os arquivos usados são inventados e inofensivos. Faltam:

1. Escolher a hospedagem, com o worker, o leitor e o ClamAV em Linux x86-64: cerca de 6,5 GB de limite de memória para os três contêineres da análise.
2. Repetir estes testes nela, e só então pedir a uma pessoa de segurança uma avaliação com amostras próprias para isso.

Até lá, os anexos continuam desligados.

## Privacidade e tempo de guarda

| O quê | Por quanto tempo | Quem lê |
| --- | --- | --- |
| Avisos do caixa e tarefas terminadas | 30 dias | Ninguém pela tela, só a contagem |
| Tarefa que falhou de vez | **Sem prazo decidido**: fica até alguém a repetir | Ninguém pela tela, só a contagem |
| Vendas acompanhadas, sem dados do cliente | 90 dias sem mudança | Proprietário e administrador, todas; gerente, as das unidades dele; vendedor, só as próprias |
| Sugestões e resultados | Junto com a venda | A pessoa. **A gerência vê cada sugestão com o nome e a resposta**, e o gerente, só nas unidades dele |
| Alertas | 30 dias | Quem a regra indicou |
| Arquivo não usado | 24 horas | Só quem enviou |
| Arquivo usado e conversa | **Sem prazo decidido** | Só quem escreveu |
| Memória | **Sem prazo decidido** | Só a própria pessoa |
| Uso da IA, sem perguntas nem respostas | **Sem prazo decidido** | O proprietário |
| Trilha administrativa e de acesso | **Sem prazo decidido** (DT-33) | O proprietário e o administrador; a de acesso não tem tela |
| Análises das vendas passadas, só contagens | 90 dias; as que têm alguma decisão ficam | Quem tem a curadoria |

Antes de guardar o primeiro dado real:

- [ ] Decidir os prazos em negrito. `CHAT_RETENTION_DAYS` e `CHAT_FILE_RETENTION_DAYS` já existem; os outros não.
- [ ] Decidir o que fazer com conversas e arquivos de quem saiu da empresa.
- [ ] Avisar a equipe do que é guardado, por quanto tempo e quem vê ([decisão 0003](decisions/0003-leitura-de-conversas.md)).
- [ ] Decidir o que pode sair para um provedor de IA, e em que país ele guarda.
- [ ] Ter o backup cifrado, em outro lugar, e a volta testada (DT-27). A cifra e o ensaio existem; o lugar externo e o agendamento, não.
- [ ] Ter duas pessoas proprietárias e o procedimento de quem perde todas as provas (DT-41).
- [ ] Conferir as obrigações legais com quem responde por elas. Este documento não é um parecer.

## Carga

Medida de 29/12/2026, no Windows 11, com a API, o worker, o banco e o gerador na mesma máquina, Bling e modelo simulados. Tempos em segundos. **Serve para comparar versões, e não é uma garantia.**

**50 pessoas em um ritmo leve**, por 30 segundos: uma pergunta por segundo, uma venda a cada dois e as sugestões abertas. Duas vezes:

| | Metade das vezes | 95% das vezes | Pior caso |
| --- | --- | --- | --- |
| Pergunta ao assistente | 0,5 · 0,6 | 1,1 · 2,7 | 1,6 · 3,1 |
| Abrir as sugestões | 0,1 · 0,1 | 0,2 · 0,7 | 0,7 · 1,2 |
| Da mudança na venda à decisão | 1,9 · 1,9 | — | 3,2 · 3,2 |

Nas duas: 330 pedidos e nenhum erro, 0,95 resposta por segundo, fila de no máximo uma tarefa, até 20 conexões com o banco e pouco mais de meio núcleo.

**50 pessoas no mesmo instante**, uma vez: nenhum erro, e a pergunta levou 6,8 na metade das vezes, 9,0 em 95% e 10,1 no pior caso. É mais do que as medidas de [25/12](TESTING.md#muitas-pessoas-ao-mesmo-tempo), de 4,3 a 6,5. Havia outros contêineres ligados na máquina, e uma medida só não separa isso de uma mudança no código. A espera é a DT-54, que continua aberta. **Nenhum limite nem tamanho de pool foi mudado.**

**Retomada depois de o banco derrubar todas as conexões**, três vezes: a primeira resposta em 0,1 a 0,2, e a venda, o arquivo e a pergunta em dia em 1,9 a 3,6. O banco não chegou a parar.

**O erro 10048 é do Windows, e não do Teseu.** Com a suíte inteira em vários processos, ele às vezes fica sem portas para novas conexões, e um grupo de testes falha. O mesmo grupo passa sozinho, e a CI, no Linux, não o tem. Uma falha com outro número não é esse caso.

## O que decide a abertura

| Porta | Situação |
| --- | --- |
| Isolamento entre empresas e entre pessoas | Provado, com dados fictícios |
| Isolamento entre unidades | O banco recusa só nas tabelas com regra própria. Nas demais, o limite é do código (DT-32) |
| Perda de acesso no meio de uma operação | Provado no acesso e no banco. O modelo, o analisador e o Bling eram simulados |
| Recursos desligados por padrão | Provado |
| Respostas do assistente | Com regras no lugar do modelo: 64 de 64, 20 de 20 e, nos casos reservados, 10 de 16. Nenhum bloqueio. **Nenhum modelo real foi medido** |
| Números iguais aos do Bling | **Sem prova** |
| Frente de Caixa sem lentidão, aviso a tempo | **Sem prova** |
| Leitor de tela real e computador de um vendedor (DT-42, DT-43) | **Sem prova.** Em 29/12/2026, as 22 áreas e abas do proprietário foram percorridas na demonstração, com 375 e 1280 px: nenhuma página transborda, todo controle visível tem nome e cada tela tem um título. Isso não substitui uma pessoa |
| Analisador de ameaças | **Sem prova** |
| Restauração e volta de versão no servidor de verdade | **Sem prova.** Ensaiadas em contêineres, neste computador e na CI |
| Recomendações aprendidas com vendas reais | **Sem prova.** Não há de onde ler as vendas (DT-57) |
| HTTPS, proxy, limite por origem (DT-40, DT-56) | **Sem prova** |

## Conferido com tudo junto

Em 29/12/2026, no Windows 11, com as quatro entregas no mesmo código e dados inventados:

| O quê | Resultado |
| --- | --- |
| [Avaliação](EVALUATION.md), sem mudar o gabarito | `base` 64 de 64, `analises` 20 de 20, `reservado` 10 de 16. Nenhum bloqueio |
| `test_readiness.py`, `test_whole_teseu.py`, `test_reader_container.py` e `test_migrations.py` | Passaram |
| `test_default_installation.py`, agora com as recomendações aprendidas | Passou |
| [Ensaio de homologação](HOMOLOGATION.md#o-ensaio), com a `0063` | Passou, neste computador e na CI |
| [Carga](#carga) de 50 pessoas em ritmo leve, uma vez | 330 pedidos e nenhum erro. Pergunta: 0,3 na metade das vezes, 0,8 em 95% e 1,2 no pior caso |

Os quatro jobs da CI e as suítes completas da versão final estão registrados na [Issue 214](https://github.com/LucasAlves0/bling-ai/issues/214).

## Risco que resta

- **O maior é o que nunca foi medido:** o Bling real. Contratos de produto, filtro de loja, ritmo de consultas e atraso dos avisos podem mudar o desenho, e não só os números.
- **A migração `0063` só volta antes do primeiro uso.** Depois que alguém pede uma análise, desfazer é restaurar um [backup](BACKUP.md).
- **Os anexos não podem ser ligados** por uma configuração esquecida: não existe uma. É preciso mudar o código, e isso passa por um PR.
- **A biblioteca de imagens tem um aviso de segurança sem correção publicada** (GHSA-rr9w-vmjp-9cg9, no Pillow, em `ImageMath`). O Teseu não usa essa parte. É a única exceção de `tools/audit.py`: quando a correção sair, a CI falha até o pacote ser atualizado.
- Quem opera o servidor lê o banco. Nenhuma regra deste projeto muda isso.
