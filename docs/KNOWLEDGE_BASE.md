# Base técnica

Que peça serve em que aparelho, o que substitui o quê e o que é um código de erro, com a fonte de cada afirmação, e a biblioteca de documentos da loja. Entrega 13, em revisão.

| | Situação em 29/12/2026 |
| --- | --- |
| Implementação | Base técnica, biblioteca, busca e respostas no chat funcionam |
| Conteúdo | **Nenhum registro verificado por uma pessoa.** Tudo aqui foi validado com dados fictícios |
| Aceite para uso | Não houve. Depende das [decisões abaixo](#o-que-falta-para-usar) |

- **Está desligada.** Exige `KNOWLEDGE_ENABLED=true`, uma pasta e uma chave pública. Sem isso, a área não aparece e o chat não ganha a consulta.
- **Não há conhecimento verificado para publicar hoje.** O que a base privada reuniu são modelos de aparelhos, todos candidatos. Ligar o recurso agora daria uma área que responde "não há registro".
- **A IA não decide se uma peça serve.** O modelo propõe a consulta; a aplicação a confere, lê o registro e escreve a resposta. O modelo não recebe nenhum registro.
- **Parecido não é prova.** A semelhança ajuda a achar um código e nunca confirma nada.

| Parte | Onde fica | O que faz |
| --- | --- | --- |
| A base | Um repositório privado, à parte | Coleta, verifica com uma pessoa, assina e publica |
| A pasta das publicações | No servidor do Teseu | Recebe os arquivos assinados. O worker só a lê |
| O índice | PostgreSQL do Teseu | A publicação em vigor, inteira, e só ela |
| Contribuições | PostgreSQL do Teseu, por empresa | O que a equipe propõe, até ser exportado para a base |

O Teseu não acessa o banco nem o código da base. Os dois só trocam arquivos: a publicação, em um sentido, e as [contribuições](#contribuições-da-equipe), no outro.

## A publicação

Contrato `2.0.0`, assinado com Ed25519. `app/knowledge/contract.py` tem os mesmos campos, e os testes os comparam com os esquemas que vêm com as publicações fictícias de `tests/knowledge_contract/`.

```text
<pasta>/CURRENT                        o identificador da publicação atual
<pasta>/snapshots/<id>/manifest.json   cabeçalho, contagens, revogações e assinatura
<pasta>/snapshots/<id>/snapshot.json   os registros
```

O worker olha a pasta a cada minuto. Uma publicação entra **inteira ou não entra**, em uma transação. Quem consulta vê a anterior até a troca terminar.

| Situação | O que acontece |
| --- | --- |
| Assinatura errada, chave desconhecida, arquivo alterado ou campo a mais | Recusada. A que estava em vigor continua |
| Mais antiga do que uma já aceita, mesmo bem assinada | Recusada, inclusive depois de a nova vencer |
| Outra finalidade, registro não verificado, revogado ou sem prova, ligação quebrada, tensões em conflito | Recusada |
| Dados fictícios sem `KNOWLEDGE_SYNTHETIC=true` | Recusada. Essa opção não inicia em produção |
| Vencida | Para de responder na hora, pelo relógio do banco, e o worker apaga o conteúdo |
| Chave retirada da configuração, ou recurso desligado | O worker apaga o conteúdo na volta seguinte |
| Pasta vazia ou fora do ar | A que está em vigor continua até vencer |
| Um registro revogado | Some com a troca. Uma resposta antiga ganha o aviso de que a base mudou |

Uma resposta confere de novo, antes de sair, se a publicação lida ainda é a que está em vigor. Se não for, nada é mostrado.

### Validade e chaves

Uma publicação vale no máximo 90 dias, e a de candidatos, 30. Para trocar a chave, deixe as duas em `KNOWLEDGE_KEYS`, publique com a nova e só então retire a antiga. **A chave privada nunca vem para o Teseu.**

## Como uma pergunta é respondida

1. **Código exato primeiro**, sem espaços e hifens e **com os zeros à esquerda**: `0012` e `12` são peças diferentes.
2. Se não houver, a resposta diz que não há e mostra códigos parecidos **como sendo de outros itens**.
3. As palavras (nome, marca, categoria) usam a busca textual do PostgreSQL, só para achar registros.
4. A compatibilidade é decidida em `app/knowledge/answers.py`, sobre o registro inteiro.

| Resposta | Quando |
| --- | --- |
| Confirmada | Há um registro para aquele modelo, e a etiqueta (PNC ou SKU), a versão e a tensão batem |
| Com condição | O registro tem uma condição, que aparece junto |
| Falta um dado | O mesmo código existe em duas marcas, ou o registro depende da etiqueta ou da tensão. A resposta é a pergunta que falta |
| Sem prova | Não há registro, ou o que há é de outra versão ou tensão. **Não quer dizer que a peça não sirva** |

- Uma equivalência tem sentido: se só a B substitui a A, perguntar se a A substitui a B recebe "sem prova", com a explicação. "A e B são equivalentes?" pede os dois sentidos.
- O sentido sai da frase, e nunca do modelo, por uma lista fechada de construções (`_FIRST_ENTERS` e `_SECOND_ENTERS`, em `app/assistant/technical.py`), e **o resto da frase não pode dizer mais nada sobre a troca** (`_PLAIN`). No que não couber, só é confirmado o que valer nos dois sentidos, e a resposta diz qual lado consta.
- Se a outra peça ficou na pergunta anterior ou foi esquecida pelo modelo, a aplicação a recupera. "Posso substituir pela B?", sem outra peça na conversa, recebe a pergunta "no lugar de qual?".
- Quem consulta às vezes troca a peça pelo aparelho. A aplicação confere na base o que cada código é.
- "Qual manual confirma isso?" repete a prova da resposta anterior. Com um código novo na frase, é outra pergunta.
- Peças de segurança trazem um aviso para uma pessoa conferir.
- Cada afirmação traz a fonte. O endereço interno da evidência não sai.
- **Estoque e preço são outra consulta.** Se a pessoa pergunta também pelo estoque, a resposta traz o saldo lido na hora, à parte, para quem pode vê-lo. O preço não vem.
- Uma instrução escrita dentro de um registro é só texto.

No chat, a consulta se chama `consultar_base_tecnica` ([quem decide o quê](ASSISTANT.md#quem-decide-o-quê)). Todo código que o modelo propõe precisa ter sido escrito ou confirmado pela pessoa. A marca, a tensão, a etiqueta e a versão são lidas pela aplicação.

## A biblioteca da loja

Manuais, procedimentos e documentos de referência que a loja pode usar, procurados por trecho. Ela é da empresa, e não tem ligação com a base verificada: **um trecho nunca prova que uma peça serve**, e a resposta diz isso quando a pergunta traz um código.

| Situação | O que acontece |
| --- | --- |
| Texto (`.txt`, `.md`) | Entra na hora, dividido por seção. Um título sem texto embaixo e os passos de uma lista ficam no trecho. Só o `# Título` que abre o documento sai: o título é informado à parte |
| PDF | Passa pela mesma [quarentena dos anexos](ATTACHMENTS.md#como-o-arquivo-é-analisado) e guarda a página. **Sem um analisador de ameaças de verdade (DT-52), a API recusa PDF.** Hoje só a demonstração o aceita |
| PDF só com imagens, com senha, com scripts, com mais de 50 páginas ou de 100 mil letras, ou com uma página que não pôde ser lida | Recusado, com o motivo. Um pedaço nunca vale como se fosse o documento inteiro |
| Outra versão | Os trechos e os vetores da anterior saem na mesma transação. Em um PDF, a anterior vale até a análise terminar |
| Retirar | Apaga trechos, vetores e arquivo. Ficam o cabeçalho das versões e quem fez o quê. Uma conversa antiga mostra a referência, sem o texto |
| Vencido ou só para a curadoria | Só a curadoria o vê, e o assistente não o usa. O banco impõe a mesma regra |
| "Não sei se pode usar" | A equipe o lê na tela, e o assistente não o usa |
| De uma unidade | Só quem alcança a unidade o vê, e o banco impõe a mesma regra. Quem a perde também deixa de ver a referência nas conversas antigas. Passar para todas exige dizer isso, mesmo que a unidade tenha sido desativada |

Cada documento exige título, origem e **com que direito a loja o usa**. O limite é de 500 documentos por empresa e 10 MB cada um, com 400 mil letras em um texto e 100 mil em um PDF. O arquivo do PDF é apagado depois da análise. Um PDF com algumas páginas só de imagem entra, e quem o abre vê quais ficaram sem texto. Uma imagem em uma página que também tem texto não é percebida.

### Como a busca funciona

1. **Um código escrito na pergunta é obrigatório** no trecho ou nos modelos do documento. O manual de outro aparelho não aparece por ser parecido.
2. As palavras usam o português do PostgreSQL. Um trecho que fala de poucos assuntos da pergunta fica de fora.
3. O significado, se houver um modelo de vetores **neste computador**, acrescenta trechos que as palavras não acham. Eles são marcados como parecidos.
4. As duas listas são juntadas pela posição, e saem até três trechos, como estão escritos, com documento, edição, versão e página ou seção.

O modelo de IA só escolhe a consulta `consultar_biblioteca` e aponta as palavras. **Nenhum trecho vai para ele.** Uma ordem escrita em um documento é só texto.

### Busca por significado

Vem desligada, e nenhum modelo foi escolhido ou baixado. Sem ela, ou se ela falhar ou demorar mais de 2 s, a busca por código e palavras responde igual. Para ligar, com autorização para baixar o modelo:

1. Tenha neste computador um servidor com a rota `/api/embed` do Ollama. Outro endereço é recusado no início.
2. Defina `KNOWLEDGE_EMBEDDINGS_URL`, `KNOWLEDGE_EMBEDDINGS_MODEL` e `KNOWLEDGE_EMBEDDINGS_CUT`, a semelhança mínima. O corte depende do modelo e sai da [avaliação](EVALUATION.md#base-técnica-e-biblioteca): não copie o de outro.
3. Reinicie a API e o worker. O worker calcula os vetores que faltam a cada 30 s, e refaz todos se o modelo mudar.

São comparados até 4.000 trechos por pergunta. Acima disso, os demais só são achados por código e palavras.

## A área Base técnica

Tem a situação da base, a busca, uma consulta por campos que responde **sem IA**, a biblioteca, as contribuições e, para quem cuida da curadoria, a fila e os candidatos. De uma peça, "Ver no estoque" abre Produtos com o código. O do fabricante pode não ser o SKU da loja.

| Função | Permissão | Alcance |
| --- | --- | --- |
| Situação, busca e consulta | `USE_CHAT` | Igual para todas as empresas |
| Contribuir, corrigir e retirar | `USE_CHAT` | Só as próprias |
| Decidir e exportar | `CURATE` | As da empresa |
| Procurar e abrir documentos da biblioteca | `USE_CHAT` | Os que valem, são para a equipe e são da unidade da pessoa |
| Enviar, trocar e retirar documentos | `CURATE` | Os da empresa |
| Candidatos | `CURATE`, e a pasta configurada | Nenhum aparece na busca, na consulta ou no chat |

## Contribuições da equipe

Quem atende descobre coisas que nenhum manual diz. Os formulários pedem o que a base precisa: aparelho, marca, modelo, códigos, tensão, etiqueta, condição e **como a pessoa sabe**.

1. A pessoa escreve. Nada muda nas respostas.
2. Quem cuida da curadoria aceita, devolve ou recusa, **uma por vez**. Não há decisão em lote.
3. As aceitas saem em um arquivo, para quem cuida da base importar.
4. Lá, elas entram como candidatas e passam pela verificação de um especialista. Só então podem voltar em uma publicação.

- **Ninguém grava conhecimento direto**, nem o proprietário. Aceitar é só autorizar a exportação.
- Corrigir cria outra versão; o histórico e as decisões não mudam.
- O arquivo não tem o nome de quem escreveu: leva um código, que muda de empresa para empresa. Dados pessoais reconhecidos no texto são recusados antes de gravar.
- "Contestar", em um registro da busca, cria uma correção ligada a ele.
- **O arquivo é interno.** Não o coloque no GitHub público.

### Catálogo da loja

`app/knowledge/catalog.py` monta o arquivo de produtos que a base lê, sem preço, custo, estoque nem fornecedor. SKUs repetidos ficam de fora, e produtos que parecem o mesmo são listados para uma pessoa decidir. **Nada o usa ainda:** nenhuma fonte comprovada entrega marca, categoria, código do fabricante e GTIN (DT-49), e a leitura do Bling real não foi autorizada.

## Ligar

> [!IMPORTANT]
> Antes, é preciso haver registros verificados por uma pessoa identificada e uma chave de publicação bem guardada. Nenhum dos dois existe hoje.

1. Crie uma pasta fora do repositório, com escrita só para quem entrega a publicação. O usuário do worker só lê.
2. No `.env`:

   | Variável | Valor |
   | --- | --- |
   | `KNOWLEDGE_ENABLED` | `true` |
   | `KNOWLEDGE_FOLDER` | A pasta |
   | `KNOWLEDGE_KEYS` | A chave **pública**, em base64. Mais de uma, separadas por vírgula |
   | `KNOWLEDGE_EXPLORATORY_FOLDER` | Outra pasta, só se quiser ver candidatos |

3. Copie a publicação: primeiro `snapshots/<id>`, por último o `CURRENT`.
4. Confira antes de iniciar, sem tocar no banco:

   ```powershell
   .\.venv\Scripts\python.exe -m app.knowledge check
   ```

5. Reinicie a API e o worker. Para não esperar a volta do worker, use `refresh`; para ver o que está em vigor, `status`.

### Voltar atrás

| Problema | O que fazer |
| --- | --- |
| Uma publicação com um erro | Publicar outra, mais nova, com o registro revogado. **Pôr a antiga de volta não funciona**, de propósito |
| Tudo deve parar agora | `KNOWLEDGE_ENABLED=false` e reiniciar a API e o worker. As contribuições ficam guardadas |
| Um documento da biblioteca está errado ou não podia ser usado | **Retirar**, na área Base técnica. O texto é apagado na hora. Depois de restaurar um backup mais antigo, retire-o de novo |
| Falta internet | Nada muda: a base e a biblioteca respondem do banco local. A publicação em vigor vale até a data dela |
| A chave vazou | Retirá-la de `KNOWLEDGE_KEYS` e reiniciar os dois. O conteúdo assinado por ela sai na volta seguinte |

| O log ou o `check` diz | O que é |
| --- | --- |
| `UNTRUSTED_KEY` ou `BAD_SIGNATURE` | A chave configurada não é a de quem assinou, ou o cabeçalho foi alterado |
| `ROLLBACK` | Já houve uma mais nova. Só o `refresh` e o worker sabem disso |
| `EXPIRED` | Passou da validade: peça outra |
| `HASH_MISMATCH` | O arquivo chegou incompleto. Copie de novo |
| `SYNTHETIC_FORBIDDEN` | É a publicação de demonstração |
| `Busca por significado indisponível` | O servidor do modelo parou. A busca por palavras continua |
| `Análise de arquivos indisponível` | Os PDFs esperam em quarentena, e a versão anterior continua valendo |

O log diz o assunto, o resultado e o tempo de cada consulta do chat, e nunca a pergunta nem um código.

## Medidas

**Biblioteca e chat inteiro:** 73 perguntas, com um conjunto reservado, estão em [EVALUATION.md](EVALUATION.md#base-técnica-e-biblioteca).

**Acerto** só da base técnica, com 46 perguntas inventadas e o modelo simulado (`python -m tests.test_knowledge_quality`): as 46 respostas certas, nenhuma confirmação sem prova, e uma fonte em cada afirmação. Cobre zeros à esquerda, PNC, versão, tensão, códigos iguais em duas marcas, sentido da troca, peça revogada, candidato e instruções escondidas. **Não mede um modelo real**, que pode propor consultas piores; a aplicação as recusa ou pergunta.

**Tokens:** a descrição da consulta usa cerca de 366 (a da biblioteca, 129), e só vai quando a pergunta pode usá-la. Nenhum registro vai para o modelo.

**Volume**, com `tests/integration/knowledge_volume.py`, em 29/12/2026, neste computador e com o PostgreSQL limitado a 512 MB:

| | 1.000 peças | 10.000 peças | 21.000 peças |
| --- | --- | --- | --- |
| Arquivo | 6 MB | 57 MB | 119 MB |
| Receber, uma vez por publicação | 4 s | 34 s | 72 s |
| Pico de memória do worker | 265 MB | 574 MB | 1.050 MB |
| Espaço no banco | 12 MB | 107 MB | 223 MB |
| Código exato, metade e 95% das vezes | 19 e 25 ms | 19 e 33 ms | 17 e 22 ms |
| "Serve ou não" | 28 e 38 ms | 28 e 40 ms | 25 e 32 ms |
| Palavras | 23 e 27 ms | 46 e 74 ms | 91 e 116 ms |

Cada peça vem com 0,8 modelo, 0,4 versão, 3 compatibilidades e 0,25 equivalência. Os tempos são de uma pessoa por vez, sem o modelo.

- **O limite é o arquivo, de 128 MB.** Daí para cima, a publicação é recusada antes de ser lida.
- **A base técnica cabe em um servidor de 4 GB:** no maior arquivo aceito, o worker usa cerca de 1 GB, só na troca. Somar com o resto do Teseu ainda precisa ser medido na [hospedagem](HOSTING.md).
- Código exato e "serve ou não" não ficam mais lentos com o volume. A busca por palavras fica.

## O que falta para usar

Cada item depende de uma decisão ou de um trabalho humano, e nenhum se resolve no código:

1. Autorizar o uso das fontes que a base privada mantém bloqueadas e nomear quem verifica os registros.
2. Gerar e guardar a chave de publicação, fora do repositório e do servidor.
3. Autorizar a leitura do catálogo real do Bling, com o escopo.
4. Escolher um analisador de ameaças (DT-52), para receber PDFs.
5. Escolher o modelo de IA e o teto de gasto, e, se quiser, o modelo local de vetores.

## Pesquisa de fontes

Vale para quem [pesquisa](COLLABORATION.md) para a base. O GitHub público recebe só documentação, esquemas e casos fictícios. Catálogos, documentos restritos, preço, estoque e publicações reais ficam no armazenamento privado. Cada afirmação precisa de fonte, edição, página, data e autorização de uso, e uma suspeita é registrada como suspeita.
