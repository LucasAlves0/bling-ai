# Arquitetura

Como o Bling AI funciona hoje e por que foi feito assim. O que ainda é plano está em [Arquitetura planejada](#arquitetura-planejada); as limitações, em [TECHNICAL_DEBT.md](TECHNICAL_DEBT.md).

## Visão geral

Um processo Python (FastAPI) serve a página, a API e as integrações. Outro, o worker, executa tarefas em segundo plano. Os dois usam o mesmo código e o mesmo PostgreSQL. O banco ainda não guarda nada do Bling: a autorização continua em memória, e pedidos, totais e chat funcionam sem ele.

```mermaid
flowchart LR
    N[Navegador<br>app/static] -->|mesma origem| R[Rotas<br>app/routers]
    P[PowerShell] --> R
    R --> V[Pedidos e totais<br>sales_orders · sales_totals]
    R --> C[Interpretação da pergunta<br>chat_model]
    V --> M[Cliente MCP<br>bling_mcp + READ_TOOLS]
    C -->|mensagem e esquema das ferramentas| O[(OpenAI)]
    M -->|OAuth, só leitura| B[(MCP oficial do Bling)]
    R -->|/ready| D[(PostgreSQL)]
    W[Worker<br>app/jobs] <-->|fila e resultados| D
```

## Componentes

| Caminho | Responsabilidade |
| --- | --- |
| `app/main.py` | Cria o FastAPI, instala as proteções e registra os routers |
| `app/config.py` | Configurações lidas do `.env` |
| `app/http_security.py` | Recusa Host externo e ações vindas de outro site |
| `app/log_safety.py` | Logs das bibliotecas sem mensagens brutas; log de acesso sem query string |
| `app/mcp_auth.py` | Tokens em memória e ligação entre o callback HTTP e o OAuth do SDK |
| `app/bling_mcp.py` | Sessão MCP, lista de ferramentas permitidas e mensagens de falha fixas |
| `app/tool_response.py` | Leitura comum das respostas das ferramentas MCP |
| `app/sales_orders.py` | Listagem, detalhe e situações: parâmetros e seleção de campos |
| `app/sales_totals.py` | Critérios e soma do total, com `Decimal` |
| `app/chat_model.py` | Esquema das ferramentas oferecidas ao modelo e chamada à OpenAI |
| `app/routers/` | Endpoints: validação de entrada, paginação e tradução de erros para HTTP |
| `app/runtime.py` | Loop de eventos compatível com o banco no Windows |
| `app/access/` | Perfis, permissões, empresa atual e trilha administrativa. Nenhuma rota usa ainda. [Detalhes](ACCESS.md) |
| `app/database/engine.py` | Conexões, transações, `/ready` e resposta HTTP para falhas do banco |
| `app/database/errors.py` | Erros do banco sem os valores que os causaram |
| `app/database/models.py` | Empresas, unidades, usuários, vínculos, trilha administrativa e resultados de tarefas |
| `app/database/migrations/` | Mudanças de estrutura, aplicadas à parte da API |
| `app/database/seed.py` | Dados fictícios de demonstração |
| `app/jobs/` | Fila, worker e linha de comando |
| `ops/server.py` | Prova de que o servidor é o deste projeto, exigida antes de qualquer operação administrativa |
| `ops/provision.py` | Papéis do PostgreSQL e o acesso de cada um |
| `ops/backup.py` | Backup, restauração, conferência e exclusão com prova de origem. A aplicação não importa nada de `ops/` |
| `app/web.py` | Serve a página e define seus cabeçalhos de segurança |
| `app/static/session.js` | Estado e chamadas da interface, sem acesso à página |
| `app/static/app.js` | Desenha o estado; textos do Bling entram como texto, nunca como HTML |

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

Os pedidos nunca são enviados ao modelo. Um argumento inválido, ou um ano que não aparece na mensagem, vira um pedido de esclarecimento e não chega ao Bling.

## Autorização do Bling

1. `POST /auth/bling/connect` inicia a conexão em segundo plano. Só essa ação pode abrir o navegador.
2. O SDK descobre o servidor, registra o cliente e gera `state` e PKCE.
3. `GET /auth/bling/callback` entrega o retorno apenas à tentativa cujo `state` confere; o SDK valida `state` e `iss` outra vez.
4. `GET /auth/bling/status` informa `idle`, `running`, `succeeded` ou `failed`, com etapa e mensagem fixa.

Um token expirado é renovado pelo SDK. Se o Bling recusar o acesso durante uma consulta, a aplicação descarta a autorização, volta o status para `idle` e responde 409, pedindo reconexão.

**Reconexão.** A nova autorização pode ser de outra conta, então nada da anterior é reaproveitado. No servidor, tokens e catálogo são descartados, e a recusa atrasada de uma consulta antiga não afeta a conexão nova. Na página, `session.js` numera as conexões: reconectar limpa resultados, detalhe, situações e avisos, e toda resposta confere se ainda pertence à conexão atual antes de mudar a tela. Isso vale mais que cancelar a requisição, porque uma resposta já recebida não pode ser cancelada.

## Falhas

| Situação | Resposta da API |
| --- | --- |
| Sem autorização, ou autorização em andamento | 409 |
| Host ou origem de outro site | 400 ou 403 |
| Parâmetro inválido | 422 |
| Pedido inexistente | 404 |
| Bling com erro, fora do ar ou com resposta inesperada | 502 |
| Tempo esgotado no Bling ou no modelo | 504 |
| Modelo sem configuração, sem saldo ou com limite de uso | 503 |
| Banco indisponível | 503, só nas rotas que dependem dele |
| Banco recusou a operação | 409, 422 ou 500, com um [código de ocorrência](DATABASE.md#erros-sem-dados) |
| Total interrompido depois da primeira página | 200 com `completo: false` |

As mensagens são escritas pela aplicação. Textos do Bling, da OpenAI e do PostgreSQL não voltam na resposta nem vão para o log.

## Decisões

| Decisão | Motivo | Alternativa e custo |
| --- | --- | --- |
| Monólito modular | Uma pessoa mantém o projeto; um processo é simples de executar e depurar | Microsserviços trariam rede, deploy e observabilidade sem necessidade atual |
| MCP oficial do Bling | Autorização e ferramentas prontas, sem cadastrar aplicativo | A API REST fica como complemento se o MCP não atender um requisito |
| Ferramentas permitidas em código (`READ_TOOLS`) | O consentimento inclui escrita; só a aplicação consegue garantir a leitura | Pedir "só leitura" no prompt não é um controle |
| O modelo propõe, a aplicação valida e calcula | Resultado verificável, menos tokens e nenhum dado de pedido no provedor | Devolver os pedidos ao modelo daria respostas mais livres, com custo e risco de erro |
| `Decimal` e todas as páginas | Dinheiro não tolera erro binário nem soma parcial apresentada como total | — |
| PostgreSQL também para a fila | Um serviço a menos para operar, e a tarefa entra na mesma transação do dado | Redis ou RabbitMQ aguentam mais volume, que uma loja não tem. [Comparação](WORKER.md#por-que-o-procrastinate) |
| Regras de integridade no banco | Valem também para scripts e correções manuais | Mudá-las exige migração. [Modelo](DATABASE.md#modelo-de-dados) |
| Um papel do PostgreSQL por processo | Um defeito na API não alcança a estrutura, a fila nem outros bancos | Cinco senhas e um passo de preparação. [Matriz](DATABASE.md#papéis-e-permissões) |
| Empresa filtrada no banco e no código | Um filtro esquecido em uma consulta não mostra dados de outra empresa | Toda consulta precisa de contexto e custa a conferência do vínculo. [Limites](ACCESS.md#limites-desta-proteção) |
| A API inicia sem o banco | O que já funcionava não ganha um novo ponto de falha | `/ready` precisa ser consultado para saber do banco |
| Interface sem framework | Duas telas; nenhum build e nenhuma dependência em execução | Reavaliar na entrega 5 |
| Host e origem conferidos | Sem login, outro site aberto no navegador poderia ler ou acionar a API local | Não substitui a autenticação da entrega 4 |

## Experimentos

`experiments/pos_monitoring/` é a prova de viabilidade da entrega 2: um processo à parte, com portas, configuração e autorização próprias. Só reaproveita de `app/` a proteção de Host e origem e a limpeza de logs; `app/` não importa nada dele. A aplicação principal continua restrita a `127.0.0.1:8000` e nunca recebe webhooks. Desenho e decisões em [POS_MONITORING.md](experiments/POS_MONITORING.md).

**Direção preliminar, depois da validação real parcial de 23/12/2026:** webhook para saber que algo mudou e REST para ler o detalhe. Serve de base para a entrega 8. Para a entrega 9, só se o vendedor estiver definido no início da venda, porque uma venda que o Bling ainda não salvou não aparece em nenhum dos dois. Evidências e alternativas em [POS_MONITORING_RESULTS.md](experiments/POS_MONITORING_RESULTS.md#decisões-arquiteturais-preliminares).

## Arquitetura planejada

Nada desta seção existe hoje. A ordem e os critérios estão no [ROADMAP.md](ROADMAP.md).

- **Entrega 4:** a base de perfis e isolamento já existe; faltam login, convites e as permissões aplicadas nas rotas. [Plano](ACCESS.md#como-as-funções-atuais-receberão-a-proteção).
- **Entrega 6:** autorização por empresa, protegida e persistente, no lugar das variáveis globais.
- **Entregas 10 e 11:** histórico, memória e um contrato comum para vários provedores de IA.
- **Entrega 16:** empacotamento, ambientes separados e hospedagem. A Azure é o destino pretendido.

A estrutura atual favorece essa evolução em três pontos: regras de negócio separadas do HTTP e do modelo, `InMemoryTokenStorage` com a interface que o SDK exige (basta outra implementação) e transporte HTTP substituível nos testes.
