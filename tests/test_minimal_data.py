"""D7-01: do pedido só sai o que a aplicação conhece, em qualquer profundidade e com o tipo esperado.

Escolher os campos do primeiro nível não basta: um campo novo dentro de `situacao` ou de `loja` passaria inteiro.
"""

import copy
import json
import unittest

from bling_support import DETAIL_PATH, PERIOD, SalesOrdersTestCase, detailed_order, order, text_result

SECRET = "segredo-ficticio-aninhado"
JUNK = {"nome": SECRET, "outro": {"mais": [SECRET]}}


def everywhere(value: object) -> object:
    """Acrescenta um campo desconhecido a cada objeto da resposta, em qualquer profundidade."""
    if isinstance(value, dict):
        return {**{key: everywhere(one) for key, one in value.items()}, "campo_inesperado": JUNK, "nota": SECRET}
    return [everywhere(one) for one in value] if isinstance(value, list) else value


def listed(number: int) -> dict:
    return {**order(number), "numeroLoja": "L-1", "loja": {"id": 5, "unidadeNegocio": {"id": 6}}}


class MinimalDataTests(SalesOrdersTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.connect()

    async def page(self, *orders: object) -> tuple[str, list[dict]]:
        self.fake.result = text_result({"data": list(orders), "_meta": {"has_more": False}})
        answer = await self.query()
        self.assertEqual(answer.status_code, 200, answer.text)
        return answer.text, answer.json()["pedidos"]

    async def detail(self, data: dict) -> tuple[str, dict]:
        self.fake.result = text_result({"data": data})
        answer = await self.http.get(DETAIL_PATH)
        self.assertEqual(answer.status_code, 200, answer.text)
        return answer.text, answer.json()

    async def test_nothing_unknown_survives_at_any_depth(self):
        for read, sample in ((self.page, listed(1)), (self.detail, detailed_order(1))):
            _, expected = await read(sample)
            text, found = await read(everywhere(sample))
            with self.subTest(read=read.__name__):
                self.assertEqual(found, expected)
                self.assertNotIn(SECRET, text)

    async def test_a_known_field_with_another_shape_is_not_informed(self):
        """Um texto onde se espera um número também poderia ser de uma pessoa."""
        for read, sample in ((self.page, listed(1)), (self.detail, detailed_order(1))):
            for path in self.leaves(sample):
                for wrong in (JUNK, [SECRET], [JUNK]):
                    changed = copy.deepcopy(sample)
                    self.put(changed, path, wrong)
                    if read == self.detail and path in (("id",), ("itens",)):
                        continue  # sem eles, a resposta inteira é recusada
                    text, _ = await read(changed)
                    with self.subTest(read=read.__name__, path=path, wrong=type(wrong).__name__):
                        self.assertNotIn(SECRET, text)

    async def test_a_number_never_becomes_text(self):
        wrong = {
            "id": SECRET,
            "total": SECRET,
            "data": SECRET,
            "situacao": {"id": SECRET, "valor": SECRET},
            "loja": SECRET,
        }
        text, [found] = await self.page({**listed(1), **wrong})
        self.assertNotIn(SECRET, text)
        self.assertEqual([found[key] for key in ("id", "total", "data")], [None] * 3)

    async def test_a_total_does_not_count_what_it_could_not_read(self):
        self.fake.results["listStatusModules"] = text_result({"data": [{"id": 98310, "nome": "Vendas"}]})
        done = {"id": 9, "nome": "Atendido"}
        self.fake.results["listStatusModuleTransitions"] = text_result(
            {"data": [{"situacaoOrigem": done, "situacaoDestino": done}]}
        )
        self.fake.result = text_result({"data": [everywhere(listed(1))], "_meta": {"has_more": False}})
        total = await self.http.get("/pedidos/vendas/total", params=PERIOD)
        self.assertEqual((total.json()["valor"], total.json()["completo"]), ("10.50", True), total.text)
        self.assertNotIn(SECRET, total.text)

        self.fake.result = text_result({"data": [{**listed(1), "situacao": JUNK}]})
        partial = await self.http.get("/pedidos/vendas/total", params=PERIOD)
        self.assertIs(partial.json()["completo"], False)
        self.assertNotIn(SECRET, partial.text)

    async def test_absent_null_and_empty_are_not_errors(self):
        for loose in ({"loja": None, "situacao": None}, {"loja": {}, "situacao": {}}, {"numeroLoja": None}):
            _, [found] = await self.page({**listed(1), **loose})
            self.assertEqual({key: found[key] or None for key in loose}, dict.fromkeys(loose))

    @classmethod
    def leaves(cls, value: object, path: tuple = ()) -> list[tuple]:
        """Os caminhos de todos os campos, incluindo os dos objetos."""
        found = [path] if path else []
        for key, one in (
            value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ()
        ):
            found += [] if isinstance(value, list) and not isinstance(one, dict) else cls.leaves(one, (*path, key))
        return [one for one in found if not isinstance(one[-1], int)]

    @staticmethod
    def put(value: object, path: tuple, new: object) -> None:
        for key in path[:-1]:
            value = value[key]
        value[path[-1]] = json.loads(json.dumps(new))


if __name__ == "__main__":
    unittest.main()
