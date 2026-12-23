# Roteiro do teste manual no Chrome e no Windows

Tempo: cerca de 40 minutos. Tudo é **simulado**: não usa credenciais, túnel nem o Bling real.

O teste responde ao que os testes automáticos não conseguem ver: **a notificação aparece mesmo na tela do Windows?** Ele também confirma, com os seus olhos, que um aviso obsoleto não aparece.

Os resultados do painel e o número de avisos foram ensaiados em 22/12/2026 em um navegador que bloqueia notificações. Em 23/12/2026 as notificações foram vistas no Chrome e no Windows do usuário: [resultados](POS_MONITORING_RESULTS.md#teste-manual-de-23122026). **Falta o teste 12, de tela cheia.**

Voltar para [o experimento](POS_MONITORING.md).

## 1. Preparar

### Windows

1. Em *Configurações › Sistema › Notificações*, deixe **Notificações** ligadas e, na lista de aplicativos, o **Google Chrome** ligado.
2. Desligue o **Não incomodar**.
3. Na mesma tela, abra *Ativar Não incomodar automaticamente* e **anote** se a opção sobre aplicativo em **tela inteira** está marcada. Não mude ainda: ela importa no teste 12.

### Iniciar o experimento

Abra o PowerShell na raiz do repositório. Confira a branch; deve aparecer `feat/bling-pos-monitoring-poc`:

```powershell
git branch --show-current
```

Confira se as portas estão livres. Este comando não deve listar nada:

```powershell
Get-NetTCPConnection -State Listen -LocalPort 8100,8101,8102 -ErrorAction SilentlyContinue
```

Inicie em modo simulado:

```powershell
$env:POS_MODE = "simulated"
```

```powershell
.\.venv\Scripts\python.exe -m experiments.pos_monitoring
```

*Como confirmar:* o terminal mostra "Experimento do PDV em modo simulated" e três endereços. Deixe-o aberto.

### Abrir as páginas

| Página | Endereço | Onde abrir |
| --- | --- | --- |
| Painel | <http://127.0.0.1:8101/> | No perfil normal do Chrome |
| Vendedor A | <http://127.0.0.1:8102/> | No mesmo perfil, em outra janela |
| Vendedor B | <http://127.0.0.1:8102/> | Em **outro perfil** do Chrome (ícone da conta › *Adicionar*). Uma aba comum do mesmo perfil não serve |

Durante os testes, não clique em **Apagar dados e pareamentos**: os vendedores fictícios somem da lista. Se clicar, reinicie o experimento.

## 2. Parear e permitir notificações

**Teste 1 — Parear o Vendedor A**

1. No painel, escolha **Vendedor A**, **Qualquer loja**, o nome `Caixa A` e clique em **Gerar código**.
2. Na página do Vendedor A, digite o código e clique em **Parear**.
3. Clique em **Permitir notificações** e, na pergunta do Chrome, em **Permitir**.

*Esperado:* a página diz "Recebendo avisos" e "Notificações permitidas". No painel, o `Caixa A` está **conectado**, com notificações **permitidas**.

**Teste 2 — Parear o Vendedor B**

Repita no outro perfil, com **Vendedor B** e o nome `Caixa B`. *Esperado:* os dois aparecem conectados.

**Teste 3 — O código vale uma vez**

Na página do Vendedor B, clique em **Desparear** e tente o mesmo código. *Esperado:* "Código inválido, vencido ou já usado". Gere outro código e pareie de novo.

## 3. Cenários

Em todos: escolha o cenário no painel, clique em **Executar** e olhe três lugares.

- **Tela do Windows:** a notificação apareceu?
- **Página do vendedor:** a lista *Avisos recebidos*.
- **Painel, tabela Eventos:** a coluna *Resultado*. O evento mais recente é o primeiro.

"Fechar a página" é fechar a aba do vendedor. Para reabrir, use o mesmo endereço; o pareamento continua valendo. **Reabra em até 60 segundos**: depois disso o aviso vence sozinho, e o teste não prova nada.

| # | Teste | O que fazer | Resultado esperado |
| --- | --- | --- | --- |
| 4 | Venda simulada | **Venda completa** | **Uma** notificação, só para A. A página diz "exibido pelo Chrome" |
| 5 | Vendas simultâneas | **Dois vendedores ao mesmo tempo** | **Uma** notificação para A e **uma** para B. Cada página mostra só a sua |
| 6 | Aviso que espera (controle) | Feche a página de A. **Evento entregue cinco vezes**. Espere 3 s e reabra | **Uma** notificação ao reabrir. Prova que o aviso esperou, e dá sentido aos testes 7 e 8 |
| 7a | Remoção do produto | Feche a página de A. **X incluído e depois removido**. Espere 5 s e reabra | **Nenhuma.** Painel, segunda linha: "aviso criado (sem oportunidade)"; contador *avisos cancelados* +1 |
| 7b | Remoção com a página aberta | **X incluído e depois removido** | **Uma**, antes da remoção. Ela **não** some da tela: o sistema não recolhe o que já foi exibido |
| 8 | Inclusão do produto sugerido | Feche a página de A. **Y incluído depois do aviso**. Espere 5 s e reabra | **Nenhuma.** Mesmo registro do 7a |
| 9 | Troca de vendedor | Com A e B abertos, **Vendedor muda de A para B** | **Uma**, só para B |
| 10a | Consulta lenta (controle) | **Consulta de 8 segundos**, sem tocar em nada | **Uma** para A, cerca de 8 s depois |
| 10b | Desligar e religar | **Consulta de 8 segundos** e, em até 6 s, **Desligar avisos** e **Ligar avisos** | **Nenhuma.** Painel: "processado (evento anterior a ativacao)" |
| 10c | Evento chega com os avisos desligados | **Desligar avisos**, **Consulta de 8 segundos** e, em até 6 s, **Ligar avisos** | **Nenhuma.** Mesmo registro do 10b |
| 10d | Pausa no dispositivo | **Consulta de 8 segundos** e, em até 6 s, na página de A, **Desativar avisos** e **Voltar a receber avisos** | **Nenhuma.** Mesmo registro do 10b |
| 10e | Depois de religar | **Evento entregue cinco vezes** | **Uma** para A: eventos novos voltam a avisar |
| 11 | Outra janela em primeiro plano | **Aviso daqui a 10 segundos** e, antes disso, abra o Bloco de Notas maximizado | **Uma**, por cima do Bloco de Notas. Clicar nela traz a página do vendedor |
| 12 | Bling em tela cheia | Abra o Frente de Caixa em uma janela do Chrome, **sem iniciar venda**. **Aviso daqui a 10 segundos** e, antes disso, volte ao Bling e pressione `F11` | **A observar.** É a principal pergunta deste roteiro |

**Sobre o teste 12**

- O experimento não se comunica com o Bling aberto na tela; ele só ocupa o monitor. Não inclua produtos nem finalize nada. Se preferir, use qualquer outro site em tela cheia: para o Windows, é igual.
- Se a notificação **não** aparecer, clique no relógio do Windows. Se ela estiver na central de notificações, o *Não incomodar* automático de tela inteira a escondeu. Desmarque a opção anotada na preparação, repita e registre os dois resultados.
- Repita o teste 12 ao menos três vezes, uma delas sem `F11`, só com a janela maximizada.

## 4. Coletar os resultados

1. Preencha a tabela:

| # | Notificações na tela | Esperado? | Som? | Tempo aproximado | Observação |
| --- | --- | --- | --- | --- | --- |
| 4 | | | | | |
| 5 (A / B) | | | | | |
| 6 | | | | | |
| 7a | | | | | |
| 7b | | | | | |
| 8 | | | | | |
| 9 (A / B) | | | | | |
| 10a | | | | | |
| 10b | | | | | |
| 10c | | | | | |
| 10d | | | | | |
| 10e | | | | | |
| 11 | | | | | |
| 12, tela cheia | | | | | |
| 12, maximizada | | | | | |

2. No painel, clique em **Baixar relatório sem identificadores**.
3. Anote as versões do Windows (`winver`) e do Chrome (`chrome://version`).

**Pode compartilhar:** a tabela, o relatório, as versões e os textos do painel. **Não compartilhe** capturas em que apareça o Bling com dados da empresa ou de clientes.

## 5. Interpretar

| O que a página diz | O que significa |
| --- | --- |
| exibido pelo Chrome | O Chrome entregou ao Windows. **Não garante** que apareceu: quem confirma são os seus olhos |
| enviado ao sistema, sem confirmação de exibição | O Windows não confirmou em 3 segundos. Costuma ser o *Não incomodar* |
| não exibido: sem permissão | Falta a permissão no Chrome |
| o Chrome não conseguiu exibir | Erro do Chrome; anote a versão |

| Situação | Conclusão |
| --- | --- |
| Testes 4 a 11 como esperado, e o 12 aparece em tela cheia | A notificação do Windows serve para o balcão |
| O 12 só aparece sem tela cheia, ou depois de mudar o *Não incomodar* | Serve com uma configuração em cada computador; entra no roteiro de instalação |
| O 12 nunca aparece | A notificação não serve sozinha. Avaliar outra forma de aviso antes da entrega 9 |
| Apareceu notificação em 7a, 8, 10b, 10c ou 10d | **Defeito.** Pare, baixe o relatório e registre o número do teste |
| Notificação na página do vendedor errado | **Defeito grave.** Pare e registre |
| O 6 ou o 10a não avisou | O teste não vale: confira se a página reabriu em até 60 s e se o vendedor está pareado e sem pausa |

O painel mostra tempos, mas **não tire conclusões sobre desempenho**: são poucas amostras, com um Bling fictício. Um P95 exige ao menos 20.

Este teste não valida o Bling. Continua em aberto se o evento real chega antes do pagamento e se o vendedor já está no pedido nesse momento.

## 6. Encerrar

1. Nas duas páginas de vendedor, clique em **Desparear**.
2. No terminal, pressione `Ctrl+C`. Tudo o que estava na memória é apagado.
3. Volte o modo ao padrão, desligado:

```powershell
Remove-Item Env:POS_MODE
```

4. Confirme que nada ficou ligado. O comando não deve listar nada:

```powershell
Get-NetTCPConnection -State Listen -LocalPort 8100,8101,8102 -ErrorAction SilentlyContinue
```

5. No Chrome, em cada perfil, abra `chrome://settings/content/notifications` e remova `http://127.0.0.1:8102`.
6. Desfaça o que mudou nas notificações do Windows, se quiser, e apague o perfil extra do Chrome.
