"""O que faz cada parte ser dada como parada, com problemas, sem movimento ou desligada. E o supervisor. Sem banco."""

import itertools
import subprocess
import sys
import time
import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from app.insights.health import (
    State,
    judge_bling,
    judge_calls,
    judge_events,
    judge_files,
    judge_offers,
    judge_worker,
)
from app.integrations.contracts import AccessState, Health
from app.jobs.supervisor import MAX_QUICK_FALLS, STUCK, GaveUp, Process, supervise
from app.offers.metrics import Report, faults_of, spread
from app.offers.settings import Mode
from app.pos.operations import FeedState

NOW = datetime(2026, 12, 25, 12, tzinfo=UTC)
FULL = {"total": 100, "failed": 0, "failures": {}, "measured": 100, "p50": 1.5, "p95": 4.0}
NONE = {"total": 0, "failed": 0, "failures": {}, "measured": 0, "p50": None, "p95": None}


def ago(**interval) -> datetime:
    return NOW - timedelta(**interval)


class JudgeTests(unittest.TestCase):
    def test_the_worker(self):
        for seen, state in ((None, State.DOWN), (ago(minutes=5), State.DOWN), (ago(seconds=20), State.WORKING)):
            self.assertIs(judge_worker(NOW, seen, {"late": False, "moving": False}).state, state)

    def test_a_heartbeat_is_not_progress(self):
        for moving, state in ((True, State.DEGRADED), (False, State.DOWN)):
            part = judge_worker(NOW, ago(seconds=5), {"late": True, "moving": moving})
            self.assertIs(part.state, state)
            self.assertNotEqual(part.reason, "Em execução.")

    def test_the_connection(self):
        fine = Health(answered_at=ago(minutes=1))
        for access, health, state in (
            (AccessState.VALID, fine, State.WORKING),
            (AccessState.EXPIRED, fine, State.WORKING),  # renovada sozinha na próxima consulta
            (AccessState.VALID, Health(), State.QUIET),
            (AccessState.NONE, Health(), State.DOWN),
            (AccessState.RECONNECT, fine, State.DOWN),
            (AccessState.VALID, Health(answered_at=ago(hours=1), failure="x", failed_at=NOW), State.DEGRADED),
            (AccessState.VALID, Health(answered_at=NOW, failure="x", failed_at=ago(hours=1)), State.WORKING),
            (AccessState.VALID, Health(answered_at=ago(hours=1), limited_at=NOW), State.DEGRADED),
            (AccessState.VALID, Health(answered_at=NOW, broken=frozenset({"x"})), State.DEGRADED),
        ):
            with self.subTest(access=access, health=health):
                self.assertIs(judge_bling(access, health).state, state)

    def events(self, feed=FeedState.ON, worker=State.WORKING, **changes):
        found = FULL | {"insisting": 0, "waiting": 0, "waiting_since": None} | changes
        return judge_events(NOW, SimpleNamespace(avisos=feed, ultimo_aviso_em=NOW), found, worker)

    def test_no_traffic_is_not_a_stopped_queue(self):
        old = {"waiting": 9, "waiting_since": ago(minutes=5).isoformat()}
        self.assertIs(self.events().state, State.WORKING)
        self.assertIs(self.events(**NONE).state, State.QUIET)
        self.assertIs(self.events(FeedState.OFF, **old).state, State.OFF)
        self.assertIs(self.events(FeedState.CONFIRM).state, State.DOWN)
        self.assertIs(self.events(**old).state, State.DEGRADED)
        self.assertIs(self.events(worker=State.DOWN, **old).state, State.DOWN)
        self.assertIs(self.events(waiting=9, waiting_since=ago(seconds=5).isoformat()).state, State.WORKING)
        self.assertIs(self.events(insisting=3).state, State.DEGRADED)

    def test_one_failure_in_a_busy_day_is_not_a_problem(self):
        for failed, total, state in ((1, 5, State.WORKING), (3, 100, State.WORKING), (10, 100, State.DEGRADED)):
            self.assertIs(self.events(failed=failed, total=total).state, state)

    def test_few_measures_have_no_tail(self):
        self.assertEqual((self.events().p50, self.events().p95), (1.5, 4.0))
        self.assertIsNone(self.events(measured=19).p95)

    def report(self, waiting=0, faults=None, **outcomes) -> Report:
        total, faults = waiting + sum(outcomes.values()), faults or {}
        steps = {"aviso_ate_decisao": spread([1.0] * total)}
        return Report(total, False, waiting, outcomes, {}, 0, steps, faults=faults, faulty=sum(faults.values()))

    def test_where_a_fault_of_the_service_is_written(self):
        """O estoque desconhecido só aparece nas recusas de uma decisão "nenhuma regra" (#191)."""
        for outcome, refusals, expected in (
            ("nenhuma_regra", {"estoque_desconhecido": 3, "sem_o_produto_x": 2}, {"estoque_desconhecido"}),
            ("nenhuma_regra", {"estoque_insuficiente": 1}, set()),
            ("nenhuma_regra", None, set()),
            ("sugerida", {"estoque_desconhecido": 1}, set()),  # outra regra serviu
            ("sem_consulta_de_estoque", {}, {"sem_consulta_de_estoque"}),
            ("old_connection", {}, {"conexao_antiga"}),
            ("no_connection", {}, {"no_connection"}),
            ("estoque_antigo", {}, {"estoque_antigo"}),
            (None, None, set()),
        ):
            with self.subTest(outcome=outcome, refusals=refusals):
                self.assertEqual(faults_of(outcome, refusals), expected)

    def test_the_suggestions(self):
        busy = self.report(nenhuma_regra=60, faults={"estoque_desconhecido": 10})
        for mode, report, worker, state in (
            (Mode.OFF, busy, State.DOWN, State.OFF),
            (Mode.SHADOW, self.report(), State.WORKING, State.QUIET),
            (Mode.SHADOW, self.report(nenhuma_regra=5), State.WORKING, State.WORKING),
            (Mode.LIVE, busy, State.WORKING, State.DEGRADED),
            (Mode.LIVE, self.report(waiting=2), State.DOWN, State.DOWN),
        ):
            self.assertIs(judge_offers(NOW, mode, report, worker).state, state)
        self.assertEqual(judge_offers(NOW, Mode.LIVE, busy, State.WORKING).failures, {"estoque_desconhecido": 10})

    def test_a_queue_that_does_not_move_is_never_healthy(self):
        """AUD-02-04: 99 esperando e nenhuma terminada aparecia como "sendo avaliadas"."""
        old, quiet = ago(minutes=30), self.report()
        waiting = replace(self.report(waiting=99), waiting_since=old)
        for report, state in (
            (waiting, State.DOWN),
            (replace(waiting, finished_at=ago(hours=1)), State.DOWN),
            (replace(waiting, finished_at=ago(minutes=1)), State.DEGRADED),  # anda, com atraso
            (replace(waiting, waiting_since=ago(seconds=30)), State.WORKING),
            (replace(quiet, waiting=1, waiting_since=ago(days=3)), State.DOWN),  # de antes do período
        ):
            with self.subTest(report=report):
                part = judge_offers(NOW, Mode.SHADOW, report, State.WORKING)
                self.assertIs(part.state, state)
                self.assertEqual((part.waiting, part.waiting_since), (report.waiting, report.waiting_since))

    def test_the_assistant_and_the_files(self):
        full, none = FULL | {"simulated": True}, NONE | {"simulated": False}
        for on, installed, resting, found, state in (
            (True, True, (), full, State.WORKING),
            (True, True, (), none, State.QUIET),
            (True, False, (), full, State.OFF),
            (False, True, (), full, State.OFF),
            (True, True, ("um",), full, State.DEGRADED),
            (True, True, (), full | {"failed": 20}, State.DEGRADED),
        ):
            self.assertIs(judge_calls(on, installed, frozenset(resting), found).state, state)
        self.assertIn("simuladas", judge_calls(True, True, frozenset(), full).reason)
        late = {"total": 1, "failed": 0, "waiting": 1, "waiting_since": ago(minutes=9).isoformat()}
        for enabled, found, worker, state in (
            (False, late, State.DOWN, State.OFF),
            (True, late, State.WORKING, State.DEGRADED),
            (True, late, State.DOWN, State.DOWN),
            (True, late | {"waiting": 0, "waiting_since": None}, State.WORKING, State.WORKING),
            (True, {"total": 0, "failed": 0, "waiting": 0, "waiting_since": None}, State.WORKING, State.QUIET),
            (True, {"total": 9, "failed": 3, "waiting": 0, "waiting_since": None}, State.WORKING, State.DEGRADED),
            (True, {"total": 9, "failed": 1, "waiting": 0, "waiting_since": None}, State.WORKING, State.WORKING),
        ):
            self.assertIs(judge_files(NOW, enabled, found, worker).state, state)


class SupervisorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now, self.asked, self.waits = 0.0, False, []
        self.finishing, self.killed = 5.0, 0  # quanto demora para terminar o que faz
        self.mute_after = float("inf")  # quando o laço de eventos dele trava

    def child(self, lasts: float, code: int):
        began, ends = self.now, self.now + lasts

        class Child:
            def poll(_self):
                return code if self.now >= ends else None

            def ask(_self):
                nonlocal ends, code
                ends, code = min(ends, self.now + self.finishing), 0

            def kill(_self):
                self.killed += 1

            def pulses(_self):
                return int(min(self.now - began, self.mute_after) // 5) + 1

        return Child()

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        self.waits.append(seconds)

    def run_with(self, *lives) -> int:
        lives = iter(lives)
        return supervise(lambda: self.child(*next(lives)), lambda: self.asked, 30, lambda: self.now, self.sleep)

    def test_a_fallen_worker_starts_again_until_someone_stops_it(self):
        self.assertEqual(self.run_with((100, 1), (100, -9), (100, 0)), 2)

    def test_one_that_never_stands_is_not_repeated_for_ever(self):
        born = itertools.count()

        def start():
            next(born)
            return self.child(1, 1)

        with self.assertRaises(GaveUp):
            supervise(start, lambda: False, 30, lambda: self.now, self.sleep)
        self.assertEqual(next(born), MAX_QUICK_FALLS + 1)
        self.assertGreater(self.now, 1 + 2 + 4 + 8 + 16)  # e cada espera foi maior do que a anterior

    def test_quick_falls_far_apart_do_not_add_up(self):
        lives = [life for _ in range(4) for life in ((1, 1), (1, 1), (100, 1))]
        self.assertEqual(self.run_with(*lives, (1, 0)), 12)

    def test_a_blocked_loop_is_replaced_and_a_long_task_is_not(self):
        self.assertEqual((self.run_with((40_000, 0)), self.killed), (0, 0))  # dá sinal: pode demorar o quanto for
        self.mute_after = 500
        lives = iter([40_000, 60])
        ended = supervise(lambda: self.child(next(lives), 0), lambda: False, 30, lambda: self.now, self.sleep)
        self.assertEqual((ended, self.killed), (1, 1))

    def test_one_that_always_gets_stuck_is_not_a_storm(self):
        """Cada vida dura mais do que um minuto: sem um limite próprio, recomeçaria para sempre."""
        for life in ((40_000, 0), (200, STUCK)):
            with self.subTest(life=life):
                self.mute_after, began = 30 if life[1] == 0 else float("inf"), itertools.count()
                with self.assertRaises(GaveUp):
                    supervise(
                        lambda life=life, began=began: (next(began), self.child(*life))[1],
                        lambda: False, 30, lambda: self.now, self.sleep,
                    )  # fmt: skip
                self.assertEqual(next(began), MAX_QUICK_FALLS + 1)

    def test_a_computer_that_slept_did_not_silence_the_worker(self):
        self.mute_after, naps = 1000, iter([3600, 7200])

        def sleep(seconds):
            self.sleep(seconds if self.now < 100 else next(naps, seconds))
            self.asked = self.now > 10_900

        supervise(lambda: self.child(1e9, 0), lambda: self.asked, 30, lambda: self.now, sleep)
        self.assertEqual(self.killed, 0)

    def test_stopping_during_the_wait_starts_nothing(self):
        def sleep(seconds):
            self.sleep(seconds)
            self.asked = self.now > 1.2

        self.assertEqual(supervise(lambda: self.child(1, 1), lambda: self.asked, 30, lambda: self.now, sleep), 1)

    def test_stopping_waits_for_the_worker_to_finish(self):
        self.asked = True
        self.assertEqual((self.run_with((1000, 1)), self.killed), (0, 0))
        self.assertGreaterEqual(self.now, self.finishing)

    def test_one_that_does_not_finish_is_ended_and_not_replaced(self):
        self.asked, self.finishing = True, 1000
        self.assertEqual((self.run_with((1000, 1)), self.killed), (0, 1))
        self.assertLess(self.now, 32)


# Um worker preso: não ouve o pedido, a entrada fechada nem os sinais.
DEAF = """
import signal, sys, time
for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
    hasattr(signal, name) and signal.signal(getattr(signal, name), signal.SIG_IGN)
time.sleep(300)
"""
# Um worker cujo trabalho não para, mas que ainda percebe a falta do supervisor.
BUSY = """
import sys, time
from app.jobs.supervisor import when_released
when_released(lambda: print("avisado", flush=True), 0.5)
print("pronto", flush=True)
time.sleep(300)
"""


# Um worker que dá sinal três vezes e trava o laço de eventos, ou que segue com uma tarefa longa.
PULSING = """
import asyncio, sys, time
from app.jobs.supervisor import pulse_line
async def main():
    beat = pulse_line()
    print("isto vai para a saída de erros")
    for number in range(40):
        beat()
        await asyncio.sleep(0.1)
        if sys.argv[1] == "travado" and number == 3:
            time.sleep(300)
asyncio.run(main())
"""


class RealProcessTests(unittest.TestCase):
    """Processos de verdade, no sistema em que o teste roda."""

    def test_a_deaf_worker_does_not_hold_the_supervisor_nor_stay_behind(self):
        made = []

        def start() -> Process:
            made.append(Process([sys.executable, "-c", DEAF]))
            return made[-1]

        began = time.monotonic()
        self.assertEqual(supervise(start, lambda: True, patience=1), 0)
        self.assertLess(time.monotonic() - began, 30)
        self.assertEqual(len(made), 1)
        self.assertIsNotNone(made[0].poll())

    def test_a_blocked_event_loop_is_noticed_and_a_busy_one_is_left_alone(self):
        made = []

        def start() -> Process:
            made.append(Process([sys.executable, "-c", PULSING, "travado" if not made else "ocupado"]))
            return made[-1]

        began = time.monotonic()
        self.assertEqual(supervise(start, lambda: False, 1, silence=2.5), 1)
        self.assertLess(time.monotonic() - began, 60)
        self.assertEqual([one.poll() for one in made][1], 0)
        self.assertEqual(len(made), 2)

    def test_a_worker_left_alone_leaves_even_when_it_cannot_stop(self):
        with subprocess.Popen(  # noqa: S603
            [sys.executable, "-c", BUSY], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        ) as worker:
            self.assertEqual(worker.stdout.readline().strip(), b"pronto")
            self.assertIsNone(worker.poll())
            worker.stdin.close()  # o que o sistema faz quando o supervisor morre
            self.assertEqual(worker.wait(30), STUCK)
            self.assertEqual(worker.stdout.read().strip(), b"avisado")


if __name__ == "__main__":
    unittest.main()
