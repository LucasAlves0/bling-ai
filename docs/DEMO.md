# Demonstração local

O Teseu em funcionamento no seu computador, com duas lojas inventadas e um **caixa de mentira** no lugar do Frente de Caixa. Serve para conferir as entregas 6 a 15 sem nenhum dado real.

- **Não lê o `.env`**, não sai do computador, não chama IA e não acessa o Bling. O assistente segue um roteiro fixo. Duas opções mudam isso, só se você pedir: [um modelo de verdade](#com-um-modelo-de-verdade) e [a internet](#com-a-internet).
- **Usa o banco dos testes**, na porta 55432. Cria um banco próprio e o apaga ao encerrar.
- **Os avisos do navegador ficam desligados.** As sugestões aparecem na página.
- **Pode ficar aberta junto com o Teseu de verdade:** o endereço, as portas e o cookie são outros.

## Abrir

Com o Docker Desktop aberto, na raiz do repositório:

```powershell
docker compose --env-file tests/integration/banco.env -p bling-ai-test up -d --wait
.\.venv\Scripts\python.exe -X utf8 tests\integration\demo.py
```

Em cerca de meio minuto aparecem dois endereços. Abra os dois no Chrome, em abas lado a lado:

| Endereço | O que é |
| --- | --- |
| `http://teseu-demo.localhost:8011` | O caixa de mentira. Vende, inclui peças, finaliza e cancela |
| `http://teseu-demo.localhost:8010` | O Teseu |

Entre no Teseu pelos botões "Entrar no Teseu como…" do caixa. Eles dispensam a senha e já trazem o computador autorizado de cada vendedor. Para ver duas pessoas ao mesmo tempo, abra uma janela anônima.

Para encerrar, use **Ctrl+C** no PowerShell. Fechar a janela deixa o banco da demonstração para trás; ele some com o `down -v` de [TESTING.md](TESTING.md#integração-com-o-postgresql).

### Com um modelo de verdade

**Custa dinheiro.** As lojas continuam inventadas. O programa pede a chave sem mostrá-la, e ela some quando ele fecha:

```powershell
.\.venv\Scripts\python.exe -X utf8 tests\integration\demo.py --modelo anthropic-haiku-5.5
```

O outro é `openai-gpt-6-luna`, e os dois podem ir juntos, repetindo `--modelo`. Ele responde só na loja de Ana, com o teto de US$ 0,05 por pergunta e US$ 0,50 no total de cada vez que a demonstração é aberta. O teto é uma estimativa: ponha outro no painel do provedor. Sem `--buscador`, o programa só alcança o endereço do provedor escolhido. Não escreva dados da sua loja.

### Com a internet

Suba o buscador e diga o endereço dele. Só as palavras que a resposta mostra saem daqui:

```powershell
docker compose -f compose.search.yaml -p teseu-busca up -d --wait
```

```powershell
.\.venv\Scripts\python.exe -X utf8 tests\integration\demo.py --buscador http://127.0.0.1:8088
```

Como Ana, pergunte "Pesquise na internet o que significa o erro E21 da lavadora Electrolux". No fim, desligue o buscador:

```powershell
docker compose -f compose.search.yaml -p teseu-busca down
```

## Roteiro

| Passo | O que fazer | O que deve acontecer |
| --- | --- | --- |
| 1 | No caixa de Fábio, **Vender uma bomba**. Depois, **Entrar no Teseu como Fábio** | Operações mostra a venda aberta, e um aviso diz que ela tem uma sugestão |
| 2 | **Ver sugestão** e **Já ofereci** | Ela sai da tela e vai para Recentes |
| 3 | No caixa, **Incluir o retentor** e **Finalizar** | Em Operações, a venda aparece como finalizada |
| 4 | **Vender uma bomba** no caixa de Nina, e olhar como Fábio | Fábio não vê a venda nem a sugestão de Nina |
| 5 | **Entrar como Bruno**, gerente da Norte | Só a venda de Nina, que é da unidade dele |
| 6 | **Entrar como Ana**, proprietária, e abrir Sugestões | Resultados mostra "1 de 1", com a venda de Fábio em "Mais recentes" |
| 7 | **Vender uma bomba** no caixa de Otto e **Entrar como Davi** | Só a venda da outra loja, mesmo com os mesmos códigos do Bling |
| 8 | Como Ana, em Sugestões, **Pausar** a regra. Vender outra bomba com Fábio | A venda aparece, sem sugestão. Depois, **Retomar** a regra |
| 9 | Como Fábio, **Pausar sugestões** | Nenhuma nova chega a Fábio. Nina continua recebendo |

### Recomendações aprendidas

Entre como Ana e abra **Sugestões**. As vendas de seis meses são inventadas, com dois hábitos plantados.

| O que fazer | O que deve acontecer |
| --- | --- |
| **Pedir análise** e, em instantes, **Atualizar** | A análise fica pronta e diz que as vendas são inventadas |
| **Ver pares** | Bomba e retentor aparecem com o aviso de que já há uma regra escrita à mão. Filtro e anel de vedação, não |
| Decidir sobre filtro → anel, aceitando com a compatibilidade confirmada, e publicar | A regra aparece na lista, marcada como "Aprendida" |
| **Tirar de vigor** | A do anel sai de vigor, e a da bomba continua |

Também funcionam Produtos, com um catálogo inventado, e Administração.

### Conversas

Abra **Conversas** e pergunte. As respostas da loja vêm do Bling simulado; as gerais são frases prontas, porque nenhum modelo de IA é chamado.

| Entre como | Pergunte | O que deve acontecer |
| --- | --- | --- |
| Fábio | Tem retentor em estoque? | O estoque da unidade dele, com a fonte e o horário |
| Fábio | Qual o total de vendas hoje? | O Teseu diz que ainda não faz isso por ele |
| Ana | Qual o total de vendas entre 1 e 7 de dezembro de 2026? | O total da empresa, com os critérios usados |
| Fábio | Depois da primeira: E agora? | O mesmo produto, com "Aproveitado da pergunta anterior" em **De onde veio** |
| Ana | Quais foram os mais vendidos ontem? | A lista por quantidade. Depois, na mesma conversa: |
| | E na semana passada? | A mesma lista, refeita para a semana do calendário |
| | Qual teve a maior queda? | O produto que mais caiu, ou uma pergunta se os períodos têm durações diferentes. Responda "Sim". **Às segundas**, ontem faz parte da semana passada, e o Teseu pede dois períodos que não se cruzem: diga as datas |
| | O estoque dele dura 5 dias no ritmo da semana passada? | O saldo e a conta |
| | Para que serve essa peça? | Uma orientação pronta, que não diz em que aparelho serve |
| | Tocar em **Gerar outra resposta** e depois em **Anterior** | As duas versões ficam guardadas, e a escolhida é a que vale |
| Davi | Abrir Conversas | Nenhuma conversa de Ana ou de Fábio |

### Fotos e documentos

Na conversa, use o botão **+**, arraste um arquivo ou cole uma imagem. Use arquivos inventados: a demonstração não tem um analisador de ameaças de verdade.

| Envie | O que deve acontecer |
| --- | --- |
| Uma foto JPEG ou PNG | Passa por "em análise" e fica "pronto". Depois da pergunta, a miniatura aparece junto dela |
| Um PDF com senha | É recusado, com o motivo. A pergunta espera até você tirá-lo |
| `etiqueta.png`, da página do caixa | Mostra os cinco dados como incertos, com "leitura simulada". Confira, toque em **Usar estes dados** e pergunte "Tem esta peça?": a resposta procura o código e cita o arquivo |
| `manual.pdf`, da mesma página | Os dados vêm com a página. O código aparece de duas formas, e você escolhe |
| `com-programa.pdf` | É recusado: tem algo que age sozinho |
| O mesmo arquivo como Fábio, e depois entre como Ana | Ana não vê a conversa nem o arquivo |

### Base técnica

Aparelhos, peças e códigos inventados, assinados por uma chave que só existe enquanto a demonstração está aberta.

| Entre como | O que fazer | O que deve acontecer |
| --- | --- | --- |
| Fábio | Em Conversas: "A peça 0012345678 da Syn Alfa serve na LAV-0012 da Syn Alfa 127V?" | Pede o PNC e a versão que estão na etiqueta |
| Fábio | "PNC 900277001, versão 02" | Diz que serve naquela versão, com a fonte em **De onde veio** |
| Fábio | Em outra conversa, a primeira pergunta com 220V | Diz que não confirma. Não diz que a peça não serve |
| Fábio | Em **Base técnica**, procurar `0012345679` e tocar em **Contestar** | Abre um formulário ligado àquela peça |
| Fábio | Enviar uma contribuição e depois entrar como Ana | Ana a vê na fila e decide. A busca não muda |
| Ana | **Exportar** as aceitas | Baixa um arquivo sem o nome de quem escreveu |
| Fábio | Em Conversas: "Qual o prazo para trocar uma peça queimada?" | Mostra o trecho do procedimento, com a versão e a seção |
| Fábio | "Qual o desconto máximo do balcão?" | Diz que não achou. O documento existe, só para a curadoria |
| Ana | Em **Base técnica**, **Retirar** o documento "Troca de peças", e Fábio pergunta de novo | Não acha mais. A resposta antiga fica só com a referência |
| Ana | **Adicionar documento**, com um `.txt` ou o `manual.pdf` do caixa | O texto vale na hora. O PDF passa por "em análise" |
| Ana | Abrir os candidatos | Aparecem à parte, com o aviso de que ninguém os verificou. Fábio não os vê |

### Memória, conversa temporária e modelo

| Entre como | O que fazer | O que deve acontecer |
| --- | --- | --- |
| Fábio | Ligar a **Memória** nas configurações e, no fim de uma conversa, **Guardar algo na memória** | Ela só vale para Fábio, e pode ser apagada a qualquer momento |
| Fábio | Abrir uma conversa temporária e perguntar | Ela não entra na lista. Ao sair, não sobra texto |
| Ana | Em Conversas, trocar o modelo | Só aparecem os que Ana aprovou em Administração, os dois simulados |

### Painel

Só quem acompanha a loja o vê. Entre como Ana.

| Onde | O que fazer | O que deve acontecer |
| --- | --- | --- |
| Indicadores | Depois de finalizar e cancelar vendas no caixa | Cada número diz se é um fato, uma estimativa ou se falta informação |
| Saúde | Abrir | Cada parte diz se está funcionando, sem movimento ou desligada |
| Uso da IA | Fazer perguntas e voltar | As chamadas simuladas são contadas, e nenhum valor é uma cobrança |
| Alertas | Cancelar uma venda no caixa de Fábio | Em até um minuto aparece "Venda cancelada". Davi não vê nada |
| Controles | **Desligar** as sugestões, e vender outra bomba | A venda aparece, sem sugestão. Para voltar, use Sugestões |
| Qualquer uma | Entrar como Bruno | Só a parte da Norte, e sem Controles |

## O que ela não prova

O Bling, o estoque e o caixa são simulados. O comportamento com o Bling real, o tempo na loja e os avisos com o caixa em tela cheia são das validações 8.5 e 9.6, que ainda não foram feitas.
