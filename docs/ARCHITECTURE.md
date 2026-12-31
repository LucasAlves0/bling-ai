# Arquitetura

Como o Teseu funciona hoje e por que foi feito assim. O que ainda é plano está em [Arquitetura planejada](#arquitetura-planejada); as limitações, em [TECHNICAL_DEBT.md](TECHNICAL_DEBT.md).

## Visão geral

Um processo Python (FastAPI) serve a página, a API e as integrações. Outro, o worker, executa tarefas em segundo plano. Os dois usam o mesmo código e o mesmo PostgreSQL. O banco guarda empresas, pessoas, senhas e convites. Do Bling, guarda só o acesso de cada empresa, cifrado; pedidos nunca. Pedidos, totais e chat dependem do banco só para saber quem está pedindo.

```mermaid
flowchart LR
    N[Navegador<br>app/static] -->|mesma origem, com o cookie| G[Quem é e o que pode<br>routers/guard]
    G --> R[Rotas<br>app/routers]
    G -->|sessão| D
    R --> V[Pedidos e totais<br>sales_service · sales_orders · sales_totals]
    R --> C[Interpretação da pergunta<br>chat_model]
    V --> M[Cliente MCP<br>bling_mcp + READ_TOOLS]
    C -->|mensagem e esquema das ferramentas| O[(OpenAI)]
    M -->|OAuth, só leitura| B[(MCP oficial do Bling)]
    R -->|/ready| D[(PostgreSQL)]
    R --> K[Sessões, convites e senhas<br>app/access]
    T[Terminal<br>app.access · ops.access] --> K
    K --> D
    W[Worker<br>app/jobs] <-->|fila e resultados| D
```

## Componentes

| Caminho | Responsabilidade |
| --- | --- |
| `app/main.py` | O que o Uvicorn inicia: lê a configuração e monta a API |
| `app/application.py` | Monta a API: proteções, routers e a conferência da tabela de rotas. Separado para os testes não lerem o `.env` |
| `app/config.py` | Configurações lidas do `.env` |
| `app/route_rules.py` | Quem pode usar cada rota. A API não inicia se uma delas não estiver classificada. [Detalhes](SESSIONS.md#classificação-das-rotas) |
| `app/http_security.py` | Recusa Host externo, ações vindas de outra origem e corpos acima de 16 KB, com uma única exceção, o [envio de arquivos](ATTACHMENTS.md); leva `127.0.0.1` ao endereço da página; impede cópias no navegador; tira das respostas 422 o valor recusado |
| `app/log_safety.py` | Logs das bibliotecas sem mensagens brutas; log de acesso sem query string |
| `app/bling_mcp.py` | As conexões MCP, uma por empresa, e a lista de ferramentas permitidas. [Detalhes](BLING.md) |
| `app/mcp_auth.py` | Uma tentativa de autorização: o endereço, o `state` e a volta |
| `app/bling_failures.py` | Falhas do Bling com dois textos fixos: o do log e o da pessoa |
| `app/integrations/` | O que uma conexão guarda e informa (`contracts.py`), a cifra (`secrets.py`) e o armazenamento no banco (`storage.py`). [Detalhes](BLING.md#onde-o-acesso-fica). `catalog.py` confere o contrato das ferramentas, e `resilience.py`, o ritmo e as novas tentativas ([detalhes](INTEGRATIONS.md)). `destination.py` escolhe o computador de um aviso, para as entregas 8 e 9 |
| `app/keyring.py` | Chaves com versão, fora do banco. Usado pelo segundo fator e pelo Bling, cada um com a sua |
| `app/erp/` | A leitura dos outros módulos do Bling, desligada. [Detalhes](BLING_MODULES.md#o-leitor-dos-outros-módulos) |
| `app/websearch/` | A [pesquisa na internet](WEB_SEARCH.md), desligada: o que pode sair, o buscador, a leitura segura das páginas e o livro de uso |
| `app/tool_response.py` | Leitura comum das respostas das ferramentas MCP |
| `app/sales_orders.py` | Listagem, detalhe e situações: parâmetros e seleção de campos |
| `app/sales_totals.py` | A soma de um período, com `Decimal` |
| `app/sales_service.py` | As consultas de vendas, para as rotas e o chat: páginas, filtros, regra da empresa e falhas com frases próprias |
| `app/business_rules/` | [Regras de negócio em versões](RULES.md) |
| `app/chat_model.py` | Esquema das ferramentas oferecidas ao modelo e chamada à OpenAI |
| `app/routers/` | Endpoints: validação de entrada e tradução de falhas para HTTP. `guard.py` confere a sessão e a permissão antes de cada rota, e `sessions.py` entra e sai. [Detalhes](AUTHENTICATION.md) |
| `app/mail.py` | Mensagens e envio por SMTP. [Detalhes](WORKER.md#e-mails) |
| `app/runtime.py` | Loop de eventos compatível com o banco no Windows |
| `app/access/` | Perfis, permissões e o que cada um permite (`capabilities.py`), empresa atual, trilha administrativa, senhas, convites, [equipe](TEAM.md) e [sessões](SESSIONS.md). [Detalhes](ACCESS.md) |
| `app/database/engine.py` | Conexões, transações, `/ready` e resposta HTTP para falhas do banco |
| `app/database/errors.py` | Erros do banco sem os valores que os causaram |
| `app/database/models.py` | Empresas, unidades, pessoas, senhas, vínculos, convites, sessões, trilhas e resultados de tarefas |
| `app/database/migrations/` | Mudanças de estrutura, aplicadas à parte da API |
| `app/products/` | [Produtos e estoque](PRODUCTS.md), por unidade |
| `app/pos/` | [Avisos do Bling](POS_EVENTS.md) e as [vendas acompanhadas](OPERATIONS.md) |
| `app/offers/` | [Sugestões de venda](OFFERS.md): regras, avaliação, avisos e resultados. Sem IA |
| `app/learning/` | [Recomendações aprendidas](LEARNING.md): cestas, pares, curadoria e o ensaio do experimento. Sem IA |
| `app/assistant/` | [Conversas](ASSISTANT.md): o que é guardado, a transmissão, as consultas oferecidas ao modelo, os provedores, o orçamento e a [avaliação](EVALUATION.md) |
| `app/insights/` | [O painel](PANEL.md) de quem acompanha a loja. Só lê o que as outras partes já guardaram |
| `app/attachments/` | [Fotos e documentos](ATTACHMENTS.md) da conversa: o que é aceito e onde fica |
| `app/database/seed.py` | Dados fictícios de demonstração |
| `app/jobs/` | Fila, worker e linha de comando |
| `ops/server.py` | Prova de que o servidor é o deste projeto, exigida antes de qualquer operação administrativa |
| `ops/provision.py` | Papéis do PostgreSQL e o acesso de cada um |
| `ops/access.py` | Primeiro proprietário de uma empresa e primeira senha de cadastros antigos |
| `ops/bling.py`, `ops/factors.py` | Gerar, conferir e trocar as chaves |
| `ops/backup.py` | Backup, restauração, conferência e exclusão com prova de origem |
| `ops/quarantine.py` | Revisão e liberação de um banco restaurado |
| `ops/erasures.py` | O que foi apagado: cópia cifrada e reaplicação depois de restaurar |
| `ops/evaluation/` | [Avaliação do assistente](EVALUATION.md), com casos sintéticos e modelos de mentira |
| `ops/common_passwords.py` | Refaz a lista de senhas muito usadas. A aplicação não importa nada de `ops/` |
| `app/web.py` | Serve a página e define seus cabeçalhos de segurança |
| `app/static/auth.js`, `factor.js`, `own.js`, `profile.js`, `sales.js`, `team.js` | Estado de quem entrou, da própria conta, das vendas e da equipe, sem acesso à página |
| Os mesmos nomes com `-view.js`, e `settings-view.js` | Desenham cada estado; textos do Bling entram como texto, nunca como HTML |
| `app/static/app.js` | Junta tudo: vendas e equipe só existem para uma pessoa autorizada, em uma empresa |
| `app/static/http.js`, `ui.js`, `menu.js`, `sidebar.js` | Pedidos à API e apoios comuns às páginas |
| `app/static/theme.js`, `theme-control.js` | Aplicar o tema antes do desenho da página, e escolhê-lo |
| `app/static/tokens.css`, `components.css`, `layout.css`, `icons.svg`, `fonts/` | O [sistema visual](design/README.md) |
| `app/static/invitation.html`, `invitation.js` | Página do convite, separada da principal |
| `app/static/password.html`, `password.js` | Pedir o link e redefinir a senha |
| `app/static/link.js` | Comum às páginas abertas por um link: envio, código do endereço e conferência da senha nova |

## Fluxo de uma pergunta

```mermaid
sequenceDiagram
    actor U as Usuário
    participant A as Aplicação
    participant O as OpenAI
    participant B as Bling (MCP)
    U->>A: "Qual o total entre 1 e 7 de dezembro de 2026?"
    A->>O: mensagem + esquema de duas ferramentas
    O-->>A: ferramenta e argumentos propostos
    A->>A: valida ferramenta, datas, ano e limites
    loop até a última página
        A->>B: listSalesOrders
        B-->>A: pedidos
    end
    A->>A: soma com Decimal e escreve a resposta
    A-->>U: texto, período, critérios e números
```

Os pedidos nunca são enviados ao modelo. Um argumento inválido, ou um período que não é o que a pessoa escreveu, vira um pedido de esclarecimento e não chega ao Bling.

## Autorização do Bling

Cada empresa tem a sua conexão. O desenho completo está em [BLING.md](BLING.md).

1. `POST /auth/bling/connect` inicia a conexão em segundo plano, presa à [sessão de quem a começou](AUTHENTICATION.md#a-conexão-com-o-bling). Só essa ação começa um login: uma consulta nunca o faz.
2. O SDK descobre o servidor, registra o cliente e gera `state` e PKCE.
3. `GET /auth/bling/callback` entrega o retorno apenas à tentativa cujo `state` confere; o SDK valida `state` e `iss` outra vez. Antes de trocar o código e antes de aceitar a conexão, o banco confirma que quem começou ainda pode.
4. `GET /auth/bling/status` informa `idle`, `running`, `succeeded` ou `failed`, com etapa e mensagem fixa.

Um acesso vencido é renovado uma vez, mesmo com várias consultas simultâneas. Se o Bling recusar o acesso durante uma consulta, a aplicação descarta a autorização, volta o status para `idle` e responde 409, pedindo reconexão.

**Reconexão.** A nova autorização pode ser de outra conta, então nada da anterior é reaproveitado. No servidor, cada autorização tem uma [geração](BLING.md#geração), e uma resposta de outra geração é descartada. Na página, `sales.js` numera as conexões: reconectar limpa resultados, detalhe, situações e avisos, e toda resposta confere se ainda pertence à conexão atual antes de mudar a tela. Isso vale mais que cancelar a requisição, porque uma resposta já recebida não pode ser cancelada.

## Falhas

| Situação | Resposta da API |
| --- | --- |
| Sem sessão; com sessão, mas sem acesso | 401; 403, com um [`motivo`](AUTHENTICATION.md#respostas) |
| Sem autorização do Bling, ou autorização em andamento | 409 |
| Conexão trocada durante a consulta | 502 ou 503, sem nenhum dado |
| Host ou origem de outro site | 400 ou 403 |
| Endereço antigo, `127.0.0.1` | 421, ou redirecionamento nas páginas |
| Parâmetro inválido | 422, sem repetir o valor enviado |
| Corpo acima de 16 KB | 413 |
| Corpo que não termina de chegar em 15 s | 408, e a conexão é fechada |
| Convite inexistente; vencido, cancelado, usado ou sem efeito | 404; 410 |
| Identidade não confirmada no convite | 403, com a mesma mensagem para todos os motivos |
| Tentativas demais, ou cálculos de senha demais | 429 ou 503, com `Retry-After` |
| Pedido inexistente | 404 |
| Bling com erro, fora do ar ou com resposta inesperada | 502 |
| Tempo esgotado no Bling ou no modelo | 504 |
| Modelo sem configuração, sem saldo ou com limite de uso | 503 |
| Banco indisponível | 503 em tudo o que exige sessão |
| Banco recusou a operação | 409, 422 ou 500, com um [código de ocorrência](DATABASE.md#erros-sem-dados) |
| Total interrompido depois da primeira página | 200 com `completo: false` |

**Pedidos lentos.** Os 15 s valem para o corpo inteiro, e não para cada pedaço: um byte de vez em quando não renova o prazo. Isso acontece antes da sessão, da rota e do banco, então um pedido parado não ocupa nada disso. O envio de arquivos tem o próprio prazo, de 60 s, e poucos lugares ao mesmo tempo ([como](ATTACHMENTS.md)). A aplicação não vê o que acontece antes do corpo: quem demora a mandar os cabeçalhos e quem abre conexões demais precisam ser contidos pelo servidor que ficar na frente dela (DT-56).

As mensagens são escritas pela aplicação, sem códigos nem nomes de protocolo; esses ficam no log. Textos do Bling, da OpenAI e do PostgreSQL não voltam na resposta nem vão para o log.

## Decisões

| Decisão | Motivo | Alternativa e custo |
| --- | --- | --- |
| Monólito modular | Uma pessoa mantém o projeto; um processo é simples de executar e depurar | Microsserviços trariam rede, deploy e observabilidade sem necessidade atual |
| MCP oficial do Bling para toda consulta | Autorização e ferramentas prontas, sem cadastrar aplicativo | REST e webhooks só para o que ele não faz. [Decisão 0001](decisions/0001-conectores-do-bling.md) |
| Ferramentas permitidas em código (`READ_TOOLS`) | O Bling oferece escrita; só a aplicação consegue garantir a leitura | Pedir "só leitura" no prompt não é um controle |
| O modelo propõe, a aplicação valida e calcula | Resultado verificável, menos tokens e nenhum dado de pedido no provedor | Devolver os pedidos ao modelo daria respostas mais livres, com custo e risco de erro |
| `Decimal` e todas as páginas | Dinheiro não tolera erro binário nem soma parcial apresentada como total | — |
| PostgreSQL também para a fila | Um serviço a menos para operar, e a tarefa entra na mesma transação do dado | Redis ou RabbitMQ aguentam mais volume, que uma loja não tem. [Comparação](WORKER.md#por-que-o-procrastinate) |
| Regras de integridade no banco | Valem também para scripts e correções manuais | Mudá-las exige migração. [Modelo](DATABASE.md#modelo-de-dados) |
| Um papel do PostgreSQL por processo | Um defeito na API não alcança a estrutura, a fila nem outros bancos | Cinco senhas e um passo de preparação. [Matriz](DATABASE.md#papéis-e-permissões) |
| Empresa filtrada no banco e no código | Um filtro esquecido em uma consulta não mostra dados de outra empresa | Toda consulta precisa de contexto e custa a conferência do vínculo. [Limites](ACCESS.md#limites-desta-proteção) |
| Um vínculo só nasce em uma função do banco, com o código do convite | Uma rota com defeito não consegue pôr alguém em uma empresa | Parte da regra fica em PL/pgSQL, mais difícil de depurar; os testes rodam no PostgreSQL real. [Funções](ACCESS.md#como-um-vínculo-nasce) |
| Sessão opaca no banco, e não um JWT | Encerrar uma sessão vale na requisição seguinte, em qualquer processo | Uma consulta a mais por requisição. [Desenho](SESSIONS.md) |
| Rotas classificadas em uma tabela, conferida ao iniciar | Uma rota esquecida impede o início, em vez de ficar aberta sem ninguém ver | Uma rota nova pede uma linha a mais, e a verificação depende de um nome interno do FastAPI |
| Argon2id com `argon2-cffi` | Biblioteca consolidada, com a implementação de referência do algoritmo; formato que guarda os próprios parâmetros | Quatro pacotes a mais. A `hashlib.scrypt` do Python evitaria a dependência, mas a OWASP prefere Argon2id |
| Convites emitidos no terminal, com senha a cada comando | Entrega o cadastro sem antecipar uma sessão improvisada | Menos prático; desde a 4.4, a página faz o mesmo |
| A API inicia sem o banco | A página abre e explica a falha, e volta sozinha com ele | `/ready` precisa ser consultado para saber do banco |
| Uma dependência global confere a sessão | Uma rota nova já nasce protegida | Uma consulta a mais até onde não faria falta |
| Um endereço só, `bling-ai.localhost` | O cookie da sessão não vai para outros programas em `127.0.0.1` | O Windows PowerShell não resolve esse nome; o `curl.exe`, sim |
| Interface sem framework | Poucas telas; nenhum build e nenhuma dependência em execução | Mantida na entrega 5. Reavaliar se surgir uma tela com muito estado compartilhado |
| Host e origem conferidos | Outro site aberto no navegador poderia agir com o cookie da pessoa | Um cliente que não seja o navegador precisa informar a origem |

## Experimentos

`experiments/pos_monitoring/` é a prova de viabilidade da entrega 2: um processo à parte, com portas, configuração e autorização próprias. Só reaproveita de `app/` a proteção de Host e origem e a limpeza de logs; `app/` não importa nada dele. A aplicação principal continua restrita a `127.0.0.1:8000` e nunca recebe webhooks. Desenho e decisões em [POS_MONITORING.md](experiments/POS_MONITORING.md).

**Direção preliminar, depois da validação real parcial de 23/12/2026:** webhook para saber que algo mudou e REST para ler o detalhe. Serve de base para a entrega 8. Para a entrega 9, só se o vendedor estiver definido no início da venda, porque uma venda que o Bling ainda não salvou não aparece em nenhum dos dois. Evidências e alternativas em [POS_MONITORING_RESULTS.md](experiments/POS_MONITORING_RESULTS.md#decisões-arquiteturais-preliminares).

## Arquitetura planejada

Esta seção relaciona as entregas concluídas que fundamentam a evolução e o que ainda é planejado; o roadmap distingue o que já existe parcialmente. A ordem e os critérios estão no [ROADMAP.md](ROADMAP.md).

- **Entregas 4 e 5 (aceitas em 24/12/2026):** perfis, isolamento, convites, sessões, login, segundo fator, recuperação, permissões e gestão de acesso, interface responsiva e preferências pessoais implementados e validados com dados fictícios. [Acesso](ACCESS.md), [gestão](TEAM.md), [interface](INTERFACE.md) e [perfil](PROFILE.md). As validações físicas e os riscos antes de dados reais continuam no [roadmap](ROADMAP.md#5-interface-moderna-e-perfil-pessoal) e em [TECHNICAL_DEBT.md](TECHNICAL_DEBT.md).
- **Entrega 6 (em desenvolvimento):** a conexão por empresa, a autorização cifrada no banco, os vínculos e a tela de integrações estão implementados, sem aceite ainda. [Conexão](BLING.md), [vínculos](LINKS.md) e [integrações](INTEGRATIONS.md).
- **Entregas 10 e 11:** histórico, memória e um contrato comum para vários provedores de IA.
- **Entrega 16:** empacotamento, ambientes separados e hospedagem. A Azure é o destino pretendido.

A estrutura atual favorece essa evolução em três pontos: regras de negócio separadas do HTTP e do modelo, `ConnectionStore`, que separa a conexão de onde ela é guardada, e transporte HTTP substituível nos testes.
