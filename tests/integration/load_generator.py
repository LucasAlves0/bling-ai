"""Quem pergunta, em um processo à parte: assim o esforço de gerar a carga não atrasa a API que está sendo medida.

Lê o plano da entrada, em JSON, e escreve as medidas na saída. Cada pedido tem hora marcada, e a espera conta desde ela:
se a API atrasar, os pedidos seguintes não esperam por ela, e o atraso aparece na medida.
"""

import asyncio
import json
import sys
import time
import uuid

import httpx


async def main(plan: dict) -> dict:
    began, took, problems = time.monotonic() + 0.5, [], []
    busy = [asyncio.Lock() for _ in plan["people"]]  # uma resposta por vez em cada conversa, como na página

    async def at(moment: float, name: str, call) -> None:
        await asyncio.sleep(max(0.0, began + moment - time.monotonic()))
        try:
            problem = await call()
        except httpx.HTTPError as exc:
            problem = type(exc).__name__
        took.append((name, moment, time.monotonic() - began - moment))
        if problem:
            problems.append(f"{name}: {problem}")

    async def ask(number: int) -> str | None:
        place = number % len(busy)
        person = plan["people"][place]
        question = plan["questions"][number % len(plan["questions"])]
        body = {"chave": str(uuid.uuid4()), "mensagem": question}
        async with busy[place]:
            path = f"/conversas/{person['conversation']}/perguntas"
            async with http.stream("POST", path, json=body, headers=person["headers"]) as answer:
                text = (await answer.aread()).decode()
        if answer.status_code != 200:
            return str(answer.status_code)
        return None if '"estado":"concluida"' in text.rpartition("event: fim")[2] else "sem resposta"

    async def look(place: int) -> str | None:
        answer = await http.get("/sugestoes", headers=plan["people"][place]["headers"])
        return None if answer.status_code == 200 else str(answer.status_code)

    limits = httpx.Limits(max_connections=None)
    async with httpx.AsyncClient(base_url=plan["address"], timeout=60, trust_env=False, limits=limits) as http:
        seconds, rate, every = plan["seconds"], plan["rate"], plan["look_every"]
        asked = [at(number / rate, "pergunta", lambda n=number: ask(n)) for number in range(int(seconds * rate))]
        looked = [
            at(turn * every + place * every / len(busy), "sugestoes", lambda p=place: look(p))
            for place in range(len(busy))
            for turn in range(int(seconds / every))
        ]
        await asyncio.gather(*asked, *looked)
    return {"took": took, "problems": problems, "seconds": time.monotonic() - began}


if __name__ == "__main__":
    json.dump(asyncio.run(main(json.load(sys.stdin))), sys.stdout)
