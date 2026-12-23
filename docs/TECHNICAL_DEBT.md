# Dívida técnica

Limitações conhecidas em 23/12/2026. **Prioridade:** alta, se bloqueia o uso por outras pessoas ou uma próxima entrega; média, se causa erro ou custo em uso normal; baixa, se só encarece a manutenção. As entregas são as do [ROADMAP.md](ROADMAP.md).

Ao resolver um item, retire-o daqui; o histórico fica no Git. Os números não são reaproveitados.

| ID | Descrição | Impacto | Prioridade | Próxima ação | Entrega |
| --- | --- | --- | --- | --- | --- |
| DT-01 | A aplicação não tem login. A proteção é escutar só em `127.0.0.1` e conferir Host e origem | Quem alcança a porta lê os pedidos e gasta com o modelo | Alta | Não expor na rede antes da autenticação | 4 |
| DT-02 | Tokens e registro do cliente ficam só em memória | Reiniciar exige novo login no Bling | Alta | Persistir com proteção, renovação e revogação | 6.2 |
| DT-03 | A conexão usa variáveis globais (`_storage`, `_provider`, `_task`, `_attempt`) | Uma conta por processo; não suporta empresas nem vários processos. Se outra aba trocar a conta, esta só percebe na próxima verificação de status | Alta | Trocar por um objeto de conexão por empresa | 6.1 |
| DT-04 | Consumo do modelo não é medido, `POST /chat` não tem limite de uso e a chamada não define `max_output_tokens` | Gasto sem visibilidade nem teto | Alta | Registrar tokens por chamada e aplicar limites antes de abrir a outras pessoas. Definir também um limite no painel da OpenAI | 11.3 |
| DT-05 | Cada chamada ao Bling abre uma sessão MCP nova. Na simulação foram 7 requisições HTTP por consulta e 35 para um total de 3 páginas | Totais lentos e mais perto de um limite de requisições | Média | Reaproveitar a sessão durante um total e medir com o Bling real | 7.3 |
| DT-06 | Não há nova tentativa nem espera após 429 ou 5xx, e o SDK MCP esconde o status HTTP: os dois viram a mesma mensagem | Uma oscilação interrompe o total, e a causa não aparece | Média | Capturar o status por um gancho do cliente HTTP e repetir leituras com espera e limite | 6.4 |
| DT-07 | O consentimento inclui `bling:write` | Um token vazado permitiria escrita | Média | Verificar se o Bling aceita só `bling:read`. Até lá, valem `READ_TOOLS` e uma conta com permissão restrita | 6.1 |
| DT-08 | `fetch_orders_page` e `compute_total` ficam nas rotas, e `chat_model` importa constantes de lá | Reusar os cálculos fora do HTTP exige depender das rotas | Média | Mover a orquestração para um módulo de serviço quando produtos e estoque entrarem | 7 |
| DT-09 | Situações vêm das transições; uma situação sem transição não aparece | O nome pode faltar. O total só depende de "Atendido" e falha de forma explícita | Média | Conferir com a conta e avaliar a consulta REST de situações | 7.1 |
| DT-10 | Não há detecção automática de mudança no contrato das ferramentas do Bling | Uma mudança só aparece como erro 502 no uso | Média | Comparar o catálogo lido na conexão com os campos usados | 6.4 |
| DT-11 | A qualidade das respostas do modelo real foi conferida com poucas perguntas | Erros de interpretação desconhecidos | Média | Criar perguntas com resultado esperado, executadas sob pedido | 11.4 |
| DT-12 | Endereço, porta e callback são fixos no código, e o servidor abre o navegador da própria máquina | Funciona só no uso local | Média | Tornar configurável e devolver a URL de autorização à página | 6.1 e 16.1 |
| DT-13 | `main` sem proteção e Dependabot desativado no GitHub | Merge possível sem verificações; alertas dependem do CI | Média | Ativar agora que a `main` está completa e o CI, aprovado. São configurações do proprietário | 1.4 |
| DT-14 | `requirements.txt` mistura dependências diretas e indiretas, sem *hashes*. `fastapi[standard]` traz pacotes de nuvem que a aplicação não usa | Atualização manual e instalação maior | Baixa | Separar diretas de travadas ao criar a imagem de produção | 16.1 |
| DT-15 | `Settings` (`bling_base_url`, `bling_access_token`), da antiga integração REST, não é usada pela aplicação | Confunde a leitura | Baixa | Remover, ou reaproveitar se o app REST for adotado | 6.1 |
| DT-16 | Os servidores simulados ficam dentro de arquivos de teste, e quatro desses arquivos estão fora do formatador | Dependência entre arquivos de teste | Baixa | Extrair para um módulo de apoio e formatar em um commit só de estilo | 3 |
| DT-17 | Logs são texto simples, sem identificador de requisição nem métricas | Difícil relacionar um erro a um uso | Baixa | Definir junto com a saúde técnica | 14.2 |
| DT-18 | O experimento do PDV guarda eventos, pareamentos e tokens só em memória | Reiniciar perde tudo e um evento repetido conta como novo | Média | Persistir se a ideia for adotada; não evoluir a versão atual | 8 |
| DT-19 | O limite de 3 consultas por segundo do Bling é da conta inteira, e cada integração controla só o próprio ritmo | Com 50 caixas simulados, o aviso levou até 28 s; o uso do experimento pode atrasar outras integrações | Média | Um só controle de ritmo por empresa, com prioridade | 6.4 e 8 |
| DT-20 | O experimento lê o Bling por REST e a aplicação, por MCP: duas autorizações e dois leitores de pedido | Regras podem divergir | Média | Escolher um caminho, ou um leitor comum. A validação real parcial favorece REST para eventos e detalhe | 6.1 |
| DT-21 | O painel do experimento não tem login, e o segundo computador depende de um túnel SSH | Não serve para uso contínuo | Média | Usar o login e o HTTPS da aplicação; retirar o experimento quando a decisão for tomada | 4 e 9 |
| DT-22 | Uma venda que o Bling ainda não salvou não gera evento nem aparece na API. Nos testes, ela só foi salva com o vendedor já escolhido; a causa não está provada | Se o vendedor for escolhido no fim, a sugestão chega tarde | Alta | Testar um login ligado ao cadastro de vendedor. [Detalhes](experiments/POS_MONITORING_RESULTS.md#pendências) | 2.3 e 9 |
| DT-23 | O tempo útil entre identificar a oportunidade e ainda poder oferecer o produto não foi medido | Um aviso rápido ainda pode ser inútil | Média | Medir em vendas reais antes de construir as sugestões | 2.2 e 9.3 |
