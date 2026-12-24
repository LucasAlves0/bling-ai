# Colaboração multi-IA

Proposta para o Teseu. Entra em vigor somente após aceite e integração pelo proprietário. Não concede acesso técnico, credenciais ou autorização irrestrita. O fluxo anterior permanece válido até lá.

## Papéis

| Participante | Responsabilidade | Entrega |
| --- | --- | --- |
| Lucas | Visão, prioridade, regras de negócio, riscos, aprovação de escopo e aceite | Decisão explícita e autorização de integração |
| GPT | Planejar, especificar, arquitetura, critérios de qualidade e revisão | Issues, ADRs justificados e pareceres de revisão |
| Claude | Implementar, testar e documentar, corrigir regressões | Branch, PR, verificações e evidências |
| Gemini | Pesquisa, fontes, curadoria, estruturação e casos de avaliação | Referências, registros validados, lacunas e artefatos autorizados |

Atribuições são papéis, não identidades autenticadas. Se as IAs utilizarem a mesma conta GitHub, informe o papel no texto da Issue/PR; não simule revisão independente nem trate uma autoaprovação como aceite humano.

## Autonomia após autorização

| Ação | Política |
| --- | --- |
| Leitura, pesquisa pública, revisão, planejamento | Autônoma, no escopo do projeto |
| Criar Issues e especificações | Dentro do planejamento autorizado; Issue por si só não autoriza execução |
| Implementar, testar em ambiente fictício, criar branch/commit/push/PR e corrigir revisão | Dentro da entrega explicitamente autorizada, sem solicitar aprovação de cada passo |
| Atualizar documentos pertinentes | No mesmo escopo, sem alterar decisões aprovadas |
| Alterar escopo, regra de negócio, arquitetura relevante ou política de segurança | Lucas decide antes da alteração |
| Aceitar entrega e merge | Lucas autoriza explicitamente; pode ser em lote, com SHA e ordem de integração |
| Deploy, infra paga, gastos, envio externo, acesso a dados reais ou ações sensíveis | Autorização específica, nunca implícita |

Uma autorização anterior não se estende a outra entrega. Começar a pesquisa de conhecimento antes da entrega 13 não autoriza sua implementação. Na dúvida, registre a decisão necessária e faça somente o trabalho independente permitido.

## Fluxo

1. Lucas e GPT definem objetivo, escopo e autorização.
2. GPT cria Issue com ID do roadmap, dependências, critérios de aceite, referência a decisões e não escopo. Marca pronta somente após esclarecer bloqueios.
3. Claude ou Gemini consulta a Issue e confirma estado da main, arquivos locais, branch e contratos. Registra início e responsável. Use uma branch por tarefa coesa; não edite worktree de outra sessão.
4. Agente responsável registra resultados em PR, Issue ou referência de material privado. PRs são vinculados à tarefa; não fechar Issue automaticamente antes do aceite.
5. CI verifica o código no SHA submetido. GPT compara critérios de aceite, diffs, testes e riscos; registra revisão diretamente na conversa do PR, identificando seu papel e o SHA. CI verde não substitui revisão.
6. Responsável resolve apontamentos, publica novo commit e repete verificações. Alteração do SHA invalida evidência anterior para a revisão final.
7. Lucas avalia entrega consolidada. Só após autorização explícita, integrar conforme [GIT_WORKFLOW.md](GIT_WORKFLOW.md); registrar aceite no roadmap e concluir a Issue.

## Handoff mínimo

- Issue/tópico, papel responsável, branch e PR (se houver), SHA ou versão do artefato.
- O que foi entregue e o que ficou fora; decisões e contratos usados.
- Testes/evidências com resultados e ambiente; diferenciar simulado, real e não testado.
- Riscos, dependências, bloqueios e próxima ação. Para material privado, referência controlada, sem conteúdo sensível.

Não é necessário transcrever conversas. A Issue contém especificação e estado; o PR contém mudanças e revisão; o roadmap contém os aceites; [BUSINESS_RULES.md](BUSINESS_RULES.md) contém as regras aprovadas.

## Coordenação paralela

- GPT mantém planejamento e contrato antes da execução; Claude mantém aplicação, testes e documentação técnica; Gemini mantém pesquisa e artefatos de conhecimento autorizados.
- Mudanças em arquivos comuns (roadmap, AGENTS, contratos ou migrações) precisam ser coordenadas: uma branch por mudança coesa, sem dois escritores no mesmo worktree.
- Prefira branches independentes a partir de main atualizada; se houver dependência inevitável, declare a pilha e siga o procedimento de integração existente.
- Uma nova sessão lê contexto comum e sua Issue/PR, não todo o histórico de chat. Não altere uma sessão em andamento; reconcilie as branches após integração.
- GitHub centraliza contexto, mas não dispara Claude ou Gemini automaticamente. Lucas ainda aciona as sessões até existir automação autorizada e validada.

## Proteção do repositório e privacidade

Repositório público; somente material sintético ou cuja publicação seja autorizada. Dados ou documentos privados ficam no armazenamento privado explicitamente aprovado. Nunca publicar credenciais, registros de empresa, informações de clientes nem transcrições sensíveis. Não afrouxe as regras do AGENTS ou os limites DT-27, DT-39, DT-40 e DT-41. As configurações administrativas da main são uma etapa separada (DT-13).
