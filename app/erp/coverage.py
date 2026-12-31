"""Todas as leituras que o Bling documenta, com o tipo de dado de cada uma e o que o Teseu aceita dela.

`operations.json` sai do contrato público (ops/bling_operations.py) e diz só o que existe: caminhos, parâmetros e
campos. O que está aqui diz o que se faz com isso. O padrão é negar: um caminho sem tipo impede o início, e um
campo que não está em nenhuma das listas não é lido.
"""

import json
import re
from collections.abc import Collection
from dataclasses import dataclass, field
from enum import StrEnum
from functools import cache
from pathlib import Path

from app.access.permissions import Permission

P = Permission
OPERATIONS_FILE = Path(__file__).with_name("operations.json")
DOCUMENT = Path(__file__).parents[2] / "docs" / "BLING_COVERAGE.md"


class Data(StrEnum):
    """O tipo de dado de uma operação. É também o nome com que ela é ligada em BLING_READS."""

    CATALOG = "cadastro"
    STOCK = "estoque"
    ORDERS = "pedidos"
    PURCHASES = "compras"
    FINANCE = "financeiro"
    FISCAL = "fiscal"
    PEOPLE = "contatos"
    SELLERS = "vendedores"
    SETUP = "apoio"
    COMPANY = "empresa"


# O que cada tipo exige, sempre na empresa toda: o Bling não separa estas consultas por unidade.
NEEDS: dict[Data, tuple[Permission, ...]] = {
    Data.CATALOG: (P.VIEW_STOCK,),
    Data.STOCK: (P.VIEW_STOCK,),
    Data.ORDERS: (P.VIEW_ORDERS,),
    Data.PURCHASES: (P.VIEW_PURCHASES, P.VIEW_COSTS),  # o preço de compra é um custo
    Data.FINANCE: (P.VIEW_FINANCE,),
    Data.FISCAL: (P.VIEW_FISCAL,),
    Data.PEOPLE: (P.VIEW_CUSTOMERS,),
    Data.SELLERS: (P.VIEW_COMMISSIONS,),
    Data.SETUP: (P.VIEW_ORDERS,),
    Data.COMPANY: (P.MANAGE_BLING,),
}

# O começo mais longo que servir decide.
_DATA = {
    "/anuncios": Data.CATALOG,
    "/borderos": Data.FINANCE,
    "/caixas": Data.FINANCE,
    "/campos-customizados": Data.SETUP,
    "/canais-venda": Data.SETUP,
    "/categorias/lojas": Data.CATALOG,
    "/categorias/produtos": Data.CATALOG,
    "/categorias/receitas-despesas": Data.FINANCE,
    "/contas": Data.FINANCE,
    "/contas-contabeis": Data.FINANCE,
    "/contatos": Data.PEOPLE,
    "/contratos": Data.FINANCE,
    "/depositos": Data.STOCK,
    "/documentos-compartilhados": Data.SETUP,
    "/empresas": Data.COMPANY,
    "/estoques": Data.STOCK,
    "/formas-pagamentos": Data.SETUP,
    "/grupos-produtos": Data.CATALOG,
    "/homologacao": Data.SETUP,
    "/listas-precos": Data.CATALOG,
    "/logisticas": Data.SETUP,
    "/logisticas/objetos": Data.ORDERS,
    "/logisticas/remessas": Data.ORDERS,
    "/logisticas/{idLogistica}/remessas": Data.ORDERS,
    "/logisticas/etiquetas": Data.ORDERS,
    "/naturezas-operacoes": Data.SETUP,
    "/nfce": Data.FISCAL,
    "/nfe": Data.FISCAL,
    "/nfse": Data.FISCAL,
    "/notificacoes": Data.SETUP,
    "/ordens-producao": Data.ORDERS,
    "/ordens/servico": Data.ORDERS,
    "/pedidos/compras": Data.PURCHASES,
    "/pedidos/vendas": Data.ORDERS,
    "/produtos": Data.CATALOG,
    "/produtos/fornecedores": Data.PURCHASES,
    "/produtos/lotes": Data.STOCK,
    "/produtos/{idProduto}/lotes": Data.STOCK,
    "/propostas-comerciais": Data.ORDERS,
    "/situacoes": Data.SETUP,
    "/usuarios": Data.SETUP,
    "/vendedores": Data.SELLERS,
}

# As 29 ferramentas de leitura do MCP e a operação da REST que faz o mesmo. O MCP é usado sempre que existe
# (decisão 0001).
TOOLS = {
    "getAccountReceivableBoletos": "/contas/receber/boletos",
    "getBordero": "/borderos/{idBordero}",
    "getCompanyBasicData": "/empresas/me/dados-basicos",
    "getContact": "/contatos/{idContato}",
    "getNfe": "/nfe/{idNotaFiscal}",
    "getProduct": "/produtos/{idProduto}",
    "getProposal": "/propostas-comerciais/{idPropostaComercial}",
    "getPurchaseOrder": "/pedidos/compras/{idPedidoCompra}",
    "getSalesOrder": "/pedidos/vendas/{idPedidoVenda}",
    "getStockBalance": "/estoques/saldos/{idDeposito}",
    "listAccountPayables": "/contas/pagar",
    "listAccountReceivables": "/contas/receber",
    "listContacts": "/contatos",
    "listLogistics": "/logisticas",
    "listNfces": "/nfce",
    "listNfes": "/nfe",
    "listProductBatches": "/produtos/lotes",
    "listProductCategories": "/categorias/produtos",
    "listProductGroups": "/grupos-produtos",
    "listProducts": "/produtos",
    "listProductSuppliers": "/produtos/fornecedores",
    "listProductVariations": "/produtos/variacoes/{idProdutoPai}",
    "listProposals": "/propostas-comerciais",
    "listPurchaseOrders": "/pedidos/compras",
    "listSalesOrders": "/pedidos/vendas",
    "listStatusModuleActions": "/situacoes/modulos/{idModuloSistema}/acoes",
    "listStatusModules": "/situacoes/modulos",
    "listStatusModuleTransitions": "/situacoes/modulos/{idModuloSistema}/transicoes",
    "listWarehouses": "/depositos",
}
# As que já leram uma conta real, com o contrato conferido (READ_TOOLS).
PROVEN = frozenset({"listSalesOrders", "getSalesOrder", "listStatusModules", "listStatusModuleTransitions"})

# Fora por decisão, e não por falta de código: nenhuma responde uma pergunta da loja, e todas entregam um arquivo, um
# endereço com dados de cliente ou uma prova de identidade.
LEFT_OUT = {
    "/contas/pagar/{idContaPagar}/anexos": "entrega endereços de arquivos",
    "/contas/receber/{idContaReceber}/anexos": "entrega endereços de arquivos",
    "/documentos-compartilhados/{token}": "pede um código de compartilhamento",
    "/homologacao/produtos": "serve só ao teste do Bling, com dados de exemplo",
    "/logisticas/etiquetas": "entrega etiquetas com o endereço do cliente",
    "/nfe/documento/{chaveAcesso}": "entrega o arquivo da nota",
    "/usuarios/verificar-hash": "confere a identidade de um usuário do Bling",
}
# A decisão de cada uma, por extenso: o que ela entrega, o que se perde sem ela e o que permitiria incluí-la.
WHY_OUT = {
    "/contas/pagar/{idContaPagar}/anexos": (
        "Nome, tamanho e **endereço para baixar** boletos e comprovantes, com dados bancários e de terceiros",
        "Saber se a conta tem um anexo. A conta em si é lida por `/contas/pagar`",
        "Decidir quem abre arquivos financeiros, e abri-los só no leitor isolado (DT-52)",
    ),
    "/contas/receber/{idContaReceber}/anexos": (
        "Nome, tamanho e **endereço para baixar** documentos ligados a um cliente",
        "Saber se a conta tem um anexo. A conta em si é lida por `/contas/receber`",
        "O mesmo da anterior, mais a base legal para dados de cliente",
    ),
    "/documentos-compartilhados/{token}": (
        "Um documento qualquer, a quem tiver o código de compartilhamento. O contrato não diz o que volta",
        "Nada que se procure: o código só existe no endereço que alguém enviou",
        "O Bling documentar a resposta. O código vale como senha, e não deve passar pelo chat",
    ),
    "/homologacao/produtos": (
        "Um produto de exemplo, igual para todos, do teste de homologação de aplicativos",
        "Nada: não é dado da loja, e uma resposta com ele enganaria",
        "Nenhum caso previsto",
    ),
    "/logisticas/etiquetas": (
        "O **endereço para baixar** a etiqueta, com nome, endereço e telefone do cliente",
        "Imprimir pelo Teseu. O envio e o rastreio são lidos pelas outras operações de logística",
        "Uma necessidade do balcão, a permissão de ver clientes e um arquivo que não fique guardado",
    ),
    "/nfe/documento/{chaveAcesso}": (
        "O **arquivo inteiro** da nota (XML ou PDF), com documento, endereço e itens do comprador",
        "Baixar a nota pelo Teseu. Número, situação, data e valor são lidos por `/nfe`",
        "Uma decisão fiscal e de privacidade, com permissão e trilha próprias para arquivos",
    ),
    "/usuarios/verificar-hash": (
        "Se um código identifica um usuário do Bling: **confere uma credencial**, e não consulta nada",
        "Nada: o Teseu tem o próprio login",
        "Só se um dia o Bling abrir telas do Teseu dentro dele",
    ),
}

# O campo da resposta que prova que um filtro de período foi respeitado.
DATED = {
    "/caixas": {"data": "data"},
    "/contas/pagar": {"dataEmissao": "dataEmissao", "dataVencimento": "vencimento"},
    "/nfce": {"dataEmissao": "dataEmissao"},
    "/nfe": {"dataEmissao": "dataEmissao"},
    "/nfse": {"dataEmissao": "dataEmissao"},
    "/ordens/servico": {"data": "data", "dataPrevista": "dataPrevista"},
    "/pedidos/compras": {"data": "data"},
    "/pedidos/vendas": {"data": "data", "dataPrevista": "dataPrevista"},
    "/propostas-comerciais": {"data": "data"},
}


def _names(listed: str) -> frozenset[str]:
    return frozenset(listed.split())


# Pelo último nome do campo. Um que o Bling acrescente não entra sozinho.
_OPEN = _names(
    """
    acao acoes agrupador aliquota aliquotaIPI altura ativo categoria cest cfop CFOP codigo codigoAgregacao codigoFiscal
    codigoFornecedor codigoItem codigoLote codigoServico competencia comprimento concluido condicao condicaoPagamento
    controlaLote cor crossdocking data dataAcao dataAlerta dataBase dataConclusao dataContrato dataCriacao dataEmissao
    dataEnvio dataFabricacao dataFim dataInclusao dataInicio dataLimite dataOperacao dataPerigo dataPrevisaoFinal
    dataPrevisaoInicio dataPrevista dataSaida dataValidade dataVencimento dataVigencia debCred desconsiderarSaldo
    desconto
    descricao descricaoCurta descricaoServico destino dia diaVencimento diasGarantia diasPermitidoVenda equipamento
    estimativaEntrega finalidade fixa formato frete freteGratis fretePorConta fretePrevisto garantia gtin gtinEmbalagem
    horaFim horaInicio id idCampoCustomizado idCategoriaPai idDestino idLote idOrigem idProduto idProdutoPai
    idUnidadeNegocio idVinculo item itensPorCaixa juros lancamentoEstoque largura localizacao marca maximo mes minimo
    modalidade modulo multa ncm nome numero numeroItem numeroLoja numeroParcelas numeroPedidoCompra numeroPedidoLoja
    numeroRPS obrigatorio ordem ordemCompra origem outrasDespesas padrao percentual periodicidade peso pesoBruto
    pesoLiquido prazo prazoEntrega prazoEntregaPrevisto preco precoLista precoPromocional profundidade promocional
    proximoNumeroLote quantidade quantidadeVolumes saldo saldoAtual saldoFisico saldoFisicoTotal saldoTotal saldoVirtual
    saldoVirtualTotal serie servico situacao status tamanho tipo tipoEstoque tipoIntegracao tipoLancamento tipoNota
    tipoOperacao tipoOrigem tipoPagamento tipoPessoa tipoProducao titulo total totalICMS totalIPI totalOutrosItens
    totalPecas totalProdutos totalRegistros totalServicos transferencia ultimaAlteracao unidade unidadeMedida validade
    valido valor valorFrete valorNota valorPago valorTotal valorUnitario vencimento vencimentoOriginal acrescimo tarifa
    borderos fonte integracaoNativa
    """
)
_COSTS = _names("precoCusto precoCompra custoFrete")
_COMMISSIONS = _names("descontoLimite descontoMaximo")
# De quem é o nome. Fora destes, “nome” é o de uma categoria, de um depósito, de um produto.
_SOMEBODY = re.compile(
    r"(?:^|\.)(?:contato|fornecedor|vendedor|transportador|etiqueta|remetente|destinatario|tecnico|responsavel|"
    r"pessoasContato|consumidor|orcamento)(?:\[\])?\."
)
_ADDRESSED = re.compile(r"(?:^|\.)(?:endereco|geral|cobranca|etiqueta|remetente|destinatario|intermediador)(?:\[\])?\.")


@dataclass(frozen=True)
class Operation:
    path: str
    module: str
    parameters: dict[str, str] = field(hash=False)
    fields: tuple[str, ...]
    data: Data
    tool: str | None  # None: só a REST faz

    @property
    def left_out(self) -> str | None:
        return LEFT_OUT.get(self.path)

    @property
    def needs(self) -> tuple[Permission, ...]:
        return NEEDS[self.data]

    @property
    def paged(self) -> bool:
        return "pagina" in self.parameters

    @property
    def one(self) -> bool:
        """Traz um registro só, e não uma lista."""
        return not any(name.startswith("data[]") for name in self.fields)

    @property
    def wrapped(self) -> bool:
        """O contrato põe a resposta dentro de `data`. Cinco operações não o fazem."""
        return all(name.startswith("data") for name in self.fields)

    def field_needs(self, name: str) -> Permission | None | bool:
        """A permissão a mais que este campo pede, None se ele acompanha a operação ou False se nunca é lido."""
        inside = re.sub(r"^data(?:\[\])?\.", "", name)
        last = inside.removesuffix("[]").rsplit(".", 1)[-1].removesuffix("[]")
        if _ADDRESSED.search(inside):
            return False  # endereço de alguém: nenhuma pergunta da loja precisa dele
        if "camposCustomizados" in inside and last == "valor":
            return False  # um texto livre da loja: pode ser um custo ou o nome de um fornecedor
        # Em uma nota de entrada, o valor de cada item é quanto a empresa pagou por ele.
        if last in _COSTS or (self.path == "/nfe/{idNotaFiscal}" and last.startswith("valor") and last in _OPEN):
            return P.VIEW_COSTS
        if re.search(r"(?:^|\.)(?:comissao|comissoes|taxas)\b", inside) or last in _COMMISSIONS:
            return P.VIEW_COMMISSIONS
        if last in ("nome", "fantasia") and (_SOMEBODY.search(inside) or self.data is Data.PEOPLE):
            return P.VIEW_CUSTOMERS
        return None if last in _OPEN else False

    def readable(self, may: Collection[Permission]) -> tuple[str, ...]:
        """Os campos que saem de uma resposta para quem tem estas permissões."""
        found = ((name, self.field_needs(name)) for name in self.fields)
        return tuple(name for name, needs in found if needs is None or (needs is not False and needs in may))


def _data(path: str) -> Data:
    begins = [one for one in _DATA if path == one or path.startswith(one + "/")]
    if not begins:
        raise RuntimeError(f"Operação do Bling sem tipo de dado: {path}")
    return _DATA[max(begins, key=len)]


@cache
def operations() -> dict[str, Operation]:
    tools = {path: name for name, path in TOOLS.items()}
    return {
        one["path"]: Operation(
            one["path"], one["module"], one["parameters"], tuple(one["fields"]), _data(one["path"]),
            tools.get(one["path"]),
        )
        for one in json.loads(OPERATIONS_FILE.read_text(encoding="utf-8"))["operations"]
    }  # fmt: skip


def tools_of(enabled: Collection[Data]) -> frozenset[str]:
    """As ferramentas do MCP que estes tipos de dado ligam, além das que já estão em uso."""
    return frozenset(name for name, path in TOOLS.items() if operations()[path].data in enabled)


def sample(tool: str) -> dict[str, object]:
    """O que o leitor sempre envia a esta ferramenta, para conferir o contrato antes de qualquer consulta."""
    given = operations()[TOOLS[tool]].parameters
    sent: dict[str, object] = {"pagina": 1, "limite": 100} if "pagina" in given else {}
    for name, kind in given.items():
        if kind.endswith("!"):
            sent[name] = [1] if "[]" in kind else 1
    return sent


# --- a matriz ----------------------------------------------------------------------------------


class Coverage(StrEnum):
    REAL = "Validada com dados reais"
    READY = "Aguardando autorização: ler o contrato do MCP"
    REST = "Aguardando autorização: aplicativo REST"
    OUT = "Fora, por segurança"


def coverage(one: Operation) -> Coverage:
    if one.left_out:
        return Coverage.OUT
    if one.tool in PROVEN:
        return Coverage.REAL
    return Coverage.READY if one.tool else Coverage.REST


# O que se pergunta em uma loja e nenhuma das operações documentadas responde.
NOT_OFFERED = (
    ("Histórico de movimentações de estoque", "a REST só cria lançamentos, e o MCP só os altera"),
    ("Lista de borderôs", "só se lê um de cada vez, pelo identificador"),
    ("Itens vendidos ou ranking de produtos em um período", "é preciso ler pedido por pedido"),
    ("Comissões a pagar", "há a faixa do vendedor e a base de cada item, e não o apurado"),
    ("Resultado do período, fluxo de caixa ou relatórios prontos", "nenhum caminho os oferece"),
    ("Saldo atual de uma conta bancária", "a lista de contas não o informa"),
)
_NAMES = {
    P.VIEW_STOCK: "estoque",
    P.VIEW_ORDERS: "pedidos",
    P.VIEW_PURCHASES: "compras",
    P.VIEW_COSTS: "custos",
    P.VIEW_FINANCE: "financeiro",
    P.VIEW_FISCAL: "fiscal",
    P.VIEW_CUSTOMERS: "clientes",
    P.VIEW_COMMISSIONS: "comissões",
    P.MANAGE_BLING: "conexão com o Bling",
}


# As operações que alguma resposta do assistente ou a análise de vendidos já usa. As outras o leitor aceita, e ninguém
# as chama ainda. Um teste compara esta lista com o código.
ANSWERED = frozenset(
    {
        "/canais-venda", "/caixas", "/categorias/produtos", "/contas/pagar", "/contas/receber", "/contatos",
        "/contratos", "/depositos", "/formas-pagamentos", "/grupos-produtos", "/listas-precos", "/logisticas",
        "/nfce", "/nfe", "/nfse", "/ordens-producao", "/ordens/servico", "/pedidos/compras", "/pedidos/vendas",
        "/pedidos/vendas/{idPedidoVenda}", "/propostas-comerciais", "/situacoes/modulos",
        "/situacoes/modulos/{idModuloSistema}/transicoes", "/vendedores",
    }
)  # fmt: skip


def matrix() -> str:
    """docs/BLING_COVERAGE.md. Um teste exige que o arquivo seja igual a isto."""
    found = sorted(operations().values(), key=lambda one: (one.module, one.path))
    tally = {kind: sum(coverage(one) is kind for one in found) for kind in Coverage}
    built = len(found) - tally[Coverage.OUT]
    lines = [
        "# Cobertura das leituras do Bling",
        "",
        "Gerado por `python -m ops.bling_operations matrix`. "
        "Não edite à mão: um teste compara este arquivo com o código.",
        "",
        "A fonte é o contrato público da REST v3 e a lista pública de ferramentas do MCP, lidos em 30/12/2026. "
        "**Nenhuma conta foi acessada para montar esta matriz.**",
        "",
        f"- Operações de leitura documentadas: **{len(found)}** na REST, das quais **{len(TOOLS)}** também no MCP.",
        f"- Aceitas pelo leitor e testadas com simulador: **{built}** de {len(found)} ({built / len(found):.0%}).",
        f"- Usadas hoje por uma resposta: **{len(ANSWERED)}**, com asterisco na tabela. As outras o leitor já lê, e "
        "nenhuma pergunta chega a elas.",
        f"- Com a ferramenta validada em dados reais, pelo código anterior a este leitor: **{tally[Coverage.REAL]}** "
        f"({tally[Coverage.REAL] / len(found):.0%}).",
        f"- Prontas, à espera de ler o contrato do MCP em uma conta real: **{tally[Coverage.READY]}**.",
        f"- Prontas, à espera de um aplicativo REST autorizado: **{tally[Coverage.REST]}**.",
        f"- Fora, por segurança: **{tally[Coverage.OUT]}**.",
        "",
        "Implementar não é ligar. Uma consulta só sai se o tipo de dado estiver em `BLING_READS`, se a pessoa tiver a "
        "permissão na empresa toda e se o contrato da sessão aceitar o que será enviado.",
        "",
        "| Módulo | Operação da REST | Ferramenta do MCP | Tipo de dado | Permissões | Campos lidos | Situação |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for one in found:
        named = ", ".join(_NAMES[need] for need in one.needs)
        said = f"{coverage(one)}: {one.left_out}" if one.left_out else str(coverage(one))
        fields = "—" if one.left_out else f"{len(one.readable(P))} de {len(one.fields)}"
        tool = f"`{one.tool}`" if one.tool else "—"
        used = " \\*" if one.path in ANSWERED else ""
        lines.append(f"| {one.module} | `{one.path}`{used} | {tool} | {one.data} | {named} | {fields} | {said} |")
    lines += [
        "",
        "Um campo que não é lido traz documento, contato, endereço, observação livre, endereço de arquivo ou um dado "
        "fiscal que ninguém pediu. Custos, comissões e nomes de pessoas só saem com a permissão de cada um.",
        "",
        f"## As {tally[Coverage.OUT]} operações fora, uma a uma",
        "",
        "A intenção é ler todos os módulos. Estas são operações, e não domínios: contas, notas e logística continuam "
        "lidas pelas outras operações delas.",
        "",
        "| Operação | O que entrega | O que se perde | O que permitiria incluí-la |",
        "| --- | --- | --- | --- |",
        *(f"| `{path}` | {' | '.join(why)} |" for path, why in WHY_OUT.items()),
        "",
        "## O que o Bling não oferece",
        "",
        "| Pergunta | Por quê |",
        "| --- | --- |",
        *(f"| {asked} | {why} |" for asked, why in NOT_OFFERED),
        "",
    ]
    return "\n".join(lines)
