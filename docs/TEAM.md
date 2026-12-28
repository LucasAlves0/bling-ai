# Gestão da equipe

Como quem administra cuida das pessoas, dos convites e das unidades pela página, e como cada pessoa cuida das próprias sessões e do próprio e-mail. É a entrega 4.4, de 24/12/2026, validada só com dados fictícios.

Quem pode o quê está em [ACCESS.md](ACCESS.md#quem-pode-o-quê). Aqui está como isso é feito.

## O que cada tela faz

| Tela | Quem abre | O que permite |
| --- | --- | --- |
| Administração › Pessoas | Proprietário e administrador | Procurar, filtrar, alterar o acesso, encerrar sessões e remover o acesso |
| Administração › Convites | Os mesmos | Convidar, acompanhar o envio, reenviar e cancelar |
| Administração › Unidades | Os mesmos; só o proprietário muda | Criar, renomear e desativar |
| Administração › Vínculos | Os mesmos; só o proprietário liga lojas | Dizer qual loja é qual unidade e quem é cada vendedor ([como](LINKS.md)) |
| Administração › Computadores | Os mesmos | Autorizar e retirar o computador de uma pessoa |
| Administração › Integrações | Os mesmos | Ver a situação do Bling, verificar, conectar e desconectar ([como](INTEGRATIONS.md)) |
| Administração › Regras | Os mesmos; só o proprietário muda | Ver, simular e publicar [o que conta como venda](RULES.md) |
| Administração › Registro | Os mesmos | Consultar a [trilha administrativa](ACCESS.md#trilha-administrativa) |
| Configurações, Segurança | Cada pessoa, sobre si | Ver e encerrar as próprias sessões, pedir a autorização do computador e trocar o próprio e-mail |

A área existe em qualquer empresa, ligada ao Bling ou não. Um administrador vê todas as pessoas da empresa, mas só muda gerentes e vendedores. **Ninguém muda o próprio acesso pela página**, nem o proprietário.

## O caminho de uma mudança

```mermaid
sequenceDiagram
    actor U as Quem administra
    participant N as Página
    participant A as API
    participant P as PostgreSQL
    U->>N: escolhe o perfil e as unidades
    N->>U: mostra o que vai acontecer
    U->>N: confirma
    N->>A: a mudança e a versão que estava na tela
    A->>A: a rota: permissão, e senha digitada há até 10 minutos?
    A->>P: espera a vez nesta empresa
    A->>P: relê o perfil de quem pediu: ainda pode?
    A->>P: a versão ainda é a mesma?
    A->>P: muda, encerra sessões e registra na trilha, tudo junto
    A-->>N: feito, ou o motivo da recusa
```

- **Uma mudança por vez em cada empresa.** `lock_for_change` faz a segunda esperar a primeira. Sem isso, dois pedidos simultâneos poderiam rebaixar os dois últimos proprietários, cada um achando que o outro continuava.
- **O perfil é lido depois da espera.** Quem foi rebaixado enquanto aguardava recebe uma recusa.
- **A versão evita decisões sobre dados antigos.** Ela é a data da última alteração do vínculo ou da unidade. Se outra pessoa mudou antes, a resposta é 409, e a lista é lida de novo.
- **A versão também protege contra a repetição.** Se a resposta se perder, a página diz que não sabe o resultado e não repete sozinha. Se a pessoa repetir, a segunda tentativa não aplica nada duas vezes.
- **Uma ação e o registro dela são uma coisa só.** Se a trilha falhar, a mudança é desfeita.

## Regras

| Situação | O que acontece |
| --- | --- |
| Mudar o perfil | Encerra as sessões da pessoa nesta empresa. As permissões adicionais do perfil anterior não passam sozinhas |
| Mudar unidades, custos ou curadoria | Vale na próxima operação, sem tirar a pessoa |
| Dar custos ou curadoria | Só quem [pode conceder](ACCESS.md#quem-pode-o-quê). Retirar, qualquer um que gerencie a pessoa |
| Gerente ou vendedor sem unidade | Recusado, no código e no banco |
| Remover o acesso | Perde unidades e adicionais, e as sessões desta empresa terminam. A conta e as outras empresas continuam |
| Voltar | Só com um [convite novo](ACCESS.md#quem-volta-à-empresa), que não devolve nada do que a pessoa tinha |
| Encerrar sessões | Só as desta empresa e as que ainda não escolheram uma. Uma sessão aberta em outra empresa continua lá, mas precisa da senha de novo para entrar nesta. O acesso não muda. **Não pede a senha recente de quem encerra** |
| Desativar uma unidade | Recusado se ela for a única de alguém. A tela diz de quem; mude a pessoa de unidade ou remova o acesso antes |
| Convite para uma unidade desativada | Deixa de valer |
| Último proprietário | Não pode sair nem ser rebaixado |

**Por que encerrar sessões não espera a senha.** O que amplia ou retira um acesso pede a senha digitada há pouco. Encerrar sessões só contém um problema, como um computador esquecido aberto: cada segundo conta, e o pior que um uso indevido causa é a pessoa entrar de novo. É ela, a atingida, que digita a senha para voltar a esta empresa. O perfil de quem pede é conferido do mesmo jeito, e a ação entra no registro. Cancelar um convite segue a mesma regra.

**Não há suspensão temporária.** Remover o acesso e convidar de novo tem o mesmo efeito, com uma prova nova de identidade. **Também não há bloqueio da conta inteira na tela:** a conta é da pessoa, e quem administra uma empresa não decide sobre as outras.

### O que quem administra não vê

- **Outras empresas da pessoa.** Nenhuma tela nem mensagem diz que elas existem. O número de sessões encerradas conta só as desta.
- **O endereço novo de quem já saiu.** Se a pessoa trocar o e-mail depois de sair, a lista mostra só que ele mudou, e a busca não o encontra.
- **O link de um convite.** Ele vai só para o e-mail convidado.
- **A trilha da conta** (entradas, senhas e segundo fator), que é da pessoa.
- **Pessoas e convites de outra empresa.** Um identificador de lá recebe a mesma resposta de um que não existe.
- **No registro, para o administrador,** o e-mail de um convite acima do alcance dele. A ação aparece sem o endereço.

## Trocar o próprio e-mail

```mermaid
sequenceDiagram
    actor U as Pessoa
    participant A as API
    participant W as Worker
    U->>A: novo endereço, com a senha confirmada há pouco
    A-->>U: pedido registrado, sempre a mesma resposta
    W->>U: link de 24 horas, só para o endereço novo
    Note over U,A: o endereço atual continua valendo
    U->>A: abre o link na própria sessão e confirma
    A->>A: troca, encerra as outras sessões e inutiliza os links antigos
    W->>U: aviso ao endereço anterior
```

- **Só a própria pessoa troca.** Não existe campo de e-mail na gestão da equipe. Se um administrador pudesse trocá-lo, receberia o link de recuperação de outra pessoa.
- **O link só vale dentro da sessão de quem pediu.** Quem recebe a mensagem por engano não consegue nada com ela.
- **Se o endereço já é de outra conta**, a resposta é a mesma e nenhuma mensagem sai. Dizer "já existe" revelaria quem tem conta.
- **Limites:** um pedido por minuto e dez por dia, por pessoa e por endereço. Um pedido novo inutiliza o anterior. Eles não gastam a cota de convites do endereço, para ninguém impedir o convite de outra pessoa.
- **Depois da troca**, a sessão que confirmou continua com um código novo, e o segundo fator não muda.
- **Em um [backup restaurado](BACKUP.md#depois-de-restaurar)**, vale o endereço de hoje, se o banco de origem existir. Sem ele, volta o endereço antigo, e [cada um precisa ser confirmado](BACKUP.md#sem-o-banco-de-origem) antes de liberar.
- **Redefinir ou trocar a senha cancela um pedido em aberto**, que pode ser de quem sabia a senha antiga. [O que cada mudança cancela](ACCOUNT_SECURITY.md#que-links-cada-mudança-inutiliza).

## Registro

A página mostra a trilha da empresa, do mais novo para o mais antigo, com filtros por período, ação e resultado. O período usa o relógio de quem consulta. O **código do registro** liga a linha ao log do servidor.

A lista continua a partir do último registro visto, e não por número de página. Como novos registros entram no começo, a página 2 repetiria linhas da página 1.

## Decisões

| Escolha | Motivo | Alternativa e custo |
| --- | --- | --- |
| Uma trava por empresa | Simples de entender e suficiente: mudar acessos é raro | Travar só as linhas de cada regra seria mais rápido e mais fácil de errar |
| Enviar o acesso inteiro, e não uma alteração por vez | A tela mostra todas as consequências antes, e a trilha recebe tudo junto | Uma rota por campo deixaria estados pela metade |
| Procurar pessoas com `POST` | O nome ou e-mail procurado não vai para o endereço, que fica em históricos e logs | Um `GET` seria mais comum, mas exporia o dado |
| Sem atualização automática das listas | Uma lista que muda sob o dedo leva a clicar na pessoa errada | É preciso atualizar para ver o que outra pessoa fez |

## Limites

- **Listas fora da tela não avisam que mudaram.** A versão recusa a decisão antiga, mas só ao salvar.
- **Um pedido de troca de e-mail não aparece para quem administra.**
- **Quem estiver na sessão aberta de uma pessoa sem segundo fator e souber a senha dela** consegue trocar o endereço. O aviso ao anterior é o sinal. Com o fator, a confirmação também pede o código.
- **Errar o código ao confirmar a senha perde o formulário aberto.** A senha já foi aceita, e a página volta à etapa do código.
- **A trilha não tem exportação nem prazo de retenção** (DT-33).

## Desempenho

Medido em 24/12/2026, neste computador, com dados sintéticos. Mediana em milissegundos pela rota inteira; entre parênteses, o valor que 95% das vezes não foi ultrapassado:

| Operação | 50 pessoas, mil registros | 500 pessoas, 100 mil registros |
| --- | --- | --- |
| Listar pessoas | 21 (24) | 24 (27) |
| Primeira página do registro | 19 (25) | 20 (25) |
| Registro com um filtro que não encontra nada | 19 (23) | 41 (44) |
| Alterar um acesso | 34 (45) | 35 (42) |
| Listar pedidos, com as três conferências e o Bling simulado | 15 (18) | 16 (20) |

A lista de pessoas e o registro quase não mudam com o volume. O filtro sem resultado percorre a trilha inteira; em uma loja, ela fica muito abaixo de 100 mil linhas. A trava por empresa só faz esperar quem altera acessos ao mesmo tempo.

## Conceitos

- **Concorrência otimista:** em vez de reservar o registro enquanto alguém pensa, a aplicação confere, ao salvar, se ele ainda é o mesmo que foi lido. Veja `_target`, em `app/access/team.py`.
- **Gatilho adiado:** a regra "gerente e vendedor têm uma unidade" só é conferida no fim da transação. Assim, é possível trocar uma unidade por outra, passando por um momento sem nenhuma. Veja `keep_a_unit`, na migração `0019`.
- **Paginação por cursor:** "os próximos depois deste", em vez de "a página 3". Veja `app/access/trail.py`.

## Testar

Os módulos são `test_team` e `test_own_account`, em `tests/integration/`, e `team.test.mjs` e `own.test.mjs`, em `tests/ui/`. As instruções estão em [TESTING.md](TESTING.md).
