"""A verificação da carga precisa acusar os defeitos que ela existe para encontrar."""

import itertools
import unittest
from unittest.mock import patch

from experiments.pos_monitoring import load_test
from experiments.pos_monitoring.verification import CONTROL, EXPECTED, WITHDRAWN, Reception, SaleRecord, rates, verify

SALES = [
    SaleRecord(1, 101, EXPECTED, included_at=10),
    SaleRecord(2, 102, EXPECTED, included_at=10),
    SaleRecord(3, 103, WITHDRAWN, included_at=10, withdrawn_at=20),
    SaleRecord(4, 104, CONTROL),
]
ORIGINS = {"a": (1, 11.0), "b": (2, 11.0), "c": (3, 15.0), "tarde": (3, 21.0), "d": (4, 11.0), "a2": (1, 12.0)}


def check(*received: tuple[int, str, float]) -> dict:
    sent = {notice for _, notice, _ in received}  # só saiu o que alguém recebeu
    return verify(SALES, [Reception(*item) for item in received], {k: v for k, v in ORIGINS.items() if k in sent})


class VerificationTests(unittest.TestCase):
    def assert_counts(self, result: dict, **expected: object) -> None:
        self.assertEqual({key: result[key] for key in expected}, expected)

    def test_everything_right(self):
        result = check((101, "a", 11), (102, "b", 14))
        self.assert_counts(
            result,
            avisos_esperados=2,
            avisos_esperados_entregues=2,
            avisos_ausentes=0,
            avisos_suprimidos_corretamente=1,
            controles_com_aviso_indevido=0,
            amostras_validas=2,
            amostras_excluidas={},
        )
        latencies = result["amostras"]["inclusao_ate_o_cliente_ms"]
        self.assertEqual(latencies, [1000, 4000])
        self.assertEqual(list(rates(result, latencies).values()), [100.0, 0.0, 50.0])

    def test_swapped_notices_are_not_a_success(self):
        result = check((102, "a", 11), (101, "b", 11))
        # O critério anterior, um aviso por vendedor, aprovaria exatamente este resultado.
        self.assert_counts(
            result,
            avisos_recebidos=2,
            avisos_com_vinculo_correto=0,
            avisos_ao_vendedor_incorreto=2,
            avisos_ausentes=2,
            amostras_validas=0,
            amostras_excluidas={"vendedor_incorreto": 2},
        )
        self.assertEqual(list(rates(result, []).values()), [0.0, 100.0, 0.0])

    def test_each_other_defect_has_its_own_count(self):
        for received, counts in (
            ([(101, "a", 11), (101, "a", 12)], {"avisos_duplicados": 1, "avisos_ausentes": 1}),
            ([(101, "a", 11), (101, "a2", 12)], {"avisos_duplicados": 1}),
            ([(103, "tarde", 21)], {"avisos_obsoletos": 1, "avisos_suprimidos_corretamente": 0}),
            ([(103, "c", 15)], {"avisos_obsoletos": 0, "avisos_entregues_antes_da_desistencia": 1}),
            ([(104, "d", 11)], {"controles_com_aviso_indevido": 1, "avisos_com_vinculo_correto": 0}),
            ([(104, "a", 11)], {"controles_com_aviso_indevido": 1, "avisos_ao_vendedor_incorreto": 1}),
            ([(101, "?", 11)], {"avisos_de_origem_desconhecida": 1, "avisos_ausentes": 2}),
            ([], {"avisos_recebidos": 0, "avisos_ausentes": 2}),
        ):
            with self.subTest(received=received):
                self.assert_counts(check(*received), **counts)

    def test_example_of_the_independent_review(self):
        sale, reception = SaleRecord(1, 11, WITHDRAWN, 1.0, 2.0), Reception(22, "n", 3.0)
        self.assert_counts(
            verify([sale], [reception], {"n": (1, 2.5)}),
            avisos_ao_vendedor_incorreto=1,
            desistencias=1,
            avisos_suprimidos_corretamente=0,
        )

    def test_a_withdrawn_sale_that_reached_anyone_is_not_a_correct_suppression(self):
        for received in (
            [(102, "tarde", 21)],  # obsoleto e ainda por cima para outro vendedor
            [(102, "c", 15)],
            [(104, "c", 15)],  # um controle
            [(103, "?", 21)],  # origem desconhecida: não dá para afirmar que foi suprimido
        ):
            with self.subTest(received=received):
                self.assert_counts(check(*received), avisos_suprimidos_corretamente=0, desistencias_com_aviso=1)

    def test_notice_sent_and_never_received_is_not_a_correct_suppression(self):
        result = verify(SALES, [], {"c": (3, 15.0)})
        self.assert_counts(result, avisos_suprimidos_corretamente=0, desistencias_com_aviso=1, avisos_recebidos=0)
        waiting = verify(SALES, [], {"c": (3, None)})  # criado e retirado antes de sair
        self.assert_counts(waiting, avisos_suprimidos_corretamente=1, desistencias_com_aviso=0)

    def test_a_control_is_counted_once(self):
        result = check((104, "a", 11), (104, "b", 12))
        self.assert_counts(result, controles=1, controles_com_aviso_indevido=1, avisos_ao_vendedor_incorreto=2)

    def test_counts_close_for_every_combination(self):
        possible = [(seller, notice, 30.0) for seller in (101, 102, 103, 104) for notice in (*ORIGINS, "?")]
        for received in itertools.chain.from_iterable(
            itertools.combinations_with_replacement(possible, size) for size in (0, 1, 2)
        ):
            result = check(*received)
            total = result["avisos_recebidos"]
            undue = rates(result, [])["indevidos_percentual"] or 0
            with self.subTest(received=received):
                self.assertEqual(total, len(received))
                self.assertEqual(total, result["amostras_validas"] + sum(result["amostras_excluidas"].values()))
                self.assertEqual(
                    result["avisos_esperados"], result["avisos_esperados_entregues"] + result["avisos_ausentes"]
                )
                self.assertEqual(
                    result["desistencias"],
                    result["avisos_suprimidos_corretamente"] + result["desistencias_com_aviso"],
                )
                self.assertLessEqual(result["controles_com_aviso_indevido"], result["controles"])
                # Cada recebimento é certo ou indevido, nunca os dois nem nenhum.
                self.assertAlmostEqual(undue, 100 * (1 - result["avisos_com_vinculo_correto"] / total) if total else 0)


class LoadTests(unittest.IsolatedAsyncioTestCase):
    """O programa de carga inteiro, com processos e HTTP reais, em uma venda rápida."""

    async def run_level(self, count: int, **options: object) -> dict:
        with patch.object(load_test, "STEP_SECONDS", 0.4):
            return load_test._merge([await load_test.run_level(count, **options)])

    async def test_all_links_are_checked(self):
        result = await self.run_level(5)
        self.assertEqual((result["avisos_esperados"], result["avisos_esperados_entregues"]), (3, 3))
        self.assertEqual((result["desistencias"], result["controles"]), (1, 1))
        self.assertEqual(result["taxas"]["indevidos_percentual"], 0)

    async def test_browsers_swapped_on_purpose_are_detected(self):
        result = await self.run_level(2, swap=True)
        self.assertEqual((result["avisos_recebidos"], result["avisos_ao_vendedor_incorreto"]), (2, 2))
        self.assertEqual(result["taxas"]["entrega_correta_percentual"], 0)


if __name__ == "__main__":
    unittest.main()
