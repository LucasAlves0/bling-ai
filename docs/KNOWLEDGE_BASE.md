# Base técnica

Que peça serve em que aparelho, o que substitui o quê e o que é um código de erro, com a fonte de cada afirmação. Entrega 13, em revisão. Validada **só com dados fictícios**.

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

- Uma equivalência tem sentido: se só a B substitui a A, perguntar se a A substitui a B recebe "sem prova", com a explicação.
- Peças de segurança trazem um aviso para uma pessoa conferir.
- Cada afirmação traz a fonte. O endereço interno da evidência não sai.
- **Estoque e preço são outra consulta.** Se a pessoa pergunta os dois de uma vez, a resposta trata de um e avisa do outro.
- Uma instrução escrita dentro de um registro é só texto.

No chat, a consulta se chama `consultar_base_tecnica` ([quem decide o quê](ASSISTANT.md#quem-decide-o-quê)). Todo código que o modelo propõe precisa ter sido escrito ou confirmado pela pessoa. A marca, a tensão, a etiqueta e a versão são lidas pela aplicação.

### Busca por significado

Não há embeddings. O lugar deles seria `by_words`, em `app/knowledge/lookup.py`: outra forma de achar registros, sem mudar quem decide. Só vale a pena com textos longos publicados, que ainda não existem, e uma medida que mostre ganho.

## A área Base técnica

Tem a situação da base, a busca, uma consulta por campos que responde **sem IA**, as contribuições e, para quem cuida da curadoria, a fila e os candidatos. De uma peça, "Ver no estoque" abre Produtos com o código. O do fabricante pode não ser o SKU da loja.

| Função | Permissão | Alcance |
| --- | --- | --- |
| Situação, busca e consulta | `USE_CHAT` | Igual para todas as empresas |
| Contribuir, corrigir e retirar | `USE_CHAT` | Só as próprias |
| Decidir e exportar | `CURATE` | As da empresa |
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
| A chave vazou | Retirá-la de `KNOWLEDGE_KEYS` e reiniciar os dois. O conteúdo assinado por ela sai na volta seguinte |

| O log ou o `check` diz | O que é |
| --- | --- |
| `UNTRUSTED_KEY` ou `BAD_SIGNATURE` | A chave configurada não é a de quem assinou, ou o cabeçalho foi alterado |
| `ROLLBACK` | Já houve uma mais nova. Só o `refresh` e o worker sabem disso |
| `EXPIRED` | Passou da validade: peça outra |
| `HASH_MISMATCH` | O arquivo chegou incompleto. Copie de novo |
| `SYNTHETIC_FORBIDDEN` | É a publicação de demonstração |

O log diz o assunto, o resultado e o tempo de cada consulta do chat, e nunca a pergunta nem um código.

## Medidas

**Acerto**, com 39 perguntas inventadas e o modelo simulado (`python -m tests.test_knowledge_quality`): as 39 respostas certas, nenhuma confirmação sem prova, e uma fonte em cada afirmação. Cobre zeros à esquerda, PNC, versão, tensão, códigos iguais em duas marcas, sentido da troca, peça revogada, candidato e instruções escondidas. **Não mede um modelo real**, que pode propor consultas piores; a aplicação as recusa ou pergunta.

**Tokens:** a descrição da consulta usa cerca de 346, e só vai quando a pergunta pode usá-la. Nenhum registro vai para o modelo.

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

## Pesquisa de fontes

Vale para quem [pesquisa](COLLABORATION.md) para a base. O GitHub público recebe só documentação, esquemas e casos fictícios. Catálogos, documentos restritos, preço, estoque e publicações reais ficam no armazenamento privado. Cada afirmação precisa de fonte, edição, página, data e autorização de uso, e uma suspeita é registrada como suspeita.
