"""Uma biblioteca fictícia, posta pela API como a tela a põe. Nenhum texto daqui veio de um documento de verdade."""

import json
from urllib.parse import quote

from knowledge_support import KnowledgeTestCase

ROUTE = "/base-tecnica/biblioteca"
TROCA = """# Troca de peça com defeito

## Prazo
O cliente tem 7 dias corridos para trocar uma peça queimada. Peça a nota fiscal e confira o código gravado na peça.

## Peça elétrica
Placa e módulo só voltam com o laudo do técnico que instalou.

## Encomenda
Uma peça sob encomenda não tem devolução depois que o fornecedor a envia.
"""
MANUAL = """# Lavadora fictícia LAV-0012

## 1. Instalação
Nivele a lavadora antes de ligar. Confira a tensão na etiqueta: a versão 127 V não liga em 220 V.

## 2. Bomba de drenagem
Se a água não sai, desligue da tomada e limpe o filtro da eletrobomba. A peça 0012345678 fica atrás do painel de baixo.

## 3. Códigos do painel
E21 aparece quando a água não sai em dez minutos.
"""
ABOUT = {"tipo": "procedure", "titulo": "Troca de peças", "origem": "Escrito pela gerência", "direito": "own"}


class LibraryTestCase(KnowledgeTestCase):
    async def put(self, tab, content: str | bytes = TROCA, status: int = 200, *, of: str = "", **about) -> dict:
        body = content.encode() if isinstance(content, str) else content
        path = f"{ROUTE}/{of}/versao" if of else ROUTE
        answer = await tab.upload(path, body, **{"x-documento": quote(json.dumps(ABOUT | about))})
        self.assertEqual(answer.status_code, status, answer.text)
        return answer.json()

    async def manual(self, tab, **about) -> dict:
        known = {
            "tipo": "manual", "titulo": "Manual da LAV-0012", "origem": "Fabricante fictício", "direito": "authorized",
            "aparelho": "washing_machine", "marca": "Syn Alfa", "modelos": ["LAV-0012"], "edicao": "2026",
        }  # fmt: skip
        return await self.put(tab, MANUAL, **(known | about))

    async def find(self, tab, text: str, **more) -> list[dict]:
        query = "&".join(f"{name}={quote(value)}" for name, value in {"texto": text, **more}.items())
        return (await self.got(tab, f"/biblioteca/busca?{query}"))["trechos"]

    async def documents(self, tab, more: str = "") -> list[dict]:
        return (await self.got(tab, f"/biblioteca{more}"))["documentos"]
