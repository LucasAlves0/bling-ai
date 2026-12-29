# Contratos e proteções de implementação

Referência extraída do AGENTS anterior (24/12/2026). Estas regras continuam obrigatórias para qualquer agente que implemente ou revise o módulo correspondente. Leia em conjunto com o código e a documentação especializada. Evidências históricas não substituem nova validação.

## 3. Decisões de arquitetura

- Python e FastAPI são a base do backend, em um monólito modular. Não introduza microsserviços.
- O modelo propõe; a aplicação decide. O modelo nunca escolhe sozinho quais operações são permitidas.
- A integração principal escolhida é o **servidor MCP oficial do Bling**. Nossa aplicação será cliente desse servidor.
- Usaremos o SDK oficial do protocolo MCP para Python, pacote `mcp`. Ele é diferente de um SDK específico para a API REST do Bling.
- A autorização e a listagem de ferramentas pelo MCP foram validadas com o Bling real. A listagem de pedidos por período, o detalhe e as situações também. Se surgir uma limitação concreta de filtros, operações, paginação ou comportamento, avalie complementar com REST.
- Não implemente um servidor MCP próprio apenas para acessar o servidor que o Bling já oferece.
- Não é necessário programar uma operação para cada frase possível do usuário. A IA utilizará ferramentas reutilizáveis com parâmetros, e a aplicação controlará as operações permitidas.
- As funções utilizadas pela IA não precisam, todas, virar endpoints HTTP públicos.
- Regras de negócio, validação, permissões e cálculos determinísticos continuam sendo responsabilidade da aplicação.
- MCP não substitui a integração com o modelo de linguagem e não garante, sozinho, que o modelo escolha a operação ou os filtros corretos.
- O servidor oficial oferece operações de escrita também. Disponibilize ao agente somente as operações de consulta necessárias ao MVP.
- O banco é PostgreSQL, também usado pela fila de tarefas; não introduza Redis ou RabbitMQ sem um volume que justifique. A hospedagem pretendida é Azure, e o deploy ainda precisa ser implementado e validado.
- Não introduza fine-tuning, banco vetorial, RAG ou um framework de agentes sem um requisito que justifique sua adoção.

### Como a autenticação funciona

- `POST /auth/bling/connect` inicia a conexão em segundo plano; `GET /auth/bling/status` informa `idle`, `running`, `succeeded` ou `failed`; `GET /auth/bling/tools` mostra os contratos das ferramentas lidos na última conexão.
- `GET /auth/bling/callback` só entrega o retorno, ou a recusa, à tentativa cujo `state` confere. O SDK valida `state` e `iss` em seguida; não desligue essas validações.
- **Uma conexão por empresa** (6.1, só com dados fictícios). Chegue a ela só por `CompanyUse`: nunca aceite o identificador da empresa do navegador, nem use a conexão de outra como reserva. Funcionamento em [BLING.md](BLING.md).
- Há uma tentativa por vez em cada empresa, presa à sessão que a iniciou. Só essa sessão recebe o endereço de autorização, que precisa ser HTTPS e do Bling.
- **O provedor OAuth do SDK só existe durante uma tentativa.** As consultas usam o acesso guardado e a renovação própria, em `_Bearer`: com o provedor, uma recusa começaria um login.
- **Toda autorização tem uma geração.** Um resultado que começou em uma e terminou em outra é descartado, inclusive um total parcial.
- **O acesso fica cifrado no banco** (6.2), com `BLING_TOKEN_KEYS`, que nunca é a chave do segundo fator nem vai para o banco, os logs ou o Git. Todo segredo passa por `ConnectionKeys`, com o dono e o tipo. Sem a chave, recuse; nunca guarde legível.
- **A API só grava nas tabelas `bling_*` pelas funções da migração.** Não conceda `INSERT` ou `UPDATE` para simplificar: elas conferem perfil, sessão, tentativa e geração com as linhas travadas, nesta ordem.
- **Uma renovação é um arrendamento com prazo, e ninguém herda um que ficou no meio.** Só `RenewalUnsent`, quando a conexão nem abriu, devolve a vez. Qualquer outra dúvida termina o acesso: o código pode ter sido gasto. Nunca segure uma transação enquanto o Bling responde.
- **Desconectar vale aqui na hora.** A revogação no Bling é outra informação: sem confirmação, é `pending`. Durante uma renovação, só o código novo confirma, nunca o antigo.
- **Depois de esperar, confira de novo.** Pausa, permissão da sessão e geração são perguntadas outra vez antes de a requisição sair (`BlingReading._perform`). Uma rota que fala com o Bling usa `CompanyUse.run`, que confere também antes de responder.
- **Um evento guarda a geração em que foi aceito** e a leva até `resolve_destination`. Nunca leia a geração atual para um evento antigo.
- Uma falha nova entra em `FailureCode`, em `_FAILURES` de uma migração e na mensagem de `bling_failures.py`, juntas.
- Uma tabela com acesso ao Bling entra em `TRANSIENT`, e a quarentena fecha as conexões restauradas.
- **A conta do Bling é "não provada"** até o próprio conector informá-la. Não a deduza de nome, e-mail, loja ou pedidos.
- **Vínculos são confirmados por uma pessoa** (6.3), nunca deduzidos de nome ou e-mail, e valem só na geração em que foram confirmados. Na dúvida, `resolve_destination` recusa. Regras em [LINKS.md](LINKS.md).
- **Só leituras se repetem** (6.4), dentro do prazo da consulta e com `Patience`. Nunca crie um laço de tentativas próprio. Regras em [INTEGRATIONS.md](INTEGRATIONS.md).
- **Toda conversa com uma ferramenta passa por `BlingReading._perform`:** é ele que espera a vez, confere o contrato antes de executar e anota o resultado.
- Uma ferramenta nova, ou um parâmetro novo, entra também em `USES` e `CAPABILITIES`. Os valores enviados também são conferidos, e não só o exemplo. Um contrato em dúvida para a consulta; não afrouxe a conferência.
- **A última resposta não é a última tentativa.** Uma falha nunca atualiza `answered_at`.
- `GET /integracoes` não fala com o Bling. Só um clique em **Verificar agora** fala.
- **Não simule um filtro por unidade.** `SEPARATES_UNITS` só recebe um conector com filtro de loja provado. Buscar tudo e esconder uma parte revela o resto.
- Peça só `bling:read` e recuse o que vier a mais. `BLING_SCOPE=read_write` é uma decisão do proprietário.
- Status e logs usam mensagens fixas por etapa. Não registre textos de exceções, corpos de resposta ou URLs de autorização.
- O servidor não abre o navegador: a página mostra o endereço, e a pessoa clica.

### Regras de negócio

- **Os critérios de um total vêm da versão em vigor** (7.1), lida uma vez por `CompanyUse.rules`. Nunca escreva o nome de uma situação no cálculo, nem leia a regra de novo no meio dele. Funcionamento em [RULES.md](RULES.md).
- **Uma versão publicada não muda.** Corrigir é publicar outra; voltar é copiar e publicar.
- O que o proprietário não decidiu fica vazio em `Policy` e aparece como não definido. Não ponha um valor padrão "provisório".
- Uma opção nova em `valor`, `data` ou `agrupamento` exige um contrato do Bling que a sustente.

### Consultas de vendas

- **A consulta está em `app/sales_service.py`**, para as rotas, o chat e o que vier. Ela não conhece HTTP: uma falha é `QueryFailed`, traduzida em um lugar só, `app/routers/failures.py`.
- **Um filtro nunca observado é conferido na resposta.** Se vier um pedido de outra situação, a consulta falha: esconder os a mais daria uma lista que parece certa.
- **Página vazia com continuação não é o fim.** A lista avisa e o total fica incompleto.
- **Um total parcial nunca vira número final:** sem valor médio, sem diferença e sem percentual. Funcionamento em [SALES.md](SALES.md).
- **A sessão do MCP dura uma operação**, dentro de `CompanyUse.run`. Nunca a guarde entre perguntas ou empresas.
- **Um aviso do Bling só é confirmado depois de gravado**, com a tarefa dele, na mesma transação. A empresa vem do endereço e da assinatura, nunca do conteúdo. Regras em [POS_EVENTS.md](POS_EVENTS.md).
- **Uma venda acompanhada só muda por `settle_pos_order`**, com o número da leitura. Não copie valores do aviso nem da lista para a venda, e não desfaça uma exclusão.
- **O worker entra em uma empresa com `service_transaction`.** Não dê a ele leitura sem esse contexto nem funções que administram.
- **Um saldo ausente nunca vira zero**, e o disponível nunca sai do físico. Um código de produto é texto. Regras em [PRODUCTS.md](PRODUCTS.md).
- **Só o depósito ao alcance da pessoa é pedido ao Bling.** Não busque os outros para esconder depois.
- **Nenhuma ferramenta de produto entra em `READ_TOOLS` por suposição.** O contrato precisa ter sido lido em uma conta real (DT-49).
- `0000-00-00` é uma data ausente (`null`), desde o leitor.

### Vendas do caixa e sugestões

- **Uma sugestão nasce, muda e termina só pelas funções do banco** (`0033` a `0036`). O motor propõe; o banco confere a venda, a geração, o destino e a regra outra vez, com as linhas travadas. Funcionamento em [OFFERS.md](OFFERS.md).
- **O que não se sabe reprova.** Estoque ausente, vendedor em dúvida, dois computadores ou uma regra da conta antiga nunca viram sugestão.
- **Uma venda gera no máximo uma sugestão**, para uma pessoa. A chave única é da venda, e não da regra.
- **Nenhuma IA participa** da avaliação, e nenhuma transação fica aberta enquanto o Bling responde.
- **`PDV_EVENTS`, `PDV_OFFERS`, `PDV_PUSH` e `PDV_LEARNED` começam desligadas** e são recusadas em produção. Não afrouxe `PosSettings.check` antes da 8.5 e da 9.6.
- **Um par contado nunca vira regra sozinho**, e nunca troca uma escrita à mão. Publicar exige uma pessoa e a compatibilidade confirmada. Na dúvida sobre a história, a análise inteira é recusada ([LEARNING.md](LEARNING.md)).
- **Os avisos do navegador são ligados e desligados dentro de `alone`**, em `app/static/browser-notices.js`, e só depois de o servidor confirmar a sessão. Não faça um pedido novo depois de um `await` sem conferir `visit`: ele sairia com a geração de agora.
- **O aviso do navegador só leva um identificador.** O conteúdo é pedido na hora de mostrar, por quem está com a sessão aberta. O endereço do navegador é cifrado e nunca vai para o log.
- **Um resultado é observado, e nunca prova causa.** Não troque "incluída depois da sugestão" por "venda gerada". Um momento desconhecido fica fora da conta.
- **Um modelo só recebe uma pergunta se a empresa o aprovou.** A aprovação é relida a cada tentativa e no fim. Não tente outro modelo quando a falha pode já ter custado, nem quando a pessoa escolheu um.
- **Toda chamada a um modelo passa por `spending`, em `app/assistant/ledger.py`.** Ela só é grátis quando o provedor recusou antes de gerar. Na dúvida, conta a reserva inteira. Nada de texto em `ai_usage`.
- **Uma conversa é só da pessoa.** Não crie leitura administrativa, nem função com `SECURITY DEFINER` que leia `conversations`, `chat_questions` ou `chat_answers` de outra pessoa. É uma decisão do proprietário, ainda não tomada. Regras em [ASSISTANT.md](ASSISTANT.md).
- **Um adaptador de modelo não repete, não lê o corpo de uma recusa e não conta zero no lugar do desconhecido.** Um provedor novo entra como mais um `dialects` em `tests/test_model_providers.py` e passa pelos mesmos casos.
- **Um arquivo só é aberto por um processo isolado, e só é servido depois de aprovado.** A API guarda bytes e nunca os interpreta. O nome não monta caminho, o tipo vem dos primeiros bytes, e o limite de 16 KB continua em todas as outras rotas. Regras em [ATTACHMENTS.md](ATTACHMENTS.md).
- **`app/attachments/inspect_file.py` não importa nada de `app`** e não recebe variáveis de ambiente. Sem resposta do analisador, nada é aprovado: não crie um analisador que sempre diz "limpo". Só o código atual (`lease`) termina uma análise.
- **Do arquivo, só o que a pessoa conferiu chega à conversa.** Não envie ao modelo o texto lido, o trecho nem o nome. Não corrija um código, nem escolha entre dois. Uma leitura de imagem nunca é "lida": é incerta.
- **Nada entra na memória sem a pessoa escrever e mandar guardar.** Não deduza preferências de uma conversa, não some a memória às instruções como regra, nem a use em uma conversa temporária. Uma tabela nova que guarde texto de conversa precisa passar por `test_nothing_of_it_is_kept_anywhere`.
- **Uma resposta com dados da loja guarda `needs` e `units`**, e toda leitura confere os dois. Os registros do Bling não são guardados.
- **A Central só mostra o que o Bling registrou.** Ela não é o total de vendas, e uma lacuna é dita, não escondida.
- **Uma resposta que chega aos poucos confere o acesso a cada segundo**, e de novo antes de mostrar dados e de guardar. Não junte essa conferência à transação que guarda, nem espere o modelo com uma transação aberta.
- **O modelo não recebe dados do Bling.** O resultado de uma consulta vai de `app/assistant/tools.py` para a página. No histórico, uma consulta vira um aviso de que ela aconteceu.
- **`REGISTRY` é a lista do que o modelo pode propor, e só tem leitura.** Uma ferramenta nova leva a permissão, os campos fechados e um teste de quem não pode. Um código de produto só vale se a pessoa o escreveu.
- **Continuar uma consulta aproveita só critérios**, de `app/assistant/context.py`, e nunca um resultado nem uma autorização. O que foi aproveitado é dito na resposta. Um campo novo em `Lookup` precisa ser lido com tolerância ao que já está guardado.

- **O texto de um modelo de verdade nunca aparece**, nem é lido (`model.simulated`, em `engine.py`). Só saem consultas conferidas e os textos de `guidance.py`. Não abra o texto livre com uma expressão regular, um prompt ou outro modelo como juiz. `Speech` só vale para o simulado. Um tema novo é texto nosso, sem preço, saldo, prazo ou "serve".

- **O cookie não diz em que empresa a aba está.** Uma rota nova confere o contexto por padrão; `without_context` exige um motivo escrito. Uma operação que espera algo leva a `Identity` com `mark` e abre outra `company_transaction` depois da espera. `settling()` só serve para fechar o que já foi feito. Não aceite a empresa como parâmetro no lugar disso.
- **Na página, todo pedido passa por `holdContext`.** Comparar só a pessoa e a empresa aceita o que foi pedido antes de ir e voltar. Um caminho novo que não use `createRequest`, `createStream` ou `createUpload` chama `check` antes de qualquer efeito, também no erro. Quem espera algo além de um pedido, como uma permissão do navegador, confere a própria contagem antes do pedido seguinte.

- **Um período só vale se nada mais na frase falar de tempo** (`_alone`, em `app/assistant/heard.py`). Uma forma nova que a leitura aceite entra em `CLEAR`, e uma que ela recuse, em `UNCLEAR`, em `test_one_period_only.py`. Na dúvida, a aplicação pergunta: não dê um significado a "desde", "menos", a um dia da semana ou a uma comparação sem a decisão do proprietário.

- **Um período só é inteiro se `pos_covered_spans` o cobrir**, na conexão atual. "Consultado agora há pouco" não prova o passado. Um número novo do painel recebe `coverage` e diz a lacuna. `uncovered` devolve todas, de qualquer tamanho: `COVERAGE_GAP` escolhe o aviso, e nunca esconde um intervalo.

- **O sinal do worker não prova trabalho.** Um estado novo de saúde olha a idade do que espera e o que terminou. Só reinicie o que estiver comprovadamente preso, e sempre com o limite do supervisor.

- **Uma tabela nova com algo que a pessoa possa apagar** entra em `erasures`, com um gatilho e um caso em `test_erasures.py`, ou em `TRANSIENT`. Senão, um backup antigo traz de volta.

- **Ver se o assistente está ligado agora não basta.** Um caminho novo que espere o modelo ou o Bling confere a aprovação do começo com `Fence`, antes de cada consulta e antes de entregar. Só o gatilho `count_withdrawals` muda os contadores.

- **O custo de uma pergunta é somado por `Begun.task`**, e não pela resposta. Um recurso novo que tente de novo ou troque de modelo usa a mesma tarefa. Uma contagem em dúvida deixa a reserva inteira: nunca a troque por zero.

### Como o chat funciona

- O modelo recebe só a mensagem e o esquema de duas ferramentas: listar pedidos e calcular o total. As orientações ficam na descrição das ferramentas; não há prompt de sistema nem data atual, e os pedidos nunca são enviados ao provedor.
- O modelo propõe datas, página e limite. A aplicação valida com as regras de `GET /pedidos/vendas`, usa o mesmo serviço, `app/sales_service.py`, e escreve a resposta.
- **O que o modelo propõe só vale se for igual ao que a aplicação leu na mensagem**, em `app/assistant/heard.py`. Isso inclui datas, situação, página, unidade e produto, aqui e nas conversas. Um critério novo ganha a própria leitura e um caso em `tests/test_grounding.py`. Na dúvida, pergunte. Períodos relativos dependem da definição de fuso em [BUSINESS_RULES.md](BUSINESS_RULES.md).
- Cada mensagem é independente; não há histórico de conversa.

### Experimento do PDV (entrega 2)

- **Prova aceita pelo usuário em 23 de dezembro de 2026, como viável com restrições e validação parcial.** O que não foi testado passou para as entregas 8.5 e 9.6 e não deve ser descrito como feito. Código em `experiments/pos_monitoring/`, validado em simulação e, em 23 de dezembro de 2026, em parte com o Bling real. Roteiro em [docs/experiments/POS_MONITORING.md](experiments/POS_MONITORING.md); evidências e hipóteses em [POS_MONITORING_RESULTS.md](experiments/POS_MONITORING_RESULTS.md).
- O Bling real enviou eventos antes do pagamento, mas só depois de salvar a venda. Nos testes, isso exigiu o vendedor já escolhido. **Não afirme que a opção "Vendedor obrigatório" é a causa:** não foi testado.
- A identificação antecipada do vendedor está em espera por decisão do usuário. Não a retome sem pedido.
- Usa webhooks e REST de um aplicativo próprio do Bling, com autorização separada da do MCP. Só leitura.
- Só a porta 8100 pode ser exposta por um túnel, com autorização explícita do usuário. Nunca 8000, 8101 ou 8102.
- Na dúvida sobre o vendedor, ninguém é avisado. Nunca envie a todos os dispositivos.
- As regras de validade de um aviso ficam só em `Monitor._ineligible` e valem ao criar, ao reler e ao enviar. Ligar, retomar ou parear vale só para eventos recebidos depois. Receber não é exibir: não trate o recibo do gerador de carga como prova de notificação no Chrome.

### Banco, fila e backup (entrega 3)

- **Concluída e aceita pelo usuário em 23 de dezembro de 2026, validada só com dados fictícios.** O estado do banco local precisa ser confirmado antes de qualquer operação.
- No Windows, o Psycopg assíncrono não aceita o loop padrão. Mantenha `--loop app.runtime:new_event_loop`; não mude a política global do asyncio.
- Tabelas mudam só por migração do Alembic, aplicada à parte. Nunca use `create_all` nem edite uma migração publicada.
- Cada processo entra no banco com o próprio papel, e a matriz está em [docs/DATABASE.md](DATABASE.md#papéis-e-permissões). A API e o worker nunca usam o administrador, nem como reserva de uma senha ausente. Uma tabela nova só é acessível se a migração conceder o acesso.
- Erros do banco saem por `app/database/errors.py`, sem os valores recusados. Não registre nem devolva o texto de uma exceção do banco.
- Toda tabela que pertence a uma empresa tem `company_id`, e vínculos usam chave estrangeira composta, para o banco recusar cruzamentos.
- A fila entrega ao menos uma vez. Uma tarefa nova usa `idempotent_task`, com efeito e chave na mesma transação. Argumentos levam identificadores, nunca dados pessoais.
- `ops.backup discard` só apaga um banco com prova de origem. O nome não é prova; não afrouxe essa verificação.
- `ops/server.py` prova que o servidor é o deste projeto. Toda operação administrativa nova passa por ele antes de alterar algo.
- A restauração vai sempre para um banco novo. Testes e restaurações nunca apontam para o banco de desenvolvimento.
- O Docker Compose, o Pydantic e o Alembic carregam o `.env` da pasta atual. Ao validar algo, use uma cópia sem `.env` ou configuração explícita, como em `tests/integration/support.py`.

- **O worker supervisionado para quando a entrada dele se fecha.** É assim que o supervisor pede, e é o que acontece se ele morrer. Não escreva nada nessa entrada nem a repasse a outro processo: o worker ficaria sem dono.
- Os testes com banco rodam em vários processos no CI. Um teste não pode supor que está sozinho no servidor: conte só o que é do próprio banco, como faz `waiting()`.

### Acesso e isolamento (entrega 4)

- **Aceita pelo usuário por inteiro em 24 de dezembro de 2026, nos PRs 10 a 20, e validada só com dados fictícios.** As rotas exigem login desde a 4.2.2 e aplicam os perfis desde a 4.3. Regras, matriz e plano em [docs/ACCESS.md](ACCESS.md).
- **Um vínculo só nasce ou volta por um convite aceito**, dentro de `finish_acceptance`, no banco. Nunca devolva à API o `INSERT` em `company_memberships`, nem crie uma função que aceite identificador de pessoa, empresa ou unidade.
- **Uma interrupção não é uma recusa.** `failed_attempts` só aumenta em `finish_acceptance`, junto com a trilha; a espera é contada antes, em `begin_acceptance`. Não volte a somar na reserva. A página não repete um aceite sozinha, e um defeito do banco nunca vira a mensagem de identidade.
- Uma regra do aceite muda na migração, em `docs/ACCESS.md` e em `tests/integration/test_acceptance.py`. A conferência que vale é a de dentro da transação, com as linhas bloqueadas na ordem escrita na função.
- Recusas de identidade têm uma só mensagem. Não diferencie "não existe", "bloqueada" e "senha errada", nem avise quem convida sobre outras empresas.
- Senhas passam por `app/access/passwords.py`: `check_policy` ao criar, `slot()` antes de contar a tentativa. Nunca em argumentos, logs, `repr` ou respostas, e nunca a serviços externos.
- O código do convite aparece uma vez e vai depois do `#`. Não o coloque em parâmetros de consulta, no log ou na trilha.
- `ops.access` é só para o primeiro proprietário e a primeira senha de cadastros antigos. Não o transforme em recuperação de senha.
- Dados de empresa são lidos e gravados só dentro de `company_transaction`. A `Identity` vem da sessão no servidor, nunca do navegador. Nos comandos de `app.access`, vem da senha conferida.
- Uma tabela nova com `company_id` recebe *Row-Level Security*, regras e permissões na mesma migração. Nunca dê `BYPASSRLS` nem o papel da dona à API ou ao worker para contornar uma recusa.
- Perfis e permissões mudam em `app/access/permissions.py`, na migração, em `docs/ACCESS.md` e em `tests/test_access.py`, juntos. Um teste compara o banco com o código.
- `Access` vale para uma transação; não o guarde. Sem unidade informada, a pergunta é sobre a empresa toda, e gerentes e vendedores recebem não.
- Ações administrativas usam `audited`, com uma `Action` de `app/access/actions.py`. O catálogo é fechado no código e no banco: uma ação nova entra no PR da operação que a usa, com uma migração como a `0007`. Não aceite textos no lugar da ação nem acrescente campos para nomes, e-mails ou mensagens.
- Em regras `CHECK` com lista de textos, use `coluna::text IN (…)`. Sem isso, o `pg_dump` devolve a regra escrita de outro modo, e a conferência da restauração acusa uma diferença.
- A pessoa é global e a senha será uma só: um administrador não pode redefinir a de quem é proprietário ou administrador em qualquer empresa.

### Sessões e rotas (entrega 4.2.1)

- **Aceita pelo usuário em 23 de dezembro de 2026, no PR 12, e validada só com dados fictícios.**
- Desenho, prazos, travas e medições em [docs/SESSIONS.md](SESSIONS.md). O `SessionGuard` é uma dependência global desde a 4.2.2.
- **Uma rota nova entra em `app/route_rules.py`**, com classe e motivo, ou a API não inicia. Não contorne a verificação. Rota que a página chama sozinha leva `activity=False`.
- **A etapa de uma sessão é calculada** em `session_step`, nunca guardada. Só `ready` vira `Identity`. Uma etapa nova entra no banco e em `Step`, juntas.
- **Mudanças de perfil, vínculo, empresa ou bloqueio encerram as sessões por gatilho**, na mesma transação. Não troque isso por uma conferência só na leitura: uma recontratação reviveria a sessão antiga.
- **Ordem das travas em qualquer função nova:** pessoa, vínculos, empresas, sessões e, por último, tentativas e credencial. `read_session` e `choose_company` rodam em transações separadas.
- O código da sessão só vai para o cookie. Nunca em logs, `repr`, endereços, trilha ou respostas. O banco guarda o SHA-256.
- **Um código já trocado só encerra a própria sessão**, por dois minutos contados da troca dele, e só `session_to_leave` o aceita. Sair de todas exige o código atual.
- Sair distingue `closed`, `expired`, `ended` e `none`. Uma sessão vencida nunca é contada nem registrada como encerrada pela pessoa.
- `HEAD` nunca é convertido em `GET` ao procurar a regra de uma rota: vale o método verificado ao iniciar.
- **Entrar em uma empresa exige uma senha conferida depois de `access_since`**, a data da última mudança do vínculo ou do encerramento das sessões por quem administra. Só o gatilho a escreve, com `clock_timestamp()`, e ela nunca recua. Horários iguais pedem nova autenticação. `password_confirmed_at` é o começo da conferência, nunca a gravação.
- **Sair usa a classe `leaving`**, que não lê a sessão antes. Não a troque por uma classe pública nem por `any_session`, que recusaria o código recém-trocado.
- Prazos usam só o relógio do banco. A atividade nunca muda `expires_at`.
- `account_events` guarda o que é da pessoa; `audit_events`, o que é da empresa. Os dois catálogos são fechados no código e no banco.
- Uma tabela temporária nova entra em `TRANSIENT`, em `ops/backup.py`, só se puder voltar vazia. Todo banco restaurado nasce em quarentena (4.2.6).
- Em uma consulta sobre muitas linhas, guarde `clock_timestamp()` em uma variável antes. Comparar uma coluna direto com ela impede o uso do índice.

### Entrar, sair e proteção das rotas (entrega 4.2.2)

- **Implementada em 23 de dezembro de 2026 e validada só com dados fictícios**, com o Bling e a OpenAI simulados. Funcionamento em [docs/AUTHENTICATION.md](AUTHENTICATION.md).
- **Permissões (4.3):** a rota diz a permissão em `app/route_rules.py`, e a matriz fica só em `app/access/permissions.py`. Consultas ao Bling passam por `company_use(request).run(...)`, que confere antes e depois sem transação aberta; o chat usa o mesmo caminho. Gerentes e vendedores seguem sem pedidos até a entrega 6: não invente uma unidade para um pedido. Um recurso com unidade usa `within_reach` dentro da consulta. Esconder um botão não protege nada.
- **Uma tentativa é reservada antes do cálculo da senha e só vira recusa depois dele.** Não some falhas na reserva: uma queda do banco puniria a pessoa. Também não responda "senha incorreta" antes de gravar a recusa.
- **Cem recusas seguidas suspendem a senha ou o aplicativo**, nunca os dois sem uma saída (4.2.5).
- Entrar, confirmar a senha e aceitar convites têm contagens separadas.
- **A confirmação da senha exige que a sessão ainda esteja aberta** ao gravar. Sem isso, uma resposta atrasada reabre a sessão de quem saiu.
- **Só uma saída confirmada apaga o cookie.** Um 401 comum não apaga: poderia ser de uma consulta que levou o código anterior.
- **A página nunca diz que saiu sem a confirmação do servidor**, e tira os dados da tela antes de perguntar.
- Toda operação que muda o cookie passa pela trava do navegador, em `app/static/auth.js`. As vendas só existem depois de uma sessão autorizada, e são descartadas quando a pessoa ou a empresa muda.
- **A conexão com o Bling guarda a sessão de quem a começou** e confere `still_allowed`, com `MANAGE_BLING`, antes de trocar o código e antes de aceitar o acesso. O callback chega em `127.0.0.1`, sem cookie: nunca o use para saber quem é a pessoa.
- Sair não desconecta o Bling: a conexão é da empresa.
- Não use cabeçalhos de proxy para identificar o endereço de alguém (DT-40).
- `app/application.py` monta a API; `app/main.py` lê a configuração. Um teste usa `tests/app_support.py`, e nunca importa `app.main`.

### E-mail comprovado (entrega 4.2.3)

- **Implementada em 23/12/2026 e validada só com dados fictícios** e o Mailpit. Funcionamento em [docs/AUTHENTICATION.md](AUTHENTICATION.md#confirmar-o-e-mail) e [docs/WORKER.md](WORKER.md#e-mails).
- **O código de um link só existe no worker e na mensagem.** Nunca o devolva a uma rota, comando, log, fila ou tela, nem para facilitar um teste.
- **Um link só vale com a sessão da pessoa**, ou no aceite do convite. Abrir a página não confirma nada.
- **Uma rota da entrada diz em quais etapas vale** (`steps`, em `app/route_rules.py`). `ANY_SESSION` sozinho não autoriza nada.
- **Uma mensagem nova** entra em `outgoing_emails.kind`, em `compose` e nas condições de `prepare_email`, para uma tarefa atrasada não reviver um pedido fechado.
- **Fora de produção, só endereços `.example`.** Não afrouxe `SmtpMailer` nem `MailSettings` para testar com um e-mail real.

### Segundo fator (entrega 4.2.4)

- **Implementado em 23/12/2026 e validado só com dados fictícios.** Funcionamento e decisões em [docs/ACCOUNT_SECURITY.md](ACCOUNT_SECURITY.md).
- **A obrigação é da pessoa** (`needs_factor`): basta um vínculo ativo de proprietário, administrador ou gerente. Uma sessão aberta em outra empresa continua, mas não alcança a que exige sem o fator.
- **A chave da cifra vem de `ACCESS_FACTOR_KEYS`** e nunca vai para o banco, o backup, os logs ou o Git. Sem ela, o acesso é recusado; nunca aceite só a senha no lugar.
- **Um código serve uma vez.** Quem decide é `use_factor`, no banco, com a linha travada. Não confira o código só no Python.
- A chave do aplicativo e os códigos de emergência aparecem uma vez, só na página. Nunca no terminal, nos logs ou em capturas.
- **Um caminho novo que confere a senha também confere o fator**, inclusive comandos. Sem isso, ele vira um desvio.
- Os testes comuns usam `factor_required = False`; os do segundo fator herdam de `FactorTestCase`, com a regra real e o relógio controlado.

### Recuperação (entrega 4.2.5)

- **Implementada em 24/12/2026 e validada só com dados fictícios.** Funcionamento e decisões em [docs/ACCOUNT_SECURITY.md](ACCOUNT_SECURITY.md#recuperar-o-acesso).
- **Quem tem segundo fator precisa sempre de duas provas independentes**, também para se recuperar. Não crie senha mestra, comando em `ops` ou atalho administrativo que devolva o acesso.
- **`POST /senha/recuperacao` responde igual para qualquer endereço**, com tempo mínimo. Não acrescente mensagens que diferenciem.
- **Redefinir não abre sessão nem desativa o fator.** Só `store_password` troca uma senha, e `changed_at` muda só ali.
- **O teto de cem é absoluto e único** (`limit_factor`, migração `0020`): toda recusa do segundo fator soma na mesma coluna, em qualquer caminho, e a centésima suspende o aplicativo. Sem códigos de emergência, a nonagésima fecha só o caminho usado, a senha ou o link, e nunca os dois. Um caminho novo que confira o fator chama `limit_factor` na mesma transação da recusa.
- **Senha suspensa encerra quem ainda estava entrando**, e nunca quem já terminou de entrar (`session_step`).
- **`store_password` cancela os links que dependem da senha antiga:** recuperação e troca de e-mail. Convites e avisos não. Um tipo novo de link entra na [tabela](ACCOUNT_SECURITY.md#que-links-cada-mudança-inutiliza).
- A API aceita convites só por `accept_invitation`, que aplica o teto. Não devolva a ela o `finish_acceptance`.
- O limite por origem usa só a ponta da conexão, fica desligado e ignora o loopback.

### Quarentena e senhas muito usadas (entrega 4.2.6)

- **O banco restaurado não dá `CONNECT` à API, ao worker nem ao backup.** Só `ops.quarantine release` devolve esse acesso, na mesma transação da revisão. Não crie rota, tarefa ou opção que o faça.
- **O que não foi confirmado fica desativado.** Com a origem aberta, só o que é igual a hoje pode ser confirmado. Sem ela, exija `--without-reference` e três confirmações separadas: o vínculo, o e-mail e o segundo fator. Uma nunca responde pela outra.
- **A liberação nunca remove nem reativa um segundo fator.** Não recomende um backup mais antigo para contornar uma suspensão.
- Um comando novo de `ops` que altere dados chama `refuse_quarantined` depois de `server.confirm`.
- **Uma prova de identidade nova** (outro fator, outro tipo de link) precisa ser tratada em `_close_old_proofs` e, se puder mudar depois do backup, em `_adopt_today`, com um caso em `test_quarantine.py`.
- `known_passwords.txt` é gerado. Não o edite; palavras do projeto vão em `common_passwords.txt`.

### Gestão de acesso (entrega 4.4)

- **Implementada em 24/12/2026 e validada só com dados fictícios.** Funcionamento e regras em [docs/TEAM.md](TEAM.md).
- **O que amplia ou retira um acesso pede a senha recente; o que só contém um problema, não.** Encerrar sessões e cancelar um convite são desse segundo tipo, de propósito.
- **Toda mudança na equipe passa por `administering`**, em `app/access/team.py`: espera a vez da empresa, relê o perfil de quem pediu e só então decide. Não leia a permissão antes da trava.
- **A `versao` vem da tela e volta em cada mudança.** Não a leia de novo no servidor para "corrigir" um 409: a decisão foi tomada sobre dados antigos.
- **Ninguém altera o próprio vínculo**, e nenhuma resposta diz que a pessoa participa de outra empresa, nem por uma contagem.
- **O e-mail de uma pessoa só muda pela sessão dela**, com o endereço novo comprovado. Não acrescente um campo de e-mail na gestão.
- **Gerente e vendedor ativos têm uma unidade ativa** (`keep_a_unit`, conferido no fim da transação). Comandos locais, sem pessoa no contexto, ficam de fora.
- Na página, uma mudança sem resposta não é sucesso e nunca se repete sozinha.

### Interface e perfil (entrega 5)

Decisões do usuário para a entrega 5 (aceita em 24/12/2026):

- **O produto se chama Teseu** nas páginas, nos e-mails e no aplicativo autenticador. Repositório, banco, cookie, variáveis e componentes internos continuam `bling-ai`.
- Símbolo Fio de Ariadne, DM Sans, #008266 no claro e #49D4AB no escuro. Tema inicial claro. Não invente cores nem peças: o guia está em [docs/design/README.md](design/README.md).
- HTML, CSS e JavaScript sem framework, com a política de conteúdo intacta.
- Preferências guardadas na conta. Sessões identificadas por um apelido que a própria pessoa escreve.
- **Nenhuma rota da própria conta aceita dizer de quem é a mudança:** a pessoa vem do código da sessão, dentro do banco. O apelido termina com a sessão e nunca autoriza nada; não crie um identificador permanente de aparelho.
- O tema da conta e o do navegador ficam separados. Só `theme.js` grava no navegador, e só palavras de tema.
- O seletor de unidade espera a entrega 6. Até lá, as unidades aparecem só como informação.
- Nada de botões para o que ainda não existe: biblioteca, alertas, histórico, anexos ou sugestões.
- **Uma falha tem dois textos:** `message` vai para o log, com a etapa e o código; `shown` é o que a pessoa lê. Não mostre códigos, nomes de variáveis ou de protocolos na página.
- "Tentar de novo" é sempre um clique, e só aparece quando repetir pode dar certo. Nada é reenviado sozinho quando a rede volta.
- Leitor de tela real e Chrome de um vendedor ainda não foram testados (DT-42 e DT-43). Não os descreva como validados.
- Celular físico com teclado virtual também permanece pendente (E04 e E10). Consulte [INTERFACE.md](INTERFACE.md), [PROFILE.md](PROFILE.md) e o aceite no [ROADMAP.md](ROADMAP.md#5-interface-moderna-e-perfil-pessoal).

### Ainda não confirmado

- No PDV: se um login de vendedor preenche o campo desde o início, o tempo útil para oferecer um produto e a notificação na tela do caixa a partir de uma venda real.
- Renovação do acesso com o Bling real; o sucesso de uma consulta REST anterior não comprova esse requisito.
- Persistência, renovação e revogação do acesso com o Bling real: só foram testadas com o simulado.
- No acesso: outros navegadores além do Chrome, leitor de tela e gerenciadores de senha.
- O login junto com o Bling e a OpenAI reais: só foi validado com os dois simulados.
- Totais em períodos longos e respostas do modelo a perguntas variadas.
- Banco com volume real, backup fora deste computador e Azure.

As configurações REST anteriores (`BLING_BASE_URL` e `BLING_ACCESS_TOKEN`) foram removidas na 6.1. Se ainda estiverem em um `.env`, são ignoradas.

## Contratos do Bling para a entrega 6

Dados de referência do Bling, para a entrega 6:

- Servidor MCP oficial: `https://mcp.bling.com.br/mcp`, por Streamable HTTP.
- Autorização: OAuth com PKCE e registro dinâmico de cliente público.
- Callback local: `http://127.0.0.1:8000/auth/bling/callback`, em `BLING_CALLBACK_URL`. Deve corresponder ao endereço que a aplicação recebe.

Orientações:

1. Baseie nomes, parâmetros, filtros e paginação no esquema retornado pelo servidor. A documentação pública cita ferramentas, mas não publica seus esquemas.
2. Permita na aplicação somente a ferramenta de leitura necessária.
3. Uma consulta não abre o navegador. Se faltar autorização, a resposta indica como reconectar por `POST /auth/bling/connect`.
4. Documente qual data do pedido o filtro representa.
5. Calcule totais em código, com `Decimal`, percorrendo todas as páginas do período. Uma falha depois da primeira página devolve `completo` falso; não apresente um resultado parcial como total.

### Contratos lidos no catálogo real em 22 de dezembro de 2026

| Ferramenta | Parâmetros relevantes | O que o contrato afirma |
| --- | --- | --- |
| `listSalesOrders` | `dataInicial`, `dataFinal`, `idsSituacoes`, `pagina`, `limite`, `fields`, `buscar_tudo` | Uma página por chamada; `limite` máximo de 100; `has_more` no campo `_meta` indica continuação |
| `getSalesOrder` | `idPedidoVenda` (obrigatório) | Um pedido pelo ID interno, não pelo número visível |
| `listStatusModules` | nenhum | Lista módulos; sem filtro ou paginação declarados |
| `listStatusModuleTransitions` e `listStatusModuleActions` | `idModuloSistema` (obrigatório) | Transições e ações de um módulo; sem paginação declarada |

- Nenhuma dessas ferramentas publica esquema de saída. Na resposta real, `listSalesOrders` devolve um bloco de texto com um JSON (`_meta.has_more` e `data`) seguido de `---` e uma nota; leia só o JSON inicial.
- `dataInicial` e `dataFinal` são descritos só como “Data inicial” e “Data final”, separados dos filtros de alteração e de data prevista. A aplicação assume a data do pedido (campo `data`). No teste real, todos os pedidos vieram com `data` dentro do intervalo, com os dois limites incluídos.
- `READ_TOOLS`, em `app/bling_mcp.py`, é a lista das ferramentas que a aplicação pode executar. Hoje contém `listSalesOrders`, `getSalesOrder`, `listStatusModules` e `listStatusModuleTransitions`.
- A listagem não pede o contato do pedido. `getSalesOrder` não permite escolher campos, então a aplicação descarta contato, etiqueta, observações, parcelas e vendedor antes de responder.
- O MCP não tem ferramenta equivalente à consulta REST de situações de um módulo. O catálogo reúne as situações de origem e destino das transições do módulo de pedidos de venda, localizado por nome em `listStatusModules`. **Pendência:** situações sem transições não aparecem; trate um ID ausente como desconhecido, sem supor o nome. Em uma amostra real de dezembro de 2026, todas as situações usadas nos pedidos estavam no catálogo.
- Datas não preenchidas vêm como `0000-00-00`; trate como ausentes, não como datas válidas.
- Pedido inexistente: `getSalesOrder` responde com `is_error` e `RESOURCE_NOT_FOUND` no texto; a API devolve 404.

Antes do uso contínuo, implemente persistência segura dos tokens e do registro do cliente, valide a renovação de acesso e trate a revogação.

## Qualidade das respostas

- Use dados retornados pelo Bling; não invente pedidos, situações ou valores.
- Percorra todas as páginas necessárias antes de declarar um total completo.
- Faça cálculos em código, com tratamento monetário adequado, por exemplo `Decimal`. Não delegue a soma de uma lista extensa ao modelo.
- Informe o período e os critérios usados em um total. Sinalize respostas parciais e falhas na obtenção dos dados.
- Se faltar informação para uma consulta precisa, faça uma pergunta curta ao usuário.
- Considere falhas de autenticação, expiração, revogação, indisponibilidade, limites de requisição e ausência de resultados.
- Restrinja as ferramentas executáveis de acordo com o escopo de consulta; descrevê-las como leitura no prompt não substitui o controle na aplicação.

## Credenciais e custos

- Use `.env` e mecanismos apropriados de configuração para os segredos locais. Mantenha `.env`, `.venv/`, `__pycache__/` e arquivos `.pyc` fora do Git.
- Não peça que o usuário cole access tokens, refresh tokens, client secrets, cookies ou códigos reais de autorização no chat.
- Não inclua esses valores em exemplos, logs, saídas de terminal, respostas HTTP, commits ou documentação.
- Para inspecionar configuração, prefira nomes das variáveis, código de carregamento e mensagens de erro sem valores secretos.
- Não reutilize automaticamente no projeto tokens de outro cliente, do Codex ou dos testes REST. A conexão MCP deve seguir sua própria autorização.
- Exemplos e dados de avaliação públicos devem ser sintéticos ou anonimizados. Evite identificadores e dados reais de clientes e pedidos quando não forem necessários.
- O login da aplicação e a autorização do Bling são separados: um diz quem é a pessoa, e a outra, o que a aplicação pode ler. A aplicação continua escutando só em `127.0.0.1`.
- Uma ferramenta nova do Bling só entra em `READ_TOOLS` se for de leitura e necessária. Uma rota nova precisa ser incluída em `app/route_rules.py` e em `PUBLIC_API`, em `tests/test_app.py`.
- Peça e devolva só os campos necessários. Descarte dados pessoais antes de a resposta sair da camada de vendas.

### Tokens e custos

- Resolva em código o que for determinístico: datas, filtros, somas e textos padronizados.
- Envie ao modelo só o necessário para interpretar a pergunta. Não envie pedidos, catálogos nem históricos inteiros.
- Reaproveite o resultado já consultado. A paginação e o total na página não passam de novo pelo modelo.
- Toda chamada paga nova precisa de limite de uso e registro de consumo. Use `spending`, em `app/assistant/ledger.py`.
- Testes e CI nunca fazem chamadas pagas.
