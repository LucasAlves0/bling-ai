# Entrada, saída e proteção das rotas

Como uma pessoa entra no Teseu, o que ela alcança depois e como sai. São as entregas 4.2.2 a 4.4, validadas só com dados fictícios, com o Bling, a OpenAI e o e-mail simulados.

O ciclo de vida da sessão, os prazos e as travas do banco estão em [SESSIONS.md](SESSIONS.md). Perfis, convites e isolamento, em [ACCESS.md](ACCESS.md).

| Existe | Ainda não |
| --- | --- |
| Entrar com e-mail e senha, escolher e trocar de empresa, confirmar a senha de novo, sair e sair de todos os aparelhos | — |
| [Recuperar e trocar a senha](ACCOUNT_SECURITY.md#recuperar-o-acesso) | — |
| [Trocar o próprio e-mail](TEAM.md#trocar-o-próprio-e-mail) e encerrar cada sessão | — |
| E-mail comprovado antes de alcançar qualquer empresa | — |
| [Segundo fator](ACCOUNT_SECURITY.md), obrigatório para proprietário, administrador e gerente | — |
| Todas as rotas exigem o que a [tabela](SESSIONS.md#classificação-das-rotas) diz | — |
| Pedidos, totais, chat e Bling [conforme o perfil](ACCESS.md#como-uma-operação-é-autorizada) (4.3) | Pedidos por unidade, para gerentes e vendedores (6) |
| [Uma conexão com o Bling por empresa](BLING.md), presa à sessão que a começou (6.1), com a autorização cifrada no banco (6.2) | — |

## O endereço

A página abre em **`http://bling-ai.localhost:8000`**. O Chrome sabe que nomes terminados em `.localhost` são este computador, então não é preciso mudar nada no Windows. A API continua escutando só em `127.0.0.1`.

| Em `http://127.0.0.1:8000` | Resposta |
| --- | --- |
| `/`, `/convite`, `/docs` | Leva para o endereço novo |
| `/auth/bling/callback`, `/health` e `/ready` | Funcionam: o callback está registrado assim no Bling |
| Qualquer outra rota | `421`, com o endereço certo na mensagem |

O motivo é o cookie. Ele pertence a um nome, e não a uma porta: em `127.0.0.1`, iria também para outros programas deste computador ([detalhes](SESSIONS.md#cookie-e-endereço-local)).

O `curl.exe` conhece esse nome; o `Invoke-RestMethod` do Windows PowerShell, não.

## Entrar

```mermaid
sequenceDiagram
    actor U as Pessoa
    participant N as Página
    participant A as API
    participant P as PostgreSQL
    U->>N: e-mail e senha
    N->>A: POST /sessao
    A->>A: há vaga para calcular uma senha?
    A->>P: begin_sign_in: reserva a tentativa
    P-->>A: espera, ou o hash guardado e a hora
    A->>A: confere com Argon2id, sem transação aberta
    alt senha errada ou conta inexistente
        A->>P: refuse_password: conta, registra e define a espera
        A-->>N: 401, a mesma frase para todos os casos
    else senha certa
        A->>P: open_session: confere tudo de novo, encerra a sessão anterior deste navegador e abre outra
        A-->>N: cookie novo, e só a etapa no corpo
        N->>A: GET /sessao
        A-->>N: nome, empresa, empresas possíveis e o que pode usar
    end
```

- **O servidor define quem é a pessoa.** O pedido só traz e-mail e senha. Nome, perfil e empresa vêm do banco.
- **O código da sessão só existe no cookie.** Nunca aparece no corpo, no endereço, no log, no `localStorage` nem no `sessionStorage`.
- **Cada entrada cria um código novo.** Um código que já estava no navegador nunca vira uma sessão.
- **A sessão anterior deste navegador termina junto**, mesmo que seja de outra pessoa. As de outros aparelhos continuam. Uma senha errada não encerra nada.
- **Com uma só empresa, a pessoa entra direto.** Com várias, escolhe. Sem nenhuma, entra, vê a explicação e só consegue sair.

### Tentativas

| Recusas seguidas | Espera até a próxima |
| --- | --- |
| 1 e 2 | Nenhuma |
| 3 | 15 s |
| 4, 5, 6… | 30 s, 1 min, 2 min… dobrando |
| 9 em diante | 15 min |

- **Só uma recusa comprovada conta.** Antes do cálculo, a tentativa é *reservada*; depois, vira recusa ou é apagada pela entrada. Se o banco ou a API cair no meio, a reserva vence sozinha em 30 segundos, e nada conta contra a pessoa.
- **As reservas também seguram pedidos simultâneos.** Até três conferências correm juntas; depois da terceira recusa, uma por vez. Sem isso, mil pedidos ao mesmo tempo seriam mil palpites sem espera.
- **A recusa é gravada antes de a pessoa ouvir "senha incorreta".** Se a gravação falhar, a resposta é um erro temporário. Do contrário, uma queda do banco daria palpites de graça.
- **Todas as contas respondem igual:** inexistente, bloqueada, sem senha ou com a senha errada têm a mesma frase, o mesmo código e as mesmas esperas, e custam o mesmo cálculo.
- **Entrar e confirmar a senha têm contagens separadas.** Quem erra de propósito na página de entrada não impede quem já entrou de confirmar a própria senha.
- **A espera vence em 24 horas; a contagem da credencial, não.** `consecutive_refusals` só zera com a senha certa. Ao chegar a 100, a senha é [suspensa](ACCOUNT_SECURITY.md#tentativas-demais), e só a recuperação a devolve.
- **Dois cálculos por vez**, com 16 na fila. O resto recebe 503 e "tente de novo", sem gastar tentativa.

**O [limite por origem](ACCOUNT_SECURITY.md#limite-por-origem) existe, mas fica desligado** até haver um proxy conhecido (DT-40).

O projeto usa o NIST SP 800-63B-4 como referência e não declara conformidade.

## Confirmar o e-mail

A senha certa prova que alguém conhece a senha, e não que o endereço é seu. Sem essa prova, quem convida poderia criar a conta no lugar da convidada, e a recuperação de senha iria para a caixa de um estranho.

| Quem | Como comprova |
| --- | --- |
| Primeiro proprietário e pessoas convidadas | Aceitando o convite. O código só foi para aquela caixa, então não há segunda mensagem |
| Contas de antes da 4.2.3 | Entram com a senha e param na etapa `email`, até usar um link pedido ali |

```mermaid
sequenceDiagram
    actor U as Pessoa
    participant N as Página
    participant A as API
    participant P as PostgreSQL
    participant W as Worker
    U->>A: senha certa
    A-->>N: etapa email: só o endereço, sem nome nem empresas
    U->>A: POST /sessao/email/envio
    A->>P: pedido e tarefa, na mesma transação
    W->>U: mensagem com o link
    U->>N: abre o link, aqui ou em outro navegador
    N->>N: tira o código do endereço; não confirma nada
    opt sem sessão neste navegador
        U->>A: entra com a senha
    end
    U->>A: clica em confirmar: POST /sessao/email/confirmacao
    A->>P: prove_email: o código é desta pessoa e deste endereço?
    P-->>A: comprovado, com código de sessão novo
```

- **O link sozinho não abre nada.** Ele precisa da sessão da mesma pessoa. Se alguém criou uma conta com o seu e-mail, abrir a mensagem não confirma a conta dessa pessoa.
- **Abrir não é confirmar.** Programas de e-mail abrem links sozinhos. Só o clique no botão usa o código.
- **O código sai do endereço imediatamente** e fica só na memória da página. Recarregar a perde: abra de novo a mensagem.
- **Vale 24 horas, uma vez, para um endereço.** Pedir outro link invalida o anterior, e mudar o e-mail apaga a comprovação e os links.
- **Uma confirmação por minuto e dez mensagens por dia** para cada endereço.
- **Uma resposta perdida não é repetida sozinha.** A página pergunta ao servidor em que etapa a pessoa está, e a resposta mostra se deu certo.

## Escolher e trocar de empresa

```mermaid
sequenceDiagram
    participant N as Página
    participant A as API
    participant P as PostgreSQL
    N->>A: POST /sessao/empresa, com a empresa desejada
    A->>P: choose_company, com o código atual e um novo
    alt vínculo ativo, e senha conferida depois da última mudança
        P-->>A: ready
        A-->>N: cookie novo, no lugar do anterior
        N->>N: limpa a tela
        N->>A: GET /sessao
    else o vínculo mudou depois da senha
        A-->>N: 403 confirmar_senha
        N->>N: pede a senha
    else sem acesso, ou empresa que não existe
        A-->>N: 403, a mesma frase
    end
```

A empresa é o único identificador que o navegador escolhe, e o banco confere o vínculo. O prazo total da sessão não recomeça.

**As outras abas não agem na empresa nova sem perceber.** Cada pedido diz [em que empresa a aba está](SESSIONS.md#em-que-empresa-a-aba-está), e o servidor recusa o que ficou para trás, mesmo que a pessoa volte à primeira.

**A tela da empresa anterior sai antes de a nova chegar.** Se a leitura da nova falhar, a página mostra o erro, e não os dados antigos.

## Confirmar a senha de novo

Acontece quando a pessoa entra em uma empresa em que o vínculo mudou depois do login, por exemplo com uma promoção ([a regra](SESSIONS.md#entrar-em-uma-empresa-depois-de-uma-mudança)).

```mermaid
sequenceDiagram
    actor U as Pessoa
    participant A as API
    participant P as PostgreSQL
    U->>A: POST /sessao/confirmacao: senha e empresa
    A->>P: begin_reauthentication, com o código do cookie
    P-->>A: o e-mail e o hash de quem está nesta sessão
    A->>A: confere com Argon2id
    A->>P: open_session, no lugar desta sessão
    alt a sessão ainda estava aberta
        P-->>A: sessão nova: outro código e outro prazo
    else a pessoa saiu durante a conferência
        P-->>A: ended
        A-->>U: 401: a saída vence
    end
```

- **A pessoa vem da sessão, não do pedido.** Não há campo de e-mail: a senha de outra pessoa não serve.
- **É uma sessão nova, e não a antiga prolongada.** Uma senha errada não muda nada nem conta como atividade.
- **Quem saiu durante a conferência continua fora.** Sem essa exigência, a resposta atrasada reabriria a sessão que acabou de ser encerrada.

## Sair, com várias abas

As abas dividem o cookie. Os problemas aparecem quando as respostas chegam fora de ordem.

```mermaid
sequenceDiagram
    participant A as Aba 1
    participant T as Trava do navegador
    participant S as Servidor
    participant B as Aba 2
    A->>T: quero mexer no cookie
    T-->>A: sua vez
    A->>A: tira os dados da tela
    A->>S: POST /sessao/saida
    B->>T: quero entrar
    Note over B,T: a aba 2 espera
    S-->>A: encerrada, e apaga o cookie
    A->>T: terminei
    A-->>B: aviso: algo mudou
    T-->>B: sua vez
    B->>S: POST /sessao
    S-->>B: cookie novo, que ninguém mais apaga
```

| Situação | O que acontece |
| --- | --- |
| Sair | Os dados deixam a tela na hora. "Você saiu" só aparece depois da resposta do servidor |
| O servidor não responde | "Não foi possível confirmar". O cookie continua, para a pessoa tentar de novo |
| Repetir a saída | Não é um erro, e não cria outro registro |
| Outra aba aberta | Recebe o aviso, pergunta ao servidor e também sai. Sem o aviso, descobre em até 1 minuto ou ao voltar para ela |
| Sair durante uma troca de empresa | O código recém-trocado ainda serve para sair, por 2 minutos ([por quê](SESSIONS.md#sair-em-uma-aba-enquanto-outra-troca-de-empresa)) |
| Resposta atrasada de uma saída depois de um novo login | A trava impede: cada operação que mexe no cookie espera a anterior, em todas as abas |
| Sair de todos os aparelhos | Diz quantas sessões foram encerradas. Só com o código atual; do contrário, avisa que nada mudou |
| Botão Voltar depois de sair | A página volta vazia e pergunta de novo quem está ali |

**Só o servidor encerra uma sessão.** Uma recusa comum (401 ou 403) não apaga o cookie: uma consulta automática que saiu com o código anterior apagaria o novo.

**Limite:** a trava é do navegador (*Web Locks*). Se ele não a tiver, cada aba continua fazendo uma coisa por vez, mas não espera pelas outras.

## Quem alcança cada rota

```mermaid
flowchart TD
    R[Requisição] --> H{Endereço conhecido?}
    H -- não --> E1[400 ou 421]
    H -- sim --> O{Ação vinda de outro site?}
    O -- sim --> E2[403]
    O -- não --> K{Rota na tabela?}
    K -- não --> E3[403]
    K -- pública --> OK[Executa]
    K -- exige sessão --> D{Banco responde?}
    D -- não --> E4[503]
    D -- "sim, e é uma saída" --> OK2[Executa, sem identidade]
    D -- sim --> S{Sessão válida?}
    S -- não --> E5[401]
    S -- falta comprovar o e-mail --> E8[403 confirmar_email]
    S -- falta a empresa --> E6[403 escolher_empresa]
    S -- pronta --> C{Rota da empresa?}
    C -- não --> OK
    C -- sim --> P{O perfil tem a permissão da rota?}
    P -- não --> E7[403 sem_permissao]
    P -- sim --> OK
```

O `SessionGuard` é uma dependência global: uma rota nova já nasce protegida. Sem uma linha em `app/route_rules.py`, a API nem inicia.

| Rotas | Sem sessão | Vendedor e gerente | Proprietário e administrador, na empresa deles |
| --- | --- | --- | --- |
| Página, convite, `/confirmar-email`, `/novo-email`, `/health`, `/ready`, `POST /sessao`, callback do Bling | sim | sim | sim |
| `GET /sessao`, escolher empresa e confirmar a senha | 401 | sim | sim |
| Pedir e usar o link do e-mail | 401 | só na etapa `email` | igual |
| Sair | sim, e responde que não havia sessão | sim | sim |
| Sair de todos os aparelhos | 401 | sim | sim |
| Conectar ao Bling, cancelar, estado e ferramentas | 401 | 403 | sim |
| Pedidos, detalhe, situações e total | 401 | 403 | sim; 409 enquanto a empresa não se conectar |
| Chat | 401 | responde que não há dados a consultar | sim |
| `/equipe/*`: pessoas, convites, unidades e registro | 401 | 403 | sim; criar e mudar unidades, só o proprietário |
| As próprias sessões e o próprio e-mail | 401 | sim | sim |
| `/docs`, `/redoc` e `/openapi.json` | só fora de produção | igual | igual |

**Cada empresa usa só a própria conexão**, escolhida pela sessão ([detalhes](BLING.md)). Os botões também somem da página, mas quem recusa é o servidor. As permissões de cada perfil estão em [ACCESS.md](ACCESS.md#como-uma-operação-é-autorizada).

### Respostas

Toda recusa traz `detail`, a frase para a pessoa, e `motivo`, para o código da página:

| Código | `motivo` | Quando |
| --- | --- | --- |
| 401 | `sem_sessao`, `sessao_vencida`, `sessao_encerrada` | Não há sessão válida |
| 401 | `senha_recusada` | E-mail ou senha incorretos, ao entrar |
| 403 | `senha_recusada` | Senha incorreta, ao confirmar. A sessão continua |
| 422 | `senha_recusada` | O texto digitado não é um e-mail |
| 403 | `confirmar_email`, `escolher_empresa`, `entrada_incompleta`, `confirmar_senha`, `sem_permissao` | Há sessão, mas falta algo |
| 403, 410 | `link_recusado` | O link não serve para esta conta, ou venceu ou já foi usado |
| 409 | `etapa_concluida` | A pessoa já passou desta etapa, por exemplo com um segundo clique |
| 409 | `nao_se_aplica` | O que estava na tela mudou, ou o endereço novo já é de outra conta |
| 422 | `corrigir` | A mudança pedida na equipe não é possível, com o motivo |
| 409 | `contexto_mudou` | A aba estava em outra empresa, em outra sessão ou antes de uma troca. Nada foi feito; a página pergunta onde está |
| 409 | `sessao_mudou` | Sair de todos com um código já trocado: nada foi encerrado |
| 429 | `aguardar` | Muitas tentativas. Traz `espera` e o cabeçalho `Retry-After` |
| 503 | `ocupado`, ou sem motivo | Muitas senhas em cálculo, ou banco fora do ar |

Um corpo que não é JSON recebe 422 antes de a sessão ser conferida, porque o FastAPI interpreta o corpo primeiro. Nada é executado.

401 pergunta "quem é você?"; 403 diz "sei quem é, e não pode". A confirmação da senha usa 403 porque a pessoa continua identificada: um 401 faria a página concluir que ela saiu.

## A conexão com o Bling

São duas autorizações diferentes:

| | Entrar no Teseu | Conectar ao Bling |
| --- | --- | --- |
| Responde | Quem é a pessoa, para a nossa aplicação | O que a nossa aplicação pode ler no Bling |
| Quem confere | Nosso PostgreSQL | O servidor do Bling, por OAuth |
| O que resulta | Uma sessão da pessoa | O acesso da empresa, [cifrado no banco](BLING.md#onde-o-acesso-fica) |
| Sair | Encerra a sessão da pessoa | **Não** desfaz a conexão, que é da empresa |

O Bling devolve a pessoa para `127.0.0.1`, onde o cookie não chega. Por isso, o retorno nunca diz quem é: a tentativa guarda, no servidor, a sessão que a começou.

```mermaid
sequenceDiagram
    actor U as Proprietário
    participant A as API
    participant P as PostgreSQL
    participant B as Bling
    U->>A: POST /auth/bling/connect, com o cookie
    A->>P: sessão pronta e permissão de conectar?
    A->>A: guarda sessão, pessoa, empresa e state
    A-->>U: endereço do Bling, só para esta sessão
    U->>B: login e consentimento, com PKCE
    B-->>A: callback em 127.0.0.1: code e state, sem cookie
    A->>A: o state é o desta tentativa?
    A-->>U: volta para a página
    A->>P: a mesma sessão ainda vale e ainda pode conectar?
    alt não, ou o banco não responde
        A->>A: abandona, sem trocar o code
    else sim
        A->>B: troca o code pelos tokens e lê as ferramentas
        A->>P: a mesma pergunta, outra vez
        A->>A: só agora a conexão pode ser usada
    end
```

| Durante a autorização | Resultado |
| --- | --- |
| A pessoa sai, a sessão vence, ou outra pessoa entra no mesmo navegador | A conexão não vale |
| Perfil rebaixado, desligamento, bloqueio ou troca de empresa | A conexão não vale |
| Banco fora do ar | Não vale: na dúvida, não |
| Falha **depois** de receber o acesso | Os tokens novos são descartados. Os de uma conexão anterior continuam |
| Retorno repetido, vencido ou com outro `state` | Recusado, sem afetar a tentativa em andamento |
| Outra pessoa da mesma empresa tenta conectar enquanto isso | Espera ou cancela a tentativa, a não ser que quem começou já não possa concluir |
| Outra empresa conecta ao mesmo tempo | As duas seguem, cada retorno para a sua |
| Quem começou sai e entra de novo | A tentativa antiga é cancelada na primeira consulta da situação, e o botão volta |
| API reiniciada | A tentativa é interrompida. O acesso que já existia continua |

## A página

| Etapa | O que aparece |
| --- | --- |
| Conferindo | Uma frase, sem dados |
| Entrada | E-mail, senha, mostrar a senha e a contagem da espera no botão |
| E-mail | O endereço, a situação do envio, pedir o link e, se a pessoa o abriu, confirmar |
| Empresa | Uma lista, com o perfil em cada uma |
| Pedidos | A tela de antes, com o nome e a empresa no menu |
| Sem acesso | Por que esta pessoa ainda não consulta pedidos |
| Saindo | Sem dados, com a opção de repetir se não houver confirmação |
| Sem resposta | O motivo e um botão para tentar de novo |

- **Os dados de vendas somem** quando a pessoa sai, a sessão vence, o perfil muda, a empresa muda, a página vai para o histórico do navegador ou o servidor fica 5 minutos sem confirmar a sessão.
- **A página pergunta sozinha a cada minuto** quem está ali. Isso não conta como atividade: uma aba esquecida vence por inatividade.
- **A senha sai do campo depois de cada resposta**, certa ou errada. Um segundo clique não envia de novo.
- **Teclado:** o foco vai para o que mudou, e o menu fecha com Escape. Todos os campos têm rótulo, e as mensagens são marcadas para leitores de tela, que não foram testados.
- **Gerenciadores de senha:** os campos se identificam com `autocomplete`. Nenhum foi testado.

O visual definitivo é da entrega 5. Aqui só há o necessário para funcionar.

## Quando algo cai

| O que acontece | Efeito |
| --- | --- |
| Banco fora do ar | 503 em tudo o que exige sessão. A página avisa e tenta de novo; a sessão continua a mesma quando ele volta |
| Banco cai durante a senha | Erro temporário. Nada conta contra a pessoa |
| Banco cai durante a saída | A página não diz que saiu, e o cookie fica para uma nova tentativa |
| API reiniciada | As sessões e a conexão com o Bling continuam, porque estão no banco |
| Dois processos da API | As sessões e a conexão com o Bling são as mesmas nos dois |
| Backup restaurado | Ninguém continua logado: as sessões não são copiadas. Vínculos e senhas antigos ficam em [quarentena](BACKUP.md#depois-de-restaurar): o banco recusa a aplicação até a revisão terminar |

## Decisões desta etapa

Tomadas durante a implementação, em pontos que o desenho aprovado deixava em aberto. Todas podem ser revistas.

| Decisão | Motivo | Alternativa e custo |
| --- | --- | --- |
| Reservar a tentativa e só contar a recusa comprovada | Separa quem errou de quem sofreu uma queda | Contar antes, como nos convites, é mais simples, mas puniria uma interrupção |
| Uma sessão nova ao confirmar a senha | Reaproveita `open_session` e troca o código | Atualizar a data na mesma sessão exigiria outra função e manteria o prazo antigo |
| `421` nas rotas de `127.0.0.1` | O cookie é de outro nome: a pessoa pareceria ter saído | Redirecionar também as ações as repetiria sem ninguém perceber |
| Sair não desconecta o Bling | A conexão é da empresa, e outra pessoa pode estar usando | Desconectar a cada saída obrigaria a autorizar todo dia |
| Perguntar a sessão a cada minuto e dados por até 5 minutos sem resposta | Equilibra uma oscilação da rede com dados esquecidos na tela | Apagar na primeira falha perderia o trabalho a cada soluço |
| Sair de todos sem pedir confirmação | É reversível: basta entrar de novo | Uma pergunta a mais, sem proteger nada |
| `app/application.py` separado de `app/main.py` | Os testes montam a API real sem ler o `.env` | Um arquivo só, com variáveis de ambiente falsas nos testes |

## Limites

- **Quem sabe o e-mail de alguém pode mantê-lo em espera**, errando de propósito (DT-40). Quem já entrou não é afetado, nem ao confirmar a senha.
- **A recusa de uma conta existente grava uma linha a mais na trilha**, então pode demorar um pouco mais. A espera a partir da terceira tentativa limita quantas medições alguém consegue fazer.
- **Voltar pelo histórico perde o resultado da consulta**, porque a página é guardada sem dados.
- **Quem sabe a senha de uma conta antiga vê o e-mail dela**, que já conhecia, e pode pedir o link, que vai para o verdadeiro endereço.
- **Foi testado só no Chrome**, sem leitor de tela nem gerenciador de senhas.

## Validar no navegador

Usa o banco de desenvolvimento, só com pessoas fictícias. O preparo está no [README](../README.md#instalar-e-executar): banco e primeiro proprietário.

1. Inicie a API e abra o endereço novo:

   ```powershell
   .\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --loop app.runtime:new_event_loop
   ```

   ```powershell
   Start-Process "http://bling-ai.localhost:8000/"
   ```

2. **Sem entrar**, a página mostra só o formulário. Em outra janela do PowerShell, os pedidos respondem 401:

   ```powershell
   curl.exe -s "http://bling-ai.localhost:8000/pedidos/vendas?data_inicial=2026-12-01&data_final=2026-12-02"
   ```

3. **Erre a senha três vezes.** Na terceira, o botão conta 15 segundos. Entre com um e-mail que não existe: a frase é a mesma.
4. **Entre como proprietário.** O menu, no alto à direita, mostra nome, e-mail, perfil e empresa.
5. **Abra outra aba** no mesmo endereço e saia na primeira. A segunda também sai.
6. **Clique em Voltar** depois de sair: nenhum dado aparece.
7. **Entre com um vendedor**, convidado pelo terminal. A página explica que ele ainda não consulta pedidos.
8. **Pare o banco** e tente entrar: a página diz que ele não respondeu. Ligue de novo e recarregue: a sessão continua.

   ```powershell
   docker compose stop
   ```

   ```powershell
   docker compose up -d --wait
   ```

9. No Chrome, `F12` → **Application** → **Cookies** mostra `__Host-sessao` com `HttpOnly` e `Secure`. Não copie o valor: ele vale como a sua senha até a sessão terminar.

## Conceitos

| Conceito | Neste projeto |
| --- | --- |
| Sessão opaca | O cookie leva 32 bytes aleatórios. Quem é a pessoa está em `sessions`, no banco |
| Só o hash | O banco guarda o SHA-256 do código. Quem ler o banco não consegue montar o cookie |
| Rotação | Trocar de empresa cria outro código. Uma cópia do anterior deixa de abrir qualquer coisa |
| Etapas | A senha certa não basta: `company` só escolhe a empresa, e `ready` alcança dados |
| CSRF | Outro site tenta agir com o seu cookie. A API confere de onde veio cada ação |
| Autenticação e autorização | Um vendedor é autenticado, recebe 200 em `GET /sessao` e 403 em `/pedidos/vendas` |
| Reserva | Marcar que algo começou, com prazo. Se quem começou sumir, a marca vence sozinha |
| Falhar fechado | Banco fora do ar, etapa desconhecida ou rota sem regra: a resposta é não |

## Fontes

- NIST SP 800-63B-4, [limite de tentativas](https://pages.nist.gov/800-63-4/sp800-63b.html) e [sessões](https://pages.nist.gov/800-63-4/sp800-63b/session/).
- OWASP, [autenticação](https://cheatsheetseries.owasp.org/cheatsheets/Authentication_Cheat_Sheet.html) e [CSRF](https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html).
- MDN, [Web Locks](https://developer.mozilla.org/docs/Web/API/Web_Locks_API) e [`bfcache`](https://web.dev/articles/bfcache).
- RFC 9110, [`421 Misdirected Request`](https://www.rfc-editor.org/rfc/rfc9110#name-421-misdirected-request).
