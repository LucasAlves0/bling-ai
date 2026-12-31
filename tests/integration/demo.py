"""Teseu em funcionamento neste computador, com duas lojas de mentira e um caixa de mentira. Veja docs/DEMO.md.

    .\\.venv\\Scripts\\python.exe tests\\integration\\demo.py

Tudo o que os testes usam, só que esperando por você: um banco próprio, apagado no fim, e o Bling simulado no
transporte HTTP. Não lê o .env, não sai deste computador e não chama IA: o assistente segue um roteiro. Os avisos do
navegador ficam desligados.

Duas escolhas mudam isso, sempre com as lojas inventadas: --modelo usa um modelo de verdade, que custa dinheiro, e
--buscador pesquisa na internet por um SearXNG.
"""

import argparse
import asyncio
import getpass
import html
import json
import os
import signal
import socket
import sys
import tempfile
import unittest
from contextlib import nullcontext, suppress
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

HOST = "teseu-demo.localhost"  # outro nome: o cookie da demonstração nunca substitui o do Teseu de verdade
MODELS = ("anthropic-haiku-5.5", "openai-gpt-6-luna")
reader = argparse.ArgumentParser(description="O Teseu com duas lojas inventadas.")
reader.add_argument("porta", nargs="?", type=int, default=8010)
reader.add_argument("--modelo", choices=MODELS, action="append", default=[], help="custa dinheiro; pede a chave")
reader.add_argument("--buscador", default="", metavar="http://127.0.0.1:PORTA", help="o endereço de um SearXNG")
asked = reader.parse_args()
PAGE = asked.porta
REGISTER = PAGE + 1
OURS = ("POSTGRES_", "OPENAI_", "BLING_", "ACCESS_", "MAIL_", "PDV_", "KNOWLEDGE_", "APP_ENV", "ASSISTANT_", "WEB_")
for name in list(os.environ):  # antes de importar: nada do ambiente entra na demonstração
    if name.upper().startswith(OURS):
        del os.environ[name]
os.environ["ACCESS_PUBLIC_URL"] = f"http://{HOST}:{PAGE}"

import uvicorn  # noqa: E402
from access_support import BRUNO, DAVI  # noqa: E402
from app_support import app  # noqa: E402
from attachment_samples import ACTIVE, PretendReader, PretendScanner, label, manual  # noqa: E402
from fastapi import FastAPI, HTTPException  # noqa: E402
from fastapi.responses import HTMLResponse, RedirectResponse, Response  # noqa: E402
from isolation import let_out  # noqa: E402
from knowledge_support import Publisher  # noqa: E402
from library_support import MANUAL as APPLIANCE  # noqa: E402
from library_support import ROUTE, TROCA  # noqa: E402
from offer_support import BOMBA, RETENTOR  # noqa: E402
from product_support import SimulatedSold, line  # noqa: E402
from pydantic import SecretStr  # noqa: E402
from session_support import ANA, FABIO, A, B, approve  # noqa: E402
from store_support import CANCELLED, DONE, OPEN, OTHER, Seller, StoreTestCase, X, Y, order  # noqa: E402
from test_links import DEPOSITO, NORTE, SUL  # noqa: E402

from app.access.links import PlaceKind  # noqa: E402
from app.access.permissions import Role  # noqa: E402
from app.assistant.assembly import PROVIDERS  # noqa: E402
from app.assistant.catalog import CATALOG  # noqa: E402
from app.assistant.engine import ChatAssistant  # noqa: E402
from app.assistant.simulated import SimulatedProvider  # noqa: E402
from app.attachments.processing import Processing  # noqa: E402
from app.config import KnowledgeSettings, WebSearchSettings, WorkerDatabase  # noqa: E402
from app.http_security import COMPUTER_COOKIE, SESSION_COOKIE  # noqa: E402
from app.insights.alerts import evaluate  # noqa: E402
from app.knowledge.contract import Channel  # noqa: E402
from app.knowledge.intake import refresh_all  # noqa: E402
from app.knowledge.library_work import LibraryProcessing  # noqa: E402
from app.learning.curation import window  # noqa: E402
from app.learning.history import Coverage  # noqa: E402
from app.learning.learner import Learner  # noqa: E402
from app.learning.pairs import Criteria  # noqa: E402
from app.learning.simulated import Planted, SimulatedHistory, invented_orders  # noqa: E402
from app.offers.settings import Mode  # noqa: E402
from app.websearch.service import own  # noqa: E402

PRODUCTS = (replace(BOMBA, description="Bomba de drenagem"), replace(RETENTOR, description="Retentor da bomba"))
NAMES = {X: PRODUCTS[0].description, Y: PRODUCTS[1].description, OTHER: "Filtro de água"}
MANUAL = ("Manual inventado da bomba", "Código: RET-1\nCódigo: RET-01\nModelo: LX-0012A\nTensão: 127 V")
FILES = {
    "etiqueta.png": label,
    "manual.pdf": lambda: manual(*MANUAL),
    "com-programa.pdf": lambda: ACTIVE["abre um programa"],
}
LIBRARY = (  # o texto e o que a proprietária diria dele na tela
    (TROCA, {"tipo": "procedure", "titulo": "Troca de peças", "origem": "Escrito pela gerência", "direito": "own"}),
    (
        APPLIANCE,
        {
            "tipo": "manual", "titulo": "Manual da LAV-0012", "origem": "Fabricante fictício", "direito": "authorized",
            "aparelho": "washing_machine", "marca": "Syn Alfa", "modelos": ["LAV-0012"], "edicao": "2026",
        },
    ),
    (
        "# Margem\n\n## Desconto\nO desconto máximo do balcão é decidido pela gerência, caso a caso.\n",
        {"tipo": "procedure", "titulo": "Desconto", "origem": "Gerência", "direito": "own", "publico": "curators"},
    ),
)  # fmt: skip
SPARE = (  # só para o catálogo não ter apenas três peças
    ("901", "MAN-1", "Mangueira de entrada"),
    ("902", "COR-1", "Correia dentada"),
    ("903", "ROL-1", "Rolamento do tambor"),
    ("904", "PRE-1", "Pressostato"),
    ("905", "ANEL-1", "Anel de vedação do filtro"),
)
RULES = {  # escolhas desta demonstração, e não de uma empresa
    "incluidas": [{"nome": "Atendido"}],
    "abertas": [{"nome": "Em aberto"}],
    "canceladas": [{"nome": "Cancelado"}],
    "periodos": {
        "fuso": "America/Sao_Paulo", "semana_comeca_em": "segunda", "vai_ate": "hoje", "anteriores": "calendario",
    },
    "mais_vendidos_por": "quantidade",
}  # fmt: skip
# Quantos dias atrás, o produto, a quantidade e o valor. Só uma vez por produto em cada dia.
SOLD = ((1, X, 4, 602), (1, Y, 9, 180), (1, OTHER, 2, 90))
# Em bilionésimos de dólar: US$ 0,05 por pergunta e US$ 0,50 enquanto a demonstração estiver aberta.
PAID = {
    "question_limit": 5 * 10**7, "person_day_limit": 5 * 10**8, "company_day_limit": 5 * 10**8,
    "company_month_limit": 5 * 10**8, "person_minute_calls": 10,
}  # fmt: skip
HOSTS = {"anthropic": "api.anthropic.com", "openai": "api.openai.com"}  # os testes não saem daqui; ela, só até estes
KEYS: dict = {}  # o provedor e a chave digitada, só na memória
OPTIONS = {"httponly": True, "secure": True, "samesite": "lax", "path": "/"}
STYLE = """body{font:16px system-ui;max-width:60rem;margin:2rem auto;padding:0 1rem;color:#1c2b26}
section{border:1px solid #cdd8d3;border-radius:.75rem;padding:1rem;margin:1rem 0}
button{font:inherit;padding:.5rem .9rem;margin:.2rem .3rem .2rem 0;border-radius:.5rem;border:1px solid #0b6b4f;
background:#0b6b4f;color:#fff;cursor:pointer}button.other{background:#fff;color:#0b6b4f}form{display:inline}"""


@dataclass
class Till:
    """Um caixa: quem está nele e a venda que está aberta."""

    name: str
    company: object
    seller: Seller
    computer: str
    number: int = 0
    products: tuple[str, ...] = ()
    state: str = "nenhuma venda aberta"


class Quiet(uvicorn.Server):
    """Dois servidores no mesmo processo: quem ouve o Ctrl+C é a demonstração."""

    def capture_signals(self):
        return nullcontext()


class Demo(StoreTestCase):
    learned_rules = True

    async def computer(self, *arguments):
        session, code, found = await super().computer(*arguments)
        self.last_code = code
        return session, code, found

    async def prepare(self) -> None:
        app.state.assistant = ChatAssistant(
            [SimulatedProvider(), SimulatedProvider("simulado-b"), *(PROVIDERS[one](key) for one, key in KEYS.items())],
            self.products,
            sold=self.sales_of_the_past(),
            knowledge=True,
            web=own(WebSearchSettings(_env_file=None, search_url=asked.buscador).address()),
        )
        app.state.attachments = True
        self.worker = self.open(WorkerDatabase)
        await self.technical_base()
        self.attachments = Processing(self.worker, PretendScanner(), reader=PretendReader())
        self.library = LibraryProcessing(self.worker, PretendScanner())
        for company in (A, B):
            approve(self, company, "simulado", "simulado-reserva", fallback=True)
        if asked.modelo:  # só na loja de Ana, e sem os simulados: a resposta de um não passa pela do outro
            approve(self, A, *asked.modelo, **PAID)
        if asked.buscador:
            await self.search_when_asked()
        self.products.products += (*PRODUCTS, replace(BOMBA, id=OTHER, code="FIL-1", description=NAMES[OTHER]))
        self.products.products += [replace(BOMBA, id=one, code=code, description=name) for one, code, name in SPARE]
        app.state.history_source = self.orders_of_the_past()
        self.learner = Learner(self.worker, self.service, app.state.history_source)
        self.products.listed = [
            replace(one, name=name) for one, name in zip(self.products.listed, ("Depósito", "Norte"), strict=True)
        ]
        for company, person in ((A, ANA), (B, DAVI)):
            self.publish_rules(company, person, RULES)
        for store, deposit, unit in (("101", "10", DEPOSITO), ("102", "20", NORTE)):
            await self.store(store, unit)
            await self.store(deposit, unit, kind=PlaceKind.DEPOSIT)
            for product in (X, Y, OTHER):
                self.stocked(deposit, product=product)
        await self.store("101", SUL, DAVI, B)
        await self.store("10", SUL, DAVI, B, kind=PlaceKind.DEPOSIT)
        self.query("DELETE FROM unit_memberships WHERE user_id = %s AND unit_id <> %s", BRUNO, NORTE)
        for company in (A, B):
            await self.rule(company, title="Bomba com retentor", trigger=PRODUCTS[0], offer=PRODUCTS[1])
            await self.turn(Mode.LIVE, company)
        await self.alerts()
        await self.shelve()
        self.numbers, self.moves = 500, 0
        self.tills: list[Till] = []
        people = [("Fábio", FABIO, DEPOSITO, 7, 101, A)]
        for number, (name, unit, code, store, company) in enumerate(
            (("Nina", NORTE, 8, 102, A), ("Otto", SUL, 7, 101, B)), 1
        ):
            person = self.hire(number, unit, company)
            email = f"{name.lower()}@demo.example"
            self.query("UPDATE users SET name = %s, email = %s WHERE id = %s", f"{name} Exemplo", email, person)
            self.query("UPDATE users SET email_verified_at = now() WHERE id = %s", person)  # mudar o e-mail a desfaz
            people.append((name, person, unit, code, store, company))
        for name, person, unit, code, store, company in people:
            seller = await self.seat(person, unit, code, store, company)
            self.tills.append(Till(name, company, seller, self.last_code))

    async def search_when_asked(self) -> None:
        """O que Ana faria em Assistente: só quando a pessoa pede, com os limites de sempre."""
        tab, everyone = await self.page(ANA), [one.value for one in Role]
        decision = {"versao": 0, "modo": "manual", "perfis": everyone, "pessoa_por_dia": 20, "empresa_por_dia": 50}
        answer = await tab.post("/assistente/pesquisa", **decision)
        self.assertEqual(answer.status_code, 200, answer.text)

    async def technical_base(self) -> None:
        """A publicação fictícia do contrato, com os candidatos à parte, assinada agora por uma chave de mentira."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        publisher = Publisher(Path(folder.name))
        publisher.publish("first")
        publisher.publish("exploratory")
        app.state.knowledge = KnowledgeSettings(
            _env_file=None,
            enabled=True,
            folder=publisher.folder(Channel.VERIFIED),
            exploratory_folder=publisher.folder(Channel.EXPLORATORY),
            keys=publisher.public,
            synthetic=True,
        )
        await refresh_all(self.worker, app.state.knowledge)

    async def shelve(self) -> None:
        """Os documentos de Ana, pela mesma rota da página. O último só a curadoria vê."""
        tab = await self.page(ANA)
        for content, about in LIBRARY:
            answer = await tab.upload(ROUTE, content.encode(), **{"x-documento": quote(json.dumps(about))})
            self.assertEqual(answer.status_code, 200, answer.text)

    def sales_of_the_past(self) -> SimulatedSold:
        """As três peças ontem, e em todos os dias da semana passada, com o filtro vendendo cada vez menos."""
        today = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
        monday = today - timedelta(days=today.weekday() + 7)
        sold = {(today - timedelta(days=ago), one): (much, worth) for ago, one, much, worth in SOLD}
        for number in range(7):
            for one, much, worth in ((X, 3, 451), (Y, 5, 100), (OTHER, 9 - number, 45 * (9 - number))):
                sold.setdefault((monday + timedelta(days=number), one), (much, worth))
        codes = {one.id: one.code for one in PRODUCTS}
        return SimulatedSold(*(
            line(f"{day}-{one}", day.isoformat(), one, str(much), str(Decimal(worth)),
                 code=codes.get(one, "FIL-1"), description=NAMES[one])
            for (day, one), (much, worth) in sorted(sold.items())
        ))  # fmt: skip

    def orders_of_the_past(self) -> SimulatedHistory:
        """Seis meses de pedidos inventados, com dois hábitos: um já tem regra escrita à mão, e o outro ninguém viu."""
        start, end = window(Criteria())
        end += timedelta(days=2)  # a demonstração pode ficar aberta de um dia para o outro
        # Da mais vendida para a menos: com um filtro em quase toda venda, o par dele não diria nada.
        *others, ring = SPARE
        ours = [(one.id, one.code, one.description) for one in PRODUCTS]
        products = [*others, *ours, (OTHER, "FIL-1", NAMES[OTHER]), ring]
        habits = (Planted(X, Y, 0.5), Planted(OTHER, ring[0], 0.4))
        # Ids das situações do Bling simulado: as mesmas que a regra da demonstração conhece pelo nome.
        orders = invented_orders(products, habits, start=start, end=end, a_day=12, seed=7, stores=("101", "102"))
        return SimulatedHistory(orders, Coverage(start, end, True))

    async def alerts(self) -> None:
        """Os alertas de Ana, criados pelas mesmas rotas da página. Os da outra loja ficam desligados."""
        tab = await self.page(ANA)
        for kind, title in (("cancelamento", "Venda cancelada"), ("nova_venda", "Venda nova")):
            wanted = {"tipo": kind, "titulo": title, "para": ["proprietario", "gerente"]}
            version = (await tab.post("/painel/alertas/regras", **wanted)).json()["versao"]
            for path in ("simulacao", "ativacao"):
                await tab.post(f"/painel/alertas/regras/{path}", versao=version)
        answer = await tab.post("/painel/alertas/ligacao", ligados=True)
        self.assertEqual(answer.status_code, 200, answer.text)

    async def sell(self, till: Till, action: str) -> None:
        """O que o caixa faz. O Teseu só fica sabendo pelo aviso, e lê a venda no Bling simulado."""
        if action == "abrir":
            self.numbers += 1
            till.number, till.products = self.numbers, (X,)
        elif not till.number:
            return
        elif action == "incluir":
            till.products = (*till.products, Y)
        elif action == "outro":
            till.products = (*till.products, OTHER)
        status, till.state = {
            "finalizar": (DONE, "finalizada"),
            "cancelar": (CANCELLED, "cancelada"),
        }.get(action, (OPEN, "aberta"))
        sale = order(till.number, till.seller.code, till.seller.store, *till.products, status=status)
        for item, product in zip(sale["itens"], till.products, strict=True):
            item["descricao"] = NAMES[product]
        self.fake.put(self.accounts[till.company], sale)
        self.moves += 1
        await self.tell(till.number, f"demo-{self.moves}", till.company)
        if status != OPEN:
            till.number = 0

    def register(self) -> FastAPI:
        """A página do caixa de mentira. Fica em outra porta e não faz parte do Teseu."""
        page = FastAPI(openapi_url=None)
        entrances = {
            "ana": ("Ana, proprietária", ANA, A),
            "bruno": ("Bruno, gerente da Norte", BRUNO, A),
            "davi": ("Davi, proprietário da outra loja", DAVI, B),
        }

        @page.get("/")
        async def show() -> HTMLResponse:
            button = '<form method="post" action="{}"><button class="{}">{}</button></form>'
            parts = []
            for number, till in enumerate(self.tills):
                actions = [("abrir", "Vender uma bomba")]
                if till.number:
                    actions = [
                        ("incluir", "Incluir o retentor"),
                        ("outro", "Incluir outra peça"),
                        ("finalizar", "Finalizar"),
                        ("cancelar", "Cancelar"),
                    ]
                content = ", ".join(NAMES[product] for product in till.products) or "vazio"
                parts.append(
                    f"<section><h2>Caixa de {html.escape(till.name)}</h2><p>{till.state}: {html.escape(content)}</p>"
                    + "".join(button.format(f"/caixa/{number}/{action}", "", text) for action, text in actions)
                    + button.format(f"/entrar/{number}", "other", f"Entrar no Teseu como {till.name}")
                    + "</section>"
                )
            others = "".join(button.format(f"/entrar/{key}", "other", text) for key, (text, _, _) in entrances.items())
            return HTMLResponse(
                f'<!doctype html><html lang="pt-BR"><meta charset="utf-8"><title>Caixa de mentira</title>'
                f"<style>{STYLE}</style>"
                "<h1>Caixa de mentira</h1>"
                "<p>Faz o papel do Frente de Caixa. Tudo aqui é inventado e some ao encerrar.</p>"
                f"{''.join(parts)}<section><h2>Quem acompanha</h2>{others}</section>"
                "<section><h2>Arquivos inventados</h2><p>Baixe e mande em uma conversa.</p><ul>"
                + "".join(f'<li><a href="/arquivos/{name}" download>{name}</a></li>' for name in FILES)
                + "</ul></section></html>"
            )

        @page.get("/arquivos/{name}")
        async def sample(name: str) -> Response:
            if name not in FILES:
                raise HTTPException(404)
            return Response(FILES[name](), media_type="application/octet-stream")

        @page.post("/caixa/{number}/{action}")
        async def act(number: int, action: str) -> RedirectResponse:
            if number not in range(len(self.tills)):
                raise HTTPException(404)
            await self.sell(self.tills[number], action)
            return RedirectResponse("/", 303)

        @page.post("/entrar/{who}")
        async def enter(who: str) -> RedirectResponse:
            answer = RedirectResponse(f"http://{HOST}:{PAGE}/", 303)
            if who in entrances:
                _, person, company = entrances[who]
            elif who.isdigit() and int(who) < len(self.tills):
                till = self.tills[int(who)]
                person, company = till.seller.person, till.company
                answer.set_cookie(COMPUTER_COOKIE, till.computer, **OPTIONS)
            else:
                raise HTTPException(404)
            answer.set_cookie(SESSION_COOKIE, await self.enter(person, company), **OPTIONS)
            return answer

        return page

    async def work_forever(self) -> None:
        while True:
            await self.work()
            await self.evaluator.catch_up()
            await self.attachments.turn()
            await self.library.turn()
            await evaluate(self.worker)
            await self.learner.work()
            await asyncio.sleep(0.5)

    async def test_demo(self) -> None:
        asyncio.get_running_loop().set_debug(False)
        await self.prepare()
        # Sem o ciclo de vida da aplicação: o banco e o Bling simulado já estão no lugar.
        servers = [
            Quiet(uvicorn.Config(served, host="127.0.0.1", port=port, lifespan="off", log_level="warning"))
            for served, port in ((app, PAGE), (self.register(), REGISTER))
        ]

        def stop(*_) -> None:
            for server in servers:
                server.should_exit = True

        for name in ("SIGINT", "SIGTERM", "SIGBREAK"):  # o último só existe no Windows
            if hasattr(signal, name):
                signal.signal(getattr(signal, name), stop)
        worker = asyncio.create_task(self.work_forever())
        print(
            f"\nCaixa de mentira: http://{HOST}:{REGISTER}\nTeseu:            http://{HOST}:{PAGE}\n"
            f"Ctrl+C encerra e apaga o banco {self.name}.\n",
            flush=True,
        )
        serving = asyncio.gather(*(server.serve() for server in servers))
        await asyncio.wait({worker, serving}, return_when=asyncio.FIRST_COMPLETED)
        stop()
        await serving
        worker.cancel()
        with suppress(asyncio.CancelledError):
            await worker  # um defeito do worker aparece aqui, em vez de a tela parar sem explicação


def busy(port: int) -> bool:
    with socket.socket() as probe:
        return probe.connect_ex(("127.0.0.1", port)) == 0


if __name__ == "__main__":
    if taken := [str(port) for port in (PAGE, REGISTER) if busy(port)]:
        sys.exit(f"A porta {' e a '.join(taken)} já está em uso. Feche a outra demonstração antes.")
    for model in asked.modelo:
        typed = SecretStr(getpass.getpass(f"Chave da API para {CATALOG[model].label} (não aparece): ").strip())
        if not typed.get_secret_value():
            sys.exit("Sem a chave, nada foi aberto.")
        KEYS[CATALOG[model].provider] = typed
    let_out(*(HOSTS[one] for one in KEYS), *("*" if asked.buscador else ""))
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as empty:
        os.chdir(empty)  # uma pasta vazia: nenhum .env é encontrado
        try:
            result = unittest.TextTestRunner(verbosity=0).run(Demo("test_demo"))
        finally:
            os.chdir(os.path.dirname(__file__))
    sys.exit(not result.wasSuccessful())
