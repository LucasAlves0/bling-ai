# Fotos e documentos na conversa

Uma pessoa pode mandar uma foto de etiqueta ou um manual junto com a pergunta. Tudo o que está aqui foi testado com arquivos inventados.

**Hoje os anexos estão desligados fora da demonstração.** O projeto ainda não tem um analisador de ameaças de verdade: o único que existe está nos testes e só reconhece um texto inventado. Sem analisador nada é aprovado, então `app/main.py` não liga `attachments`, o worker não recebe a tarefa e o botão não aparece.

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
3. Ela lê aos poucos e para no limite. O tamanho que o navegador declara só serve para recusar mais cedo.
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
| Criar outros processos | *Job Object* | `setrlimit` |
| Ver senhas e chaves da aplicação | não recebe as variáveis de ambiente | igual |
| Abrir arquivos e usar a rede | o Python recusa | o Python recusa, e nenhum arquivo pode crescer |

**Limite conhecido:** as duas últimas barreiras são do Python. Se um defeito no código nativo de um leitor desse a alguém o controle do processo, ele agiria com o usuário do worker: leria o que esse usuário lê e chegaria à rede. Fechar isso exige um usuário próprio ou um contêiner sem rede, e é uma decisão da hospedagem (DT-45).

### O que se teme e o que responde a isso

| Ameaça | Resposta |
| --- | --- |
| Arquivo com dois formatos ao mesmo tempo | Só um formato é lido, e só o que foi entendido passa para a cópia |
| Arquivo pequeno que cresce ao abrir | Limite de pixels antes de abrir, de memória, de tempo e de tamanho da cópia |
| Defeito em um leitor | Processo separado, sem segredos e sem banco. A queda recusa o arquivo |
| Resposta falsa do processo | Só códigos conhecidos e números dentro do esperado são aceitos |
| Trocar o arquivo depois de aprovado | A API não grava o conteúdo. Aprovar troca o conteúdo na mesma gravação |
| Nome que vira caminho | O nome não chega ao processo, e nenhum arquivo é criado |
| Texto que dá ordens à IA | O arquivo não vai para o modelo |

### Bibliotecas

| Biblioteca | Versão | Por quê |
| --- | --- | --- |
| Pillow | 13.0.0 | Ler e redesenhar JPEG e PNG. Licença MIT-CMU |
| pypdf | 7.4.2 | Ler e refazer PDFs, em Python puro: um defeito dela não corrompe memória. Licença BSD |

As duas só são carregadas no processo isolado. O `pip-audit` do CI procura vulnerabilidades conhecidas nelas, como nas outras.

## Onde fica guardado

No PostgreSQL, em duas tabelas: `attachments`, com nome, tamanho, SHA-256 e situação, e `attachment_contents`, com os bytes. Não há pasta de arquivos, endereço público nem link que funcione sem login.

Foi escolhido o banco porque a autorização, a exclusão e a transação já estão nele: apagar a conversa apaga os arquivos no mesmo instante, sem sobra em outro lugar. O custo é o tamanho do banco, contido pelo limite de 1 GB por empresa. Um armazenamento de objetos só se justifica com um volume maior, e entraria atrás de `app/attachments/store.py`.

## Quem vê

- Só a própria pessoa, na empresa em que enviou. Nenhum perfil abre o arquivo de outra pessoa, nem o proprietário.
- Um identificador de outra pessoa recebe a mesma resposta de um que não existe.
- O banco recusa a leitura do conteúdo que ainda não foi aprovado, mesmo a uma consulta direta da API.
- A resposta com o arquivo leva `no-store`, `nosniff` e uma política que não executa nada. O PDF é sempre baixado, nunca aberto dentro da página.
- O nome é só um texto. Nenhum caminho é montado com ele.

## O que não é feito

- Uma conversa temporária não recebe arquivos.
- Um arquivo nunca vai para a base de conhecimento da empresa.
- Os anexos não entram no backup.
