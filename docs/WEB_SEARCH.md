# Pesquisa na internet

O assistente pode procurar em páginas públicas quando a pessoa pede, ou quando a base técnica e a biblioteca não têm a resposta. **Está desligada**: falta um buscador no servidor e a decisão do proprietário. Nenhuma pesquisa real foi feita; tudo aqui foi testado com um buscador e páginas inventados.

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
- Um código de erro só com letras, como "OE" ou "dE", sai se estiver escrito em maiúsculas depois de "erro" ou "código".
- O número de série, as datas, os preços e o número que vem depois de "OS", "compra", "nota", "chamado" e parecidos ficam. Um telefone, mesmo sem o DDD, impede a pesquisa. Um nome colado a um número, como "Joana-302", também fica.
- O que sai não pode dizer outra coisa: "não para de gelar" vai inteiro, e um "não" cuja palavra seguinte ficou não vai.
- Se algo ficou, são precisas pelo menos duas palavras do assunto para pesquisar, e a resposta avisa que parte da mensagem não foi enviada. Se quase nada sobra, a pessoa é convidada a escrever o aparelho, a marca e o defeito.
- Quando ninguém pediu a pesquisa, são sempre precisas duas palavras. Prazo, garantia, devolução e desconto não são procurados: a regra de outra loja enganaria quem pergunta.

Se a mensagem passar de 12 palavras, os códigos e as marcas têm preferência, e a resposta avisa que a busca leva poucas palavras.

**Limites.** Um nome escrito só com palavras da lista, como "Casa Fria", passa pela lista; se for o nome da empresa, de uma unidade ou de alguém da equipe, o banco o recusa, mas o de um cliente não. Um número curto ao lado de uma palavra técnica, sem nada que diga que é da loja, sai como se fosse de uma peça. E uma palavra técnica que falta na lista não é pesquisada. Por isso a tela mostra o que foi enviado, e o modo automático começa desligado.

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
- Se nenhum trecho fala do que foi pedido, ela diz que não achou. Um código de erro ou de peça, com algarismos ou só com letras, precisa estar, inteiro, no trecho mostrado. Uma página aberta que não fala do assunto sai da lista, mesmo que o buscador dissesse o contrário.
- Se a base respondeu e a pesquisa falhou, a resposta traz as duas coisas, e as palavras que foram enviadas.

Para a loja usar o que foi achado, alguém confere a página e registra em **Base técnica**, com o endereço. O registro passa pela [curadoria](KNOWLEDGE_BASE.md) de sempre.

## Ligar e desligar

**No servidor.** O operador instala um [SearXNG](https://docs.searxng.org/) próprio, com `json` em `search.formats`, e põe o endereço em `WEB_SEARCH_URL`. Só vale `https`, ou `http://127.0.0.1` com a porta. O assistente de verdade também ainda não é montado em `app/main.py`: quem o montar entrega a ele `websearch.service.own(WebSearchSettings().address())`.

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

## Antes de ligar de verdade

- [ ] O proprietário escolhe o buscador e autoriza a primeira pesquisa real.
- [ ] O operador instala o buscador, com a imagem conferida, sem acesso à rede do banco.
- [ ] Um roteiro com 20 perguntas públicas mede acerto, tempo e quantas páginas recusam a leitura.
- [ ] Alguém do balcão confere os trechos. Enquanto isso, só o modo "quando a pessoa pedir".
