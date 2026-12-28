# Vínculos com o Bling e computadores autorizados

Como o Teseu sabe que a loja 101 do Bling é a unidade Centro, que o vendedor 7 é o Fábio, e em qual computador ele está. Etapa 6.3, em revisão. Tudo foi validado **só com dados fictícios**: nenhum código real de loja ou vendedor foi conferido.

## Por que alguém precisa confirmar

O Bling e o Teseu têm cadastros separados. Nomes se repetem, e-mails mudam e um vendedor do Bling não precisa ter conta aqui. Deduzir a ligação por nome mandaria, um dia, a informação de uma pessoa para outra. Por isso, quem administra informa cada par, e o Teseu nunca completa o que falta.

O Teseu também não confere se o código existe no Bling. As ferramentas do MCP permitidas hoje não oferecem essa consulta.

```mermaid
flowchart LR
    L[Loja no Bling] -->|proprietário confirma| U[Unidade]
    V[Vendedor ou operador no Bling] -->|quem administra confirma| P[Pessoa]
    P -->|pede no computador, e quem administra autoriza| C[Computador em uma unidade]
    U --> D{Um só destino?}
    P --> D
    C --> D
    D -->|sim| S[Esse computador]
    D -->|não| N[Ninguém]
```

## Regras

| | Loja e unidade | Vendedor ou operador e pessoa | Computador |
| --- | --- | --- | --- |
| Quem cria | Proprietário | Proprietário; administrador, para gerentes e vendedores | A pessoa pede; os mesmos da coluna anterior autorizam |
| Senha recente | Sim | Sim | Para autorizar, sim. Para retirar, não: só contém um problema |
| Quantos | Uma loja é de uma unidade só. A unidade pode reunir várias lojas | Um código é de uma pessoa só. A pessoa pode ter vários códigos | Vários por pessoa. Um pedido em aberto por vez |
| Quando vale | Na conexão em que foi confirmado | O mesmo | 180 dias. O pedido, 1 hora |
| Quando termina | Alguém desliga, ou a unidade é desativada | Alguém desliga, ou a pessoa sai da empresa | Alguém retira, vence, a pessoa sai da empresa ou da unidade, ou a unidade é desativada |
| Trocar | Desligue e ligue de novo. A troca direta é recusada | O mesmo | Retire e peça de novo |

- **Os códigos são textos opacos**, comparados dentro da empresa e do conector. A loja 101 de uma empresa não tem relação com a 101 de outra. No Bling, vendedor 7 e operador 7 também são cadastros diferentes.
- **Uma conexão nova suspende os vínculos.** Se a empresa conectar de novo, a conta pode ser outra, e o mesmo código seria outra loja. Cada vínculo guarda a [geração](BLING.md#geração) em que foi confirmado e só volta a valer com um clique em **Confirmar de novo**. Quando um conector provar a conta, os da mesma conta continuarão valendo sem isso.
- **O fim de um acesso não é desfeito.** Se a pessoa voltar à empresa, os vínculos e computadores dela não voltam.
- **A recusa não conta o que existe.** Uma unidade, uma pessoa ou um vínculo de outra empresa recebem a mesma resposta que um inexistente.
- **Tudo entra na trilha**, com quem fez e quando. O código do Bling e o nome do computador, não.

## Autorizar um computador

1. A pessoa entra no Teseu no computador em que trabalha, abre **Configurações › Segurança › Dispositivos e sessões** e dá um nome a ele.
2. A página mostra um número de seis dígitos.
3. Quem administra abre **Administração › Computadores**, compara o número, escolhe a unidade e autoriza.

O número impede que alguém aprove, por engano, o pedido de outra máquina. Ele não é uma senha e não abre nada.

O computador é reconhecido por um código aleatório em um cookie que a página não consegue ler. O banco guarda só o SHA-256. **O cookie não substitui a sessão:** sem a pessoa certa, na empresa certa, a resposta é a de um computador desconhecido. O apelido de uma sessão, que a própria pessoa escreve, não tem relação com isto.

Depois de restaurar um backup, os computadores precisam ser autorizados de novo: a cópia não sabe quais foram retirados depois dela.

## Para onde vai um aviso

`resolve_destination`, em `app/integrations/destination.py`, é o contrato que as entregas 8 e 9 vão usar. Ele recebe os códigos de loja, vendedor e operador e devolve **um computador ou uma recusa**. Nada é enviado hoje.

| Recusa | Quando |
| --- | --- |
| `no_connection` | A empresa não tem uma conexão válida |
| `unknown_store`, `unknown_person` | Falta um vínculo, ou o aviso não trouxe vendedor nem operador |
| `confirm_again` | A empresa conectou de novo e ninguém confirmou o vínculo |
| `many_people` | Vendedor e operador são pessoas diferentes |
| `out_of_unit` | A pessoa não atua na unidade daquela loja |
| `no_computer` | Nenhum computador autorizado, com a pessoa dentro e em uso |
| `many_computers` | Mais de um. O Teseu não escolhe |

Uma recusa nunca vira outra tentativa nem um envio a todos. Só o worker pode perguntar, porque um aviso do Bling não tem uma pessoa por trás. A empresa vem da conexão que recebeu o aviso, nunca de um valor dentro dele.

## Pedidos por unidade

**Ainda não existem, e a página diz isso.** O vínculo entre loja e unidade está pronto, mas a ferramenta de listagem do MCP, `listSalesOrders`, não tem filtro de loja. As alternativas foram descartadas:

| Alternativa | Por que não |
| --- | --- |
| Buscar tudo e esconder as outras unidades | A quantidade, as páginas, o total e a demora já revelariam o resto |
| Ler o detalhe de cada pedido para saber a loja | Uma chamada por pedido esgotaria o limite do Bling, e o campo não é um filtro garantido |

Então:

- Gerentes e vendedores continuam sem pedidos.
- Proprietários e administradores veem a empresa toda, com um aviso de que não há separação.
- Um pedido com `unidade` é recusado com 422 **antes** de chamar o Bling ou o modelo. A resposta é igual para qualquer unidade.
- `GET /sessao` traz `recorte`: `empresa_toda` e as `unidades` que podem ser escolhidas, hoje sempre vazia. O seletor aparece sozinho quando ela tiver itens. Ele foi testado com respostas simuladas.

Para ligar isso, é preciso um conector com filtro de loja comprovado: inclua-o em `SEPARATES_UNITS` e escreva a consulta com o filtro. Só a primeira parte não basta: a consulta continua recusada.

## No banco

A migração `0023` cria `bling_store_links`, `bling_person_links` e `computers`. A `0027` cria `bling_deposit_links`, com as regras das lojas ([PRODUCTS.md](PRODUCTS.md)).

- **A API lê e não grava.** As mudanças passam por funções que conferem o perfil e a geração com as linhas travadas. Um índice único impede dois donos para o mesmo código, mesmo com dois pedidos ao mesmo tempo.
- **A unidade também é conferida pelo banco** (DT-32). Um gerente só lê o vínculo de loja das unidades dele, mesmo que o código esqueça o filtro.
- **O worker não lê as tabelas.** Ele só chama `resolve_bling_destination`, sempre com a **geração em que o aviso foi aceito**. Um aviso de uma conexão anterior é recusado (`old_connection`), mesmo que os mesmos códigos já tenham sido confirmados de novo: podem ser de outra conta.
- **A trilha cita o vínculo que ficou gravado.** Duas confirmações ao mesmo tempo falam do mesmo registro.
- **O fim de um acesso é um gatilho**, na mesma transação do desligamento.

## Limites

- **Um código errado, digitado e confirmado, é aceito.** O Teseu não tem como conferir no Bling.
- **Um vendedor parado há mais tempo que o limite da sessão fica sem destino.** É a escolha segura agora. A entrega 9 precisa decidir se um caixa aberto conta como em uso.
- **Dois vendedores no mesmo computador e na mesma sessão** não são distinguidos: a sessão é de uma pessoa.
- **Quem copiar o cookie do computador e o da sessão** é tratado como aquele computador.
- Não resolve o tempo útil do aviso nem a hora em que o vendedor aparece no PDV (DT-22 e DT-23).

## Decisões que dependem do proprietário

1. Como a loja, o depósito, o vendedor e o operador aparecem na conta real, e se um operador atende por vários vendedores.
2. Se mais de uma conta do Bling pode pertencer à mesma empresa.
3. Se dois vendedores dividem um computador, e como trocam de sessão.

Enquanto não houver resposta, vale o mais restrito: na dúvida, ninguém recebe.

## Testar

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests/integration -p "test_links.py" -v
```

Os casos estão em `tests/integration/test_links.py` e `tests/ui/links.test.mjs`.
