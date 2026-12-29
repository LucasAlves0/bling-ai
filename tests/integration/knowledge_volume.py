"""Quanto a base técnica pesa: tempo, memória e disco, com uma publicação fictícia do tamanho que se quiser.

    .\\.venv\\Scripts\\python.exe tests\\integration\\knowledge_volume.py [--parts 10000]

Cada peça traz 0,8 modelo, 0,4 versão, 3 compatibilidades e 0,25 equivalência. Usa um banco próprio, apagado no fim, e
nenhum dado real. Os números valem para este computador; em outro, meça de novo.
"""

import argparse
import asyncio
import json
import statistics
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path[:0] = [str(Path(__file__).parent), str(Path(__file__).parents[1]), str(Path(__file__).parents[2])]

from access_support import ANA, AccessTestCase, identity  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402
from knowledge_shelf import published  # noqa: E402

from app.access.context import company_transaction  # noqa: E402
from app.config import KnowledgeSettings, WorkerDatabase  # noqa: E402
from app.knowledge import contract, intake  # noqa: E402
from app.knowledge.answers import About, Asked, State, answer  # noqa: E402
from app.knowledge.contract import Channel, canonical  # noqa: E402
from app.knowledge.lookup import PART_CODES, Published  # noqa: E402
from app.knowledge.published import current  # noqa: E402

SPACE = uuid.UUID("6f1c7b0e-8f5e-5b0a-9d0a-1f2e3d4c5b6a")
BRANDS = 300
KINDS = ("Eletrobomba", "Placa", "Filtro", "Correia", "Rolamento", "Mangueira", "Termostato", "Compressor")


def key(kind: str, number: int) -> str:
    return str(uuid.uuid5(SPACE, f"{kind}-{number}"))


def brand(number: int) -> str:
    return f"syn-marca-{number % BRANDS}"


def content(parts: int) -> dict:
    """Os registros da publicação fictícia do contrato, repetidos com outros códigos e ligações coerentes."""
    data = published("first")
    model, variant = data["appliance_models"][0], data["technical_variants"][0]
    catalog = data["catalog"]
    part, fits, same = catalog["parts"][0], catalog["compatibilities"][0], catalog["equivalences"][0]
    error = catalog["error_codes"][0]
    models, variants = parts * 8 // 10, parts * 4 // 10
    data["appliance_models"] = [
        model | {"model_id": key("model", n), "commercial_code": f"LAV-{n:05}", "brand_slug": brand(n)}
        for n in range(models)
    ]
    data["technical_variants"] = [
        variant
        | {"variant_id": key("variant", n), "model_id": key("model", n), "technical_identifier": f"{900000000 + n}"}
        for n in range(variants)
    ]

    def one_part(n: int) -> dict:
        code = f"{n:010}"
        named = [one | {"raw_value": code, "normalized_value": code, "issuer_brand_slug": brand(n)}
                 for one in part["identifiers"][:1]]  # fmt: skip
        sku = part["identifiers"][1] | {"raw_value": f"SKU-{n:06}", "normalized_value": f"SKU{n:06}"}
        return part | {
            "part_id": key("part", n), "primary_code": code, "brand_slug": brand(n), "voltage": "not_applicable",
            "canonical_name_pt": f"{KINDS[n % len(KINDS)]} ficticia {n}", "identifiers": [*named, sku],
        }  # fmt: skip

    catalog["parts"] = [one_part(n) for n in range(parts)]
    catalog["compatibilities"] = [
        fits
        | {
            "compatibility_id": key("fits", n), "part_id": key("part", n // 3), "part_voltage": "not_applicable",
            "part_primary_code": f"{n // 3:010}", "model_commercial_code": f"LAV-{(n // 3 * 7 + n % 3) % variants:05}",
            "brand_slug": brand((n // 3 * 7 + n % 3) % variants),
            "technical_identifier": f"{900000000 + (n // 3 * 7 + n % 3) % variants}",
        }
        for n in range(parts * 3)
    ]  # fmt: skip
    catalog["equivalences"] = [
        same | {"equivalence_id": key("same", n), "source_part_id": key("part", 2 * n),
                "target_part_id": key("part", 2 * n + 1)}
        for n in range(parts // 4)
    ]  # fmt: skip
    catalog["error_codes"] = [
        error | {"error_code_id": key("error", n), "code": f"E{n}", "display_pattern": f"E{n}", "brand_slug": brand(n)}
        for n in range(500)
    ]
    return data


def make(folder: Path, parts: int) -> None:
    """Em outro processo: a memória de quem inventa os dados não pode entrar na conta de quem os lê."""
    data = content(parts)
    catalog = data["catalog"]
    now, made = datetime.now(UTC), str(uuid.uuid4())
    moments = {
        "published_at_utc": now.isoformat().replace("+00:00", "Z"),
        "valid_until_utc": (now + timedelta(days=30)).isoformat().replace("+00:00", "Z"),
    }
    data |= {"snapshot_id": made, **moments}
    artifact, secret = canonical(data), Ed25519PrivateKey.generate()
    public = secret.public_key().public_bytes_raw()
    names = {name for name in contract.Manifest.model_fields if name in data}
    header = {name: data[name] for name in names} | {
        "artifact_sha256": contract.hashlib.sha256(artifact).hexdigest(), "artifact_bytes": len(artifact),
        "record_counts": {
            "appliance_models": len(data["appliance_models"]), "technical_variants": len(data["technical_variants"]),
            **{one: len(catalog[one]) for one in ("parts", "compatibilities", "equivalences", "error_codes")},
        },
        "signature_algorithm": "Ed25519", "key_id": contract.key_id(public),
    }  # fmt: skip
    header["signature"] = contract.base64.b64encode(secret.sign(canonical(header))).decode()
    place = folder / "snapshots" / made
    place.mkdir(parents=True)
    (place / "snapshot.json").write_bytes(artifact)
    (place / "manifest.json").write_bytes(canonical(header))
    (folder / "CURRENT").write_text(made, "ascii")
    (folder / "key.txt").write_text(contract.base64.b64encode(public).decode(), "ascii")


def peak() -> float:
    """O máximo de memória física deste processo até agora, em MB."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD), *(
                (name, ctypes.c_size_t)
                for name in ("peak", "now", "peak_paged", "paged", "peak_other", "other", "pagefile", "peak_pagefile")
            )]  # fmt: skip

        found = Counters()
        found.cb = ctypes.sizeof(found)
        process = ctypes.windll.kernel32.GetCurrentProcess
        process.restype = wintypes.HANDLE
        ctypes.windll.psapi.GetProcessMemoryInfo(wintypes.HANDLE(process()), ctypes.byref(found), found.cb)
        return found.peak / 2**20
    import resource

    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


def spread(taken: list[float]) -> dict[str, float]:
    ordered = sorted(taken)
    return {"mediana_ms": round(statistics.median(ordered), 1), "p95_ms": round(ordered[int(len(ordered) * 0.95)], 1)}


class Volume(AccessTestCase):
    parts = 10_000
    rounds = 60

    def setUp(self) -> None:
        super().setUp()
        made = tempfile.TemporaryDirectory()
        self.addCleanup(made.cleanup)
        self.root, started = Path(made.name), time.perf_counter()
        subprocess.run([sys.executable, __file__, "--make", made.name, "--parts", str(self.parts)], check=True)  # noqa: S603
        self.shown = {"peças": self.parts, "gerar_s": round(time.perf_counter() - started, 1)}
        size = sum(one.stat().st_size for one in self.root.rglob("snapshot.json"))
        self.shown["arquivo_mb"] = round(size / 2**20, 1)
        keys = (self.root / "key.txt").read_text("ascii")
        self.knowledge = KnowledgeSettings(_env_file=None, enabled=True, folder=self.root, keys=keys, synthetic=True)

    async def test_volume(self) -> None:
        asyncio.get_running_loop().set_debug(False)  # o unittest o liga, e ele entraria na conta
        shown, worker = self.shown, self.open(WorkerDatabase)
        shown["memoria_antes_mb"] = round(peak())
        started = time.perf_counter()
        result, reason = await intake.refresh(worker, self.knowledge, Channel.VERIFIED)
        shown |= {"receber_s": round(time.perf_counter() - started, 1), "memoria_pico_mb": round(peak())}
        self.assertEqual((result, reason), (intake.Result.RECEIVED, None))
        started = time.perf_counter()
        await intake.refresh(worker, self.knowledge, Channel.VERIFIED)
        shown["sem_novidade_ms"] = round((time.perf_counter() - started) * 1000, 1)
        self.query("ANALYZE")
        tables = ("knowledge_entries", "knowledge_codes")
        shown["banco_mb"] = {
            one: round(self.value("SELECT pg_total_relation_size(%s::regclass)", one) / 2**20) for one in tables
        }
        shown["consultas"] = await self.questions()
        print(json.dumps(shown, ensure_ascii=False, indent=1))

    async def questions(self) -> dict[str, dict]:
        """Cada pergunta em uma transação, como em uma página, e sempre com outras peças."""
        database = self.open()
        taken: dict[str, list[float]] = {}
        step = max(1, self.parts // self.rounds)
        for part in range(0, step * self.rounds, step):
            variant = part * 7 % (self.parts * 4 // 10)
            code, model = f"{part:010}", f"LAV-{variant:05}"
            fits = Asked(
                About.FITS, code, None, model, brand(variant), brand(part), f"{900000000 + variant}", "02", "127V"
            )
            for name, ask in (
                ("código exato", lambda shelf, code=code: shelf.by_code(code, PART_CODES)),
                ("código parecido", lambda shelf, code=code: shelf.near(code[1:], PART_CODES)),
                ("palavras", lambda shelf, part=part: shelf.by_words(f"filtro {part}", ("part",), 20)),
                ("palavra comum", lambda shelf: shelf.by_words("filtro", ("part",), 20)),
                ("serve ou não", lambda shelf, fits=fits: answer(shelf, fits)),
                ("substitutas", lambda shelf, code=code: answer(shelf, Asked(About.SAME, code))),
            ):
                started = time.perf_counter()
                async with company_transaction(database, identity(ANA)) as operation:
                    publication = await current(operation.session, Channel.VERIFIED)
                    found = await ask(Published(operation.session, publication))
                taken.setdefault(name, []).append((time.perf_counter() - started) * 1000)
                if name == "serve ou não":
                    self.assertIs(found.state, State.CONFIRMED, found.text)
        return {name: spread(times) for name, times in taken.items()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parts", type=int, default=Volume.parts)
    parser.add_argument("--make", type=Path, help=argparse.SUPPRESS)
    options = parser.parse_args()
    if options.make:
        make(options.make, options.parts)
    else:
        Volume.parts = options.parts
        sys.exit(not unittest.TextTestRunner(verbosity=0).run(Volume("test_volume")).wasSuccessful())
