"""Confere cada aviso da carga simulada contra a venda que o originou.

Duas fontes independentes: o gerador sabe de quem é cada venda e qual navegador recebeu; o
experimento só informa de qual pedido nasceu cada aviso. Contar um aviso por vendedor não
basta: dois avisos trocados entre si passariam por certos.
"""

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

EXPECTED, WITHDRAWN, CONTROL = "aviso", "desistencia", "controle"
FAST_MS = 3000


@dataclass(frozen=True)
class SaleRecord:
    """O que o gerador fez. Os instantes são do relógio monotônico, comum aos processos da máquina."""

    order_id: int
    seller: int
    role: str  # aviso: X fica | desistencia: X entra e sai | controle: X nunca entra
    included_at: float = 0.0
    withdrawn_at: float | None = None  # quando o experimento confirmou ter recebido a retirada de X


@dataclass(frozen=True)
class Reception:
    seller: int  # dono do navegador que recebeu, e não o que o experimento diz
    notice_id: str
    at: float


def verify(
    sales: Iterable[SaleRecord], receptions: Iterable[Reception], origins: Mapping[str, tuple[int, float | None]]
) -> dict[str, Any]:
    """`origins`: de cada aviso, o pedido de origem e o instante do envio, ou None se não saiu.

    Cada recebimento cai em uma só categoria, e as somas fecham: recebidos = corretos + indevidos,
    esperados = entregues + ausentes, desistências = suprimidas + com aviso.
    """
    by_order = {sale.order_id: sale for sale in sales}
    controls = {sale.seller for sale in by_order.values() if sale.role == CONTROL}
    # Uma venda só foi suprimida se o aviso dela não saiu para ninguém, certo ou errado.
    sent = {order_id for order_id, sent_at in origins.values() if sent_at is not None}
    unexplained: set[int] = set()  # receberam um aviso de origem desconhecida, que pode ser da venda deles
    undue_controls: set[int] = set()
    found: Counter[str] = Counter()
    noticed: set[int] = set()
    latencies = []
    received = 0
    for reception in sorted(receptions, key=lambda item: item.at):
        received += 1
        if reception.seller in controls:
            undue_controls.add(reception.seller)
        order_id, sent_at = origins.get(reception.notice_id, (None, 0.0))
        sale = by_order.get(order_id)
        if sale is None:
            found["origem_desconhecida"] += 1
            unexplained.add(reception.seller)
        elif sale.seller != reception.seller:
            found["vendedor_incorreto"] += 1
        elif order_id in noticed:
            found["duplicado"] += 1
        elif sale.role == CONTROL:
            found["controle"] += 1
        elif sale.role == WITHDRAWN:
            found["obsoleto" if sent_at > sale.withdrawn_at else "antes_da_desistencia"] += 1
            noticed.add(order_id)
        else:
            found["correto"] += 1
            noticed.add(order_id)
            latencies.append((reception.at - sale.included_at) * 1000)

    expected = sum(sale.role == EXPECTED for sale in by_order.values())
    withdrawn = [sale for sale in by_order.values() if sale.role == WITHDRAWN]
    suppressed = sum(sale.order_id not in sent and sale.seller not in unexplained for sale in withdrawn)
    return {
        "avisos_esperados": expected,
        "avisos_recebidos": received,
        "avisos_com_vinculo_correto": found["correto"] + found["antes_da_desistencia"],
        "avisos_esperados_entregues": found["correto"],
        "avisos_ao_vendedor_incorreto": found["vendedor_incorreto"],
        "avisos_de_origem_desconhecida": found["origem_desconhecida"],
        "avisos_duplicados": found["duplicado"],
        "avisos_ausentes": expected - found["correto"],
        "avisos_obsoletos": found["obsoleto"],
        "avisos_entregues_antes_da_desistencia": found["antes_da_desistencia"],
        "desistencias": len(withdrawn),
        "desistencias_com_aviso": len(withdrawn) - suppressed,
        "avisos_suprimidos_corretamente": suppressed,
        "controles": len(controls),
        "controles_com_aviso_indevido": len(undue_controls),
        "amostras_coletadas": received,
        "amostras_validas": len(latencies),
        "amostras_excluidas": {key: count for key, count in found.items() if key != "correto"},
        "amostras": {"inclusao_ate_o_cliente_ms": latencies},
    }


def rates(totals: Mapping[str, Any], latencies: list[float]) -> dict[str, float | None]:
    """Sobre as contagens somadas. "Indevido" é todo aviso que aquele navegador não devia receber."""
    undue = sum(
        totals[key]
        for key in (
            "avisos_ao_vendedor_incorreto",
            "avisos_de_origem_desconhecida",
            "avisos_duplicados",
            "avisos_obsoletos",
        )
    ) + totals["amostras_excluidas"].get("controle", 0)

    def percent(part: int, whole: int) -> float | None:
        return round(100 * part / whole, 1) if whole else None

    return {
        "entrega_correta_percentual": percent(totals["avisos_esperados_entregues"], totals["avisos_esperados"]),
        "indevidos_percentual": percent(undue, totals["avisos_recebidos"]),
        # Um aviso ausente conta como fora do prazo.
        "ate_3_segundos_percentual": percent(sum(ms <= FAST_MS for ms in latencies), totals["avisos_esperados"]),
    }
