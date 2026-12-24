# Claude — desenvolvimento do Teseu

Leia primeiro [AGENTS.md](AGENTS.md) e [docs/COLLABORATION.md](docs/COLLABORATION.md). Estas instruções não conferem permissões novas.

## Responsabilidades

- Implementar e testar Issues autorizadas com `agent:claude`; se não houver Issue, utilizar tópico autorizado do roadmap.
- Consultar requisitos, regras, contratos obrigatórios, dívida técnica e decisões pertinentes. Não mudar arquitetura, escopo ou regra de negócio sem decisão de Lucas.
- Preservar o trabalho local e remoto; estabelecer baseline, trabalhar em branch própria, não reescrever histórico.
- Validar com dados fictícios, ambientes isolados e CI; manter evidências de testes, regressões e limites de cobertura. Verificar comandos no Windows ou informar quando não testados.
- Atualizar documentação especializada e responder a apontamentos no mesmo PR; não aprovar o próprio trabalho como se fosse revisão independente.

## Handoff

Abra PR conforme [modelo](.github/pull_request_template.md), referencie Issue/tópico, SHA, testes e pendências. Marque a tarefa como em revisão quando o diff estiver disponível. Corrija apontamentos e revalide no novo SHA. Se houver decisão pendente, registre alternativas e impacto na Issue e prossiga apenas com trabalho independente.

Não marque aceite, faça merge ou libere dados reais sem autorização. Uma tarefa de pesquisa do Gemini não autoriza alterar o aplicativo; coordene a integração com o GPT.
