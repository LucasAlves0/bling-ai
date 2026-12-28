"""A evidência publicada da avaliação é a original, e os números saem dela? Nenhum modelo é chamado.

`evidence/original` guarda os bytes da época. `evidence/index.json` diz de onde cada um veio, o que foi escrito depois
e o que não existe mais.
"""

import json
from pathlib import Path

from tools.teseu.bench import freeze, measure

FOLDER = Path(__file__).parent / "evidence"
RESULTS = Path(__file__).parent / "results.json"


def verify(folder: Path = FOLDER, results: Path = RESULTS) -> list[str]:
    index = json.loads((folder / "index.json").read_text(encoding="utf-8"))
    published = json.loads(results.read_text(encoding="utf-8"))
    original = folder / "original"
    kept = freeze.tree(original)
    expected = {f"{run['run']}/{freeze.RESULT}": run["result_sha256"] for run in index["runs"]}
    problems = freeze.compare({**expected, "labels.json": index["labels_sha256"]}, kept)
    if problems:
        return problems  # sem os originais, o resto não prova nada

    runs = {run["run"]: run for run in index["runs"]}
    labels = json.loads((original / "labels.json").read_text(encoding="utf-8"))
    # Os cartões cegos são refeitos com a mesma semente: o número de cada um não foi escolhido depois.
    _, origin = measure.blind({name: original / name for name in index["blind_order"]}, published["seed"])
    if set(origin) != set(labels) or set(origin) != {found["card"] for found in index["findings"]}:
        problems.append("os cartões, os rótulos e o índice não são os mesmos")
    if {run["run"] for run in published["runs"]} != set(runs):
        problems.append("as execuções publicadas não são as do índice")
    seen = set()
    for run in published["runs"]:
        entry = runs.get(run["run"], {})
        if (entry.get("case"), entry.get("arm")) != (run["case"], run["arm"]):
            problems.append(f"{run['run']}: caso ou braço diferente do índice")
        found = measure.results(original / run["run"])
        if len(found) != len(run["findings"]):
            problems.append(f"{run['run']}: {len(run['findings'])} achados publicados, e {len(found)} originais")
            continue
        for position, (first, second) in enumerate(zip(run["findings"], found, strict=True)):
            card = first["card"]
            seen.add(card)
            if origin.get(card) != [run["run"], position]:
                problems.append(f"{card}: não corresponde ao achado original")
            if labels.get(card) != [first["label"], first["theme"]]:
                problems.append(f"{card}: o rótulo publicado não é o do julgamento")
            if (first["title"], first["severity"]) != (second["title"], second["severity"]):
                problems.append(f"{card}: o título ou a severidade mudou")
    if seen != set(labels):
        problems.append("há achados julgados e não publicados")
    for found in index["findings"]:
        if not all(str(found.get(key) or "").strip() for key in ("justification", "checked_by")):
            problems.append(f"{found['card']}: sem justificativa ou sem o modo de conferência")
    return problems
