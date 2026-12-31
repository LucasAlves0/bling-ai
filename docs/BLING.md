# Conexão com o Bling

Como cada empresa se liga ao Bling, o que é conferido e o que ainda não foi provado. Tudo aqui foi validado **só com dados fictícios e um Bling simulado**. A escolha entre MCP e REST está na [decisão 0001](decisions/0001-conectores-do-bling.md).

## Três coisas diferentes

| | O que é | De onde vem |
| --- | --- | --- |
| Empresa | Quem usa o Teseu | Da sessão, conferida no banco. Nunca de um valor enviado pelo navegador |
| Conector | O caminho até o Bling: `bling_mcp`, ou `bling_rest`, previsto para a entrega 8 | Do código |
| Conta do Bling | O que está do outro lado | Só do próprio conector. O MCP não informa, então fica **não provada** |

A situação, as falhas e o ritmo das consultas estão em [INTEGRATIONS.md](INTEGRATIONS.md).

Cada empresa tem a sua conexão: estado, ferramentas, tentativa e autorização. Uma empresa sem conexão recebe "conecte ao Bling", nunca os dados de outra.

```mermaid
flowchart LR
    S[Sessão conferida] -->|empresa e permissão| U[CompanyUse]
    U --> R[BlingConnections]
    R --> A[Conexão da empresa A]
    R --> B[Conexão da empresa B]
    A --> T[(PostgreSQL: autorizações cifradas, por empresa)]
    B --> T
    A -->|READ_TOOLS| MA[Bling de A]
    B -->|READ_TOOLS| MB[Bling de B]
```

`CompanyUse`, em `app/routers/guard.py`, é o único caminho até uma conexão. Não existe rota, parâmetro ou cabeçalho que escolha outra.

## Conectar

1. Quem administra a empresa clica em **Conectar ao Bling**. Proprietários e administradores podem, mesmo que a empresa nunca tenha se conectado. Gerentes e vendedores, não.
2. A página recebe o endereço do Bling e mostra **Abrir o Bling**. Só a sessão que começou recebe esse endereço, e só enquanto ele serve.
3. O Bling devolve a pessoa ao callback. O `state` diz a que tentativa o retorno pertence e funciona uma vez.
4. O banco confirma, antes de trocar o código e de novo antes de aceitar o acesso, que a mesma sessão ainda pode administrar a mesma empresa.
5. Só então a autorização passa a valer, com um número novo: a **geração**.

**Cancelar** desiste da tentativa em andamento. Vale para qualquer pessoa que administre a empresa, porque uma tentativa esquecida impediria as outras por alguns minutos. O acesso que já existia continua.

| Rota | Faz |
| --- | --- |
| `POST /auth/bling/connect` | Começa. 409 se a empresa já tiver uma tentativa em andamento |
| `POST /auth/bling/cancel` | Desiste. 409 se não houver nenhuma |
| `POST /auth/bling/disconnect` | [Desconecta](#desconectar). Pede uma senha recente. 409 se não houver conexão |
| `GET /auth/bling/status` | `status` (`idle`, `running`, `succeeded`, `failed`), `access`, `tools`, `error`, `authorization_url`, `account_proven` e `remote_revocation`. Não conta como atividade e não chama o Bling |
| `GET /auth/bling/tools` | Os contratos lidos ao conectar, só no processo que conectou |
| `GET /auth/bling/callback` | A volta do Bling. Pública, protegida pelo `state` |

`access` diz o que há guardado, com ou sem uma tentativa em andamento:

| `access` | Quer dizer | O que fazer |
| --- | --- | --- |
| `none` | Nunca conectada | Conectar |
| `valid` | Em uso | Nada |
| `expired` | Venceu. A próxima consulta o renova sozinha | Nada |
| `renewing` | Uma consulta o está renovando agora | Nada |
| `reconnect` | O Bling não o aceita mais, ou o banco foi restaurado | Conectar de novo |
| `disconnected` | Alguém da empresa desconectou | Conectar, se quiser voltar |
| `unavailable` | Está guardado, mas este servidor não tem a chave que o abre | Configurar a chave certa ou conectar de novo |

## Onde o acesso fica

No PostgreSQL, desde a 6.2. Reiniciar a API não exige conectar de novo, e todos os processos da API usam a mesma conexão.

| Tabela | Guarda |
| --- | --- |
| `bling_connections` | Situação, geração, permissões, endereços, datas e quem conectou. Nenhum segredo |
| `bling_credentials` | O acesso, o código de renovação e o registro do cliente, **cifrados** |
| `bling_attempts` | A tentativa em andamento. O `state` fica só como hash; o endereço e o retorno, cifrados e apagados assim que servem |

- **A chave fica fora do banco**, em `BLING_TOKEN_KEYS`. Um banco ou um backup copiado não dá acesso ao Bling de ninguém.
- **Não é a chave do segundo fator.** A API não inicia se as duas forem iguais: perder uma não pode custar a outra.
- **Cada segredo diz a quem pertence:** empresa, conector, conta e tipo. Copiar a linha de uma empresa para outra, ou o código de renovação para o lugar do acesso, não abre.
- **Na dúvida, não.** Sem a chave, com outra chave ou com um valor alterado, a consulta recebe 503 e nada é aceito legível.
- **A API lê, mas só grava por funções** que conferem empresa, perfil, sessão e geração com as linhas travadas. O worker não alcança nenhuma das três tabelas.

### A chave

Gere, coloque no `.env` e guarde uma cópia fora deste computador, separada do backup do banco. Quem executa a API faz isso; ninguém a envia por mensagem.

```powershell
.\.venv\Scripts\python.exe -m ops.bling new-key
```

```
BLING_TOKEN_KEYS=1:valor-gerado
```

**Trocar.** Gere outra, que vem com a versão seguinte, e deixe as duas, separadas por vírgula. Reinicie a API: a maior cifra, e as outras só abrem. Então passe tudo para a nova e confira:

```powershell
.\.venv\Scripts\python.exe -m ops.bling rekey
```

```powershell
.\.venv\Scripts\python.exe -m ops.bling check
```

Só tire a antiga do `.env` quando `check` mostrar apenas a versão nova. Uma tentativa de conexão feita durante a troca pode falhar; basta repetir. `check` também prova que uma cópia guardada ainda serve. Nenhum dos comandos mostra um segredo nem fala com o Bling.

**Se a chave vazou junto com o banco**, trocar não basta: desconecte cada empresa, encerre o acesso também no Bling e conecte de novo.

**Se a chave se perdeu**, nenhum dado se perde com ela: cada empresa conecta de novo.

### Quanto tempo

- O acesso fica guardado enquanto a conexão valer. O Bling define o vencimento, e a aplicação o renova ao ser usada.
- Desconectar, ou uma recusa do Bling, apaga os segredos na hora. A linha da conexão fica, para a geração nunca se repetir.
- Uma tentativa vale no máximo 7 minutos, e a pessoa tem 5 para autorizar. Só a última de cada empresa fica registrada, sem segredos.
- Conectar de novo registra um cliente novo no Bling e substitui o acesso anterior aqui. O anterior **não** é revogado no Bling; para isso, desconecte antes.

### Vários processos

| Situação | O que acontece |
| --- | --- |
| O retorno do Bling chega a outro processo | Ele o entrega pelo banco. Quem começou confere a pessoa e troca o código |
| Vários processos encontram o acesso vencido | Um renova, com um prazo de 60 s. Os outros esperam e usam o resultado |
| Quem renovava caiu ou passou do prazo | Ninguém assume: o código pode ter sido gasto. A empresa conecta de novo, e um resultado atrasado é recusado |
| O pedido saiu e a resposta se perdeu, ou não serve | O mesmo: o acesso termina como `reconnect`, e o código nunca é enviado outra vez |
| A conexão com o Bling nem abriu | O código não saiu daqui. O acesso continua, e a próxima consulta tenta |
| Alguém desconecta no meio | O que estava em andamento é descartado em todos os processos |
| O processo que conduzia a tentativa parou | Em 15 s ela deixa de ocupar o lugar |

Nenhuma transação fica aberta enquanto o Bling responde. Parar a API espera as renovações em andamento terminarem.

## Desconectar

`POST /auth/bling/disconnect`, para proprietários e administradores, com a senha digitada há menos de 10 minutos. O botão fica em [Administração › Integrações](INTEGRATIONS.md#a-tela).

São duas coisas, e a resposta diz qual delas aconteceu:

| | Quando | Onde aparece |
| --- | --- | --- |
| **Aqui** | Na hora, mesmo com o Bling fora do ar. Os segredos são apagados, e consultas em andamento são descartadas | `access: disconnected` |
| **No Bling** | Só se ele publicar onde revogar e confirmar | `remote_revocation`: `done` ou `pending` |

**Desconectar durante uma renovação** começa sempre como `pending`: o Bling pode estar entregando um código novo, e desligar o antigo não diz nada sobre ele. Quem renovava recebe o código, não o guarda e pede ao Bling que o desligue. Só essa confirmação muda para `done`.

`pending` não é um erro da aplicação: ela já não tem o acesso, mas o Bling não confirmou que o encerrou. **Uma pessoa precisa removê-lo nas integrações da conta no Bling.** Não há nova tentativa automática, porque o que seria preciso para tentar já foi apagado. **Não foi provado que o Bling real oferece a revogação**, então espere `pending`.

Sair da aplicação não desconecta: a conexão é da empresa. Conectar e desconectar ficam na trilha da empresa, com quem fez e quando, sem nenhum valor.

## Geração

Toda autorização nova ganha um número, que não se repete na empresa. Ele resolve as respostas atrasadas:

- uma consulta que começou em uma geração e terminou em outra é descartada, porque pode ser de outra conta;
- um total nunca soma páginas de duas gerações, nem como resultado parcial;
- uma conexão que termina depois de outra não a substitui;
- uma renovação que termina depois de uma troca é jogada fora.

Dentro da mesma geração, a **versão** muda a cada renovação. Consultas simultâneas que encontram o acesso vencido, no mesmo processo ou em outro, esperam por uma única renovação. Desconectar também avança a geração, e a pessoa e a empresa são conferidas de novo depois de cada espera, antes de falar com o Bling. Os [vínculos](LINKS.md#regras) de lojas e vendedores valem só na geração em que foram confirmados.

## Só leitura

São três barreiras, e nenhuma confia na outra:

1. **O que é pedido.** O Bling anuncia `bling:read bling:write`. A aplicação pede só `bling:read` e recusa um acesso que venha com mais do que isso.
2. **O que é executado.** `READ_TOOLS`, em `app/bling_mcp.py`, lista as quatro ferramentas permitidas, e `BLING_READS` acrescenta só leituras já classificadas. Outra é recusada antes de qualquer requisição.
3. **Quem chama.** O modelo propõe uma consulta, e a aplicação escolhe a ferramenta.

**A primeira barreira não foi provada com o Bling real** (DT-07). Se ele não aceitar só a leitura, a conexão falha com uma mensagem clara, em vez de aceitar a escrita em silêncio. `BLING_SCOPE=read_write` volta ao comportamento anterior. É uma decisão do proprietário, e então a conta usada deve ter permissões restritas no próprio Bling.

## Configuração

| Variável | Padrão | Para que serve |
| --- | --- | --- |
| `BLING_CALLBACK_URL` | `http://127.0.0.1:8000/auth/bling/callback` | Para onde o Bling devolve a pessoa. Aceita só este computador ou, com HTTPS, o endereço de `ACCESS_PUBLIC_URL`. Em produção, só o segundo |
| `BLING_SCOPE` | `read` | O que pedir ao Bling |
| `BLING_READS` | vazio | Que [outros tipos de dado](BLING_MODULES.md#o-leitor-dos-outros-módulos) esta instalação pode ler, além das vendas. Cada um precisa da autorização do proprietário |
| `BLING_TOKEN_KEYS` | vazio | [A chave](#a-chave) que cifra o acesso. Sem ela, ninguém conecta |

`ACCESS_BLING_COMPANY`, `BLING_BASE_URL` e `BLING_ACCESS_TOKEN` deixaram de existir. Se ainda estiverem no seu `.env`, são ignoradas e podem ser apagadas.

O endereço de autorização também é conferido: precisa ser HTTPS e de `bling.com.br`, porque vem do que o servidor anunciou, e uma pessoa vai digitar a senha dela ali.

## Limites

- **Os contratos completos ficam no processo que conectou.** Depois de reiniciar, `/auth/bling/tools` responde 409. Os nomes, em `tools`, e as consultas continuam, porque [a conferência](INTEGRATIONS.md#quando-o-bling-muda-uma-consulta) é feita a cada uso.
- **Quem tem o `.env` e o banco tem o acesso.** A cifra protege cópias do banco, não este computador.
- **A renovação e a revogação só foram testadas com um Bling simulado.**
- **A conta não é provada.** Se alguém autorizar a conta errada, a aplicação não percebe.
- **Pedidos de gerentes e vendedores** continuam bloqueados: falta um filtro de loja ([detalhes](LINKS.md#pedidos-por-unidade)).
