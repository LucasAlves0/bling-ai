# Módulos do Bling: o que existe, o que o Teseu usa e a ordem do resto

Levantamento de 30/12/2026, só com a documentação pública do Bling. **Nenhuma conta foi acessada.** Onde a documentação não basta, está escrito "a conferir".

## O que está ligado hoje

Confirmado no código: `READ_TOOLS`, em `app/bling_mcp.py`, tem **quatro** ferramentas, todas de leitura: `listSalesOrders`, `getSalesOrder`, `listStatusModules` e `listStatusModuleTransitions`. Qualquer outro nome é recusado antes de sair deste computador, e o modelo de IA não escolhe ferramentas do Bling: ele preenche consultas do Teseu.

Desde a entrega 13.6 existe um **leitor para o resto** ([o leitor dos outros módulos](#o-leitor-dos-outros-módulos)), testado com respostas inventadas e desligado. A cobertura, operação por operação, está em [BLING_COVERAGE.md](BLING_COVERAGE.md), que é gerada do código. A tabela de módulos abaixo é a análise de valor e de risco que orientou a ordem; onde ela diz "Ausente", leia "sem leitura real".

| Palavra | Quer dizer |
| --- | --- |
| Implementado | Funciona no código, com o contrato lido em uma conta real |
| Simulado | A tela e as regras funcionam, com uma fonte inventada |
| Preparado | O leitor existe e tem testes, mas está desligado |
| Parcial | Só uma parte do módulo |
| Ausente | Nada no Teseu |

## Os dois caminhos

| | MCP | REST v3 |
| --- | --- | --- |
| Endereço | `https://mcp.bling.com.br/mcp` | `https://api.bling.com.br/Api/v3` |
| Tamanho | 49 ferramentas documentadas em 6 grupos | 173 caminhos em 50 módulos |
| Permissão | `bling:read` e `bling:write`, para tudo | Escolhida por módulo no cadastro do aplicativo |
| Contrato | Só aparece depois de autorizar: sem acesso, a lista responde 401 | OpenAPI público |
| Limite | O mesmo da conta: 3 por segundo e 120 mil por dia | O mesmo |

- **`bling:read` abre a leitura de tudo**, com financeiro e contatos. O que restringe o Teseu é `READ_TOOLS`, e não o Bling.
- Um filtro de período com mais de um ano é recusado. Insistir depois de erros bloqueia o endereço da loja por um tempo.
- `getCompanyBasicData` é a primeira ferramenta conhecida que pode dizer **de que conta** é a conexão, o que falta à [decisão 0001](decisions/0001-conectores-do-bling.md). Depende de ler a resposta em uma conta real.

## Matriz de cobertura

"L/E" são as operações de leitura e de escrita da REST. "Alcance" repete as regras de [ACCESS.md](ACCESS.md): **E** é a empresa toda, **U** só as próprias unidades. P é proprietário, A administrador, G gerente e V vendedor. Nenhuma escrita está prevista.

| Módulo | Ferramentas MCP de leitura | REST (L/E) | No Teseu | Conta real | Quem veria | Dados sensíveis | Valor | Esforço | Ordem |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Pedidos de venda | `listSalesOrders`, `getSalesOrder` | 2/13 | **Implementado** | Sim | P, A: E | Cliente: descartado na leitura | Alto | Feito | — |
| Situações | `listStatusModules`, `listStatusModuleTransitions`, `listStatusModuleActions` | 6/6 | **Implementado**, menos as ações | Sim | P, A: E | Não | Alto | Feito | — |
| Produtos e códigos | `listProducts`, `getProduct`, `listProductVariations` | 3/9 | **Simulado e preparado** | Não (DT-49) | P, A: E; G, V: U | Preço de custo: não lido | Alto | Baixo | **1** |
| Depósitos | `listWarehouses` | 2/2 | **Simulado e preparado** | Não | P, A: E; G, V: U | Não | Alto | Baixo | **1** |
| Estoque | `getStockBalance` | 2/2 | **Simulado e preparado** | Não | P, A: E; G, V: U | Não | Alto | Médio: o sentido de cada saldo | **1** |
| Dados da empresa | `getCompanyBasicData` | 1/0 | Ausente | Não | P, A: E | CNPJ e contato da empresa | Alto: prova a conta | Baixo | **1** |
| Categorias de produtos | `listProductCategories` | 2/3 | **Preparado** | Não | P, A: E | Não | Médio: liga à base técnica | Baixo | **2** |
| Fornecedores do produto | `listProductSuppliers` | 2/4 | **Preparado**, só o código | Não | P, A: E | Custo e compra: não lidos | Médio: o código do fabricante | Baixo | **2** |
| Grupos de produtos | `listProductGroups` | 2/4 | Ausente | Não | P, A: E | Não | Baixo | Baixo | 5 |
| Kits e composições | Nenhuma documentada | 1/5 | Ausente | Não | P, A: E; G, V: U | Não | Médio | Médio | 3 |
| Lotes | `listProductBatches` | 9/7 | Ausente | Não | P, A: E; G, V: U | Não | Baixo para peças | Médio | 6 |
| Listas de preços | Nenhuma documentada | 4/0 | Ausente | Não | P, A: E | Regra comercial | Médio | Médio | 3 |
| Produtos e categorias por loja virtual | Nenhuma documentada | 4/6 | Ausente | Não | P, A: E | Não | Baixo | Médio | 6 |
| Vendedores | Nenhuma documentada | 2/0 | Parcial: vínculo escrito à mão | Não | P, A: E | Pessoa e comissão | Médio | Baixo | 3 |
| Canais de venda | Nenhuma documentada | 3/0 | Parcial: vínculo escrito à mão | Não | P, A: E | Não | Médio | Baixo | 3 |
| Avisos de venda (webhook) | Não oferece | 2/1 | Parcial: recebe, e a leitura REST é de teste | Só no experimento | G: U; V: as próprias | Identidade da venda | Alto | Médio | 2 |
| Compras | `listPurchaseOrders`, `getPurchaseOrder` | 2/8 | Ausente | Não | P, A: E | Custo e fornecedor | Médio: o que vai chegar | Médio | 4 |
| Contatos e clientes | `listContacts`, `getContact` | 5/7 | Ausente, de propósito | Não | A decidir | **Alta:** CPF, telefone, endereço | Médio | Alto: LGPD | 7 |
| Propostas | `listProposals`, `getProposal` | 2/5 | Ausente | Não | P, A: E; G: U | Cliente e desconto | Médio | Médio | 5 |
| Ordens de serviço | Nenhuma documentada | 2/4 | Ausente | Não | P, A: E; G: U | Cliente e aparelho | Médio, se a loja usar | Médio | 5 |
| Logística e etiquetas | `listLogistics` | 8/12 | Ausente | Não | P, A: E | Endereço do cliente | Baixo no balcão | Médio | 6 |
| Produção | Nenhuma documentada | 2/5 | Ausente | Não | P, A: E | Não | Nenhum para a loja | Médio | Não fazer |
| Anúncios | Nenhuma documentada | 4/5 | Ausente | Não | P, A: E | Não | Baixo | Alto | Não fazer agora |
| Notas fiscais | `listNfes`, `getNfe`, `listNfces` | 8/22 | Ausente, de propósito | Não | Só P | **Alta:** fiscal e cliente | Baixo no balcão | Alto | 8, com decisão |
| Contas, caixas e borderôs | `listAccountPayables`, `listAccountReceivables`, `getAccountReceivableBoletos`, `getBordero` | 14/21 | Ausente, de propósito | Não | Só P | **Alta:** financeiro | Médio para o proprietário | Alto | 8, com decisão |
| Contratos | Nenhuma documentada | 2/3 | Ausente | Não | Só P | Cliente e valores | Nenhum para a loja | Médio | Não fazer |
| Cadastros de apoio: formas de pagamento, naturezas, campos próprios, usuários, documentos | Nenhuma documentada | 9/12 | Ausente | Não | P, A: E | Usuários: dado pessoal | Baixo | Baixo | 6 |

A documentação do MCP também oferece ferramentas que **escrevem**: criar e alterar produto, contato, proposta, pedido, estoque e compra, e gerar ou autorizar nota. Nenhuma entra em `READ_TOOLS`, e um teste exige que ela seja igual à lista dos contratos conferidos (`USES`).

## O que foi preparado

`app/products/bling.py` lê produtos, depósitos, saldos, categorias e o código da peça no fornecedor. Segue `ProductSource`, usa a conexão, a permissão e o ritmo que já existem, e **não pode ser chamado**: nenhuma das ferramentas dele está em `READ_TOOLS`, e a instalação não liga nenhum tipo de dado (`BLING_READS` vazio). Testes garantem isso.

`/vendedores` é outro ponto a conferir: o contrato público descreve a resposta como um objeto, embora o caminho seja o de uma lista. O leitor espera uma lista e recusa o resto.

A documentação mostrou três enganos fáceis, que o leitor foi escrito para evitar. Só a conta real confirma:

| Engano | O que faz |
| --- | --- |
| Listar sem `criterio` | O Bling devolve só os últimos incluídos. O leitor pede todos e descarta os excluídos |
| Ler `saldoFisicoTotal` como disponível | O disponível é o `saldoVirtualTotal`, que já desconta o reservado |
| Repassar a resposta inteira | O custo vem ao lado do preço. Ele nunca é lido |

**Por que MCP e não REST:** a decisão 0001 continua valendo, e o MCP documenta todas estas leituras. A REST é a alternativa se uma delas não existir ou responder diferente. O formato das respostas do MCP não é público: o leitor supõe que é igual ao da REST, e o passo 1 abaixo confere. Kits, listas de preços, vendedores e canais só existem na REST, que pede um aplicativo e outra autorização.

## Para ligar: a conferência em uma conta real

Precisa da autorização de Lucas, com data, conta e pessoas. É a DT-49. Só leitura, e nenhum valor é copiado para o GitHub.

1. Conferir no catálogo os contratos de `listProducts`, `listWarehouses`, `getStockBalance`, `listProductCategories` e `listProductSuppliers`: nomes dos argumentos, se se declaram de leitura, o formato da resposta e **se o saldo diz de que depósito é**. O leitor supõe os nomes da REST. Ver também se dá para escolher os campos, para o custo nem ser enviado.
2. Escolher os produtos: um comum, um inativo, um excluído, um com variação, um kit, um com código começado em zero, um com saldo reservado e **um com saldos diferentes em dois depósitos**.
3. Comparar com a tela do Bling, na mesma hora:

| Conferir | Passa quando |
| --- | --- |
| Código | Igual, com os zeros |
| Busca por código | Traz só o pedido. Se o filtro for ignorado, a ferramenta não serve |
| Produto antigo e inativo | Aparecem |
| Busca por descrição e por ID | Traz o produto certo. Um ID inexistente e um excluído não aparecem |
| Disponível e físico | Cada um igual ao da tela |
| **Isolamento entre unidades** | O produto com saldos diferentes mostra o de cada depósito, e não o total da empresa. Um gerente de uma só unidade vê só o dela. **Se vier o total, a fonte não liga** |
| Depósito inativo | Lucas decide se ele aparece |
| Quantas consultas uma busca gasta | Cabe no limite do Bling: é uma por depósito |
| Produto com saldo zero | Vem com zero. Se não vier, a tela diz "não informado", e é preciso pedir com `filtroSaldoEstoque` |
| Depósito marcado para não contar no saldo | Lucas decide se ele entra |
| Mais de 100 itens | A última página termina a lista |

4. Só então ligar `BLING_READS=cadastro,estoque` na instalação, o que dá à tela Produtos a fonte real, e fechar a DT-49.

### O primeiro contato: o contrato e 30 produtos

A conexão que já existe basta: as ferramentas são do mesmo conector. **Nada disto foi executado em uma conta real.** São duas autorizações, nesta ordem:

| Passo | O que acontece | O que é lido da loja |
| --- | --- | --- |
| 1. Contrato | O proprietário conecta de novo na tela e abre `/auth/bling/tools?search=product`. A página mostra os argumentos e o formato de `listProducts`, `getProduct` e `listProductCategories` | Nada: só a descrição das ferramentas |
| 2. Lote | `python -m ops.catalog_lot`, com até 30 códigos escolhidos pela loja, de uma unidade | Esses produtos e os nomes das categorias. No máximo 72 consultas, sem contar as repetições depois de uma falha |

O passo 2 só vale se o contrato do passo 1 for o esperado. Se ele deixar escolher os campos, o preço nem chega a ser enviado; ajusta-se o pedido antes.

```powershell
$env:BLING_READS = "cadastro"   # só nesta janela: a API e o worker continuam como estão
python -m ops.catalog_lot --company <ID da empresa> --unit <ID da unidade> --codes C:\teseu-catalogo\codigos.txt --to C:\teseu-catalogo\catalogo.json
Remove-Item Env:BLING_READS
```

- **O que fica no arquivo:** ID, código da loja, nome, marca, categoria, GTIN, NCM e se está ativo. É o formato que a base de conhecimento importa, e a [curadoria](KNOWLEDGE_BASE.md) de sempre vem depois.
- **O que chega e é descartado na memória:** preço, custo, estoque, observações e fornecedor, porque `getProduct` responde com o cadastro inteiro. Nenhum cliente é consultado.
- **O código do fabricante não vem.** O contrato público só tem o do fornecedor, que é outro. Quem conhece a peça o preenche na prévia da base.
- **De quem é o arquivo.** A empresa e a unidade são os IDs delas no Teseu, e não apelidos digitados. A unidade precisa estar ativa e ter um depósito vinculado nesta conexão, que é o que a liga à conta do Bling. O cadastro de produtos é da conta inteira: a unidade diz quem escolheu o lote, e não onde a peça está.
- **Permissões.** A conexão precisa ter `bling:read` e nada além do que `BLING_SCOPE` aceita. Isso, a geração e o vínculo são conferidos antes de cada consulta e antes de gravar: desconectar ou desfazer o vínculo no meio encerra o lote sem arquivo.
- Se o Bling devolver um produto que não foi pedido, um detalhe de outro produto ou uma lista incompleta, nada é gravado. Um código que está em mais de um produto fica de fora e é contado.
- **O arquivo aparece inteiro ou não aparece**, e nunca substitui outro. Ao lado fica `<arquivo>.trilha.json`, com data, empresa, unidade, quantidades e o SHA-256 do lote, e nenhum produto.

## O leitor dos outros módulos

`app/erp/` lê qualquer uma das operações de leitura documentadas, menos as sete deixadas de fora por segurança. Ele não executa o que o modelo pedir: cada resposta do chat é uma função escrita no Teseu, com as operações e os filtros fixos.

| Peça | O que faz |
| --- | --- |
| `operations.json` | As 106 operações de leitura do OpenAPI público, com parâmetros e campos. `python -m ops.bling_operations read` refaz o arquivo |
| `coverage.py` | Que tipo de dado cada operação traz, a ferramenta MCP equivalente, a permissão de cada campo e o que fica de fora. Uma operação sem tipo impede o início |
| `reader.py` | Confere os parâmetros antes de enviar, lê as páginas e devolve **só os campos conhecidos que a pessoa pode ver**. Um registro fora do período ou da situação pedidos, ou sem a situação, recusa a resposta inteira |
| `rest.py` | O caminho pela REST, só com `GET` e só para o endereço do Bling. Nada o usa ainda: falta o cadastro de um aplicativo no Bling, que é de Lucas |

- **`BLING_READS`** liga por tipo de dado: `cadastro`, `estoque`, `pedidos`, `compras`, `financeiro`, `fiscal`, `contatos`, `vendedores`, `apoio` e `empresa`, separados por vírgula. O padrão é vazio, e só Lucas autoriza cada um para uma conta real.
- **Documento, telefone, e-mail, endereço, chave de acesso, XML e links de boleto ou nota nunca são lidos**, com nenhuma permissão. Nome de cliente e de fornecedor, custo e comissão têm permissão própria ([quem vê](ACCESS.md#quem-pode-o-quê)).
- **Uma lista só está completa com o aviso do Bling ou com uma página vazia.** Passou do limite de páginas, a resposta diz "ao menos" e avisa que não é um total.
- **Uma lista de várias páginas é conferida enquanto é lida.** Depois de cada página, a anterior é lida de novo: se mudou, um registro pode ter passado sem ser visto, e a resposta diz que a leitura não foi completa.
- **Uma resposta sem `data` é uma falha, e nunca "nenhuma conta".**
- **Um período que o registro não prova é avisado.** Nas contas a pagar, por exemplo, o contrato não traz a data de emissão nem a do pagamento.
- **Cada situação tem a própria soma.** Sem uma situação dita, contas, notas de serviço e propostas não têm um total único: ele juntaria o que vale com o que foi cancelado.
- **"Notas fiscais" são só as NF-e**, e a resposta diz que NFC-e e NFS-e são consultas à parte.
- **"A vencer" começa hoje**, e "vencidas" termina ontem. "Emitidas e pagas em novembro" fala de duas datas, e vira pergunta.
- **Situação de compra e de proposta vem do nome cadastrado na conta.** Se o nome não for reconhecido, a resposta diz que não sabe quais pedidos estão pendentes.

## A ordem

1. **Produtos, depósitos, saldos e a prova da conta.** É o que falta para a tela Produtos, para as recomendações e para o assistente dizer se há a peça.
2. **Categorias e código do fornecedor**, que ligam o cadastro à base técnica, e a leitura REST da venda avisada.
3. **Vendedores, canais, listas de preços e kits.** Pedem o aplicativo REST.
4. **Compras**, para responder "quando chega".
5. **Propostas, ordens de serviço e grupos**, se a loja usar.
6. **Lotes, logística e cadastros de apoio.**
7. **Contatos.** Antes, uma decisão de privacidade: para quê, quem vê e por quanto tempo.
8. **Fiscal e financeiro.** Só com uma decisão própria, só leitura e só para o proprietário. As respostas do chat estão prontas e desligadas.

## Fontes

- MCP: `https://developer.bling.com.br/mcp`, lida em 30/12/2026.
- REST: OpenAPI v3.0 publicado em `https://developer.bling.com.br`, com SHA-256 `6b665a82ea1e21f80f1ffd308decfb4635191c6c7e3dbfba9e93b5c0ab5b3af3`.
