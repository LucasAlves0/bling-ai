"""Leitura do pedido, diferenças, janela de atividade e estatísticas."""

import unittest
from decimal import Decimal

from experiments.pos_monitoring.metrics import Pseudonyms, memory_mb, summarize
from experiments.pos_monitoring.orders import (
    UnexpectedOrder,
    classify,
    diff,
    normalize,
    read_order,
    sales_module_id,
)


def item(code: str, quantity: float = 1, value: float = 10, product: int | None = None, line: int = 1, **extra) -> dict:
    product = {"id": product} if product else None
    return {
        "id": line,
        "codigo": code,
        "quantidade": quantity,
        "valor": value,
        "desconto": 0,
        "produto": product,
    } | extra


def order(*items: dict, **extra: object) -> dict:
    base = {"id": 1, "total": 10, "situacao": {"id": 61}, "vendedor": {"id": 501}, "loja": {"id": 7001}}
    return base | {"itens": list(items)} | extra


def changes(before: dict, after: dict) -> list[tuple]:
    return [(c.kind, c.code, c.before, c.after) for c in diff(read_order(before, 1), read_order(after, 1))]


class DiffTests(unittest.TestCase):
    def test_first_reading_is_not_a_sequence_of_actions(self):
        found = diff(None, read_order(order(item("A"), item("B", 2)), 1))
        self.assertEqual([(c.kind, c.code) for c in found], [("primeira_leitura", "A"), ("primeira_leitura", "B")])
        self.assertEqual([c.kind for c in diff(None, read_order(order(), 1))], ["primeira_leitura"])

    def test_products_quantities_prices_and_discounts(self):
        a = item("0001", product=5)
        self.assertEqual(changes(order(), order(a)), [("produto_adicionado", "0001", None, "1")])
        self.assertEqual(changes(order(a), order()), [("produto_removido", "0001", "1", None)])
        self.assertEqual(changes(order(a), order({**a, "quantidade": 3})), [("quantidade", "0001", "1", "3")])
        self.assertEqual(changes(order(a), order({**a, "valor": 9})), [("preco_ou_desconto", "0001", None, None)])
        self.assertEqual(changes(order(a), order({**a, "desconto": 5})), [("preco_ou_desconto", "0001", None, None)])
        discount = {"desconto": {"valor": 5, "unidade": "REAL"}}
        self.assertEqual(changes(order(a), order(a, **discount)), [("desconto_do_pedido", None, None, None)])

    def test_saving_again_with_new_line_ids_is_not_a_change(self):
        self.assertEqual(changes(order(item("A", line=1, product=5)), order(item("A", line=99, product=5))), [])

    def test_leading_zeros_distinguish_products(self):
        found = changes(order(item("00123")), order(item("123")))
        self.assertEqual(found, [("produto_adicionado", "123", None, "1"), ("produto_removido", "00123", "1", None)])

    def test_repeated_lines_of_a_product_are_added(self):
        before = order(item("A", 1, product=5))
        after = order(item("A", 1, product=5), item("A", 2, product=5, line=2))
        self.assertEqual(changes(before, after), [("quantidade", "A", "1", "3")])

    def test_status_seller_store_and_unit(self):
        after = order(situacao={"id": 62}, vendedor={"id": 502}, loja={"id": 7002, "unidadeNegocio": {"id": 8}})
        self.assertEqual(
            changes(order(), after),
            [
                ("situacao", None, "61", "62"),
                ("vendedor", None, "501", "502"),
                ("loja", None, "7001", "7002"),
                ("unidade", None, None, "8"),
            ],
        )

    def test_zero_means_no_seller(self):
        for seller in ({"id": 0}, {}, None, {"id": True}, {"id": "5"}):
            with self.subTest(seller=seller):
                self.assertIsNone(read_order(order(vendedor=seller), 1).seller_id)

    def test_unexpected_details(self):
        for data in (
            None,
            [],
            order(id=2),
            order(itens="x"),
            order(itens=[1]),
            order({"quantidade": 1}),
            order(item("A", quantidade=None)),
            order(item("A", quantidade=True)),
        ):
            with self.subTest(data=str(data)[:50]), self.assertRaises(UnexpectedOrder):
                read_order(data, 1)

    def test_personal_data_is_not_kept(self):
        data = order(item("A", descricao="SEGREDO"), contato={"nome": "SEGREDO"}, observacoes="SEGREDO")
        self.assertNotIn("SEGREDO", repr(read_order(data, 1)))


class ClassificationTests(unittest.TestCase):
    def test_window_measures_inactivity(self):
        active = frozenset({"em aberto"})
        for name, deleted, idle, expected in (
            ("Em Aberto ", False, 0, "ativa"),
            ("Em aberto", False, 1199, "ativa"),
            ("Em aberto", False, 1200, "inativa"),
            ("Atendido", False, 0, "encerrada"),
            (None, False, 0, "situacao_desconhecida"),
            ("Em aberto", True, 0, "excluida"),
        ):
            with self.subTest(name=name, deleted=deleted, idle=idle):
                self.assertEqual(classify(name, active, deleted, idle, 1200), expected)

    def test_sales_module_needs_a_single_candidate(self):
        sales = {"id": 40, "nome": "Vendas", "descricao": ""}
        self.assertEqual(sales_module_id([{"id": 1, "nome": "Compras"}, sales, "x"]), 40)
        self.assertIsNone(sales_module_id([sales, {"id": 41, "nome": "Pedidos de Venda"}]))
        self.assertIsNone(sales_module_id([]))
        self.assertEqual(normalize(None), "")


class StatisticsTests(unittest.TestCase):
    def test_high_percentiles_need_enough_samples(self):
        self.assertEqual(summarize([])["media"], None)
        few = summarize(range(1, 20))
        self.assertEqual((few["amostras"], few["mediana"], few["p95"], few["p99"]), (19, 10, None, None))
        many = summarize(range(1, 101))
        self.assertEqual((many["media"], many["p95"], many["p99"], many["maximo"]), (50.5, 95, 99, 100))
        self.assertIsNone(summarize(range(99))["p99"])

    def test_pseudonyms_are_stable_only_within_a_run(self):
        first, second = Pseudonyms(), Pseudonyms()
        self.assertEqual(first.of("ped", 123456), first.of("ped", "123456"))
        self.assertNotEqual(first.of("ped", 1), first.of("vend", 1).replace("vend", "ped"))
        self.assertNotEqual(first.of("ped", 123456), second.of("ped", 123456))
        self.assertNotIn("123456", first.of("ped", 123456))

    def test_memory_is_measured(self):
        self.assertGreater(memory_mb(), 5)
        self.assertEqual(Decimal("1"), 1)


if __name__ == "__main__":
    unittest.main()
