"""O que pode sair daqui para um buscador: poucas palavras públicas, tiradas só da mensagem de agora.

O histórico, a memória, os arquivos, os dados do Bling e a proposta do modelo nunca entram. Na dúvida, nada sai, e a
pessoa é avisada: um texto recusado custa uma frase a mais, e um dado de cliente enviado não volta.
"""

import re
from dataclasses import dataclass

from app.assistant.heard import listed
from app.assistant.phrases import fold

MOST_WORDS, MOST_CHARS = 12, 120


@dataclass(frozen=True)
class Refused:
    """Por que nada foi enviado. O motivo não repete o que foi achado."""

    why: str


PERSONAL = "a mensagem parece ter um dado pessoal (documento, telefone, e-mail, endereço ou nome de alguém)"
INTERNAL = "a mensagem fala de dados da empresa, que não saem daqui"
SECRET = "a mensagem parece ter uma senha ou uma chave de acesso"  # noqa: S105 (uma frase)
LINK = "a mensagem tem um endereço de página, e eu só pesquiso palavras"
EMPTY = "não achei o que pesquisar"

_BARE = r"\b(?:n[ao]|pela) (?:internet|web|google)\b|\bonline\b"
_VERB = (
    r"\b(?:(?:pesquis|procur|busc|consult|olh|ve(?:ja|r|rifi))\w*|faca uma (?:pesquisa|busca)|google\w*)"
    r"(?:\W+(?:para mim|por favor|ai|isso|isto|sobre|por))*\W+(?:(?:n[ao]s?|pel[ao]|em) )?"
    r"(?:internet|web|google|rede|sites?|paginas? publicas?|online)\b"
)
_ASKED = re.compile(f"{_VERB}|{_BARE}")
_LINK = re.compile(r"\bhttps?:|\bwww\.|\b[\w-]+\.(?:com|net|org|gov|br|io|info|local|internal)\b")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+")
_SECRET = re.compile(
    r"\b(?:senhas?|tokens?|api.?keys?|chaves? de (?:acesso|api)|credencia\w+|secret\w*|bearer|codigo de verificacao)\b"
    r"|\b(?:sk|pk|ghp|xox[a-z])[-_]\w{8,}"
)
_DOCUMENT = re.compile(
    r"\b(?:cpf|cnpj|rg|cnh|pis|titulo de eleitor|passaporte|cep|telefone|celular|whats\w*|e-?mail)\b"
    r"|\b\d{3}\.\d{3}\.\d{3}-?\d{2}\b|\b\d{2}\.\d{3}\.\d{3}/\d{4}-?\d{2}\b|\b\d{5}-\d{3}\b|\b\d{14}\b|\b\d{40,}\b"
    r"|\(\d{2}\)\s*\d|\b\d{2}\s+9?\d{4}[- ]\d{4}\b|\b9\d{4}-\d{4}\b|\+\d{2}\s*\d"
)
_PLACE = re.compile(r"\b(?:rua|avenida|av\.|travessa|alameda|apartamento|bairro)\s+\w+")
# “Dona Maria”, “o cliente João”, “do Sr. Fulano”: a palavra que apresenta alguém já basta.
_SOMEONE = re.compile(
    r"\b(?:clientes?|sr|sra|srs|seu|dona|senhora?|vendedor\w*|funcionari[oa]s?|colega|contato|fulan[oa])\b"
)
_INTERNAL = re.compile(
    r"\b(?:noss[oa]s?|minhas? (?:loja|empresa|vendas?|contas?)|da loja|na loja|da empresa|bling|"
    r"estoques?|saldos?|depositos?|faturamento|faturamos|vendemos|compramos|vendas?|pedidos?|orcamentos? d[eo]|"
    r"notas? fisca\w+|nf-?e|boletos?|contas? a (?:pagar|receber)|margem|margens|custos?|comiss\w+|lucros?|"
    r"fornecedor\w*|inadimplen\w+|devedor\w*)\b"
)
_AMOUNT = re.compile(r"r\$\s*[\d.,]+|\b[\d.,]+\s*(?:reais|mil reais)\b")
_FILLER = listed(
    """
    a o as os um uma uns umas de do da dos das em no na nos nas por pelo pela para pra pro com sem e ou que qual
    quais quem onde como quando quanto se me te isso isto este esta esse essa aquele aquela sobre favor porfavor
    voce pode poderia consegue gostaria queria quero preciso saber dizer diga fale mostre veja ver procure
    pesquise busque pesquisar procurar buscar acha ache achar encontre encontrar tem ter existe ha eh sao foi ser
    esta estao estava ai oi ola bom boa dia tarde noite obrigado obrigada mim eu nao sim ainda ja agora tambem
    entao
    """
)
# Uma palavra com inicial maiúscula no meio da frase. Um código (LTD09) e uma sigla (PNC) não são assim.
_PROPER = re.compile(r"(?<=[^\s.!?:;“”\"'(\n-] )[A-ZÀ-Ý][a-zà-ÿ]{2,}")
_BRANDS = listed(
    """
    electrolux brastemp consul samsung panasonic midea philco esmaltec continental bosch whirlpool mueller colormaq
    suggar britania mondial arno walita atlas dako fischer tramontina elgin gree springer carrier embraco tecumseh
    """
)
_WORD = re.compile(r"[^\W_][\w./+-]*", re.UNICODE)


def asks(message: str) -> bool:
    """Se a pessoa pediu a internet com todas as letras. “Quanto vendemos pela internet?” é uma consulta à loja."""
    said = fold(message)
    return re.search(_VERB, said) is not None or (re.search(_BARE, said) is not None and _INTERNAL.search(said) is None)


def _is_a_person(digits: str) -> bool:
    """Um CPF sem pontos, ou um celular com DDD. Um código de peça com onze dígitos pode ser recusado por engano."""
    if len(digits) != 11:
        return False
    if digits[2] == "9" and digits[0] != "0":
        return True
    numbers = [int(one) for one in digits]
    for size in (9, 10):
        total = sum(one * (size + 1 - place) for place, one in enumerate(numbers[:size]))
        if total * 10 % 11 % 10 != numbers[size]:
            return False
    return True


def public(message: str, unasked: bool = False) -> str | Refused:
    """As palavras que saem, na ordem em que foram escritas. `unasked`: a pessoa não pediu a internet.

    Os nomes da empresa, das unidades e da equipe quem confere é o banco, em `reserve_web_search`. O de um cliente sem
    nada que o apresente não tem como ser reconhecido: por isso a tela mostra o que foi enviado, e por isso, quando
    ninguém pediu a pesquisa, qualquer nome próprio que não seja uma marca conhecida a impede.
    """
    folded = fold(message)
    if _LINK.search(folded) and not _EMAIL.search(folded):
        return Refused(LINK)
    if _SECRET.search(folded):
        return Refused(SECRET)
    if _EMAIL.search(folded) or _DOCUMENT.search(folded) or _PLACE.search(folded) or _SOMEONE.search(folded):
        return Refused(PERSONAL)
    if any(_is_a_person(re.sub(r"\D", "", one)) for one in re.findall(r"\d[\d.\- ]{9,}\d", folded)):
        return Refused(PERSONAL)
    if unasked and any(fold(one) not in _BRANDS for one in _PROPER.findall(message)):
        return Refused(PERSONAL)
    # “Pesquise na internet o preço de venda” fala do mercado; “nossas vendas”, da empresa. Não se sabe: nada sai.
    asked = _AMOUNT.sub(" ", _ASKED.sub(" ", folded))
    if _INTERNAL.search(asked):
        return Refused(INTERNAL)
    words = [one.strip("./+-") for one in _WORD.findall(asked)]
    kept = list(dict.fromkeys(one for one in words if one and one not in _FILLER))
    if not any(len(one) > 2 for one in kept):
        return Refused(EMPTY)
    text = ""
    for one in kept[:MOST_WORDS]:
        if len(text) + len(one) + 1 > MOST_CHARS:
            break
        text = f"{text} {one}".strip()
    return text or Refused(EMPTY)
