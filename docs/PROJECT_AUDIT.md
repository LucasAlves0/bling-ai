# Auditoria do projeto — entrega 1

Data: 22/12/2026. Base: commit `25e7023` mais o MVP (interface e totais, commit `95b0564`), na branch `chore/project-foundation`.

## Conclusão

A arquitetura é adequada para continuar. O monólito tem responsabilidades separadas, privacidade tratada no código e boa cobertura. A auditoria encontrou cinco defeitos pontuais, todos corrigidos com teste. O que bloqueia o uso por outras pessoas é conhecido: falta de login, autorização só em memória e consumo do modelo sem limite.

## Inventário funcional

**Tipos de evidência**

- **Auto:** testes automáticos, executados nesta sessão contra serviços simulados.
- **Navegador:** uso em um navegador real, com Bling e modelo simulados, nesta sessão ou na anterior.
- **Real:** validação do usuário com o Bling, e com a OpenAI quando indicado, em dezembro de 2026. A interface e os totais foram conferidos em 22/12/2026, depois da implementação, em um período; o usuário informou que estava tudo certo, sem registrar os números.

| Funcionalidade | Interface | Arquivos em `app/` | Evidência | Estado | Limitações |
| --- | --- | --- | --- | --- | --- |
| Health check | `GET /health` | `main.py` | Auto, Real | Implementado e validado | Não verifica dependências |
| Autorização OAuth no Bling | `/auth/bling/connect`, `status`, `callback` | `mcp_auth.py`, `bling_mcp.py`, `routers/bling_auth.py` | Auto, Real | Implementado e validado | Uma conta por processo |
| Renovação do acesso | interna | `bling_mcp.py` | Auto | Implementado e parcialmente validado | Nunca observada com o Bling real |
| Catálogo de ferramentas MCP | `GET /auth/bling/tools` | `bling_mcp.py` | Auto, Real | Implementado e validado | Lido só ao conectar |
| Restrição a ferramentas de leitura | interna | `bling_mcp.py` | Auto | Implementado e validado | O token ainda permite escrita (DT-07) |
| Pedidos por período, com paginação | `GET /pedidos/vendas` | `sales_orders.py`, `routers/sales_orders.py` | Auto, Navegador, Real | Implementado e validado | Filtra só por data |
| Detalhe do pedido | `GET /pedidos/vendas/{id}` | os mesmos | Auto, Navegador, Real | Implementado e validado | Busca pelo ID interno |
| Situações | `GET /pedidos/vendas/situacoes` | os mesmos | Auto, Navegador, Real | Implementado e validado | Situação sem transição não aparece (DT-09) |
| Totais por período | `GET /pedidos/vendas/total` | `sales_totals.py`, `routers/sales_orders.py` | Auto, Navegador, Real | Implementado e validado | Períodos longos ainda não medidos (DT-05) |
| Chat: listar pedidos | `POST /chat` | `chat_model.py`, `routers/chat.py` | Auto, Navegador, Real (poucas perguntas) | Implementado e parcialmente validado | Sem histórico nem períodos relativos |
| Chat: total do período | `POST /chat` | os mesmos | Auto, Navegador, Real (uma pergunta) | Implementado e parcialmente validado | Falta um conjunto variado de perguntas (DT-11) |
| Interface do navegador | `GET /` | `web.py`, `static/` | Auto, Navegador, Real | Implementado e validado | Uma pessoa, uso local |
| Logs sem segredos | interna | `log_safety.py` | Auto | Implementado e validado | Sem métricas (DT-17) |
| Proteção de Host e origem | todas as rotas | `http_security.py` | Auto, Navegador | Implementado e validado | Não substitui login |
| Integração REST com o Bling | — | `config.py` | — | Não implementado | Restaram só variáveis sem uso (DT-15). O teste no Postman foi externo à aplicação |
| Persistência de tokens | — | — | — | Não implementado | DT-02 |

Nenhuma funcionalidade ficou com defeito confirmado em aberto.

## Defeitos encontrados e corrigidos

| Prioridade | Defeito | Consequência | Correção |
| --- | --- | --- | --- |
| Alta | Host externo era aceito | Um site malicioso poderia usar *DNS rebinding* para ler pedidos pela API local | Só `127.0.0.1` e `localhost` são aceitos |
| Alta | Após um 401 passageiro, a reconexão dizia "sucesso", mas toda consulta seguia pedindo reconexão | Só reiniciar o servidor resolvia | O provedor OAuth é descartado junto com os tokens |
| Média | Com o log de acesso ligado, como em `fastapi dev`, `code` e `state` do callback iam para o terminal | Dados temporários da autorização expostos em log | A query string é removida do log de acesso |
| Média | Outro site podia acionar `POST /auth/bling/connect` | Abria o login do Bling sem o usuário pedir | Ações com origem de outro site recebem 403 |
| Baixa | Um valor absurdo vindo do ERP causava erro 500 no total | Falha sem explicação | O pedido é tratado como inválido, e o total, como incompleto |

Os quatro primeiros foram reproduzidos antes da correção, e os testes novos falham quando executados contra o código anterior.

## Segurança e privacidade

| Verificação | Resultado |
| --- | --- |
| Segredos nos arquivos versionáveis e no histórico | Nenhum encontrado, por busca de padrões conhecidos. O `.env` não foi aberto |
| `.env` ignorado pelo Git | Sim; agora também variações como `.env.local` |
| Proteção de segredos no GitHub | *Secret scanning* e *push protection* ativos |
| CORS | Desligado, como deve ser: nenhum outro site lê a API |
| Erros e logs | Mensagens fixas; textos dos provedores não aparecem |
| Dados pessoais | Contato, observações, etiqueta e vendedor são descartados antes da resposta |
| O que a OpenAI recebe | A mensagem digitada e o esquema das ferramentas, com `store=False` |
| Ferramentas pedidas pelo modelo | Só as duas previstas; qualquer outra é recusada antes do Bling |
| Dependências | Nenhuma vulnerabilidade conhecida, por `pip-audit` e `npm audit`, em 22/12/2026 |
| Riscos aceitos no uso local | Sem login (DT-01), sem limite de uso do modelo (DT-04) e escopo de escrita no token (DT-07) |

O usuário ainda pode digitar dados de clientes na pergunta, e eles iriam para a OpenAI. A interface avisa para não fazer isso.

## Git

No início da entrega, a `main` tinha só o health check, os PRs 1 a 3 estavam abertos em branches empilhadas e o MVP era trabalho local sem commit. Os PRs 1 a 5 entraram na `main` em 22/12/2026, com *merge commit* e sem perda de histórico. O fluxo daqui em diante está em [GIT_WORKFLOW.md](GIT_WORKFLOW.md).

**Versão de referência:** `main` em `a713558`, aceita pelo usuário em 22/12/2026. A tag `v0.1.0` deve ser criada depois do merge do registro de aceite.

## Verificações desta entrega

| Verificação | Antes | Depois |
| --- | --- | --- |
| Testes da API | 92 | 116 |
| Testes da interface | 11 | 23 |
| Cobertura da API | 97% | 99% |
| Cobertura da interface (linhas) | só `session.js`: 94% | dois arquivos: 99% |
| Lint e formatação | não havia | Ruff e Biome sem avisos |

- Os comandos do pipeline para a API passaram em Linux (Ubuntu, Python 3.12), em uma cópia sem `.env`. Os da interface passaram em uma cópia limpa no Windows.
- A suíte da API passou em três ordens aleatórias.
- O GitHub Actions foi aprovado nos PRs 4 e 5 em 22/12/2026, na [primeira execução do pipeline completo](https://github.com/LucasAlves0/bling-ai/actions/runs/51115187089), e depois na [`main`](https://github.com/LucasAlves0/bling-ai/actions/runs/51123971350).

## Pendências

- **Versão:** criar a tag `v0.1.0`.
- **Decisões de negócio:** quais situações formam "em aberto" e como definir "hoje" e "esta semana".

## Prontidão para as próximas entregas

- **Entrega 2 (Frente de Caixa): pronta para começar.** Exige um aplicativo no Bling para receber eventos, um endereço HTTPS de teste e acesso a dois computadores com caixa. O receptor deve ficar isolado desta aplicação.
- **Entrega 3 (banco de dados): pronta para começar.** O ambiente é reproduzível e o CI aceita um serviço PostgreSQL. O Docker Desktop está instalado, mas não estava em execução nesta sessão.
