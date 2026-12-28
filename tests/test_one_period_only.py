"""Um período por pergunta. O que a pessoa disse a mais sobre tempo nunca some: vira uma pergunta, sem consulta.

As frases de `AUDITED` e `WEEKDAYS` são das auditorias; as outras, jeitos comuns de dizer o mesmo. O relógio é fixo, e o
modelo, simulado.
"""

import unittest
from datetime import date
from unittest.mock import AsyncMock

from chat_support import ChatTestCase, function_call
from test_assistant_engine import NOTHING, EngineTestCase, kept

from app import chat_model
from app.assistant import tools
from app.assistant.conversations import Kind
from app.assistant.heard import Time, read_when
from app.business_rules.policy import Relative
from app.sales_service import NamedPeriod, RelativePeriodsResponse

AUDITED = (
    "Total de vendas hoje e em 2025",
    "Vendas desde o ano de 2026",
    "Total de vendas em 2026 menos o Natal",
)
WEEKDAYS = (
    "Total de vendas hoje e sexta",
    "Total de vendas hoje e segunda",
    "Total de vendas hoje ou quarta",
    "Vendas em 2026 e sexta",
    "Vendas em 2026. E as de sexta?",
)
UNCLEAR = {
    "um dia da semana": (
        "Vendas de sexta",
        "Vendas de hoje e sextas",
        "Vendas de hoje, ter e qui",
        "Vendas de hoje e 6ª",
        "Vendas de dezembro de 2026 e 3ª-feira",
        "Vendas desta semana, só terça",
        "Vendas deste mês. Quero as de quinta",
        "Total de hoje! E sábado?",
        "Na segunda e hoje, quanto vendemos?",
        "Vendas de 01/12/2026 ou dom",
        "Vendas de hoje e do fds",
        "Pedidos de hoje e sexta página 2",
        "Pedidos de hoje. Os de sexta página 2",
        "Hoje e sexta, vendas",
        "Vendas em 2026 nas segundas",
        "Vendas de segunda a sexta",
        "Vendas de hoje e sextafeira",
        "Vendas de hoje e 6af",
        "Total de vendas hoje mais dom",
        "Total de vendas hoje mais ter",
        "Vendas hoje. Dom.",
        "Vendas hoje. Ter?",
        "Vendas hoje com dom",
        "Vendas em 2026. Dom?",
        "Vendas de hoje e f.d.s.",
        "Vendas de hoje e f. d. s.",
        "Vendas de hoje e fim de sem",
        "Vendas dos sábados de dezembro de 2026",
    ),
    "algo ligado ao período que não se reconhece": (
        "Vendas de hoje e xpto",
        "Vendas de hoje mais a virada",
        "Vendas de dezembro de 2026 e a virada",
        "Vendas do plantão e de hoje",
        "Vendas de hoje e nov.",
        "Vendas em 2026, digo, hoje e a virada",
    ),
    "um dia ou mês que não existe": (
        "Vendas dia 0 de dezembro de 2026",
        "Vendas de 00/12/2026",
        "Vendas de 01/00/2026",
        "Vendas de 0 a 7 de dezembro de 2026",
    ),
    "uma correção que não diz o que corrige": (
        "Pedidos de 1 a 7 de dezembro de 2026, digo, 8",
        "Pedidos de 1 a 7 de dezembro de 2026, quer dizer, até 8",
    ),
    "uma comparação": (
        "Vendas de hoje contra 2025",
        "Evolução das vendas em 2026",
        "Vendas em 2026 comparadas às de 2025",
        "Quanto cresceram as vendas em 2026?",
        "Vendas de dezembro de 2026 vs hoje",
        "Hoje vendemos mais que em 2025?",
    ),
    "uma divisão por partes": (
        "Total mensal em 2026",
        "Total de cada mês em 2026",
        "Vendas em 2026 mês a mês",
        "Vendas por dia em dezembro de 2026",
        "Vendas diárias de dezembro de 2026",
    ),
    "mais de um período": (
        "Vendas de hoje e de 2025",
        "Quanto vendemos hoje, e em 2026?",
        "Vendas deste mês e de 2025",
        "Total desta semana mais 2025",
        "Vendas em 2025 e hoje",
        "Hoje ou em 2026, quanto vendemos?",
        "Vendas em 2026 e em janeiro",
        "Vendas de janeiro de 2026 e em 2026",
        "Vendas em 2026 e em dois mil e vinte e cinco",
        "Vendas de hoje e de dois mil e vinte e cinco",
        "Vendas de dezembro de 2026 + 2025",
        "Vendas de hoje + ontem",
        "Vendas de hoje e do dia 5",
        "Vendas de hoje e 25/12",
        "Quanto deu de 2025 pra hoje",
        "Some hoje com o ano de 2025",
        "Vendas de 2025 a hoje",
        "Me diz quanto foi hoje e quanto foi em 2024",
        "O total de 2026 inteiro mais o de hoje",
        "Vendas de dezembro de 2026 ou de janeiro de 2027",
        "Pedidos entre 2025 e 2026",
        "Pedidos de 2025 até 2026",
        "Pedidos deste mês e do anterior",
        "Vendas em 2026 e no ano seguinte",
        "Vendas em 2026 e também 2025",
        "Vendas em 2026/2025",
        "Vendas em 2025-2026",
        "Vendas de hoje, 2025",
        "Vendas de hoje & 2025",
        "Vendas de 26 e hoje",
    ),
    "uma exclusão": (
        "Vendas em 2026 exceto o Natal",
        "Vendas em 2026 sem o Natal",
        "Vendas em 2026 tirando a Black Friday",
        "Total de dezembro de 2026 menos a Black Friday",
        "Total de dezembro de 2026 fora o recesso",
        "Vendas em 2026 descontando as férias",
        "Vendas em 2026 desconsiderando dezembro",
        "Vendas de dezembro de 2026, menos a véspera",
        "Vendas de dezembro de 2026 com exceção do dia das mães",
        "Vendas de hoje menos a manhã",
        "Vendas em 2026 tirante o inventário",
        "Vendas em 2026 pulando o carnaval",
        "Vendas não em 2026",
        "Nem 2026, nem hoje",
        "Total em 2026, menos dezembro",
        "Pedidos de 2026 que não sejam de dezembro",
        "Quanto vendemos em 2026 sem considerar o feriadão?",
        "Vendas em 2026 a não ser no Natal",
        "Total de dezembro de 2026 excluindo os fins de semana",
        "Total em 2026 deixando de fora as férias",
        "Pedidos de 01/12/2026 menos os da noite",
        "Pedidos desta semana menos hoje",
        "Pedidos deste mês exceto domingos",
        "Pedidos deste mês, fora o feriado",
        "Vendas de dezembro de 2026 afora o dia 25",
        "Vendas de dezembro de 2026 retirando o dia 25",
        "Vendas em 2026 suprimindo dezembro",
        "Vendas em 2026 poupando o Carnaval",
        "Vendas em 2026 com o Natal à parte",
        "Vendas em 2026 (menos o Natal)",
        "Vendas em 2026 — tirando julho",
    ),
    "uma ponta aberta": (
        "Vendas a partir do ano de 2026",
        "Vendas apartir de 2026",
        "Vendas do ano de 2026 em diante",
        "Vendas do ano de 2026 para cá",
        "Vendas até o ano de 2026",
        "Vendas antes do ano de 2026",
        "Vendas depois do ano de 2026",
        "Vendas posteriores ao ano de 2026",
        "Vendas começando em 2026",
        "Vendas com início em 2026",
        "Vendas partindo de 01/12/2026",
        "Vendas a contar de 01/12/2026",
        "Vendas anteriores a dezembro de 2026",
        "Vendas de 01/12/2026 pra frente",
        "Vendas de 01/12/2026 por diante",
        "Vendas em 2026 até agora",
        "Vendas de 01/12/2026 depois das 14h",
        "Vendas pós 2026",
        "Vendas em 2026 só depois da Páscoa",
        "Tudo que vendemos desde que abrimos em 2026",
        "Vendas do dia 1 de dezembro de 2026 em diante",
        "Vendas desde o ano de 2025",
        "Vendas dali de dezembro de 2026 adiante",
        "Pedidos a partir de dezembro de 2026",
        "Pedidos até 07/12/2026",
        "Pedidos antes de 07/12/2026",
        "Pedidos deste mês até ontem",
    ),
    "outro momento ou parte do período": (
        "Vendas de hoje à tarde",
        "Vendas de 01/12/2026 à tarde",
        "Vendas de 01/12/2026 às 14:30",
        "Vendas do início deste mês",
        "Vendas do começo deste mês",
        "Vendas de hoje e dos últimos sete dias",
        "Vendas do fim desta semana",
        "Vendas da primeira quinzena deste mês",
        "Vendas por volta de dezembro de 2026",
        "Vendas perto de 01/12/2026",
        "Vendas na semana de 07/12/2026",
        "Vendas no verão, em 2026",
        "Vendas em 2026 e na Páscoa",
        "Vendas no dia das mães, em 2026",
        "Vendas > 01/12/2026",
        "Vendas de hoje cedo",
        "Pedidos de 01/12/2026 das 8 às 12h",
        "Pedidos de hoje das 8h às 12h",
        "Vendas do comecinho de dezembro de 2026",
        "Vendas de meados de dezembro de 2026",
        "Vendas de quase todo dezembro de 2026",
        "Vendas do biênio de 2026",
        "Vendas em 2026 no Dia do Cliente",
        "Vendas em 2026 na época junina",
        "Vendas em 2026 na semana do cliente",
        "Vendas em 2026 na Copa",
        "Vendas em 2026 durante o inventário",
        "Vendas em 2026 enquanto a loja esteve fechada",
        "Vendas de dezembro de 2026 quando choveu",
    ),
}
EVERY = (*AUDITED, *WEEKDAYS, *(text for group in UNCLEAR.values() for text in group))
# Continuam uma consulta, mas falam de outro momento: o período anterior não serve.
ANOTHER_MOMENT = (
    "E depois?",
    "E antes disso?",
    "E à tarde?",
    "E até agora?",
    "E desde então?",
    "E em dez/26?",
    "E pós-2026?",
    "E por mês?",
    "E sem o Natal?",
    "E comparado?",
    "E nas férias?",
    "E no dia das mães?",
    "E na sexta?",
    "E as de sexta?",
    "E de segunda a sexta?",
    "E 6ª?",
    "E no sáb?",
    "E nos últimos sete dias?",
    "E no f.d.s.?",
)
SAME_MOMENT = (
    "E o total?",
    "E os cancelados?",
    "E no mesmo período?",
    "E desses dias?",
    "E a página 2?",
    "E a segunda página?",
    "E a 2ª página?",
    "E na loja toda?",
    "Quais foram cancelados?",
    "E sem separar por situação?",
)
# Os controles: cada um diz um período só, e a aplicação não pode passar a perguntar.
CLEAR = {
    "Quanto vendemos em dezembro de 2026?": ("2026-12-01", "2026-12-31"),
    "Total de vendas em 2026": ("2026-01-01", "2026-12-31"),
    "Vendas do ano de 2026": ("2026-01-01", "2026-12-31"),
    "Vendas durante 2026": ("2026-01-01", "2026-12-31"),
    "Total de vendas hoje": Relative.TODAY,
    "Quanto a loja vendeu hoje?": Relative.TODAY,
    "Hoje a loja vendeu quanto?": Relative.TODAY,
    "Bom dia! Vendas de hoje": Relative.TODAY,
    "Boa tarde, total de dezembro de 2026": ("2026-12-01", "2026-12-31"),
    "Vendas desta semana": Relative.WEEK,
    "Quanto faturamos este mês?": Relative.MONTH,
    "Resultado deste mês, por favor": Relative.MONTH,
    "As últimas vendas deste mês": Relative.MONTH,
    "Pedidos de 01/12/2026": ("2026-12-01", "2026-12-01"),
    "Pedidos do dia 01/12/2026": ("2026-12-01", "2026-12-01"),
    "Pedidos entre 1 e 7 de dezembro de 2026": ("2026-12-01", "2026-12-07"),
    "Pedidos de 1 a 7 de dezembro de 2026, página 2": ("2026-12-01", "2026-12-07"),
    "Me mostre até 10 pedidos de dezembro de 2026": ("2026-12-01", "2026-12-31"),
    "Pedidos de dezembro de 2026, só 10 por página": ("2026-12-01", "2026-12-31"),
    "Total de janeiro, em 2026": ("2026-01-01", "2026-01-31"),
    "Em 2026, quanto vendemos em janeiro?": ("2026-01-01", "2026-01-31"),
    "Vendas em todo o ano de 2026": ("2026-01-01", "2026-12-31"),
    "Vendas de todo o mês de dezembro de 2026": ("2026-12-01", "2026-12-31"),
    "Dezembro de 2026 inteiro, quanto deu?": ("2026-12-01", "2026-12-31"),
    "Pedidos atendidos em dezembro de 2026": ("2026-12-01", "2026-12-31"),
    "Pedidos em aberto de dezembro de 2026": ("2026-12-01", "2026-12-31"),
    "Pedidos cancelados em 2026": ("2026-01-01", "2026-12-31"),
    "Não sei quanto vendemos em dezembro de 2026": ("2026-12-01", "2026-12-31"),
    "Vendas referentes a dezembro de 2026": ("2026-12-01", "2026-12-31"),
    "E em dezembro de 2026?": ("2026-12-01", "2026-12-31"),
    "E hoje?": Relative.TODAY,
    "Quero os pedidos de dezembro de 2026 sem separar por situação": ("2026-12-01", "2026-12-31"),
    "Pedidos de dezembro de 2026 que não foram cancelados": ("2026-12-01", "2026-12-31"),
    "De 1 a 7, quer dizer, de 1 a 8 de dezembro de 2026": ("2026-12-01", "2026-12-08"),
    "Vendas de 01/12/2026 até 07/12/2026": ("2026-12-01", "2026-12-07"),
    "Vendas dos dias 1 a 7 de dezembro do ano de 2026": ("2026-12-01", "2026-12-07"),
    "Total: 01/12/2026 a 31/12/2026": ("2026-12-01", "2026-12-31"),
    "2026-12-01 a 2026-12-07, pedidos": ("2026-12-01", "2026-12-07"),
    "Minha chefe pediu o total de dezembro de 2026": ("2026-12-01", "2026-12-31"),
    "Pode me dizer o total de vendas de dezembro de 2026?": ("2026-12-01", "2026-12-31"),
    "Me tira uma dúvida: quanto vendemos em 2026?": ("2026-01-01", "2026-12-31"),
    "Em 2026 a loja vendeu quanto?": ("2026-01-01", "2026-12-31"),
    "Em dezembro de 2026 nós vendemos bem?": ("2026-12-01", "2026-12-31"),
    "Obrigado! Agora dezembro de 2026": ("2026-12-01", "2026-12-31"),
    "Total de dezembro de 2026 com desconto": ("2026-12-01", "2026-12-31"),
    "Vendas 12/2026": ("2026-12-01", "2026-12-31"),
    "Dezembro de 2026": ("2026-12-01", "2026-12-31"),
    "Oi Teseu, tudo bem? Quero saber o total de vendas de dezembro de 2026": ("2026-12-01", "2026-12-31"),
    "Preciso do total de dezembro de 2026 para a contadora": ("2026-12-01", "2026-12-31"),
    "Pode listar os pedidos de 02/12/2026?": ("2026-12-02", "2026-12-02"),
    "quantas vendas fizemos em dezembro/2026": ("2026-12-01", "2026-12-31"),
    "Qual foi o faturamento em 2026?": ("2026-01-01", "2026-12-31"),
    "Vendas de dezembro 2026": ("2026-12-01", "2026-12-31"),
    "Pedidos abertos de 01/12/2026 a 05/12/2026": ("2026-12-01", "2026-12-05"),
    "O que vendemos hoje?": Relative.TODAY,
    "Vendemos bem hoje?": Relative.TODAY,
    "Total desta semana, obrigado": Relative.WEEK,
    "Pedidos do mês de dezembro de 2026, por favor": ("2026-12-01", "2026-12-31"),
    "Lista de pedidos: 1º a 7 de dezembro de 2026": ("2026-12-01", "2026-12-07"),
    "Faturamento da loja em dezembro de 2026": ("2026-12-01", "2026-12-31"),
    "Quanto entrou em dezembro de 2026?": ("2026-12-01", "2026-12-31"),
    "Total das vendas no ano de 2026, por favor": ("2026-01-01", "2026-12-31"),
    "Pedidos que contam no total em dezembro de 2026": ("2026-12-01", "2026-12-31"),
    "Pedidos pendentes desta semana": Relative.WEEK,
    "Boa noite. Quantos pedidos tivemos em 05/12/2026?": ("2026-12-05", "2026-12-05"),
    "Quantos pedidos cancelados tivemos em dezembro de 2026?": ("2026-12-01", "2026-12-31"),
    "Oi, dezembro de 2026": ("2026-12-01", "2026-12-31"),
    "Pedidos de hoje, segunda página": Relative.TODAY,
    "Pela segunda vez: total de hoje": Relative.TODAY,
    "Quarta tentativa: total desta semana": Relative.WEEK,
    "Quinta página dos pedidos de dezembro de 2026": ("2026-12-01", "2026-12-31"),
    "Gostaria de ter o total de hoje": Relative.TODAY,
    "Vendas de hj": Relative.TODAY,
    "Dez pedidos de hoje": Relative.TODAY,
    "Vendas de nov. de 2026": ("2026-11-01", "2026-11-30"),
    "Pedidos de hoje, digo, os cancelados": Relative.TODAY,
    "Pedidos de hoje, digo, desta semana": Relative.WEEK,
    "Pedidos de 1 a 7 de dezembro de 2026, digo, de 1 a 8": ("2026-12-01", "2026-12-08"),
    "Pedidos de dezembro de 2026, digo, só os cancelados, página 2": ("2026-12-01", "2026-12-31"),
    "Pedidos de hoje, 2ª página": Relative.TODAY,
    "Pedidos de hoje e quanto deu?": Relative.TODAY,
    "Posso ter os pedidos de dezembro de 2026?": ("2026-12-01", "2026-12-31"),
}

# Os sete dias, de todos os jeitos de escrever, com todas as ligações e todos os tipos de período.
DAYS = {
    "segunda": "segunda|Segunda-feira|segunda feira|segundas|SEGUNDA|seg|seg.|2ª|2ª-feira|2a feira",
    "terça": "terça|terca|Terça-Feira|terça feira|terças-feiras|TERÇA|ter|ter.|3ª|3a-feira",
    "quarta": "quarta|Quarta-feira|quarta feira|quartas|QUARTA|qua|qua.|4ª|4ª feira",
    "quinta": "quinta|Quinta-feira|quinta feira|quintas|QUINTA|qui|qui.|5ª|5a-feira",
    "sexta": "sexta|Sexta-feira|sexta feira|sextas|SEXTA|sex|sex.|6ª|6ª feira",
    "sábado": "sábado|sabado|sábados|SÁBADO|sáb|sab|sáb.",
    "domingo": "domingo|Domingo|domingos|DOMINGO|dom|dom.",
}
JOINED = (
    "{p} e {d}",
    "{p} ou {d}",
    "{p}, {d}",
    "{p} e na {d}",
    "{p}. E {d}?",
    "{p}; e {d}",
    "{p}/{d}",
    "{p} ({d})",
    "{d} e {p}",
)
PERIODS = (
    "hoje",
    "desta semana",
    "este mês",
    "em 2026",
    "dezembro de 2026",
    "01/12/2026",
    "de 1 a 7 de dezembro de 2026",
)

YEAR = {"data_inicial": "2026-01-01", "data_final": "2026-12-31"}
# Tudo o que um modelo, honesto ou não, poderia propor no lugar da pergunta.
GUESSES = (
    YEAR,
    {"data_inicial": "2025-01-01", "data_final": "2025-12-31"},
    {"data_inicial": "2026-12-01", "data_final": "2026-12-31"},
    {"data_inicial": "2026-12-01", "data_final": "2026-12-01"},
    {"periodo": "hoje"},
    {"periodo": "semana"},
    {"periodo": "mes"},
    {"continua": True},
    {"continua": True, **YEAR},
)
DECEMBER = (date(2026, 12, 1), date(2026, 12, 31))


class ReadingTests(unittest.TestCase):
    def test_what_is_said_besides_the_period_is_never_dropped(self):
        self.assertEqual(len(EVERY), len(set(EVERY)))
        for text in EVERY:
            for written in (text, text.upper(), f"Oi! {text}, por favor"):
                with self.subTest(text=written):
                    self.assertIs(read_when(written).time, Time.UNCLEAR)
                    self.assertIs(read_when(written, DECEMBER).time, Time.UNCLEAR)

    def test_a_weekday_beside_a_period_is_never_dropped(self):
        for day, forms in DAYS.items():
            for form in forms.split("|"):
                for joined in JOINED:
                    for period in PERIODS:
                        text = "Total de vendas " + joined.format(p=period, d=form)
                        if read_when(text).time is not Time.UNCLEAR:
                            self.fail(f"{day}: {text}")

    def test_the_forms_of_a_weekday_are_read_alike_after_another_lookup(self):
        for forms in DAYS.values():
            for form in forms.split("|"):
                for text in (f"E {form}?", f"E na {form}?", f"Só {form}", f"E de {form}?"):
                    with self.subTest(text=text):
                        self.assertIs(read_when(text, DECEMBER).time, Time.UNCLEAR)

    def test_one_period_is_still_understood(self):
        for text, expected in CLEAR.items():
            with self.subTest(text=text):
                found = read_when(text)
                if isinstance(expected, Relative):
                    self.assertEqual((found.time, found.named), (Time.NAMED, expected))
                else:
                    self.assertEqual((found.time, str(found.start), str(found.end)), (Time.DATES, *expected))

    def test_the_earlier_period_only_serves_the_same_moment(self):
        for text in ANOTHER_MOMENT:
            with self.subTest(text=text):
                self.assertIs(read_when(text, DECEMBER).time, Time.UNCLEAR)
        for text in SAME_MOMENT:
            with self.subTest(text=text):
                self.assertIs(read_when(text, DECEMBER).time, Time.NONE)


class NoLookupTests(EngineTestCase):
    def setUp(self):
        super().setUp()
        self.total = self.replace(tools, "total_of", AsyncMock())
        today = [
            NamedPeriod(nome=one, data_inicial=date(2026, 12, 24), data_final=date(2026, 12, 24)) for one in Relative
        ]
        self.replace(
            tools,
            "periods_of",
            AsyncMock(return_value=RelativePeriodsResponse(fuso="America/Sao_Paulo", periodos=today)),
        )

    async def test_an_unclear_period_never_reads_the_store(self):
        """Nem se a empresa já definiu "hoje", nem se há uma consulta anterior para continuar."""
        for text in (*EVERY, *ANOTHER_MOMENT):
            for guess in GUESSES:
                for tool, before in ((tools.TOTAL, "total"), (tools.ORDERS, "pedidos")):
                    self.turns = [kept(tool=tool, start=DECEMBER[0], end=DECEMBER[1])]
                    with self.subTest(text=text, guess=guess, tool=tool):
                        base = {**NOTHING, "continua": False, "periodo": None}
                        (whole,) = await self.lookup(tool, f"{text} ({before})", **{**base, **guess})
                        self.assertEqual(whole.kind, Kind.CLARIFY, whole.body)
        self.orders.assert_not_awaited()
        self.total.assert_not_awaited()

    async def test_the_audited_questions_say_what_to_write(self):
        for text in (*AUDITED, *WEEKDAYS):
            with self.subTest(text=text):
                (whole,) = await self.lookup(tools.TOTAL, f"{text} (total)", periodo=None, **YEAR)
                self.assertRegex(whole.body, "um período por vez.*data inicial e a final com o ano")

    async def test_a_clear_question_is_looked_up_only_as_it_was_said(self):
        for text, start, end in (
            ("Pedidos de dezembro de 2026", "2026-12-01", "2026-12-31"),
            ("Pedidos em 2026", "2026-01-01", "2026-12-31"),
            ("Pedidos de 01/12/2026", "2026-12-01", "2026-12-01"),
        ):
            right = {"data_inicial": start, "data_final": end}
            for guess in (right, *(one for one in GUESSES if one != right and "continua" not in one)):
                with self.subTest(text=text, guess=guess):
                    self.orders.reset_mock()
                    parts = await self.lookup(text=text, **{**NOTHING, "continua": False, **guess})
                    self.assertEqual(parts[-1].kind, Kind.LOOKUP if guess is right else Kind.CLARIFY, parts[-1].body)
                    if guess is right:
                        read = self.orders.await_args.args[1:3]
                        self.assertEqual(read, (date.fromisoformat(start), date.fromisoformat(end)))
                    else:
                        self.orders.assert_not_awaited()


class QuickChatTests(ChatTestCase):
    """`POST /chat`, com o SDK do modelo e o do Bling de verdade, e os dois serviços simulados."""

    async def test_an_unclear_period_never_reaches_bling(self):
        await self.connect()
        for text in EVERY:
            for name in (chat_model.LIST_ORDERS, chat_model.TOTAL_SALES):
                with self.subTest(text=text, tool=name):
                    self.assertEqual((await self.proposing(name, text))["tipo"], "periodo_necessario")
        self.assertEqual(self.fake.calls, [])

    async def test_a_clear_period_still_does(self):
        await self.connect()
        self.assertEqual((await self.proposing(chat_model.LIST_ORDERS, "Pedidos em 2026"))["tipo"], "pedidos")
        self.assertEqual(len(self.fake.calls), 1)

    async def test_what_was_not_said_never_reaches_bling(self):
        """A página, o limite, a situação e a intenção, com propostas que os trocam."""
        await self.connect()
        orders, total = chat_model.LIST_ORDERS, chat_model.TOTAL_SALES
        for name, text, more in (
            (orders, "Pedidos em 2026, 2ª página", {}),
            (orders, "Pedidos em 2026, 2ª página", {"pagina": 1}),
            (orders, "Pedidos em 2026, página dois", {}),
            (orders, "Pedidos de 1 de janeiro de 2026 a 31 de dezembro de 2026", {"limite": 1}),
            (orders, "Pedidos em 2026 que não foram cancelados", {}),
            (orders, "Pedidos, digo, o total em 2026", {}),
            (total, "Somente pedidos em 2026", {}),
            (total, "Total das canceladas de 2025, digo, em 2026", {}),
        ):
            with self.subTest(text=text, more=more):
                self.assertNotIn((await self.proposing(name, text, **more))["tipo"], ("pedidos", "total"))
        self.assertEqual(self.fake.calls, [])
        found = await self.proposing(orders, "Pedidos em 2026, 2ª página", pagina=2)
        self.assertEqual((found["tipo"], len(self.fake.calls)), ("pedidos", 1))

    async def proposing(self, name: str, text: str, **arguments) -> dict:
        more = {"pagina": None, "limite": None, **arguments} if name == chat_model.LIST_ORDERS else {}
        self.model.output = [function_call({**YEAR, **more}, name)]
        response = await self.ask(text)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()


if __name__ == "__main__":
    unittest.main()
