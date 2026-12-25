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
| Pedidos por período, com paginação | `GET /pedidos/vendas` | `sales_orders.py`, `sales_service.py` | Auto, Navegador, Real | Implementado e validado | O filtro por situação (7.2) só com o Bling simulado (DT-48) |
| Detalhe do pedido | `GET /pedidos/vendas/{id}` | os mesmos | Auto, Navegador, Real | Implementado e validado | Busca pelo ID interno |
| Situações | `GET /pedidos/vendas/situacoes` | os mesmos | Auto, Navegador, Real | Implementado e validado | Situação sem transição não aparece (DT-09) |
| Totais por período | `GET /pedidos/vendas/total` | `sales_totals.py`, `sales_service.py` | Auto, Navegador, Real | Implementado e validado | Valor médio e cobertura (7.3) só com o Bling simulado. Períodos longos não medidos (DT-05) |
| Comparação de períodos e datas relativas | `/pedidos/vendas/comparacao`, `/pedidos/vendas/periodos` | `sales_service.py` | Auto | Implementado, em revisão (7.3) | As datas relativas esperam a definição do proprietário |
| Produtos, preço e estoque por unidade | `/produtos`, `/equipe/vinculos/depositos` | `app/products/`, migração `0027` | Auto, com fonte simulada | Implementado, em revisão (7.4); **sem ligação com o Bling** | Nenhum contrato real lido (DT-49) |
| Vendas do caixa | `/eventos/bling/{origem}`, `/operacoes` | `app/pos/`, `routers/events.py`, `routers/operations.py`, migrações `0028` a `0031` | Auto, Navegador (demonstração) | Implementado, em revisão (8.1 a 8.4) | Só com avisos simulados. Falta a 8.5 |
| Sugestões de venda | `/sugestoes`, `/sugestoes/regras` | `app/offers/`, `routers/offers.py`, `routers/offer_rules.py`, migrações `0032` a `0036` | Auto, Navegador (demonstração) | Implementado, em revisão (9.1 a 9.5) | Avisos do navegador nunca testados com o Chrome real (DT-50). Falta a 9.6 |
| Conversas, memória e resposta em partes | `/conversas`, `/memoria`, `/conversa-temporaria` | `assistant/`, `routers/conversations.py`, migrações `0041` e `0042` | Auto, Navegador (demonstração) | Implementado, em revisão (10.1 a 10.5) | Nenhum modelo real. O prazo de guarda é uma decisão pendente |
| Provedores, modelos e orçamento | `/assistente/…` | `assistant/`, `routers/assistant.py`, migrações `0043`, `0044`, `0055` e `0056` | Auto, com provedores simulados | Implementado, em revisão (11.1 a 11.4) | Preços e qualidade nunca conferidos com um provedor real |
| Fotos e documentos | `/conversas/{id}/anexos`, `/anexos/{id}/…` | `attachments/`, `routers/attachments.py`, migrações `0045` a `0048` | Auto, Navegador (demonstração) | Implementado, em revisão (12.1 a 12.4) | Desligados: faltam um analisador de ameaças e o isolamento na hospedagem (DT-52) e um leitor de imagens (DT-53) |
| Painel, alertas e controles | `/painel/…` | `insights/`, `routers/panel.py`, `routers/alerts.py`, migrações `0049` a `0054` | Auto, Navegador (demonstração) | Implementado, em revisão (14.1 a 14.5) | Metas, queda de vendas e estoque baixo dependem de decisões ou de uma fonte |
| Chat: listar pedidos | `POST /chat` | `chat_model.py`, `routers/chat.py` | Auto, Navegador, Real (poucas perguntas) | Implementado e parcialmente validado | Sem histórico nem períodos relativos |
| Chat: total do período | `POST /chat` | os mesmos | Auto, Navegador, Real (uma pergunta) | Implementado e parcialmente validado | Falta um conjunto variado de perguntas (DT-11) |
| Interface do navegador | `GET /` | `web.py`, `static/` | Auto, Navegador, Real | Implementado e validado | Uma pessoa, uso local |
| Logs sem segredos | interna | `log_safety.py` | Auto | Implementado e validado | Sem métricas (DT-17) |
| Proteção de Host e origem | todas as rotas | `http_security.py` | Auto, Navegador | Implementado e validado | Não substitui login |
| Integração REST com o Bling | — | `config.py` | — | Não implementado | Restaram só variáveis sem uso (DT-15). O teste no Postman foi externo à aplicação |
| Vínculos com o Bling e computadores | `/equipe/vinculos`, `/equipe/computadores`, `/sessao/computador` | `access/links.py`, `access/computers.py`, `integrations/destination.py`, migração `0023` | Auto | Implementado, em revisão (6.3) | Nenhum código real conferido. Pedidos por unidade bloqueados (DT-45) |
| Persistência de tokens | `/auth/bling/disconnect` | `integrations/`, migração `0022` | Auto | Implementado, em revisão (6.2) | Só com o Bling simulado |
| Regras de negócio em versões | `/regras` | `business_rules/`, `routers/business_rules.py`, migração `0026` | Auto | Implementado, em revisão (7.1) | Pedidos em aberto e períodos relativos esperam a decisão do proprietário |
| Situação das integrações, novas tentativas, ritmo e contrato | `/integracoes`, `/integracoes/bling/verificacao` | `routers/integrations.py`, `integrations/catalog.py`, `integrations/resilience.py`, migração `0024` | Auto | Implementado, em revisão (6.4) | Só com o Bling simulado. Limite real não medido (DT-19) |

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
| Riscos aceitos no uso local | Sem login (resolvido na entrega 4), sem limite de uso do modelo (DT-04) e escopo de escrita no token (DT-07) |

O usuário ainda pode digitar dados de clientes na pergunta, e eles iriam para a OpenAI. A interface avisa para não fazer isso.

## Git

No início da entrega, a `main` tinha só o health check, os PRs 1 a 3 estavam abertos em branches empilhadas e o MVP era trabalho local sem commit. Os PRs 1 a 5 entraram na `main` em 22/12/2026, com *merge commit* e sem perda de histórico. O fluxo daqui em diante está em [GIT_WORKFLOW.md](GIT_WORKFLOW.md).

**Versão de referência**, com o papel de cada commit:

| Commit | Papel |
| --- | --- |
| `a713558` | Merge do PR 5: implementação da entrega 1, aceita pelo usuário em 22/12/2026 |
| `a47858c` | Registro do aceite na documentação |
| `acd0d31` | Merge do PR 6, que levou o aceite à `main`. É o alvo da tag anotada `v0.1.0`, criada em 22/12/2026 |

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

## Correções depois do aceite

Uma revisão independente do código publicado apontou quatro pontos. Os defeitos foram reproduzidos com testes que falhavam antes da correção. Versão proposta: `v0.1.1`.

| Ponto | Consequência | Correção |
| --- | --- | --- |
| Reconectar mantinha na tela pedidos, totais, detalhe e avisos da conexão anterior, e uma resposta atrasada podia trazê-los de volta | Dados de uma conta poderiam aparecer depois de autorizar outra | Cada conexão tem um número; reconectar limpa tudo, e respostas de outra conexão são ignoradas |
| Um inteiro com centenas de dígitos no total causava `OverflowError` | Erro 500 no lugar de total incompleto | O limite é comparado sem converter para `float` |
| O README mandava copiar `.env.example` por cima do `.env` | Perda das chaves já configuradas | O comando só cria o arquivo se ele não existir |
| A criação da tag `v0.1.0` constava como pendente | Documentação desatualizada | Tabela acima |

A verificação do backend no primeiro ponto encontrou mais três defeitos, também corrigidos com teste: o status seguia `succeeded` depois de o Bling recusar o acesso; o catálogo de ferramentas anterior continuava disponível após uma reconexão que falhou; e a recusa atrasada de uma consulta antiga apagava a autorização nova.

| Verificação | Antes | Depois |
| --- | --- | --- |
| Testes da API | 116 | 123 |
| Testes da interface | 23 | 33 |
| Cobertura da API | 99% | 99% |
| Cobertura da interface (linhas) | 99,50% | 99,54% |

Pisos de cobertura mantidos: 95% e 90%. Tudo foi verificado com dados simulados; a troca real de conta no Bling não foi testada.

## Pendências

- **Decisões de negócio:** quais situações formam "em aberto" e como definir "hoje" e "esta semana".

## Prontidão para as próximas entregas

- **Entrega 2 (Frente de Caixa): pronta para começar.** Exige um aplicativo no Bling para receber eventos, um endereço HTTPS de teste e acesso a dois computadores com caixa. O receptor deve ficar isolado desta aplicação.
- **Entrega 3 (banco de dados): pronta para começar.** O ambiente é reproduzível e o CI aceita um serviço PostgreSQL. O Docker Desktop está instalado, mas não estava em execução nesta sessão.
