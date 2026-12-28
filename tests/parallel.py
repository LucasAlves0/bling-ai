"""Os testes com banco, divididos entre processos: python -m tests.parallel [--jobs 4] [--coverage] [--only padrão]

Cada processo recebe vários módulos e os executa juntos, como na execução em um processo só: um módulo que atrapalhe
outro continua aparecendo. A divisão depende só da quantidade de testes, então uma falha se repete com o comando que é
mostrado. As migrações são aplicadas uma vez, em um banco que serve de modelo a todos.
"""

import argparse
import os
import re
import subprocess
import sys
import time
import unittest
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).parents[1]
FOLDER = ROOT / "tests" / "integration"
GROUPS_PER_JOB = 3  # mais grupos do que processos: quem termina antes pega outro
PATHS = [str(FOLDER), str(ROOT / "tests"), str(ROOT)]
sys.path[:0] = PATHS


def count(only: str) -> Counter[str]:
    """Quantos testes há em cada módulo. Um módulo que não pode ser importado interrompe tudo."""
    found: Counter[str] = Counter()

    def visit(suite: unittest.TestSuite) -> None:
        for item in suite:
            if isinstance(item, unittest.TestSuite):
                visit(item)
            elif type(item).__name__ == "_FailedTest":
                raise SystemExit(f"Não foi possível carregar: {item.id()}")
            elif re.search(only, type(item).__module__):
                found[type(item).__module__] += 1

    visit(unittest.TestLoader().discover(str(FOLDER)))
    return found


def divide(tests: Counter[str], groups: int) -> list[list[str]]:
    """Os maiores primeiro, cada um no grupo com menos testes até ali."""
    made: list[tuple[int, list[str]]] = [(0, []) for _ in range(min(groups, len(tests)))]
    for name, size in sorted(tests.items(), key=lambda item: (-item[1], item[0])):
        place = min(range(len(made)), key=lambda index: made[index][0])
        made[place] = (made[place][0] + size, [*made[place][1], name])
    return [names for _, names in sorted(made, key=lambda group: -group[0])]


def judge(expected: int, results: list[tuple[int, str]]) -> str | None:
    """Por que a execução não vale, ou nada. Um processo que caiu no meio não passa por ter mostrado poucos testes."""
    ran = sum(int(shown[-1]) for _, output in results if (shown := re.findall(r"^Ran (\d+) tests? in", output, re.M)))
    if failed := sum(code != 0 for code, _ in results):
        return f"{failed} de {len(results)} grupos falharam."
    return None if ran == expected else f"Foram executados {ran} testes, e existem {expected}."


def run(modules: list[str], template: str, coverage: bool) -> tuple[int, str]:
    measure = ["-m", "coverage", "run", "--parallel-mode"] if coverage else []
    command = [sys.executable, *measure, "-m", "unittest", "--durations", "3", *modules]
    environment = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(PATHS),
        "PYTHONUTF8": "1",
        "TEST_TEMPLATE": template,
    }
    began = time.monotonic()
    done = subprocess.run(  # noqa: S603
        command,
        cwd=ROOT,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    state = "falhou" if done.returncode else "passou"
    print(f"{state} em {time.monotonic() - began:.0f} s: python -m unittest {' '.join(modules)}", flush=True)
    return done.returncode, done.stdout


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--jobs", type=int, default=min(4, os.cpu_count() or 1), choices=range(1, 9))
    parser.add_argument("--coverage", action="store_true", help="soma a medida à que já existir")
    parser.add_argument("--only", default="", help="só os módulos cujo nome combina com este padrão")
    options = parser.parse_args()
    tests = count(options.only)
    if not tests:
        raise SystemExit("Nenhum teste combina com o padrão.")

    import support

    began = time.monotonic()
    template = support.template()  # apagado quando este processo termina
    print(f"{tests.total()} testes, {options.jobs} processos. Modelo pronto em {time.monotonic() - began:.0f} s.")
    with ThreadPoolExecutor(options.jobs) as pool:
        groups = divide(tests, options.jobs * GROUPS_PER_JOB)
        results = list(pool.map(lambda group: run(group, template, options.coverage), groups))
    for code, output in results:
        if code:
            print("=" * 100, output, sep="\n")
    if options.coverage:
        subprocess.run([sys.executable, "-m", "coverage", "combine", "--append"], cwd=ROOT, check=True)  # noqa: S603
    print(f"{tests.total()} testes em {time.monotonic() - began:.0f} s.")
    if problem := judge(tests.total(), results):
        raise SystemExit(problem)


if __name__ == "__main__":
    main()
