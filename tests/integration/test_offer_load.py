"""Muitos vendedores ao mesmo tempo, com cada sugestão conferida por pedido e por destinatário.

O que se espera de cada venda está escrito em CASES, à mão. Não vem do motor: se viesse, ele se daria razão.

    $env:OFFER_LOAD = "1,5,10,20,50"; $env:OFFER_LOAD_WORKERS = "1"; $env:OFFER_LOAD_REPORT = "carga.json"
    .\\.venv\\Scripts\\python.exe -m unittest discover -s tests/integration -p test_offer_load.py -v
"""

import asyncio
import json
import os
import time
import unittest
from collections import Counter
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from access_support import identity
from offer_support import RETENTOR
from session_support import ANA, A
from store_support import CANCELLED, DONE, OTHER, Seller, StoreTestCase, X, Y, order, replace
from test_links import DEPOSITO, NORTE

from app.access.links import PlaceKind
from app.integrations.storage import DatabaseConnections
from app.offers.metrics import read_report
from app.offers.settings import Mode

# Quantos workers dividem a fila. Cada um atende duas vendas ao mesmo tempo, como em produção.
WORKERS = int(os.environ.get("OFFER_LOAD_WORKERS", "1"))
SIZES = [int(size) for size in os.environ.get("OFFER_LOAD", "1,5").split(",")]
SHORT, UNKNOWN = "52", "62"  # produtos sugeridos sem estoque e com estoque desconhecido
# Como a venda está quando é lida, e o que deve ser sugerido. Quase metade é o caso comum.
CASES = [
    ({"products": (X,)}, Y),
    ({"products": (X, OTHER)}, Y),
    ({"products": (X, Y)}, None),
    ({"products": (X,), "quantity": 3}, Y),
    ({"products": (OTHER,)}, None),  # X foi retirado antes da leitura
    ({"products": (X,)}, Y),
    ({"products": (X,), "status": DONE}, None),
    ({"products": (X,), "seller_moves": True}, Y),  # outro vendedor assumiu
    ({"products": (X,), "status": CANCELLED}, None),
    ({"products": ("51",)}, None),  # pede SHORT
    ({"products": ("61",)}, None),  # pede UNKNOWN
]


@dataclass(frozen=True)
class Expected:
    person: object
    unit: object
    computer: object
    product: str


def problems(expected: dict[str, Expected | None], actual: Iterable[tuple]) -> Counter[str]:
    """Compara venda por venda. Contar só o total esconderia dois avisos trocados."""
    found: Counter[str] = Counter()
    seen: Counter[str] = Counter()
    for number, *got in actual:
        seen[number] += 1
        wanted = expected.get(number)
        if wanted is None:
            found["indevida"] += 1
        elif tuple(got[:3]) != (wanted.person, wanted.unit, wanted.computer):
            found["destinatario_errado"] += 1
        elif got[3] != wanted.product:
            found["produto_errado"] += 1
    found["duplicada"] += sum(count - 1 for count in seen.values())
    found["ausente"] += sum(wanted is not None and number not in seen for number, wanted in expected.items())
    return +found


class LoadTests(StoreTestCase):
    async def prepare(self, count: int) -> list[Seller]:
        for store, deposit, unit in (("101", "10", DEPOSITO), ("102", "20", NORTE)):
            await self.store(store, unit)
            await self.store(deposit, unit, kind=PlaceKind.DEPOSIT)
            for product in (Y, SHORT):
                self.products.put(product, deposit, "0" if product == SHORT else "9")
        await self.rule()
        for x, y in (("51", SHORT), ("61", UNKNOWN)):
            trigger, offer = replace(RETENTOR, id=x), replace(RETENTOR, id=y)
            await self.rule(trigger=trigger, offer=offer, title=f"Regra {x}")
        await self.turn(Mode.LIVE)
        sellers = []
        for number in range(count):
            unit, store = (DEPOSITO, 101) if number % 2 == 0 else (NORTE, 102)
            sellers.append(await self.seat(self.hire(number, unit), unit, 500 + number, store))
        return sellers

    def sell(self, sellers: list[Seller], first: int) -> dict[str, Expected | None]:
        """Uma venda por vendedor. Cada caso cai em pessoas das duas unidades."""
        expected = {}
        for position, seller in enumerate(sellers):
            case, offer = CASES[position % len(CASES)]
            case = dict(case)
            products, moves = case.pop("products"), case.pop("seller_moves", False)
            # Quem assume é da mesma loja: de duas em duas posições, e nunca a própria pessoa se houver outra.
            owner = sellers[(position + 2) % len(sellers)] if moves and len(sellers) > 2 else seller
            owner = owner if owner.store == seller.store else seller
            number = first + position
            self.fake.put(7, order(number, owner.code, seller.store, *products, **case))
            expected[str(number)] = offer and Expected(owner.person, owner.unit, owner.computer, offer)
        return expected

    async def test_every_suggestion_reaches_the_right_person(self):
        sellers = await self.prepare(max(SIZES))
        self.fake.call_delay = 0.15
        # O unittest liga a depuração do asyncio, que sozinha dobraria os tempos. A aplicação não a usa.
        asyncio.get_running_loop().set_debug(False)
        workers = [self.projection, *(self.new_worker() for _ in range(WORKERS - 1))]
        report = []
        for turn, size in enumerate(SIZES, 1):
            with self.subTest(sellers=size):
                expected = self.sell(sellers[:size], turn * 1000)
                began, before = time.monotonic(), len(self.fake.log)
                # Todos ao mesmo tempo, e cada aviso chega duas vezes.
                answers = await asyncio.gather(
                    *(self.tell(int(number), f"ev-{number}") for number in expected for _ in range(2))
                )
                self.assertEqual(set(answers), {204})
                await self.work(*workers)
                self.assertEqual(await self.evaluator.catch_up(), 0)
                took = time.monotonic() - began
                actual = [row for row in self.offered() if row[0] in expected]
                self.assertEqual(problems(expected, actual), Counter())
                found = await read_report(self.database, identity(ANA), timedelta(seconds=time.monotonic() - began))
                self.assertEqual((found.total, found.waiting), (size, 0))
                report.append(
                    {
                        "vendedores": size,
                        "workers": WORKERS,
                        "sugestoes": len(actual),
                        "problemas": 0,
                        "segundos": round(took, 1),
                        "consultas_ao_bling": dict(Counter(tool for _, _, tool in self.fake.log[before:])),
                        "consultas_de_estoque": found.stock_calls,
                        "resultados": found.outcomes,
                        "tempos": {step: asdict(one) for step, one in found.steps.items()},
                        "chamadas_de_ia": 0,
                    }
                )
        if path := os.environ.get("OFFER_LOAD_REPORT"):
            content = json.dumps(report, ensure_ascii=False, indent=1)
            await asyncio.to_thread(Path(path).write_text, content, "utf-8")

        # A prova de que a conferência enxerga: dois destinos trocados de propósito, e um aviso que sumiu.
        everything = self.offered()
        expected = {number: Expected(*got) for number, *got in everything}
        self.assertEqual(problems(expected, everything), Counter())
        if len({row[1] for row in everything}) > 1:
            first = everything[0]
            other = next(row for row in everything if row[1] != first[1])
            swapped = [(first[0], *other[1:4], first[4]), (other[0], *first[1:4], other[4])]
            rest = [row for row in everything if row not in (first, other)]
            self.assertEqual(problems(expected, [*rest, *swapped]), Counter(destinatario_errado=2))
            self.assertEqual(problems(expected, [*everything, first]), Counter(duplicada=1))
            self.assertEqual(problems(expected, everything[1:]), Counter(ausente=1))
            self.assertEqual(problems({**expected, first[0]: None}, everything), Counter(indevida=1))

    async def test_a_link_to_the_wrong_person_is_noticed(self):
        """O erro vem de fora do Teseu, e a conferência por destinatário o acusa. A contagem não acusaria."""
        sellers = await self.prepare(4)
        expected = self.sell(sellers, 1000)
        first, third = sellers[0], sellers[2]  # da mesma loja
        for person, code in ((first.person, -1), (third.person, first.code), (first.person, third.code)):
            self.query("UPDATE bling_person_links SET external_id = %s WHERE user_id = %s", str(code), person)
        for number in expected:
            await self.tell(int(number), f"ev-{number}")
        await self.work()
        actual = self.offered()
        self.assertEqual(len(actual), sum(wanted is not None for wanted in expected.values()))
        self.assertGreater(problems(expected, actual)["destinatario_errado"], 0)


class PauseTests(LoadTests):
    """O que a revisão da entrega 6 corrigiu, visto de ponta a ponta."""

    test_every_suggestion_reaches_the_right_person = None
    test_a_link_to_the_wrong_person_is_noticed = None

    async def test_a_pause_asked_by_the_bling_stops_who_already_had_a_turn(self):
        sellers = await self.prepare(9)
        asyncio.get_running_loop().set_debug(False)
        expected = self.sell(sellers, 1000)
        self.fake.call_delay = 0.3
        self.fake.limit_at = {len(self.fake.log) + 1: 5}
        for number in expected:
            await self.tell(int(number), f"ev-{number}")
        held = []
        hold = DatabaseConnections.hold

        async def noticed(*args) -> None:
            await hold(*args)
            held.append(time.monotonic())

        with patch.object(DatabaseConnections, "hold", noticed):
            await self.work(self.projection, self.new_worker(), self.new_worker())
        self.assertEqual(len(held), 1)
        # Quem já tinha conferido a pausa termina, e a máquina pode estar lenta. Depois de ela ser gravada, ninguém
        # começa pelo tempo pedido.
        begun = [at for at in self.fake.begun if held[0] + 0.8 < at < self.fake.paused_at + 4.9]
        self.assertEqual(begun, [])
        self.assertGreater(max(self.fake.begun), self.fake.paused_at + 4.9)
        self.assertEqual(problems(expected, self.offered()), Counter())

    async def test_an_event_of_the_old_connection_goes_nowhere(self):
        sellers = await self.prepare(2)
        expected = self.sell(sellers, 1000)
        for number in expected:
            await self.tell(int(number), f"ev-{number}")
        self.accounts[A] = 8  # outra conta, com os mesmos códigos para outras vendas
        self.fake.put(8, *(order(int(number), sellers[0].code, 101, X) for number in expected))
        await self.connect(A)
        before = len(self.fake.log)
        await self.work()
        self.assertEqual(self.fake.log[before:], [])
        self.assertEqual({(state, outcome) for _, state, outcome, _ in self.events()}, {("ignored", "old_connection")})
        self.assertEqual(self.offered(), [])
        # Um aviso novo é lido, mas a regra e os vínculos ainda são da conta antiga.
        self.assertEqual(await self.tell(1000, "ev-novo"), 204)
        await self.work()
        self.assertEqual(self.offered(), [])
        self.assertEqual(self.query("SELECT outcome FROM offer_decisions"), [("nenhuma_regra",)])

    async def test_a_revoked_access_stops_everything(self):
        sellers = await self.prepare(5)
        expected = self.sell(sellers, 1000)
        self.fake.refused.add("conta-7")
        for number in expected:
            await self.tell(int(number), f"ev-{number}")
        with self.assertLogs("app.jobs", "WARNING"):
            await self.work()
        status = "SELECT status FROM bling_connections WHERE company_id = %s"
        self.assertEqual(self.value(status, A), "reconnect")
        reads = len(self.fake.log)
        await self.projection.check_due()
        await self.evaluator.catch_up()
        self.assertEqual((len(self.fake.log), self.offered()), (reads, []))


if __name__ == "__main__":
    unittest.main()
