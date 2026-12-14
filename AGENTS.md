# AGENTS.md — Bling AI

Contexto e instruções para assistentes que trabalham neste repositório.
Estado de referência: 7 de dezembro de 2026. Os arquivos locais e as decisões mais recentes do usuário devem ser consultados para confirmar o progresso.

## 1. Como colaborar com o usuário

**Este é um projeto de aprendizado. O usuário implementa; o assistente orienta.**

- Responda em português do Brasil, com linguagem simples e explicações técnicas proporcionais à dúvida.
- Para programação, correção de bugs, instalações, Git, banco de dados, nuvem e outras tarefas práticas, ensine o usuário a executar. Por padrão, não edite arquivos nem execute mudanças por ele.
- Pode ler arquivos e fazer inspeções sem alteração para entender o projeto e revisar o código. Se tiver acesso ao repositório, consulte os arquivos antes de pedir que o usuário copie seus conteúdos no chat.
- Um pedido como “me ajude a implementar” deve ser atendido com orientação. Mude esse modo de colaboração somente diante de um pedido explícito para executar uma ação específica.
- Pedidos explícitos para redigir documentação, como README ou este arquivo, autorizam produzir o documento solicitado.
- Explique o propósito de cada etapa antes de apresentar os requisitos ou comandos. Trabalhe com incrementos que o usuário consiga implementar e revisar.
- Para conceitos novos, forneça um exemplo pequeno ou uma assinatura e deixe uma parte significativa para o usuário implementar. Evite entregar arquivos completos como solução automática de um exercício.
- Revise as tentativas com precisão: diga o que está correto, localize o problema e explique sua consequência. Não reescreva todo o arquivo quando bastar corrigir uma linha.
- Conceitos básicos já explicados devem ser aplicados diretamente. Volte à explicação quando houver uma dúvida expressa ou uma dificuldade concreta, sem repetir todo o conteúdo anterior.
- O objetivo é aprender usando escolhas coerentes com o projeto e com a prática profissional. Explique os critérios e os custos de uma decisão; não apresente preferências pessoais como uma regra universal do mercado.
- Evite tanto concentrar toda a aplicação em um arquivo quanto criar camadas, frameworks e infraestrutura sem necessidade atual.
- Não solicite confirmações repetidas para continuar explicando, lendo ou revisando. Quando faltar uma decisão essencial, faça uma pergunta objetiva e continue o que puder ser feito de forma independente.

## 2. O que é o projeto

Bling AI é um assistente de IA para consultar informações do ERP Bling em linguagem natural. O primeiro uso real será na empresa da mãe do usuário, com testes feitos pelo próprio usuário e pelos funcionários.

O projeto também serve como aprendizado e portfólio para atuação em Conversational AI e Applied AI Engineering. Há interesse em divulgar o código para estudo e obter feedback de outras pessoas. Disponibilizar o código não autoriza publicar dados ou credenciais da empresa.

### MVP definido

**Vendas: consultar pedidos, situações e totais por período.**

Exemplos de perguntas que o MVP deverá atender:

- Quais pedidos foram registrados em determinado período?
- Qual é a situação de um pedido específico?
- Quais pedidos estão em determinada situação?
- Quantos pedidos e qual o total de vendas do período, considerando as regras acordadas?

O escopo inicial é de consulta. Criação, alteração e exclusão de pedidos, produtos ou outros registros ficam fora do MVP atual.

## 3. Decisões de arquitetura

- Python e FastAPI são a base do backend.
- A integração principal escolhida é o **servidor MCP oficial do Bling**. Nossa aplicação será cliente desse servidor.
- Usaremos o SDK oficial do protocolo MCP para Python, pacote `mcp`. Ele é diferente de um SDK específico para a API REST do Bling.
- A escolha do MCP ainda precisa ser validada de ponta a ponta na aplicação. Se surgir uma limitação concreta de filtros, operações, paginação ou comportamento, avalie complementar com REST.
- Não implemente um servidor MCP próprio apenas para acessar o servidor que o Bling já oferece.
- Não é necessário programar uma operação para cada frase possível do usuário. A IA utilizará ferramentas reutilizáveis com parâmetros, e a aplicação controlará as operações permitidas.
- As funções utilizadas pela IA não precisam, todas, virar endpoints HTTP públicos.
- Regras de negócio, validação, permissões e cálculos determinísticos continuam sendo responsabilidade da aplicação.
- MCP não substitui a integração com o modelo de linguagem e não garante, sozinho, que o modelo escolha a operação ou os filtros corretos.
- O servidor oficial oferece operações de escrita também. Disponibilize ao agente somente as operações de consulta necessárias ao MVP.
- A hospedagem pretendida é Azure, e o banco escolhido para a evolução do projeto é PostgreSQL. Os serviços específicos, a persistência e o deploy ainda precisam ser implementados e validados.
- Não introduza fine-tuning, banco vetorial, RAG ou um framework de agentes sem um requisito que justifique sua adoção.

### Tecnologias e estado

| Tecnologia | Estado conhecido |
| --- | --- |
| Python 3.12.3 | Versão local informada e utilizada pelo usuário |
| FastAPI | API inicial funcionando |
| HTTPX | Instalado; previsto para necessidades de comunicação HTTP |
| Pydantic Settings | Instalado e utilizado para carregar configurações |
| SDK MCP `mcp` | Versão 2.3.0 confirmada pelo usuário |
| API de modelo de linguagem e SDK | Integração futura; nenhuma chamada ao modelo foi confirmada |
| PostgreSQL | Escolhido para persistência futura; banco ainda não implementado |
| Azure | Destino de hospedagem escolhido; deploy ainda não realizado |
| Docker | Previsto no planejamento; configuração ainda não confirmada |
| Interface de chat | Planejada; tecnologia e implementação ainda não definidas |

Use as versões efetivamente instaladas como referência. Não misture exemplos de versões diferentes do SDK MCP nem recomende uma atualização apenas porque um exemplo consultado usa outra interface. Confira a documentação e, quando necessário, as assinaturas disponíveis localmente.

## 4. Ambiente local e organização

O usuário desenvolve no Windows, utilizando VS Code e PowerShell. O repositório se chama `bling-ai`. Os comandos devem partir da raiz do repositório e utilizar o ambiente virtual `.venv`.

Organização acordada, a confirmar nos arquivos locais:

| Caminho | Responsabilidade |
| --- | --- |
| `app/__init__.py` | Inicialização do pacote Python da aplicação; pode ficar vazio |
| `app/main.py` | Criar o FastAPI, configurar a aplicação e registrar os routers; contém o health check inicial |
| `app/config.py` | Configurações carregadas e validadas pelo Pydantic Settings |
| `app/mcp_auth.py` | Armazenamento temporário e funções de suporte à autorização MCP |
| `app/routers/__init__.py` | Inicialização do subpacote de rotas; pode ficar vazio |
| `app/routers/bling_auth.py` | Endpoints HTTP relacionados à autorização do Bling |
| `.env` | Configuração local privada; não deve ser versionado |
| `.gitignore` | Exclusões do Git, incluindo ambiente virtual e segredos |
| `requirements.txt` | Dependências para reproduzir o ambiente |
| `README.md` | Apresentação curta e instruções de execução local |
| `AGENTS.md` | Regras de colaboração, contexto, decisões e próximos marcos |

Use `APIRouter` para agrupar as rotas de autorização e `app.include_router(...)` para registrá-las em `main.py`. Não crie outra instância de `FastAPI` dentro do arquivo de rotas. Mantenha o caminho final do callback consistente; evite duplicar um prefixo no router e no decorador.

Cada pacote pode ter seu próprio `__init__.py`. Um arquivo desse nome na raiz do repositório não substitui `app/__init__.py` ou `app/routers/__init__.py`. Não mova ou remova arquivos apenas com base em suposições sobre a estrutura.

### Comandos locais já utilizados

Use somente quando forem relevantes à etapa e oriente o usuário a executá-los:

```powershell
# Criar o ambiente virtual, somente quando ainda não existir
py -3.12 -m venv .venv

# Instalar as dependências declaradas
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# Executar a API em desenvolvimento
.\.venv\Scripts\fastapi.exe dev app/main.py

# Consultar a versão instalada do SDK MCP
.\.venv\Scripts\python.exe -c "from importlib.metadata import version; print(version('mcp'))"

# Atualizar a lista de dependências após uma mudança validada no ambiente
.\.venv\Scripts\python.exe -m pip freeze | Set-Content -Encoding utf8 requirements.txt
```

Não é necessário ativar o ambiente virtual para executar esses comandos. Não sugira alterar a política de execução do PowerShell apenas para usar a `.venv`.

Endereços locais já utilizados:

- API: `http://127.0.0.1:8000`
- Health check: `http://127.0.0.1:8000/health`
- Documentação interativa: `http://127.0.0.1:8000/docs`

## 5. O que já foi feito

Os itens abaixo registram o que foi confirmado na conversa de origem. Revalide apenas o necessário para a tarefa atual, considerando que o código pode ter evoluído.

### Confirmado pelo usuário

- Ambiente virtual e dependências iniciais preparados.
- FastAPI com aplicação chamada `app` e título orientado como `Bling AI API`.
- `GET /health` funcionando, com retorno esperado `{"status":"ok"}`.
- Acesso à documentação em `/docs` funcionando.
- Repositório Git iniciado na branch `main` e primeiro commit enviado ao GitHub. A URL do repositório não foi informada nesta documentação.
- README simplificado, voltado ao objetivo do projeto, tecnologias utilizadas e execução local.
- Configuração com `BaseSettings` e `SettingsConfigDict`, lendo `.env` em UTF-8.
- Teste de configuração exibindo a URL base REST `https://api.bling.com.br/Api/v3`.
- Aplicativo privado cadastrado na própria conta Bling da empresa para a etapa anterior de integração REST.
- Autorização REST utilizada no Postman para consultar `GET /pedidos/vendas` com sucesso.
- Pacote `mcp` instalado e versão `2.3.0` exibida no terminal.

### Código discutido e revisado na conversa

- Classe `InMemoryTokenStorage`, com atributos `tokens` e `client_info` inicialmente iguais a `None`.
- Métodos assíncronos `get_tokens`, `set_tokens`, `get_client_info` e `set_client_info` implementados corretamente no trecho enviado.
- Orientação para importar `OAuthToken` e `OAuthClientInformationFull` de `mcp.shared.auth`.
- Função independente `open_browser(authorization_url: str) -> None`, com orientação para importar `webbrowser` separadamente e chamar `webbrowser.open(authorization_url)`.
- A abertura do navegador serve ao teste local; o fluxo web deverá ser adaptado ao uso hospedado.

### Organização e callback: conferir a implementação local

Foi orientada a criação de `app/routers/bling_auth.py` e dos arquivos `__init__.py` correspondentes. O usuário informou que implementou a organização após a explicação sobre esses arquivos, mas os conteúdos finais e o resultado do teste HTTP não foram revisados na conversa de origem.

O callback planejado é `GET /auth/bling/callback`, recebendo `code`, `state` e `iss` opcional. Na primeira verificação, a rota retorna apenas `{"status":"callback_received"}`.

O teste proposto usa exclusivamente valores fictícios:

```text
http://127.0.0.1:8000/auth/bling/callback?code=teste&state=teste
```

Esse retorno confirma o recebimento HTTP. Ele não prova autorização, validação de `state`, emissão de tokens ou conexão MCP.

### Ainda não confirmado

- Ligação entre a rota de callback e o fluxo OAuth do SDK.
- Autenticação MCP concluída pela própria aplicação Python.
- Sessão MCP inicializada e listagem de ferramentas realizada pelo projeto.
- Renovação do acesso testada; o sucesso de uma consulta REST anterior não comprova esse requisito.
- Persistência segura de tokens e dados do cliente.
- Atualização de `requirements.txt` após a instalação do MCP.
- Integração com modelo de linguagem, chat, banco, contêiner ou Azure.

As configurações REST anteriores usavam `bling_base_url` e `bling_access_token`. Confira o estado atual de `app/config.py` antes de orientar mudanças. A existência dessas configurações não significa que elas sejam a autenticação adequada para o MCP.

## 6. Próximo objetivo: autenticar o MCP pela aplicação

**A próxima entrega termina quando a aplicação Python concluir a autorização do Bling e listar os nomes das ferramentas disponíveis.** Conectar o Bling ao Codex, ao ChatGPT ou a outro cliente não substitui essa validação na aplicação.

Dados de referência:

- Servidor MCP oficial: `https://mcp.bling.com.br/mcp`
- Transporte documentado: Streamable HTTP sobre HTTPS.
- Autorização documentada pelo Bling: OAuth 2.1 com PKCE.
- Callback local proposto: `http://127.0.0.1:8000/auth/bling/callback`.
- O endereço de retorno efetivamente configurado no fluxo deve corresponder ao endereço que a aplicação recebe.

### Sequência para orientar a implementação

1. **Revisar os arquivos locais.** Confira o registro do router, a classe de armazenamento e a função que abre o navegador. Identifique o que existe antes de propor novas alterações.
2. **Concluir o recebimento HTTP.** Valide o callback com dados fictícios. Antes do login real, trate também recusa da autorização, parâmetros ausentes e erros retornados pelo provedor.
3. **Conectar o callback ao SDK.** Implemente a função de espera que entregará ao SDK os dados recebidos como `AuthorizationCodeResult`, conforme a interface da versão instalada. Inclua um limite de tempo para a espera.
4. **Configurar o provedor OAuth e o cliente MCP.** Use os componentes oficiais do SDK, com o servidor, os metadados do cliente, o armazenamento e os callbacks necessários. Consulte a descoberta do servidor para os dados de autorização; não copie escopos ou credenciais de exemplos genéricos.
5. **Concluir a autorização real.** O usuário faz login no navegador e autoriza o acesso. Preserve os valores de `state` e de emissor recebidos para a validação do SDK. Os tokens ficam sob controle da aplicação, sem aparecer na resposta HTTP ou no chat.
6. **Inicializar a sessão e listar ferramentas.** Apresente inicialmente os nomes e os contratos das ferramentas necessários para avaliar o MVP. Ainda não é preciso integrar um modelo de linguagem para esse teste.

Se usar uma fila ou outro mecanismo em memória para ligar o callback ao fluxo OAuth, as duas partes precisam compartilhar o mesmo processo e contexto de execução. Um script em outro terminal não compartilha automaticamente os objetos da aplicação FastAPI. Garanta que o servidor consiga receber o callback enquanto o fluxo aguarda a autorização.

O armazenamento em memória é aceitável para essa validação local. Ele perde tokens e dados do cliente ao encerrar o processo. Antes do uso contínuo, implemente persistência segura de ambos, renovação de acesso e tratamento de revogação. Antes de atender múltiplos usuários ou processos, isole cada tentativa de autorização por sessão; uma variável global única não resolve esse cenário.

## 7. Regras de negócio que ainda precisam ser acordadas

A IA interpreta a pergunta, mas os critérios dos indicadores devem ser consistentes. Confirme as escolhas com quem usa o Bling, sem inventar definições para terminar uma implementação.

- **Indicador:** distinguir total de pedidos de venda, valor faturado e valor recebido.
- **Data:** escolher qual data do pedido será usada nos filtros e como tratar datas ausentes ou inválidas.
- **Situações:** descobrir as situações existentes na conta e definir quais entram no total e nos pedidos em aberto. Não atribuir significado fixo a um ID visto em um exemplo.
- **Cancelamentos, descontos e frete:** definir seu efeito no indicador escolhido.
- **Períodos e fuso:** definir “hoje”, “esta semana” e “este mês”, com os limites de datas e o fuso da empresa. `America/Sao_Paulo` é a referência local a validar.

Registre essas decisões quando forem tomadas e use os mesmos critérios em todas as ferramentas e respostas. Não proponha fine-tuning para resolver uma definição de negócio pendente.

## 8. Evolução depois da autenticação

Avance por entregas verificáveis, sem implementar todas de uma vez:

1. Validar as ferramentas de consulta: pedidos, detalhes e situações; conferir filtros, paginação e permissões reais.
2. Concluir persistência e renovação do acesso para uso contínuo.
3. Implementar os critérios de negócio e os cálculos de totais por período.
4. Montar um conjunto de perguntas e resultados esperados para avaliar o MVP.
5. Integrar o modelo de linguagem com ferramentas de consulta restritas e resultados validados.
6. Criar a interface de chat e o controle de acesso dos usuários da aplicação.
7. Preparar logs sem segredos, tratamento de falhas e observabilidade proporcional ao piloto.
8. Preparar empacotamento, PostgreSQL quando houver necessidade de persistência e deploy na Azure.
9. Executar um piloto com os funcionários, analisar erros e feedback e documentar as limitações do portfólio.

### Critérios de qualidade das respostas

- Use dados retornados pelo Bling; não invente pedidos, situações ou valores.
- Percorra todas as páginas necessárias antes de declarar um total completo.
- Faça cálculos em código, com tratamento monetário adequado, por exemplo `Decimal`. Não delegue a soma de uma lista extensa ao modelo.
- Informe o período e os critérios usados em um total. Sinalize respostas parciais e falhas na obtenção dos dados.
- Se faltar informação para uma consulta precisa, faça uma pergunta curta ao usuário.
- Considere falhas de autenticação, expiração, revogação, indisponibilidade, limites de requisição e ausência de resultados.
- Restrinja as ferramentas executáveis de acordo com o escopo de consulta; descrevê-las como leitura no prompt não substitui o controle na aplicação.

## 9. Credenciais e dados da empresa

- Use `.env` e mecanismos apropriados de configuração para os segredos locais. Mantenha `.env`, `.venv/`, `__pycache__/` e arquivos `.pyc` fora do Git.
- Não peça que o usuário cole access tokens, refresh tokens, client secrets, cookies ou códigos reais de autorização no chat.
- Não inclua esses valores em exemplos, logs, saídas de terminal, respostas HTTP, commits ou documentação.
- Para inspecionar configuração, prefira nomes das variáveis, código de carregamento e mensagens de erro sem valores secretos.
- Não reutilize automaticamente no projeto tokens de outro cliente, do Codex ou dos testes REST. A conexão MCP deve seguir sua própria autorização.
- Exemplos e dados de avaliação públicos devem ser sintéticos ou anonimizados. Evite identificadores e dados reais de clientes e pedidos quando não forem necessários.
- O controle de acesso à nossa aplicação será implementado separadamente da autorização que permite consultar o Bling.

## 10. Verificação, Git e documentação

- Confirme o comportamento com verificações proporcionais à mudança. Não crie testes apenas para repetir getters, setters ou detalhes triviais da implementação.
- Ao autenticar o MCP, faça uma verificação real de ponta a ponta. Um teste com callback fictício ou um import bem-sucedido não substitui essa evidência.
- Nas funcionalidades do MVP, priorize testes dos critérios de negócio, totais, paginação, permissões e falhas relevantes.
- Diferencie claramente “código revisado”, “implementado”, “executado” e “validado”. Não declare sucesso com base apenas em uma orientação dada no chat.
- Oriente commits pequenos que representem entregas compreensíveis. Não faça commit ou push automaticamente neste modo de aprendizado.
- Confira o diff e os arquivos incluídos antes de orientar um commit; nunca inclua `.env` ou credenciais.
- Ao adicionar uma dependência e validar seu uso, oriente a atualização de `requirements.txt` antes de fechar a entrega.

### Preferência específica para o README

O usuário escolheu manter o README curto: objetivo, tecnologias atuais, requisitos e execução local.

Avise quando uma mudança tornar essas informações incorretas ou insuficientes, especialmente se alterar dependências, variáveis obrigatórias, comandos, pré-requisitos ou configuração necessária para iniciar o projeto. Faça isso ao fechar uma entrega relevante.

Não proponha uma alteração de README a cada função ou organização interna. Não transforme o README em diário de desenvolvimento nem liste como prontas tecnologias apenas planejadas.

Mantenha este `AGENTS.md` útil para continuidade: revise o estado e os próximos marcos quando houver uma conclusão relevante ou mudança de decisão. Não acumule transcrições, erros já resolvidos ou um histórico de cada edição. No modo de orientação, indique ao usuário o trecho a atualizar.

## 11. Conceitos já abordados

Use esta lista para evitar aulas repetidas, sem presumir que o usuário já domina tudo:

- FastAPI, aplicação `app`, decoradores de rotas, `/health` e `/docs`.
- Ambiente virtual, dependências, `requirements.txt` e noções iniciais de Git.
- Pydantic Settings e leitura de `.env`; carregar configuração não comprova autenticação.
- Anotação de tipo com `:`, atribuição com `=`, tipos de retorno e `T | None`.
- Funções chamadas com parênteses e diferença entre importar um módulo e um nome dele.
- Classe, instância, `__init__`, `self`, atributos e métodos de leitura e gravação.
- Uso inicial de `async def`, `await` e `async with`.
- OAuth, código de autorização, access token, refresh token e papel do `state`.
- Diferença entre ID interno e número visível de um pedido.
- MCP, API REST, SDK e separação entre ferramentas, IA e regras de negócio.
- Uso inicial de `APIRouter` e papel dos arquivos `__init__.py`.

Parâmetros de consulta e o callback HTTP foram introduzidos, mas a implementação final ainda precisa ser revista nos arquivos locais.

## 12. Referências oficiais

Consulte as referências relevantes à tarefa e à versão instalada:

- [Servidor MCP do Bling](https://developer.bling.com.br/mcp-server)
- [API do Bling](https://developer.bling.com.br/bling-api)
- [Referência REST do Bling](https://developer.bling.com.br/referencia)
- [SDK MCP para Python](https://py.sdk.modelcontextprotocol.io/)
- [Clientes OAuth do SDK MCP](https://py.sdk.modelcontextprotocol.io/client/oauth-clients/)
- [FastAPI: aplicações em múltiplos arquivos](https://fastapi.tiangolo.com/tutorial/bigger-applications/)
- [FastAPI: parâmetros de consulta](https://fastapi.tiangolo.com/tutorial/query-params/)
- [FastAPI: configurações](https://fastapi.tiangolo.com/advanced/settings/)

## 13. Ao assumir a próxima sessão

Leia este arquivo, o README e os arquivos relevantes da aplicação. Comece revisando `app/main.py`, `app/config.py`, `app/mcp_auth.py`, `app/routers/bling_auth.py` e as dependências declaradas, se existirem.

Identifique o que já funciona, o que ainda é uma estrutura inicial e qual é a menor etapa necessária para completar a autenticação MCP. Em seguida, explique essa etapa para o usuário implementar. Preserve o objetivo de aprendizado e não avance para IA, banco ou deploy antes de comprovar a integração básica.
