# Pesquisa na internet

O assistente pode procurar em páginas públicas quando a pessoa pede, ou quando a base técnica e a biblioteca não têm a resposta. **Está desligada**: falta um buscador no servidor, o [assistente ligado](ASSISTANT.md#ligar-neste-computador) e a decisão do proprietário. Os testes usam um buscador e páginas inventados. As únicas pesquisas reais foram as da [medição](#a-primeira-medição), com perguntas públicas.

A escolha do buscador está na [decisão 0009](decisions/0009-pesquisa-na-internet.md).

## O que acontece em uma pesquisa

1. A pessoa escreve "pesquise na internet…", ou usa o botão **Pesquisar na internet**. "Não pesquise na internet" e "vi na internet que…" não são pedidos. Se ela pedir a base **e** a internet, as duas respondem. No modo automático, a aplicação também pesquisa quando a base técnica ou a biblioteca foi consultada e não tem a resposta. Uma pergunta que não passou por elas nunca vai sozinha à internet.
2. O modelo só diz que a pergunta pede a internet. **Quem tira as palavras da mensagem é a aplicação**, e a resposta mostra quais saíram.
3. O banco confere se a empresa ligou, se o perfil pode, se há um nome da casa nas palavras e se ainda há pesquisas no dia. A vez é contada antes de qualquer pedido sair.
4. O buscador devolve até 8 endereços. A aplicação abre no máximo 3, com 14 segundos para tudo, e a página mostra "Pesquisando na internet…".
5. Os trechos aparecem em uma tabela, com os endereços para abrir. **O texto das páginas nunca volta para o modelo**, não fica guardado e não entra na base técnica nem na memória.

A pessoa pode parar a qualquer momento: as páginas deixam de ser lidas na hora.

## O que sai daqui

No máximo 12 palavras da mensagem de agora. O histórico, a memória, os arquivos, os dados do Bling e o que o modelo propôs nunca entram. Nada sai, e a pessoa é avisada, se a mensagem tiver:

| O que | Exemplo |
| --- | --- |
| Dado pessoal | CPF, CNPJ, chave de nota, telefone, e-mail, endereço, "o cliente…", "dona…" |
| Assunto da empresa | vendas, estoque, custo, contas, notas, fornecedor, "nossa loja" |
| Senha ou chave | "senha", "token", uma chave de API |
| Um endereço de página | a pesquisa é por palavras, e um endereço poderia ser interno |
| Um nome da casa | o da empresa, de uma unidade ou de alguém da equipe, conferido no banco |

**A frase nunca sai inteira, nem quando a pessoa pede a pesquisa.** Só saem palavras de uma lista de palavras públicas: aparelhos, peças, defeitos, medidas e termos técnicos, mais as marcas conhecidas e os códigos. O nome de um cliente não está na lista, e por isso não precisa ser reconhecido.

- Um código sai se parecer de peça ou de modelo: até 12 letras e algarismos, ou até 9 se forem só algarismos. Só algarismos, ou um código com mais de 8 caracteres, precisam estar ao lado de uma palavra da lista.
- Um código de erro só com letras, como "OE" ou "dE", sai se estiver em uma lista curta e escrito como no visor, depois de "erro" ou "código". "Erro Ana" não sai.
- O número de série, as datas, os preços e o número que vem depois de "OS", "compra", "nota", "chamado" e parecidos ficam. Um celular, um telefone com DDD ou um fixo escrito como 3456-7890 impede a pesquisa. Oito algarismos seguidos, que tanto podem ser um telefone como uma peça, só saem logo depois do nome da peça. Um nome colado a um número, como "Joana-302", também fica.
- O que sai não pode dizer outra coisa: "não está mais gelando" vira "nao gelando", e "não para de gelar" vai inteiro. Se não dá para saber o que o "não" nega, como em "não para, gela demais", nada sai.
- Se algo ficou, são precisas pelo menos duas palavras do assunto para pesquisar, e a resposta avisa que parte da mensagem não foi enviada. Se quase nada sobra, a pessoa é convidada a escrever o aparelho, a marca e o defeito.
- Quando ninguém pediu a pesquisa, são sempre precisas duas palavras. Prazo, garantia, devolução e desconto não são procurados: a regra de outra loja enganaria quem pergunta.

Se a mensagem passar de 12 palavras, os códigos e as marcas têm preferência, e a resposta avisa que a busca leva poucas palavras.

**Limites.** Um nome escrito só com palavras da lista, como "Casa Fria", passa pela lista; se for o nome da empresa, de uma unidade ou de alguém da equipe, o banco o recusa, mas o de um cliente não. Um nome curto grudado em um número, como "Ana302" ou "Ruth302", tem o desenho de um modelo e sai. Em "trocar o compressor 220v por 350", o preço tem o tamanho da tensão, e também sai. Um número curto ao lado de uma palavra técnica, sem nada que diga que é da loja, sai como se fosse de uma peça. E uma palavra técnica que falta na lista não é pesquisada. Para o lado seguro, algumas perguntas perdem um número ou são recusadas: um "6203-2RS" ou "127/220v" na mesma frase de uma OS, um "100 nF", que parece uma nota, e "não tenho manual da lavadora", em que o "não" pode negar o resto. Por isso a tela mostra o que foi enviado, e o modo automático começa desligado.

## O que pode ser aberto

| Risco | Proteção |
| --- | --- |
| Rede interna e metadados do servidor | Só `https`, porta 443 e IP público. Um nome com um endereço interno, mesmo entre outros públicos, é recusado |
| O nome trocar de endereço entre a conferência e a conexão | A conexão vai para o IP conferido, com o certificado do nome |
| Redirecionamento | No máximo três, e cada um repete todas as conferências |
| Página autenticada | Nenhum cookie nem senha é enviado. Um 401 ou 403 encerra a leitura |
| O site não permitir | O `robots.txt` é lido antes, e respeitado. Redirecionamentos são seguidos, os curingas `*` e `$` valem, e a regra mais específica decide. Sem conseguir lê-lo, a página não é aberta |
| Arquivo perigoso | Só HTML e texto, até 1 MB, sem compressão. Nada é executado, e PDF não é aberto |
| Página feita para travar o servidor | O texto é tirado em uma passada, fora do laço da API, com limite de tamanho e de blocos |
| Instruções escondidas na página | O modelo não lê nada dela. Texto oculto, roteiros e caracteres invisíveis são descartados |
| Endereço malicioso na resposta | Só `https` vira um link, em outra aba e sem dizer de onde a pessoa veio |

## O que a resposta diz

- De onde veio cada parte: "Internet", "Base técnica e internet" ou só a fonte da casa.
- Quais páginas foram abertas e quais só apareceram no buscador, com a data e a hora.
- Que ninguém da loja conferiu. **Uma página não prova que uma peça serve**, e toda resposta com páginas diz isso no texto.
- Se nenhum trecho fala do que foi pedido, ela diz que não achou. Um código de erro ou de peça, com algarismos ou só com letras, precisa estar, inteiro, no trecho mostrado. Um trecho que só cita outra marca, ou que fala do defeito contrário ("não gela" e "não para de gelar"), não é mostrado. Uma página aberta que não fala do assunto sai da lista, mesmo que o buscador dissesse o contrário.
- Se a base respondeu e a pesquisa falhou, a resposta traz as duas coisas, e as palavras que foram enviadas.

Para a loja usar o que foi achado, alguém confere a página e registra em **Base técnica**, com o endereço. O registro passa pela [curadoria](KNOWLEDGE_BASE.md) de sempre.

## Ligar e desligar

**No servidor.** O operador instala um [SearXNG](https://docs.searxng.org/) próprio, com `json` em `search.formats`, e põe o endereço em `WEB_SEARCH_URL`. Só vale `https`, ou `http://127.0.0.1` com a porta. Só vale com o [assistente ligado](ASSISTANT.md#ligar-neste-computador). Para experimentar neste computador, use [`compose.search.yaml`](#a-primeira-medição) e a [demonstração](DEMO.md#com-a-internet).

**Na empresa.** Em Equipe → Assistente → Pesquisa na internet, o proprietário escolhe quando pesquisar, quais perfis e quantas pesquisas por dia. A mudança pede a senha recente e fica na trilha.

| Para | Faça |
| --- | --- |
| Parar uma empresa | "Nunca" na mesma tela. Uma pesquisa em andamento não é entregue, mesmo que a pesquisa seja religada ou só os perfis mudem |
| Parar tudo | Tire `WEB_SEARCH_URL` e reinicie a API |
| Uma urgência | "Desligar agora", que desliga o assistente inteiro sem pedir a senha |

## Limites, repetição e falhas

- O mesmo pedido, da mesma empresa, em até uma hora, usa o que já foi lido. Uma empresa não recebe o que outra pesquisou. Isto fica só na memória do processo.
- Um buscador que falha três vezes descansa um minuto, e o próximo da lista responde. Sem nenhum, a pessoa é avisada; a resposta da base ou da biblioteca sai sem a internet.
- Uma recusa por nome da casa também conta no limite do dia. Sem isso, daria para descobrir nomes da equipe tentando.
- `web_searches` guarda quem, quando, por onde, com que resultado e a que custo. **Não guarda as palavras.** O proprietário vê os totais. Uma pesquisa sem fim conhecido continua contando.
- O registro do servidor traz só quantidades e tempo.

### Por quanto tempo cada coisa fica

| O que | Onde | Prazo |
| --- | --- | --- |
| Uma linha por pesquisa: quem, quando, por onde, resultado e custo | `web_searches` | **30 dias.** O worker apaga de hora em hora, em lotes. O prazo está na função do banco, e quem a chama não o muda |
| Os trechos lidos, para não repetir o pedido | Memória da API | Até uma hora, ou até a API reiniciar |
| A pergunta e a resposta, com as palavras enviadas e os endereços | A conversa da pessoa | O da conversa. Uma conversa temporária não guarda |
| Quantidades e tempo | Registro do servidor | O do registro do servidor |

Com o worker parado, as linhas passam dos 30 dias, e saem quando ele volta.

## A primeira medição

Em 30/12/2026, com a avaliação local autorizada pelo proprietário, um SearXNG 2026.12.29 respondeu neste computador às 20 perguntas públicas de `ops/web_search_trial.py`, três vezes. Nenhuma tinha algo da loja. Os números são da terceira, já com as correções que as duas primeiras pediram. Uma quarta vez, depois das correções da revisão, deu o mesmo: 20 respondidas, 19 com trecho, 13 com página aberta, e mediana de 1,8 s.

| O que | Resultado |
| --- | --- |
| Perguntas que o buscador respondeu | 20 de 20, nas três vezes |
| Com algum trecho | 19 de 20. Em 11, uma página foi aberta e conferida; nas outras, só o resumo do buscador |
| Trechos que ajudam | 14 de 20, lidos por quem desenvolve. **Ninguém do balcão conferiu** |
| Os outros seis | Três só acharam páginas de venda, dois acharam algo vago ou de outro aparelho, e um não achou nada, que era o certo |
| Tempo, com a leitura das páginas | Mediana de 1,6 s (2,6 s e 3,1 s nas outras vezes), e 8,6 s na mais lenta |
| Páginas | Das 60 procuradas, 40 abriram, 10 o site não permite, 4 tinham outro formato, 3 eram grandes demais e 3 falharam |
| Memória e processador do buscador | Pico de 100 MB, e cerca de 1,6 s de processador para as 20 perguntas |
| Disco | Imagem de 409 MB. Ele não guarda nada: o cache fica na memória |

A medição achou dois erros de sentido, corrigidos com testes: páginas sobre "não gela" para quem perguntou "não para de gelar", e o F05 de uma Ariston para quem perguntou de uma Brastemp.

**O que ela não prova.** Os 14 de 20 são das mesmas perguntas que mostraram o que corrigir: perguntas novas podem dar menos. Foram cerca de 60 perguntas em poucos minutos, de uma conexão doméstica. Brave e Qwant já recusaram esta máquina na primeira pergunta, e o Google devolveu endereços que não abrem: os três ficaram de fora. DuckDuckGo, Bing, Startpage e Mojeek podem fazer o mesmo, sobretudo com um servidor de hospedagem. A disponibilidade por dias não foi medida.

**Quanto custaria hospedar.** Pela memória e pelo processador, deve caber na mesma máquina da API, sem outra contratação, com 768 MB livres. Falta conferir na máquina que for escolhida, e com várias perguntas ao mesmo tempo. O risco não é o preço, é ser recusado pelos buscadores de origem.

Para repetir, com o Docker ligado:

```powershell
docker compose -f compose.search.yaml -p teseu-busca up -d --wait
python -m ops.web_search_trial http://127.0.0.1:8088 "$env:TEMP\pesquisa.json"
docker compose -f compose.search.yaml -p teseu-busca down
```

`compose.search.yaml` é para medir e experimentar neste computador, e nenhum ambiente hospedado o usa. O buscador roda sem administrador, com o disco só de leitura, sem registro das palavras, e só este computador o alcança. **O contrário não vale:** conferido aqui, ele alcança as portas abertas do computador, inclusive a de um banco, que ainda pede senha. Meça com os bancos desligados. Em um servidor, o firewall precisa impedir que o buscador chegue a endereços internos.

Em 31/12/2026, a demonstração respondeu a perguntas públicas com este buscador, pela página: palavras enviadas, trechos, endereços e quais páginas foram abertas.

## Antes de ligar de verdade

- [x] O proprietário aprova o SearXNG para uma avaliação local (30/12/2026).
- [x] Um roteiro com 20 perguntas públicas mede tempo, trechos e quantas páginas recusam a leitura.
- [ ] O proprietário decide quem opera o buscador, e onde.
- [ ] A disponibilidade é medida por alguns dias no lugar em que ele vai ficar.
- [ ] Alguém do balcão confere os trechos. Enquanto isso, só o modo "quando a pessoa pedir".
