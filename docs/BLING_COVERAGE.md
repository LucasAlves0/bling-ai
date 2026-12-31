# Cobertura das leituras do Bling

Gerado por `python -m ops.bling_operations matrix`. Não edite à mão: um teste compara este arquivo com o código.

A fonte é o contrato público da REST v3 e a lista pública de ferramentas do MCP, lidos em 30/12/2026. **Nenhuma conta foi acessada para montar esta matriz.**

- Operações de leitura documentadas: **106** na REST, das quais **29** também no MCP.
- Aceitas pelo leitor e testadas com simulador: **99** de 106 (93%).
- Usadas hoje por uma resposta: **24**, com asterisco na tabela. As outras o leitor já lê, e nenhuma pergunta chega a elas.
- Com a ferramenta validada em dados reais, pelo código anterior a este leitor: **4** (4%).
- Prontas, à espera de ler o contrato do MCP em uma conta real: **25**.
- Prontas, à espera de um aplicativo REST autorizado: **70**.
- Fora, por segurança: **7**.

Implementar não é ligar. Uma consulta só sai se o tipo de dado estiver em `BLING_READS`, se a pessoa tiver a permissão na empresa toda e se o contrato da sessão aceitar o que será enviado.

| Módulo | Operação da REST | Ferramenta do MCP | Tipo de dado | Permissões | Campos lidos | Situação |
| --- | --- | --- | --- | --- | --- | --- |
| Anúncios | `/anuncios` | — | cadastro | estoque | 5 de 5 | Aguardando autorização: aplicativo REST |
| Anúncios | `/anuncios/{idAnuncio}` | — | cadastro | estoque | 18 de 20 | Aguardando autorização: aplicativo REST |
| Anúncios - Categorias | `/anuncios/categorias` | — | cadastro | estoque | 2 de 2 | Aguardando autorização: aplicativo REST |
| Anúncios - Categorias | `/anuncios/categorias/{idCategoria}` | — | cadastro | estoque | 6 de 7 | Aguardando autorização: aplicativo REST |
| Borderôs | `/borderos/{idBordero}` | `getBordero` | financeiro | financeiro | 10 de 12 | Aguardando autorização: ler o contrato do MCP |
| Caixas e Bancos | `/caixas` \* | — | financeiro | financeiro | 12 de 14 | Aguardando autorização: aplicativo REST |
| Caixas e Bancos | `/caixas/{idCaixa}` | — | financeiro | financeiro | 19 de 21 | Aguardando autorização: aplicativo REST |
| Campos Customizados | `/campos-customizados/modulos` | — | apoio | pedidos | 6 de 7 | Aguardando autorização: aplicativo REST |
| Campos Customizados | `/campos-customizados/modulos/{idModulo}` | — | apoio | pedidos | 3 de 3 | Aguardando autorização: aplicativo REST |
| Campos Customizados | `/campos-customizados/tipos` | — | apoio | pedidos | 2 de 3 | Aguardando autorização: aplicativo REST |
| Campos Customizados | `/campos-customizados/{idCampoCustomizado}` | — | apoio | pedidos | 11 de 12 | Aguardando autorização: aplicativo REST |
| Canais de Venda | `/canais-venda` \* | — | apoio | pedidos | 4 de 4 | Aguardando autorização: aplicativo REST |
| Canais de Venda | `/canais-venda/tipos` | — | apoio | pedidos | 3 de 3 | Aguardando autorização: aplicativo REST |
| Canais de Venda | `/canais-venda/{idCanalVenda}` | — | apoio | pedidos | 7 de 9 | Aguardando autorização: aplicativo REST |
| Categorias - Lojas | `/categorias/lojas` | — | cadastro | estoque | 5 de 5 | Aguardando autorização: aplicativo REST |
| Categorias - Lojas | `/categorias/lojas/{idCategoriaLoja}` | — | cadastro | estoque | 5 de 5 | Aguardando autorização: aplicativo REST |
| Categorias - Produtos | `/categorias/produtos` \* | `listProductCategories` | cadastro | estoque | 3 de 3 | Aguardando autorização: ler o contrato do MCP |
| Categorias - Produtos | `/categorias/produtos/{idCategoriaProduto}` | — | cadastro | estoque | 3 de 3 | Aguardando autorização: aplicativo REST |
| Categorias - Receitas e Despesas | `/categorias/receitas-despesas` | — | financeiro | financeiro | 4 de 4 | Aguardando autorização: aplicativo REST |
| Categorias - Receitas e Despesas | `/categorias/receitas-despesas/{idCategoria}` | — | financeiro | financeiro | 5 de 5 | Aguardando autorização: aplicativo REST |
| Contas Financeiras | `/contas-contabeis` | — | financeiro | financeiro | 3 de 4 | Aguardando autorização: aplicativo REST |
| Contas Financeiras | `/contas-contabeis/{idContaContabil}` | — | financeiro | financeiro | 3 de 4 | Aguardando autorização: aplicativo REST |
| Contas a Pagar | `/contas/pagar` \* | `listAccountPayables` | financeiro | financeiro | 6 de 6 | Aguardando autorização: ler o contrato do MCP |
| Contas a Pagar | `/contas/pagar/{idContaPagar}` | — | financeiro | financeiro | 17 de 22 | Aguardando autorização: aplicativo REST |
| Contas a Pagar | `/contas/pagar/{idContaPagar}/anexos` | — | financeiro | financeiro | — | Fora, por segurança: entrega endereços de arquivos |
| Contas a Receber | `/contas/receber` \* | `listAccountReceivables` | financeiro | financeiro | 18 de 23 | Aguardando autorização: ler o contrato do MCP |
| Contas a Receber | `/contas/receber/boletos` | `getAccountReceivableBoletos` | financeiro | financeiro | 7 de 8 | Aguardando autorização: ler o contrato do MCP |
| Contas a Receber | `/contas/receber/{idContaReceber}` | — | financeiro | financeiro | 29 de 39 | Aguardando autorização: aplicativo REST |
| Contas a Receber | `/contas/receber/{idContaReceber}/anexos` | — | financeiro | financeiro | — | Fora, por segurança: entrega endereços de arquivos |
| Contatos | `/contatos` \* | `listContacts` | contatos | clientes | 4 de 7 | Aguardando autorização: ler o contrato do MCP |
| Contatos | `/contatos/consumidor-final` | — | contatos | clientes | 14 de 44 | Aguardando autorização: aplicativo REST |
| Contatos | `/contatos/{idContato}` | `getContact` | contatos | clientes | 14 de 44 | Aguardando autorização: ler o contrato do MCP |
| Contatos | `/contatos/{idContato}/tipos` | — | contatos | clientes | 2 de 2 | Aguardando autorização: aplicativo REST |
| Contatos - Tipos | `/contatos/tipos` | — | contatos | clientes | 2 de 2 | Aguardando autorização: aplicativo REST |
| Contratos | `/contratos` \* | — | financeiro | financeiro | 7 de 7 | Aguardando autorização: aplicativo REST |
| Contratos | `/contratos/{idContrato}` | — | financeiro | financeiro | 21 de 33 | Aguardando autorização: aplicativo REST |
| Depósitos | `/depositos` \* | `listWarehouses` | estoque | estoque | 5 de 5 | Aguardando autorização: ler o contrato do MCP |
| Depósitos | `/depositos/{idDeposito}` | — | estoque | estoque | 5 de 5 | Aguardando autorização: aplicativo REST |
| Documentos Compartilhados | `/documentos-compartilhados/{token}` | — | apoio | pedidos | — | Fora, por segurança: pede um código de compartilhamento |
| Empresas | `/empresas/me/dados-basicos` | `getCompanyBasicData` | empresa | conexão com o Bling | 3 de 5 | Aguardando autorização: ler o contrato do MCP |
| Estoques | `/estoques/saldos` | — | estoque | estoque | 7 de 9 | Aguardando autorização: aplicativo REST |
| Estoques | `/estoques/saldos/{idDeposito}` | `getStockBalance` | estoque | estoque | 4 de 5 | Aguardando autorização: ler o contrato do MCP |
| Formas de Pagamentos | `/formas-pagamentos` \* | — | apoio | pedidos | 9 de 9 | Aguardando autorização: aplicativo REST |
| Formas de Pagamentos | `/formas-pagamentos/{idFormaPagamento}` | — | apoio | pedidos | 15 de 19 | Aguardando autorização: aplicativo REST |
| Grupos de Produtos | `/grupos-produtos` \* | `listProductGroups` | cadastro | estoque | 4 de 4 | Aguardando autorização: ler o contrato do MCP |
| Grupos de Produtos | `/grupos-produtos/{idGrupoProduto}` | — | cadastro | estoque | 4 de 4 | Aguardando autorização: aplicativo REST |
| Homologação | `/homologacao/produtos` | — | apoio | pedidos | — | Fora, por segurança: serve só ao teste do Bling, com dados de exemplo |
| Listas de Preços | `/listas-precos` \* | — | cadastro | estoque | 8 de 9 | Aguardando autorização: aplicativo REST |
| Listas de Preços | `/listas-precos/produtos` | — | cadastro | estoque | 6 de 6 | Aguardando autorização: aplicativo REST |
| Listas de Preços | `/listas-precos/{idListaPreco}` | — | cadastro | estoque | 8 de 9 | Aguardando autorização: aplicativo REST |
| Listas de Preços | `/listas-precos/{idListaPreco}/produtos` | — | cadastro | estoque | 5 de 6 | Aguardando autorização: aplicativo REST |
| Logísticas | `/logisticas` \* | `listLogistics` | apoio | pedidos | 7 de 7 | Aguardando autorização: ler o contrato do MCP |
| Logísticas | `/logisticas/{idLogistica}` | — | apoio | pedidos | 13 de 15 | Aguardando autorização: aplicativo REST |
| Logísticas - Etiquetas | `/logisticas/etiquetas` | — | pedidos | pedidos | — | Fora, por segurança: entrega etiquetas com o endereço do cliente |
| Logísticas - Objetos | `/logisticas/objetos/{idObjeto}` | — | pedidos | pedidos | 17 de 22 | Aguardando autorização: aplicativo REST |
| Logísticas - Remessas | `/logisticas/remessas/{idRemessa}` | — | pedidos | pedidos | 26 de 32 | Aguardando autorização: aplicativo REST |
| Logísticas - Remessas | `/logisticas/{idLogistica}/remessas` | — | pedidos | pedidos | 4 de 6 | Aguardando autorização: aplicativo REST |
| Logísticas - Serviços | `/logisticas/servicos` | — | apoio | pedidos | 7 de 11 | Aguardando autorização: aplicativo REST |
| Logísticas - Serviços | `/logisticas/servicos/{idLogisticaServico}` | — | apoio | pedidos | 7 de 11 | Aguardando autorização: aplicativo REST |
| Naturezas de Operações | `/naturezas-operacoes` | — | apoio | pedidos | 4 de 4 | Aguardando autorização: aplicativo REST |
| Notas Fiscais Eletrônicas | `/nfe` \* | `listNfes` | fiscal | fiscal | 12 de 27 | Aguardando autorização: ler o contrato do MCP |
| Notas Fiscais Eletrônicas | `/nfe/documento/{chaveAcesso}` | — | fiscal | fiscal | — | Fora, por segurança: entrega o arquivo da nota |
| Notas Fiscais Eletrônicas | `/nfe/{idNotaFiscal}` | `getNfe` | fiscal | fiscal | 47 de 87 | Aguardando autorização: ler o contrato do MCP |
| Notas Fiscais de Consumidor Eletrônicas | `/nfce` \* | `listNfces` | fiscal | fiscal | 12 de 27 | Aguardando autorização: ler o contrato do MCP |
| Notas Fiscais de Consumidor Eletrônicas | `/nfce/{idNotaFiscalConsumidor}` | — | fiscal | fiscal | 47 de 87 | Aguardando autorização: aplicativo REST |
| Notas Fiscais de Serviço Eletrônicas | `/nfse` \* | — | fiscal | fiscal | 9 de 11 | Aguardando autorização: aplicativo REST |
| Notas Fiscais de Serviço Eletrônicas | `/nfse/configuracoes` | — | fiscal | fiscal | 10 de 49 | Aguardando autorização: aplicativo REST |
| Notas Fiscais de Serviço Eletrônicas | `/nfse/{idNotaServico}` | — | fiscal | fiscal | 11 de 34 | Aguardando autorização: aplicativo REST |
| Notificações | `/notificacoes` | — | apoio | pedidos | 12 de 19 | Aguardando autorização: aplicativo REST |
| Notificações | `/notificacoes/quantidade` | — | apoio | pedidos | 1 de 1 | Aguardando autorização: aplicativo REST |
| Ordens de Produção | `/ordens-producao` \* | — | pedidos | pedidos | 11 de 12 | Aguardando autorização: aplicativo REST |
| Ordens de Produção | `/ordens-producao/{idOrdemProducao}` | — | pedidos | pedidos | 18 de 20 | Aguardando autorização: aplicativo REST |
| Ordens de Serviço | `/ordens/servico` \* | — | pedidos | pedidos | 11 de 12 | Aguardando autorização: aplicativo REST |
| Ordens de Serviço | `/ordens/servico/{idOrdemServico}` | — | pedidos | pedidos | 46 de 60 | Aguardando autorização: aplicativo REST |
| Pedidos - Compras | `/pedidos/compras` \* | `listPurchaseOrders` | compras | compras, custos | 9 de 9 | Aguardando autorização: ler o contrato do MCP |
| Pedidos - Compras | `/pedidos/compras/{idPedidoCompra}` | `getPurchaseOrder` | compras | compras, custos | 31 de 37 | Aguardando autorização: ler o contrato do MCP |
| Pedidos - Vendas | `/pedidos/vendas` \* | `listSalesOrders` | pedidos | pedidos | 15 de 16 | Validada com dados reais |
| Pedidos - Vendas | `/pedidos/vendas/{idPedidoVenda}` \* | `getSalesOrder` | pedidos | pedidos | 53 de 71 | Validada com dados reais |
| Produtos | `/produtos` | `listProducts` | cadastro | estoque | 11 de 12 | Aguardando autorização: ler o contrato do MCP |
| Produtos | `/produtos/{idProduto}` | `getProduct` | cadastro | estoque | 111 de 186 | Aguardando autorização: ler o contrato do MCP |
| Produtos - Estruturas | `/produtos/estruturas/{idProdutoEstrutura}` | — | cadastro | estoque | 4 de 4 | Aguardando autorização: aplicativo REST |
| Produtos - Fornecedores | `/produtos/fornecedores` | `listProductSuppliers` | compras | compras, custos | 8 de 8 | Aguardando autorização: ler o contrato do MCP |
| Produtos - Fornecedores | `/produtos/fornecedores/{idProdutoFornecedor}` | — | compras | compras, custos | 9 de 9 | Aguardando autorização: aplicativo REST |
| Produtos - Lojas | `/produtos/lojas` | — | cadastro | estoque | 10 de 10 | Aguardando autorização: aplicativo REST |
| Produtos - Lojas | `/produtos/lojas/{idProdutoLoja}` | — | cadastro | estoque | 10 de 10 | Aguardando autorização: aplicativo REST |
| Produtos - Lotes | `/produtos/lotes` | `listProductBatches` | estoque | estoque | 9 de 9 | Aguardando autorização: ler o contrato do MCP |
| Produtos - Lotes | `/produtos/lotes/controla-lote` | — | estoque | estoque | 2 de 2 | Aguardando autorização: aplicativo REST |
| Produtos - Lotes | `/produtos/lotes/{idLote}` | — | estoque | estoque | 9 de 9 | Aguardando autorização: aplicativo REST |
| Produtos - Lotes Lançamentos | `/produtos/lotes/lancamentos/{idLancamento}` | — | estoque | estoque | 6 de 7 | Aguardando autorização: aplicativo REST |
| Produtos - Lotes Lançamentos | `/produtos/lotes/{idLote}/lancamentos` | — | estoque | estoque | 6 de 7 | Aguardando autorização: aplicativo REST |
| Produtos - Lotes Lançamentos | `/produtos/{idProduto}/lotes/depositos/{idDeposito}/saldo` | — | estoque | estoque | 4 de 4 | Aguardando autorização: aplicativo REST |
| Produtos - Lotes Lançamentos | `/produtos/{idProduto}/lotes/depositos/{idDeposito}/saldo/soma` | — | estoque | estoque | 3 de 3 | Aguardando autorização: aplicativo REST |
| Produtos - Lotes Lançamentos | `/produtos/{idProduto}/lotes/saldo/soma` | — | estoque | estoque | 2 de 2 | Aguardando autorização: aplicativo REST |
| Produtos - Lotes Lançamentos | `/produtos/{idProduto}/lotes/{idLote}/depositos/{idDeposito}/saldo` | — | estoque | estoque | 4 de 4 | Aguardando autorização: aplicativo REST |
| Produtos - Variações | `/produtos/variacoes/{idProdutoPai}` | `listProductVariations` | cadastro | estoque | 111 de 186 | Aguardando autorização: ler o contrato do MCP |
| Propostas Comerciais | `/propostas-comerciais` \* | `listProposals` | pedidos | pedidos | 9 de 9 | Aguardando autorização: ler o contrato do MCP |
| Propostas Comerciais | `/propostas-comerciais/{idPropostaComercial}` | `getProposal` | pedidos | pedidos | 33 de 43 | Aguardando autorização: ler o contrato do MCP |
| Situações | `/situacoes/{idSituacao}` | — | apoio | pedidos | 3 de 4 | Aguardando autorização: aplicativo REST |
| Situações - Módulos | `/situacoes/modulos` \* | `listStatusModules` | apoio | pedidos | 3 de 4 | Validada com dados reais |
| Situações - Módulos | `/situacoes/modulos/{idModuloSistema}` | — | apoio | pedidos | 3 de 4 | Aguardando autorização: aplicativo REST |
| Situações - Módulos | `/situacoes/modulos/{idModuloSistema}/acoes` | `listStatusModuleActions` | apoio | pedidos | 3 de 3 | Aguardando autorização: ler o contrato do MCP |
| Situações - Módulos | `/situacoes/modulos/{idModuloSistema}/transicoes` \* | `listStatusModuleTransitions` | apoio | pedidos | 8 de 8 | Validada com dados reais |
| Situações - Transições | `/situacoes/transicoes/{idTransicao}` | — | apoio | pedidos | 8 de 8 | Aguardando autorização: aplicativo REST |
| Usuários | `/usuarios/verificar-hash` | — | apoio | pedidos | — | Fora, por segurança: confere a identidade de um usuário do Bling |
| Vendedores | `/vendedores` \* | — | vendedores | comissões | 6 de 6 | Aguardando autorização: aplicativo REST |
| Vendedores | `/vendedores/{idVendedor}` | — | vendedores | comissões | 8 de 8 | Aguardando autorização: aplicativo REST |

Um campo que não é lido traz documento, contato, endereço, observação livre, endereço de arquivo ou um dado fiscal que ninguém pediu. Custos, comissões e nomes de pessoas só saem com a permissão de cada um.

## As 7 operações fora, uma a uma

A intenção é ler todos os módulos. Estas são operações, e não domínios: contas, notas e logística continuam lidas pelas outras operações delas.

| Operação | O que entrega | O que se perde | O que permitiria incluí-la |
| --- | --- | --- | --- |
| `/contas/pagar/{idContaPagar}/anexos` | Nome, tamanho e **endereço para baixar** boletos e comprovantes, com dados bancários e de terceiros | Saber se a conta tem um anexo. A conta em si é lida por `/contas/pagar` | Decidir quem abre arquivos financeiros, e abri-los só no leitor isolado (DT-52) |
| `/contas/receber/{idContaReceber}/anexos` | Nome, tamanho e **endereço para baixar** documentos ligados a um cliente | Saber se a conta tem um anexo. A conta em si é lida por `/contas/receber` | O mesmo da anterior, mais a base legal para dados de cliente |
| `/documentos-compartilhados/{token}` | Um documento qualquer, a quem tiver o código de compartilhamento. O contrato não diz o que volta | Nada que se procure: o código só existe no endereço que alguém enviou | O Bling documentar a resposta. O código vale como senha, e não deve passar pelo chat |
| `/homologacao/produtos` | Um produto de exemplo, igual para todos, do teste de homologação de aplicativos | Nada: não é dado da loja, e uma resposta com ele enganaria | Nenhum caso previsto |
| `/logisticas/etiquetas` | O **endereço para baixar** a etiqueta, com nome, endereço e telefone do cliente | Imprimir pelo Teseu. O envio e o rastreio são lidos pelas outras operações de logística | Uma necessidade do balcão, a permissão de ver clientes e um arquivo que não fique guardado |
| `/nfe/documento/{chaveAcesso}` | O **arquivo inteiro** da nota (XML ou PDF), com documento, endereço e itens do comprador | Baixar a nota pelo Teseu. Número, situação, data e valor são lidos por `/nfe` | Uma decisão fiscal e de privacidade, com permissão e trilha próprias para arquivos |
| `/usuarios/verificar-hash` | Se um código identifica um usuário do Bling: **confere uma credencial**, e não consulta nada | Nada: o Teseu tem o próprio login | Só se um dia o Bling abrir telas do Teseu dentro dele |

## O que o Bling não oferece

| Pergunta | Por quê |
| --- | --- |
| Histórico de movimentações de estoque | a REST só cria lançamentos, e o MCP só os altera |
| Lista de borderôs | só se lê um de cada vez, pelo identificador |
| Itens vendidos ou ranking de produtos em um período | é preciso ler pedido por pedido |
| Comissões a pagar | há a faixa do vendedor e a base de cada item, e não o apurado |
| Resultado do período, fluxo de caixa ou relatórios prontos | nenhum caminho os oferece |
| Saldo atual de uma conta bancária | a lista de contas não o informa |
