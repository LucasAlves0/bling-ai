# Fotos e documentos na conversa

Uma pessoa pode mandar uma foto de etiqueta ou um manual junto com a pergunta. Tudo o que está aqui foi testado com arquivos inventados.

**Hoje os anexos estão desligados fora da demonstração.** O analisador de ameaças e o leitor isolado [estão prontos e provados juntos](#o-caminho-inteiro-medido), com arquivos inofensivos, e nada na aplicação os usa. Sem analisador nada é aprovado, então `app/main.py` não liga `attachments`, o worker não recebe a tarefa e o botão não aparece.

## O que é aceito

| Regra | Valor |
| --- | --- |
| Formatos | JPEG, PNG e PDF, reconhecidos pelos primeiros bytes |
| Tamanho | 10 MB por arquivo, contados durante a leitura |
| Por pergunta | 5 arquivos |
| Ritmo | 20 envios em 10 minutos, por pessoa |
| Espaço | 100 MB por pessoa e 1 GB por empresa |
| Tempo | 60 segundos para o arquivo chegar |
| Ao mesmo tempo | 4 envios na instalação; o próximo recebe "tente de novo" |

Os limites ficam em `app/attachments/files.py` e são conferidos de novo no banco, por `add_attachment`. Um teste compara os dois. São valores técnicos, de segurança, e não uma decisão sobre o uso.

## Como o arquivo entra

1. A página cria a conversa, se ainda não houver uma, e manda cada arquivo sozinho no corpo do pedido.
2. A rota confere a sessão, a empresa e a permissão antes de ler o corpo.
3. Ela lê aos poucos e para no limite, de tamanho ou de tempo (60 s para o arquivo inteiro). O tamanho que o navegador declara só serve para recusar mais cedo.
4. Os primeiros bytes dizem o formato. O nome e o tipo informados não valem nada.
5. Terminada a leitura, a pessoa é conferida outra vez, na transação que grava. Quem saiu ou perdeu o acesso no meio não deixa nada guardado.
6. O arquivo fica em quarentena. Ninguém consegue abri-lo, nem quem o mandou.
7. O worker o analisa. Aprovado, o conteúdo é trocado por uma cópia limpa. Recusado, os bytes são apagados, e a pessoa vê o motivo.

Repetir um envio com a mesma chave devolve o mesmo anexo. Se a conexão cair antes do fim, nada é gravado: o conteúdo só existia na memória do processo.

O limite de 16 KB continua em todas as outras rotas. A exceção vale para um único endereço, `POST /conversas/{id}/anexos`.

## Como o arquivo é analisado

O worker pega um arquivo por vez, por dois minutos, com um código novo. Se ele cair, outro worker pega o mesmo arquivo depois do prazo, e a resposta atrasada do primeiro é recusada: o código dele já não vale. Depois de três quedas o arquivo é recusado.

1. **Procura de ameaças**, pela interface `Scanner`. Se ela não responder, o arquivo volta para a quarentena e espera. Isso não conta como queda.
2. **Abertura em outro processo** (`app/attachments/inspect_file.py`), que recebe só o conteúdo e devolve a cópia limpa ou um código de recusa.
3. **Gravação**, se o arquivo ainda existir. Quem apagou durante a análise apagou de vez.

Nenhuma transação fica aberta nos passos 1 e 2. Um arquivo de quem perdeu o acesso não é analisado.

| Formato | O que passa para a cópia | O que é recusado |
| --- | --- | --- |
| Imagem | Só os pixels, já na posição certa. Localização, modelo do celular, miniaturas e qualquer sobra ficam de fora | Mais de 24 milhões de pixels, lado acima de 12 mil, animação, arquivo incompleto |
| PDF | Só as páginas, em um arquivo novo. Autor, links, comentários e o que não pertence a uma página ficam de fora | Senha, scripts, programas, formulários que enviam dados, arquivos embutidos ou externos, mídia, mais de 50 páginas |

A cópia do PDF é lida de novo antes de ser aprovada. A busca pelo que age percorre todos os objetos, até os que nenhuma página usa.

### O que o processo isolado não pode fazer

| Barreira | Windows | Linux |
| --- | --- | --- |
| Prazo de 20 segundos | sim | sim |
| 768 MB de memória e limite de processador | *Job Object* | `setrlimit` |
| Criar outros processos | *Job Object* | `setrlimit` e filtro do kernel |
| Ver senhas e chaves da aplicação | não recebe as variáveis de ambiente | igual |
| Criar e alterar arquivos | integridade baixa | filtro do kernel |
| Ler arquivos | **só o Python recusa** | filtro do kernel |
| Usar a rede | **só o Python recusa** | filtro do kernel |
| Ver ou sinalizar outros processos | não medido | filtro do kernel |

O filtro do Linux (seccomp) libera só as chamadas que calcular, ler a entrada e escrever a resposta pedem; qualquer outra é recusada, venha do Python ou de um código nativo. Ele é ligado depois de os leitores serem carregados e antes de o arquivo ser lido, e não pode ser desligado. Se não puder ser ligado, o arquivo não é aberto.

**O que faltar no meio da leitura recusa o arquivo.** O leitor carrega antes tudo o que um PDF pode pedir, e uma biblioteca que tente abrir algo depois disso perde o arquivo inteiro. Um PDF com uma cifra que o leitor não conhece também é recusado como protegido. Sem essa regra, ela engolia o erro e seguia: até 31/12/2026, cerca de 1 em 140 PDFs com senha passava por um sem senha.

`tests/test_attachment_isolation.py` faz o papel do código nativo: tenta cada item, sem causar dano, por funções que o bloqueio do Python não vê.

**O que falta (DT-52, ainda aberta):**

- **No Windows**, um código nativo malicioso ainda leria o que o usuário do worker lê e chegaria à rede. Ele serve para desenvolver, não para receber arquivos de verdade.
- O filtro foi medido em x86-64. A lista de ARM64 foi escrita, mas não executada.
- O worker continua com um usuário só. Na hospedagem, a recomendação é um contêiner próprio para a análise: Linux, sem rede, sem as senhas da API, com usuário sem privilégios e disco só de leitura. Usá-lo é uma decisão da hospedagem. [Ele está escrito e medido](#o-leitor-em-um-contêiner-só-dele), com arquivos inofensivos, e desligado.
- O [ClamAV](#o-analisador-proposto) foi provado com a lista de ameaças real e continua desligado.

Até isso ser resolvido, os anexos continuam desligados.

### O analisador proposto

A recomendação é o [ClamAV](https://docs.clamav.net/): gratuito (GPLv2, como programa à parte), roda na própria máquina e nenhum arquivo sai dela. **Ele não substitui o processo isolado.** Um antivírus só conhece o que já foi visto; o isolamento é o que segura o resto.

| Alternativa | Por que não |
| --- | --- |
| Microsoft Defender | Só existe no Windows, que não serve para receber arquivos de verdade |
| VirusTotal e serviços parecidos | O arquivo da empresa sairia da máquina |
| Nenhum, só o isolamento | A regra atual exige uma resposta de alguém antes de abrir |

`app/attachments/clamav.py` já conversa com ele, e nada na aplicação o usa: `tests/test_attachment_clamav.py` falha se alguém o ligar. Os casos de falha são testados contra um serviço de mentira, e [o caminho inteiro](#o-caminho-inteiro-medido), com o programa e a lista de verdade.

| Situação | O que acontece |
| --- | --- |
| Respondeu que nada foi encontrado | O arquivo segue para o processo isolado |
| Reconheceu uma ameaça | Recusado, e os bytes são apagados |
| Desligado, lento, erro, resposta cortada ou desconhecida | Continua em quarentena |
| Lista de ameaças ausente ou com mais de 7 dias | Continua em quarentena |
| Arquivo maior que `StreamMaxLength` | Continua em quarentena |
| Só conseguiu ler uma parte, com `AlertExceedsMax` | Recusado, com um motivo próprio: não é uma ameaça, e também não foi conferido |

`compose.scanner.yaml` sobe o ClamAV 1.5.5, com a imagem oficial fixada pelo digest, em dois contêineres:

| Serviço | Internet | Arquivos | Lista de ameaças |
| --- | --- | --- | --- |
| `lista` | Sim, para buscar a lista a cada 6 horas | Nunca recebe um | Escreve |
| `clamd` | **Não.** Só uma rede interna, dele e do worker, que não alcança nem a máquina | Recebe | Só lê |

Os dois usam um usuário comum, sem privilégios, com o disco só de leitura e limites de memória, processador e processos. Sem a lista, o `clamd` nem inicia.

O que a instalação precisa ter:

- 3 GB de memória para o `clamd` e 2 GB para a troca da lista. Aqui eles chegaram a 1,1 GB e a 0,7 GB. A imagem tem 183 MB e a lista, 113 MB;
- acesso à internet só para o programa que atualiza a lista. O `clamd` não precisa;
- a porta 3310 fechada para fora, porque ela não tem senha nem cifra: `127.0.0.1`, ou uma rede só dele e do worker;
- `StreamMaxLength` de pelo menos 10 MB, o nosso limite;
- `AlertExceedsMax yes`. Sem isso, ele responde "nada encontrado" para um arquivo que só leu em parte.

### O leitor em um contêiner só dele

Quem abre o arquivo é outra peça, para que o worker não precise do controle do Docker, que equivale ao de administrador da máquina. **Ela está escrita e medida, e nada na aplicação a usa.**

| Peça | O que é |
| --- | --- |
| `reader.Dockerfile` | O Python, duas bibliotecas e cinco arquivos do leitor. Sem o resto da aplicação |
| `compose.reader.yaml` | As paredes: sem rede, disco só de leitura, usuário comum, nenhum privilégio, e limites de memória, processador e processos |
| `app/attachments/remote.py` | O serviço, do lado do contêiner, e `RemoteReader`, do lado do worker. Os dois se falam por um *socket* local, em um volume que só eles alcançam |

- **O leitor confere as paredes ao iniciar e não abre sem elas.** Falta de uma só, inclusive um limite pequeno de memória, de processos ou de processador, uma rede sem saída ou uma variável de ambiente a mais, encerra o serviço dizendo qual.
- Cada arquivo ainda passa pelo processo isolado, com o prazo e o filtro do kernel de sempre. O processo não consegue ler a memória do serviço, onde outro arquivo poderia estar.
- O worker confere a resposta como a de um estranho: formato, tamanho, páginas e motivo da recusa.
- Dois arquivos por vez. Leitor cheio, desligado ou mudo devolve o arquivo à quarentena, **sem gastar uma das três tentativas dele**. Se a leitura começou e quebrou, a tentativa conta.
- Desistir encerra a leitura do outro lado.

**O que ainda pode acontecer.** O processo que abre o arquivo tem o mesmo usuário do serviço que o chama. Quem explorasse uma falha na biblioteca **e** escapasse do filtro do kernel não leria a memória do serviço, mas poderia pará-lo ou responder no lugar dele, dizendo que um arquivo ruim é bom. Poderia também tomar o *socket*, receber os próximos arquivos, **de qualquer empresa**, e devolver o conteúdo deles nas respostas. Ele não tem rede nem segredos, mas as respostas são um caminho de saída. Por isso, antes de ativar em produção e antes de uma segunda empresa, é preciso um contêiner descartável por arquivo, ou outro usuário para cada processo.

O worker e o leitor precisam de Linux e do mesmo número de usuário. No Windows, o Docker roda o leitor, mas o worker de fora não alcança o *socket*.

#### O contrato do leitor

A base de conhecimento, que é outro repositório, usa só a imagem, por este contrato. A imagem diz a versão dele no rótulo `teseu.reader.contract`, hoje `1`. Mudar qualquer linha abaixo pede outro número.

| | Versão 1 |
| --- | --- |
| Comando | `python -m app.attachments.inspect_file pdf /bibliotecas <segundos> <bytes de memória>` |
| Entrada | O arquivo inteiro, pela entrada padrão |
| Resposta | Uma linha de JSON: `ok`, e então `pages`, `texts` e `missing`, ou o `reason` da recusa. Depois da linha vem a cópia limpa |
| Motivos | `protegido`, `conteudo_ativo`, `paginas`, `dimensoes`, `invalido` |

### O caminho inteiro, medido

`tests/integration/test_scanner_service.py`, em 30/12/2026, em contêineres Linux x86-64 (Docker Desktop): envio pela API, quarentena no PostgreSQL, worker, ClamAV com a lista do dia (28226), leitor isolado e gravação.

| Enviado | Resultado |
| --- | --- |
| PDF e foto comuns | Aprovados. Só a cópia limpa fica guardada |
| PDF com o arquivo EICAR dentro | Recusado como ameaça, e apagado |
| PDF com um arquivo comum dentro | O ClamAV aprova, e o leitor recusa |
| PDF que cresce até 80 MB ao abrir | Recusado: não foi conferido inteiro |
| PDF com script, e PDF cortado | Recusados pelo leitor |
| ClamAV desligado, ou leitor desligado | Continua em quarentena, sem gastar tentativa, e é aprovado quando eles voltam |
| Quem enviou perdeu o acesso | Nada é analisado até a pessoa voltar |
| Dois workers ao mesmo tempo | Cada arquivo é analisado uma vez |
| ClamAV sem a lista do projeto | Ele responde "nada encontrado", e a aplicação não aceita |

- O padrão EICAR só vale no começo de um conteúdo. Solto no fim de um PDF ele não é reconhecido, e a cópia limpa o deixa de fora.
- Um arquivo comum leva centésimos de segundo, e um de 10 MB levou 10 segundos. O prazo é de 30.
- De dentro do `clamd` não há rota para fora, nomes da internet não são achados e a rede não tem o endereço da máquina.
- Os testes não usam nenhuma amostra maliciosa. Eles provam o caminho, e não quanto o ClamAV conhece.

Para repetir, com o Docker aberto e o banco de testes no ar:

```powershell
docker compose -f compose.scanner.yaml -p teseu-dt52 up -d --wait
$env:TESEU_CLAMAV = "teseu-dt52"; python -m tests.parallel --only scanner_service
```

A CI não baixa a lista. Nela rodam as paredes do leitor, o que `compose.scanner.yaml` pede e a prova de que um ClamAV sem a lista não aprova nada. O resto da tabela só roda onde a lista está.

#### Neste computador, com o WSL2

Avaliado em 31/12/2026. **Serve para a homologação local, e não para a hospedagem.** O Docker Desktop já roda sobre o WSL2, e nada mais precisa ser instalado.

| O que é preciso | Como está aqui |
| --- | --- |
| Linux de verdade, x86-64 | Kernel 6.6 do WSL2, com seccomp e cgroup v2. As paredes do leitor foram conferidas nele, uma por uma |
| Worker, leitor e ClamAV se alcançando | Sim, com o worker também em um contêiner. O worker do Windows não alcança o leitor |
| Memória | O Docker tem 8 GB dos 16 do computador. O ClamAV usa 0,9 GB parado, e carrega outra cópia quando a lista muda. Os limites dos três contêineres somam 6,5 GB, sem contar o worker e o banco: feche o que não estiver em uso |
| Disco | Cerca de 0,6 GB, com a lista |
| O que não prova | O tempo em outra máquina, a disponibilidade e a separação entre duas empresas |

- O disco do Windows continua acessível ao WSL2, mas não a estes contêineres: nenhum monta uma pasta do computador.
- O Ubuntu do WSL2 não é necessário, e o worker não deve rodar direto nele: ali ele enxergaria os discos do Windows.
- Na hospedagem, uma máquina Linux comum repete os mesmos testes. Antes de uma segunda empresa, vale [um contêiner por arquivo](#o-leitor-em-um-contêiner-só-dele).

**Para ligar**, falta o proprietário escolher a máquina Linux e autorizar os anexos nela. Depois:

1. juntar o worker à rede `analise` e ao volume `canal`;
2. repetir nessa máquina `test_attachment_isolation.py`, `test_reader_container.py`, `test_reader_service.py` e `test_scanner_service.py`;
3. entregar `ClamAV` e `RemoteReader(...).inspect` a `attachment_chore` e `library_chore`, e mudar o teste que hoje impede isso.

### O que se teme e o que responde a isso

| Ameaça | Resposta |
| --- | --- |
| Arquivo com dois formatos ao mesmo tempo | Só um formato é lido, e só o que foi entendido passa para a cópia |
| Arquivo pequeno que cresce ao abrir | Limite de pixels antes de abrir, de memória, de tempo e de tamanho da cópia |
| Defeito em um leitor | Processo separado, sem segredos e sem banco. A queda recusa o arquivo |
| Resposta falsa do processo | Só códigos conhecidos, números dentro do esperado e uma cópia do mesmo formato são aceitos. Uma resposta sem fim, enorme ou malformada só estraga aquele arquivo |
| Processo que não termina, ou worker que desiste | O prazo ou o cancelamento encerram o processo. O arquivo volta à fila quando o prazo dele vence |
| Trocar o arquivo depois de aprovado | A API não grava o conteúdo. Aprovar troca o conteúdo na mesma gravação |
| Nome que vira caminho | O nome não chega ao processo, e nenhum arquivo é criado |
| Texto que dá ordens à IA | O arquivo e o texto dele não vão para o modelo. Só vão os cinco dados que a pessoa conferiu, e o modelo continua sem escolher acesso, período ou loja |

## O que é lido do arquivo

Cinco dados: marca, código, modelo, revisão e tensão. As regras estão em `app/attachments/labels.py`, são iguais para todos os arquivos e não usam IA.

| Certeza | Quando | O que a pessoa vê |
| --- | --- | --- |
| Lido | Estava escrito em um PDF, com o nome do campo | O valor, a linha e a página |
| Incerto | Veio de uma imagem, sem o nome do campo ou com mais texto logo depois | O mesmo, com o pedido de conferir |
| Conflito | O arquivo traz valores diferentes, como `000123` e `00123` | Os valores, e o campo vazio |
| Ausente | Nada foi encontrado | O campo vazio |

- **Nada é corrigido.** Zeros, hifens, pontos e letras parecidas ficam como estavam: `0O1` e `001` são peças diferentes.
- O texto inteiro não é guardado. Ficam o valor, uma linha de até 160 caracteres e a página.
- **A leitura de imagens ainda não existe.** Há só a interface `Reader`. O leitor da demonstração entende apenas as etiquetas que ela mesma gera, e a tela diz "leitura simulada". Com uma foto de verdade, a pessoa escreve os dados. Escolher um leitor real é uma decisão pendente (DT-53).

### O que a resposta usa

1. A pessoa confere os cinco dados e toca em **Usar estes dados**. Um campo vazio diz que o dado não consta.
2. Só o que foi conferido entra na pergunta, como dado, sem o nome do arquivo e sem o trecho.
3. Um código conferido vale como um código escrito: pode ser procurado no catálogo. Um código que ninguém conferiu, mesmo que o modelo o adivinhe, é recusado.
4. A resposta mostra o arquivo, a versão e os dados considerados. Sem nada conferido, ela diz isso.
5. Depois da pergunta, os dados daquele arquivo não mudam mais. Para corrigir, envie o arquivo de novo.

A resposta guarda só o identificador do arquivo. Se ele for apagado, os dados somem junto, e a conversa passa a dizer "um arquivo que foi apagado". Apagado durante a resposta, ela termina com falha em vez de citar algo que não existe mais. O texto de uma resposta já dada continua na conversa, e pode trazer o código que a pessoa conferiu.

**Um dado lido não prova que uma peça serve.** Compatibilidade continua dependendo de uma pessoa.

### Bibliotecas

| Biblioteca | Versão | Por quê |
| --- | --- | --- |
| Pillow | 13.0.0 | Ler e redesenhar JPEG e PNG. Licença MIT-CMU |
| pypdf | 7.4.2 | Ler e refazer PDFs, em Python puro: um defeito dela não corrompe memória. Licença BSD |

As duas só são carregadas no processo isolado. O `pip-audit` do CI procura vulnerabilidades conhecidas nelas, como nas outras.

## Onde fica guardado

No PostgreSQL, em três tabelas: `attachments`, com nome, tamanho, SHA-256 e situação; `attachment_contents`, com os bytes; e `attachment_fields`, com o que foi lido e o que a pessoa conferiu. Não há pasta de arquivos, endereço público nem link que funcione sem login.

Foi escolhido o banco porque a autorização, a exclusão e a transação já estão nele: apagar a conversa apaga os arquivos no mesmo instante, sem sobra em outro lugar. O custo é o tamanho do banco, contido pelo limite de 1 GB por empresa. Um armazenamento de objetos só se justifica com um volume maior, e entraria atrás de `app/attachments/store.py`.

## Quem vê

- Só a própria pessoa, na empresa em que enviou. Nenhum perfil abre o arquivo de outra pessoa, nem o proprietário.
- Um identificador de outra pessoa recebe a mesma resposta de um que não existe.
- O banco recusa a leitura do conteúdo que ainda não foi aprovado, mesmo a uma consulta direta da API.
- A resposta com o arquivo leva `no-store`, `nosniff` e uma política que não executa nada. O PDF é sempre baixado, nunca aberto dentro da página.
- O nome é só um texto. Nenhum caminho é montado com ele.

## Como um arquivo termina

| Quando | O que acontece |
| --- | --- |
| A pessoa apaga o arquivo ou a conversa | Conteúdo, dados lidos e registro somem na mesma transação. Apagar de novo não é erro |
| Ninguém o usou em uma pergunta | O worker o apaga depois de 24 horas, em qualquer situação |
| Ele já foi usado | Fica até a pessoa apagar. Com `CHAT_FILE_RETENTION_DAYS` (30 a 3650), o worker apaga os mais antigos |
| A análise termina depois da exclusão | É recusada: o arquivo não volta |
| A pessoa sai ou perde o acesso | Nenhuma rota entrega mais o arquivo, e nada dele é analisado |
| Uma falha deixou só uma parte | O worker apaga o resto e avisa no log, só com a quantidade |

**O prazo dos arquivos usados é uma decisão do proprietário, ainda não tomada.** Sem ela, nada usado é apagado sozinho. Falta decidir também o que fazer com os arquivos de quem saiu da empresa: hoje ficam guardados e fora do alcance de todos.

Não há "tentar de novo" para um arquivo recusado: os bytes já foram apagados, e a pessoa o envia outra vez. A limpeza roda mesmo com os anexos desligados.

### Depois de restaurar um backup

Os anexos não são copiados, então um arquivo apagado nunca volta por uma restauração. As conversas que ninguém apagou voltam, e uma resposta que usou um arquivo mostra "um arquivo que foi apagado". Para conferir:

1. Restaure para um banco novo, como em [BACKUP.md](BACKUP.md). A restauração já recusa uma cópia que traga anexos.
2. Inicie o worker. A primeira limpeza acontece em seguida e se repete a cada hora.
3. Procure "Arquivos pela metade" no log. A mensagem não deveria aparecer; se aparecer, algo gravou nas tabelas por fora da aplicação.

O espaço é limitado a 1 GB por empresa, e o backup não cresce com os anexos.

## O que não é feito

- Uma conversa temporária não recebe arquivos.
- Um arquivo da conversa nunca vai para a [biblioteca da loja](KNOWLEDGE_BASE.md#a-biblioteca-da-loja). Ela tem envio próprio, com origem e direito de uso, e usa a mesma quarentena e o mesmo processo isolado. A leitura para em 100 mil letras: em um anexo, a etiqueta é procurada no que veio; na biblioteca, o documento é recusado.
- Os anexos não entram no backup.
