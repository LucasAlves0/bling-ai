# Conexão com o Bling

Como cada empresa se liga ao Bling, o que é conferido e o que ainda não foi provado. Tudo aqui foi validado **só com dados fictícios e um Bling simulado**. A escolha entre MCP e REST está na [decisão 0001](decisions/0001-conectores-do-bling.md).

## Três coisas diferentes

| | O que é | De onde vem |
| --- | --- | --- |
| Empresa | Quem usa o Teseu | Da sessão, conferida no banco. Nunca de um valor enviado pelo navegador |
| Conector | O caminho até o Bling: `bling_mcp`, ou `bling_rest`, previsto para a entrega 8 | Do código |
| Conta do Bling | O que está do outro lado | Só do próprio conector. O MCP não informa, então fica **não provada** |

Cada empresa tem a sua conexão: estado, ferramentas, tentativa e autorização. Uma empresa sem conexão recebe "conecte ao Bling", nunca os dados de outra.

```mermaid
flowchart LR
    S[Sessão conferida] -->|empresa e permissão| U[CompanyUse]
    U --> R[BlingConnections]
    R --> A[Conexão da empresa A]
    R --> B[Conexão da empresa B]
    A --> T[(Autorizações, por empresa)]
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

**Cancelar** desiste da tentativa em andamento. Vale para qualquer pessoa que administre a empresa, porque uma tentativa esquecida impediria as outras por até 5 minutos. O acesso que já existia continua.

| Rota | Faz |
| --- | --- |
| `POST /auth/bling/connect` | Começa. 409 se a empresa já tiver uma tentativa em andamento |
| `POST /auth/bling/cancel` | Desiste. 409 se não houver nenhuma |
| `GET /auth/bling/status` | `status` (`idle`, `running`, `succeeded`, `failed`), `tools`, `error`, `authorization_url` e `account_proven`. Não conta como atividade e não chama o Bling |
| `GET /auth/bling/tools` | Os contratos lidos ao conectar |
| `GET /auth/bling/callback` | A volta do Bling. Pública, protegida pelo `state` |

`authorization_url` e `account_proven` são novos na 6.1. Os campos anteriores não mudaram.

## Geração

Toda autorização nova ganha um número, que não se repete na empresa. Ele resolve as respostas atrasadas:

- uma consulta que começou em uma geração e terminou em outra é descartada, porque pode ser de outra conta;
- um total nunca soma páginas de duas gerações, nem como resultado parcial;
- uma conexão que termina depois de outra não a substitui;
- uma renovação que termina depois de uma troca é jogada fora.

Dentro da mesma geração, a **versão** muda a cada renovação. Consultas simultâneas que encontram o acesso vencido esperam por uma única renovação.

## Só leitura

São três barreiras, e nenhuma confia na outra:

1. **O que é pedido.** O Bling anuncia `bling:read bling:write`. A aplicação pede só `bling:read` e recusa um acesso que venha com mais do que isso.
2. **O que é executado.** `READ_TOOLS`, em `app/bling_mcp.py`, lista as quatro ferramentas permitidas. Outra é recusada antes de qualquer requisição.
3. **Quem chama.** O modelo propõe uma consulta, e a aplicação escolhe a ferramenta.

**A primeira barreira não foi provada com o Bling real** (DT-07). Se ele não aceitar só a leitura, a conexão falha com uma mensagem clara, em vez de aceitar a escrita em silêncio. `BLING_SCOPE=read_write` volta ao comportamento anterior. É uma decisão do proprietário, e então a conta usada deve ter permissões restritas no próprio Bling.

## Configuração

| Variável | Padrão | Para que serve |
| --- | --- | --- |
| `BLING_CALLBACK_URL` | `http://127.0.0.1:8000/auth/bling/callback` | Para onde o Bling devolve a pessoa. Aceita só este computador ou, com HTTPS, o endereço de `ACCESS_PUBLIC_URL`. Em produção, só o segundo |
| `BLING_SCOPE` | `read` | O que pedir ao Bling |

`ACCESS_BLING_COMPANY`, `BLING_BASE_URL` e `BLING_ACCESS_TOKEN` deixaram de existir. Se ainda estiverem no seu `.env`, são ignoradas e podem ser apagadas.

O endereço de autorização também é conferido: precisa ser HTTPS e de `bling.com.br`, porque vem do que o servidor anunciou, e uma pessoa vai digitar a senha dela ali.

## Limites

- **A autorização fica na memória do processo.** Reiniciar exige conectar de novo, e outro processo da API responde "não conectado" (6.2).
- **A conta não é provada.** Se alguém autorizar a conta errada, a aplicação não percebe.
- **Pedidos de gerentes e vendedores** continuam bloqueados (6.3).
