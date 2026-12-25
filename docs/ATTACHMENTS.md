# Fotos e documentos na conversa

Uma pessoa pode mandar uma foto de etiqueta ou um manual junto com a pergunta. Tudo o que está aqui foi testado com arquivos inventados.

**Hoje os anexos estão desligados fora da demonstração.** Só uma instalação que analisa os arquivos pode recebê-los, e a análise ainda não existe. Por isso `app/main.py` não liga `attachments`, e o botão não aparece.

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

Repetir um envio com a mesma chave devolve o mesmo anexo. Se a conexão cair antes do fim, nada é gravado: o conteúdo só existia na memória do processo.

O limite de 16 KB continua em todas as outras rotas. A exceção vale para um único endereço, `POST /conversas/{id}/anexos`.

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
