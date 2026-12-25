"""As frases com que a aplicação descreve o que consultou. Usadas pela conversa e pelo `POST /chat`."""

import re
import unicodedata
from datetime import date
from decimal import Decimal

from app.sales_service import SalesOrdersResponse, SalesTotalResponse


def fold(text: str) -> str:
    """Sem acentos e em minúsculas, para comparar o que a pessoa escreveu."""
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def year_was_informed(day: date, message: str) -> bool:
    """O modelo não sabe a data atual; um ano ausente da mensagem foi suposto por ele."""
    short_date = rf"\d[/.-]\d{{1,2}}[/.-]{day.year % 100:02d}(?!\d)"
    return re.search(rf"(?<!\d){day.year}(?!\d)", message) is not None or re.search(short_date, message) is not None


def br(day: date) -> str:
    return day.strftime("%d/%m/%Y")


def brl(amount: Decimal | float) -> str:
    return "R$ " + f"{Decimal(str(amount)):,.2f}".translate(str.maketrans(",.", ".,"))


def period(start: date, end: date) -> str:
    return f"em {br(start)}" if start == end else f"entre {br(start)} e {br(end)}"


def describe_page(page: SalesOrdersResponse) -> str:
    when = period(page.data_inicial, page.data_final)
    if page.quantidade:
        noun = "pedido registrado" if page.quantidade == 1 else "pedidos registrados"
        text = f"A página {page.pagina} traz {page.quantidade} {noun} {when}."
    elif page.pagina == 1:
        text = f"Não encontrei pedidos registrados {when}."
    else:
        text = f"A página {page.pagina} não tem pedidos registrados {when}."
    if page.aviso:
        return f"{text} {page.aviso}"
    if page.proxima_pagina is None:
        return text
    if page.tem_mais:
        return f"{text} Há mais pedidos na página {page.proxima_pagina}."
    return f"{text} O Bling não informou se há mais pedidos; confira a página {page.proxima_pagina}."


def _counted(total: SalesTotalResponse) -> str:
    """Quais pedidos a regra somou, no singular ou no plural."""
    names, one = total.criterios.situacoes, total.quantidade == 1
    if names == ["Atendido"]:
        return "pedido atendido" if one else "pedidos atendidos"
    listed = " ou ".join(f"“{name}”" for name in names)
    return f"{'pedido' if one else 'pedidos'} em {listed}"


def describe_total(total: SalesTotalResponse) -> str:
    when = period(total.data_inicial, total.data_final)
    numbers = f"{total.quantidade} {_counted(total)} {when}, somando {brl(total.valor)}"
    if total.completo:
        return f"{'Foi' if total.quantidade == 1 else 'Foram'} {numbers}."
    return (
        f"Cálculo incompleto: {total.motivo_incompleto} Até a falha, contei {numbers}. Não use como total do período."
    )
