# Experimento: avisos durante a venda no Frente de Caixa

Prova de viabilidade da [entrega 2](../ROADMAP.md#2-prova-de-viabilidade-no-frente-de-caixa). O código está em `experiments/pos_monitoring/` e é temporário: serve para responder a uma pergunta, não para uso contínuo.

**Estado em 23/12/2026: viável com restrições, validação parcial.** Validado em simulação e, em parte, com o Bling real. A identificação antecipada do vendedor está em espera. Números, hipóteses e decisões em [POS_MONITORING_RESULTS.md](POS_MONITORING_RESULTS.md).

- [Pergunta e hipóteses](#pergunta-e-hipóteses)
- [Como funciona](#como-funciona)
- [Experimentar sem o Bling](#experimentar-sem-o-bling)
- [Validação real](#validação-real)
- [Encerrar e limpar](#encerrar-e-limpar)
- [Decisões](#decisões)
- [Segurança e privacidade](#segurança-e-privacidade)
- [Limitações](#limitações)
- [Fontes oficiais](#fontes-oficiais)

## Pergunta e hipóteses

> É possível avisar o vendedor certo, no computador certo, enquanto a venda ainda está aberta?

| | Hipótese | O que a documentação diz | Situação em 23/12/2026 |
| --- | --- | --- | --- |
| H1 | O caixa gera um evento a cada mudança, antes do pagamento | Há eventos de criação, atualização e exclusão de pedido. Não diz em que momento do caixa são enviados | Confirmada com restrição: só depois que a venda é salva |
| H2 | O detalhe do pedido já mostra os itens quando o evento chega | O evento não traz itens; `GET /pedidos/vendas/{id}` traz | Confirmada na amostra, exceto na finalização |
| H3 | O vendedor está no pedido antes do pagamento | A ajuda diz que o vendedor é escolhido [na aba Pagamento](https://ajuda.bling.com.br/hc/pt-br/articles/10448621211671), ou atribuído sozinho [no login do vendedor](https://ajuda.bling.com.br/hc/pt-br/articles/360035444474-Cadastrar-vendedores) | **Parcial, em espera** |
| H4 | O pedido identifica o caixa ou a pessoa logada | Nenhum campo de usuário, operador ou terminal na referência da API | Sem evidência |
| H5 | O aviso chega em poucos segundos | O Bling não publica prazo de entrega do webhook | Parcial: medido até a leitura dos itens |
| H6 | O Chrome mostra o aviso com o caixa em primeiro plano | Depende da permissão do Chrome e do Windows | Não testada com o caixa |

H3 é a que decide: se o vendedor só for escolhido no pagamento, o pedido pode nem existir antes disso, e o aviso chega tarde. O que foi observado e o que ainda não está provado: [Hipóteses](POS_MONITORING_RESULTS.md#hipóteses).

## Como funciona

```mermaid
flowchart LR
    F[Frente de Caixa] --> B[(Bling)]
    B -->|webhook assinado| T[Túnel HTTPS]
    T --> R
    subgraph PC[Computador do experimento]
        R[Receptor :8100] --> M[Monitor<br>fila, diferenças e regra]
        P[Painel :8101] --- M
        M --> D[Dispositivos :8102]
    end
    M -->|GET do detalhe, REST| B
    D -->|SSE| C[Chrome do vendedor]
```

```mermaid
sequenceDiagram
    actor V as Vendedor
    participant B as Bling
    participant R as Receptor
    participant M as Monitor
    participant C as Chrome
    V->>B: inclui o produto (T0)
    B->>R: evento do pedido (T1)
    R->>R: tamanho, assinatura, empresa, repetição (T2)
    R-->>B: 200, sem esperar a consulta (T3)
    M->>B: GET do detalhe
    B-->>M: itens, vendedor, situação (T4)
    M->>M: diferenças e regra (T5)
    M->>C: aviso só ao dispositivo pareado (T6)
    C->>M: recibo com T7 (chegou) e T8 (exibido)
```

| Arquivo | Responsabilidade |
| --- | --- |
| `webhook.py` | Assinatura e formato do evento |
| `orders.py` | Leitura do pedido, diferenças e situação da venda |
| `bling_api.py` | OAuth e consultas REST, só leitura |
| `monitor.py` | Repetição, agrupamento, regra, destino e medições |
| `devices.py` | Pareamento e entrega por dispositivo |
| `apps.py` | As três aplicações HTTP |
| `simulator.py`, `load_test.py`, `verification.py` | Bling fictício, cenários, carga e conferência de cada aviso |
| `static/` | Painel e página do vendedor |

**Janela da venda.** Uma venda é ativa se a situação está em `POS_ACTIVE_STATUSES` e houve mudança nos últimos `POS_INACTIVITY_MINUTES` (20). A janela mede inatividade, não a duração do atendimento.

**Regra fictícia.** O produto X está no pedido e o Y não. No modo real só existe se a empresa informar um par autorizado; sem ele, o experimento apenas observa.

**Quando não avisa.** Em qualquer dúvida, ninguém recebe: sem vendedor, sem dispositivo pareado, loja diferente, venda encerrada ou inativa, evento com mais de 60 segundos, detalhe que ainda não reflete o evento, evento mais novo na fila que muda vendedor, loja ou situação, ou pedido já avisado. O motivo aparece no painel.

O detalhe reflete o evento quando vendedor, loja, situação e total coincidem. Um campo que o evento não traz não é comparado; um vínculo que ele declara vazio (`0`), sim. A unidade de negócio só existe no detalhe, então não há com que compará-la.

### Validade de um aviso

Criar um aviso não garante que ele saia. As mesmas regras valem em três momentos, em um só lugar (`_ineligible`, em `monitor.py`): ao criar, a cada nova leitura do pedido e no instante do envio, inclusive em um reenvio.

| Situação | O que acontece |
| --- | --- |
| X saiu, Y entrou, venda encerrada, excluída ou inativa, ou mudou de vendedor, loja ou unidade | **Retirado** de vez |
| Dispositivo pausado, revogado ou trocado; avisos desligados | **Retirado** de vez |
| O evento foi recebido antes de ligar os avisos, retomar o dispositivo ou parear | Atualiza o pedido, mas **não gera aviso** |
| Há evento na fila, a última consulta falhou ou o detalhe ainda diverge | **Retido** até uma leitura confirmar o pedido, ou até vencer (60 segundos) |

Cada evento recebido ganha um número, e ligar, retomar e parear guardam o número atual: só vale o que vier depois. Em um grupo de eventos, conta o último **recebido**. Ligar o que já está ligado não muda nada.

Reter não custa consultas: usa a leitura que o próprio evento já provoca. O preço é esperar um pouco mais quando a venda muda sem parar.

**Enviado não é exibido.** Um aviso sem recibo pode ter aparecido ou não. Se perde a validade, não é reenviado (`avisos_sem_reenvio`), mas o experimento **não afirma que o recolheu**: a notificação que já está na tela continua lá. Se o recibo chegar depois, conta em `recibos_de_avisos_ja_invalidos`.

### Quem recebe o aviso

O Bling separa coisas que no balcão parecem uma só, e a API não mostra todas:

| | O que é | O experimento enxerga? |
| --- | --- | --- |
| **Vendedor** | Campo do pedido, ligado a um cadastro de vendedor | **Sim, e é o único usado.** Vem no evento e no detalhe |
| **Usuário** | Quem fez login no Bling | Não. Nenhum campo do pedido o informa |
| **Operador** | Quem está atendendo no caixa | Não. Só a própria pessoa pode dizer |
| **Caixa** | O computador ou o caixa aberto | Não. A listagem aceita um filtro de controle de caixa, mas o pedido não traz o campo |

Quem liga o vendedor ao navegador é uma pessoa, no pareamento. O experimento não confirma se é ela mesma que está diante da tela.

**Computador compartilhado.** O aviso segue o vendedor escrito no pedido, não quem está logado.

- Cada perfil do Chrome recebe os avisos de **um** vendedor. Parear outro no mesmo perfil encerra o anterior.
- Para dois vendedores no mesmo computador, use dois perfis. Os dois avisos aparecem na mesma tela, e quem estiver ali vê ambos.
- Se alguém vende sem trocar o vendedor do pedido, o aviso vai para o vendedor registrado. O experimento não tem como perceber; por isso a página pergunta "Era a minha venda?".

### Dados em memória e retenção

Se alguém autorizar **outra empresa**, tudo o que veio da anterior é apagado, com os pareamentos. Com `POS_COMPANY_ID` preenchida, uma conta diferente é recusada. Até a empresa ser conhecida, nenhum aviso sai e o Bling é orientado a reenviar os eventos.

Nada é gravado em disco, exceto o relatório, se alguém o baixar. Encerrar o programa ou clicar em **Apagar dados e pareamentos** apaga tudo o que veio dos pedidos e os pareamentos. Tokens, identificador da empresa, nomes das situações e contadores ficam até encerrar.

| Dado | Limite |
| --- | --- |
| ID de evento já recebido | 3 dias ou 50.000 |
| Última leitura de cada pedido: IDs, códigos, quantidades, valores, vendedor, loja e situação | 2.000 pedidos |
| Linha do tempo com os eventos e o que resultou deles | 500 eventos |
| Código de pareamento, só o resumo criptográfico | 5 minutos |
| Pareamento, com o nome digitado e o resumo do token | Até o fim do experimento (8 horas) |
| Avisos por dispositivo | Entregues por até 60 segundos; saem da memória no primeiro aviso após 1 hora |
| Tokens do Bling, identificador da empresa e nomes das situações | Até encerrar o programa |
| Tempos e contadores, sem identificadores | 5.000 amostras por etapa |

Depois das 8 horas o programa deixa de aceitar eventos, mas **não apaga sozinho** o que já guardou: encerre-o.

### Variáveis

Ficam em `experiments/pos_monitoring/.env`, separado do `.env` da aplicação. O modelo é o `.env.example` da mesma pasta.

| Variável | Padrão | Uso |
| --- | --- | --- |
| `POS_MODE` | `off` | `simulated` ou `real`; desligado, o programa não inicia |
| `POS_BLING_CLIENT_ID`, `POS_BLING_CLIENT_SECRET` | — | Aplicativo do Bling, só no modo real |
| `POS_TRIGGER_CODE`, `POS_SUGGESTION_CODE`, `POS_SUGGESTION_TEXT` | — | Par autorizado e texto do aviso |
| `POS_ACTIVE_STATUSES` | `Em aberto` | Situações de venda aberta, separadas por vírgula |
| `POS_INACTIVITY_MINUTES` | 20 | Janela de inatividade |
| `POS_NOTICE_TTL_SECONDS` | 60 | Validade do aviso e idade máxima do evento |
| `POS_EXPERIMENT_HOURS` | 8 | Depois disso, nada é avisado nem guardado |
| `POS_REQUESTS_PER_SECOND` | 2 | Ritmo de consultas; o limite da conta inteira é 3 |
| `POS_WEBHOOK_PORT`, `POS_PANEL_PORT`, `POS_DEVICE_PORT` | 8100, 8101, 8102 | Só mude se houver conflito |

## Experimentar sem o Bling

Não usa credenciais nem rede externa. É também a primeira etapa da validação, porque só no seu Chrome dá para ver a notificação do Windows.

```powershell
$env:POS_MODE = "simulated"
```

```powershell
.\.venv\Scripts\python.exe -m experiments.pos_monitoring
```

Abra o painel em <http://127.0.0.1:8101/> e a página do vendedor em <http://127.0.0.1:8102/>.

**O passo a passo está no [roteiro do teste manual](POS_MANUAL_TEST.md):** pareamento, permissão, 12 testes com o resultado esperado, coleta, interpretação e encerramento.

Testes e carga simulada: [TESTING.md](../TESTING.md#experimento-do-pdv).

## Validação real

Faça só com a autorização da empresa, em horário calmo e com produtos de teste. **Quem altera vendas é você ou um funcionário autorizado, no próprio Frente de Caixa.** O experimento só lê. Se ele parar, o caixa continua igual.

Não envie na conversa: segredo, códigos, conteúdo de webhooks, nomes de clientes ou números de pedidos. Pode compartilhar o **relatório sem identificadores** do painel e as respostas das tabelas abaixo.

### Etapa 1 — Aplicativo no Bling (15 min)

1. Em *Central de Extensões › Área do Integrador*, crie um aplicativo **privado** só para o teste. Um aplicativo separado evita mexer no que já existe: mudar os escopos revoga as autorizações.
2. Escopos, sempre de **leitura**: pedidos de venda, situações e seus módulos, e dados básicos da empresa. Os nomes na tela podem ser outros. Não marque escrita.
3. Link de redirecionamento: `http://127.0.0.1:8101/oauth/callback`. O Bling aceitou esse endereço local em 23/12/2026. Se recusar, pare aqui e me diga a mensagem, sem dados da conta.
4. Crie o arquivo local e preencha `POS_MODE=real`, `POS_BLING_CLIENT_ID` e `POS_BLING_CLIENT_SECRET` com os valores da aba *Informações do app*:

```powershell
if (Test-Path experiments\pos_monitoring\.env) { "O .env do experimento ja existe e foi mantido." } else { Copy-Item experiments\pos_monitoring\.env.example experiments\pos_monitoring\.env }
```

```powershell
notepad experiments\pos_monitoring\.env
```

Deixe os códigos de produto vazios por enquanto. *Como confirmar:* o Git não pode listar o arquivo.

```powershell
git status --short experiments
```

### Etapa 2 — Iniciar e publicar só o receptor (10 min)

O Bling precisa de um endereço HTTPS público. O túnel encaminha **somente a porta 8100**, que só tem o webhook e um health check. Nunca aponte um túnel para 8000, 8101 ou 8102.

| | Cloudflare Quick Tunnel | ngrok, plano gratuito |
| --- | --- | --- |
| Conta | Não precisa | Precisa |
| Endereço | Muda a cada execução | Fixo |
| Limites | 200 requisições simultâneas, sem garantia de disponibilidade | 1 GB e 20 mil requisições por mês |
| Privacidade | Sem painel de inspeção | O painel guarda e repete requisições, com o conteúdo |
| Para este teste | **Recomendado** | Só se o endereço fixo for necessário, com a inspeção desligada |

Nos dois casos os eventos passam pelo servidor do fornecedor. Eles contêm IDs, número e total do pedido, sem nome de cliente nem itens.

1. Se ainda não tiver o `cloudflared`, instale-o:

```powershell
winget install --id Cloudflare.cloudflared
```

2. Em um terminal, inicie o experimento. Se `POS_MODE` tiver sido definida no terminal, remova-a antes: ela vale mais que o arquivo.

```powershell
Remove-Item Env:POS_MODE -ErrorAction SilentlyContinue
```

```powershell
.\.venv\Scripts\python.exe -m experiments.pos_monitoring
```

3. Em outro terminal, abra o túnel e copie o endereço `https://….trycloudflare.com`:

```powershell
cloudflared tunnel --url http://127.0.0.1:8100
```

4. O endereço pode levar alguns minutos para existir no DNS. Espere sem reiniciar: cada reinício cria outro endereço. Em 23/12/2026, dos quatro túneis abertos, um levou cerca de 1,5 minuto, outro cerca de 5, e um não respondeu em 11.
5. *Como confirmar*, trocando o endereço: o primeiro comando deve responder `OK`; o segundo deve falhar com **404**.

```powershell
Invoke-RestMethod https://SEU-ENDERECO.trycloudflare.com/health
```

```powershell
Invoke-RestMethod https://SEU-ENDERECO.trycloudflare.com/api/estado
```

### Etapa 3 — Webhook e autorização (10 min)

1. Na aba *Webhooks* do aplicativo, cadastre o servidor `https://SEU-ENDERECO.trycloudflare.com/webhooks/bling`, o recurso **pedido de venda** com criação, atualização e exclusão, versão **v1**.
2. No painel, clique em **Autorizar no Bling** e conclua o consentimento. Os webhooks só começam depois disso.
3. *Como confirmar:* o painel mostra **receptor pronto**.

### Etapa 4 — Linha do tempo de uma venda (20 min)

Um caixa por vez. Antes de cada ação, escreva-a em **Marcar uma ação no caixa** e clique no mesmo instante em que agir.

| Ação no caixa | Chegou evento? | Vendedor no detalhe | Observação |
| --- | --- | --- | --- |
| Abrir a venda, sem itens | | | |
| Incluir o primeiro produto | | | |
| Mudar a quantidade | | | |
| Incluir e remover outro produto | | | |
| Aplicar desconto | | | |
| Abrir a tela de pagamento | | | |
| Escolher o vendedor | | | |
| Finalizar | | | |
| Em outra venda: cancelar | | | |

Escolha o vendedor **antes** do primeiro produto; foi assim que o pedido nasceu mais cedo no teste de 23/12/2026. A marca vale para o próximo evento de **qualquer** pedido, então confira pelo apelido se ele é o da sua venda.

Se a situação aparecer como desconhecida ou diferente de "Em aberto", ajuste `POS_ACTIVE_STATUSES` com o nome mostrado e reinicie. Baixe o relatório ao terminar.

**Ponto de decisão.** Se nenhum evento chegar antes do pagamento, ou se o vendedor ficar *ausente* até lá, a identificação automática não serve ao objetivo. Registre e siga para a etapa 6. Na execução de 23/12/2026 a validação parou aqui, por decisão do usuário.

### Etapa 5 — Dois vendedores e a notificação (30 min)

1. Preencha `POS_TRIGGER_CODE` e `POS_SUGGESTION_CODE` com um par **autorizado pela empresa** e reinicie. Reiniciar apaga os tokens: autorize de novo.
2. Cada vendedor abre uma venda, uma por vez. É assim que o apelido dele (`vend-…`) aparece no painel e pode ser pareado.
3. Pareie cada um. A página do dispositivo só mostra notificações em `127.0.0.1` ou HTTPS; em `http://192.168…` o Chrome bloqueia. Opções:
   - **No mesmo computador:** dois perfis do Chrome. Basta para testar o destino.
   - **Em dois computadores:** no PC do vendedor, um túnel SSH até o PC do experimento, que precisa do OpenSSH Server do Windows. Depois abra <http://127.0.0.1:8102/>.

```powershell
ssh -N -L 8102:127.0.0.1:8102 USUARIO@PC-DO-EXPERIMENTO
```

4. Os dois vendem ao mesmo tempo, com o Frente de Caixa em primeiro plano. Cada um marca na página **Era a minha venda** ou **Não era a minha venda**.
5. Repita ao menos 20 vezes antes de ler um P95. Abaixo disso, o painel não o calcula.

### Etapa 6 — Encerramento

Siga [Encerrar e limpar](#encerrar-e-limpar) no mesmo dia e envie o relatório e as tabelas.

### Como ler o resultado

| Sinal | Interpretação |
| --- | --- |
| Vendedor presente antes do pagamento, avisos corretos e em poucos segundos | O caminho automático é viável |
| Nenhum evento até o vendedor ser escolhido | A venda ainda não foi salva pelo Bling. Confira se ela aparece em Pedidos de Venda |
| Eventos só depois de finalizar | O webhook não serve para avisar durante a venda |
| "Rejeitado: assinatura" subindo | Segredo errado no `.env` ou tráfego estranho no endereço |
| Nenhum evento | Falta a autorização, o escopo, ou o endereço do túnel mudou |

## Encerrar e limpar

A ordem importa: enquanto houver webhook cadastrado, o Bling insiste por até 3 dias e depois desativa a configuração.

1. Remova o webhook e o servidor na aba *Webhooks* do aplicativo.
2. Desinstale o aplicativo em *Minhas instalações* ou exclua-o. Isso revoga os tokens.
3. `Ctrl+C` no terminal do túnel e no do experimento. Os dados estavam só na memória.
4. No Chrome, retire a permissão de notificações de `127.0.0.1:8102`.
5. Apague o arquivo com o segredo e os relatórios que não precisar guardar:

```powershell
Remove-Item experiments\pos_monitoring\.env
```

*Como confirmar:* este comando não deve listar nada.

```powershell
Get-NetTCPConnection -State Listen -LocalPort 8100,8101,8102 -ErrorAction SilentlyContinue
```

Parada rápida, sem encerrar tudo: **Desligar avisos** no painel.

## Decisões

| Decisão | Por quê | Alternativa e custo |
| --- | --- | --- |
| Reagir a eventos | O Bling avisa quando algo muda; não se gasta consulta quando nada acontece | Consultar em intervalos gasta o limite da conta e atrasa em média meio intervalo |
| Responder o webhook antes de consultar | O Bling espera até 5 segundos e reenvia; a consulta pode demorar mais | Processar antes de responder geraria repetições nas horas de pico |
| Guardar os IDs dos eventos (idempotência) | O mesmo evento pode chegar várias vezes e deve ter um só efeito | Sem isso, avisos repetidos |
| Agrupar eventos do mesmo pedido | O detalhe sempre mostra o estado atual: uma consulta atende a todos | Uma consulta por evento esgota o limite antes |
| REST para o detalhe | O webhook exige um aplicativo REST; o mesmo token lê o pedido em 1 requisição | O MCP exige outra autorização e, na simulação da aplicação, 7 requisições por consulta |
| SSE, não WebSocket | O fluxo é só do servidor para a página, e o navegador reconecta sozinho | WebSocket valeria a pena com mensagens frequentes nos dois sentidos |
| Notificação da página, não *push* | Não depende de serviço externo nem de chaves | Exige a aba aberta. *Web Push* funciona com ela fechada, com mais partes para manter |
| Pareamento por código | Verificável, revogável e sem senha: o painel gera, o vendedor digita | Supor o destino pelo computador ou avisar todos arrisca o vendedor errado |
| Três portas | A única porta pública não tem como alcançar o painel | Uma porta só dependeria de regras de rota no túnel |
| Tudo em memória | Encerrar apaga; não há arquivo com dados da empresa | Reiniciar perde pareamentos, tokens e a lista de eventos já vistos |
| Medições no próprio programa | Bastam contadores e tempos por etapa | Uma ferramenta de observabilidade só se justifica com uso contínuo |
| Testes com HTTP real no transporte | Assinatura, limites e reconexão são o que mais falha | Simular as funções internas não os exercitaria |

Nenhum modelo de IA participa: tudo aqui é determinístico, e o custo com tokens é zero. Não há dependência nova.

## Segurança e privacidade

- A assinatura é conferida sobre os bytes recebidos, em tempo constante, antes de interpretar o conteúdo. Corpo acima de 64 KB ou lento é recusado.
- Evento de outra empresa é recusado. O leitor REST só faz `GET`, em quatro caminhos.
- Contato, documento, observações e parcelas são descartados na leitura. Pedidos, vendedores e lojas viram apelidos com chave sorteada a cada execução. O painel local mostra códigos de produto; o relatório, não.
- O aviso não leva dados do pedido, do cliente ou do produto, só o texto configurado.
- No retorno da autorização, um `state` errado é recusado sem consumir a tentativa verdadeira; o certo vale uma vez, por 10 minutos. Uma autorização ou renovação antiga que termine depois não substitui a mais nova.
- A rota que liga cada aviso ao pedido de origem só existe no modo simulado e no painel local; serve para conferir a carga.
- O código de pareamento vale 5 minutos e uma vez, com limite de tentativas. O cookie não é acessível a scripts nem enviado por outros sites.
- Painel e dispositivo recusam Host e origem externos, com a mesma proteção da aplicação principal, que não foi alterada.

**Riscos que permanecem:** qualquer pessoa com o endereço do túnel alcança o receptor e pode ocupá-lo com requisições inválidas; quem tem acesso ao computador vê o painel, que não tem login; monitorar vendas por vendedor é dado de pessoas, então os funcionários precisam saber do teste.

## Limitações

- Uma venda que o Bling ainda não salvou é invisível para o webhook e para a API.
- O modo real **começa com os avisos ligados**. Para só observar, clique em **Desligar avisos** antes de autorizar. Sem um par de produtos configurado, nada é avisado de qualquer forma.
- Um processo, uma empresa e estado só em memória.
- O ritmo de 2 consultas por segundo vale só para este programa. As outras integrações da empresa não são vistas; se elas ocuparem o limite, o Bling responde 429 e há duas novas tentativas, depois de 0,5 e 1 segundo.
- Um aviso já entregue não pode ser recolhido se a venda mudar em seguida.
- Uma troca de itens que mantém o mesmo total não é percebida se o detalhe estiver atrasado: o evento não traz os itens.
- Um evento repetido depois de reiniciar é tratado como novo; se tiver mais de 60 segundos, não gera aviso.
- Uma mudança desfeita entre duas consultas não é vista: o detalhe mostra o estado atual, não o histórico.
- "Exibido" é o que o Chrome informou. O Windows pode ocultar o aviso.
- A aba precisa ficar aberta. O Chrome pode suspender abas em segundo plano para economizar memória.

## Fontes oficiais

Consultadas em 22 e 23/12/2026.

- Bling: [webhooks](https://developer.bling.com.br/webhooks), [aplicativos e OAuth](https://developer.bling.com.br/aplicativos), [limites](https://developer.bling.com.br/limites), [referência da API](https://developer.bling.com.br/referencia), [migração para JWT](https://developer.bling.com.br/migracao-jwt), [servidor MCP](https://developer.bling.com.br/mcp-server)
- Bling, ajuda: [vendas no Frente de Caixa](https://ajuda.bling.com.br/hc/pt-br/articles/360035625414-Fazer-vendas-no-Frente-de-Caixa), [cadastro de vendedores](https://ajuda.bling.com.br/hc/pt-br/articles/360035444474-Cadastrar-vendedores)
- Cloudflare: [Quick Tunnels](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/)
