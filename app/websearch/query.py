"""O que pode sair daqui para um buscador: poucas palavras públicas, tiradas só da mensagem de agora.

O histórico, a memória, os arquivos, os dados do Bling e a proposta do modelo nunca entram. Na dúvida, nada sai, e a
pessoa é avisada: um texto recusado custa uma frase a mais, e um dado de cliente enviado não volta.
"""

import re
from dataclasses import dataclass

from app.assistant.heard import listed
from app.assistant.phrases import fold
from app.knowledge.index import CATEGORIES, PART_TYPES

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

_BARE = re.compile(r"\b(?:n[ao]|pela) (?:internet|web|google)\b|\bonline\b")
_VERB = re.compile(
    r"\b(?:pesquis(?:e|a|ar|em|ando)|procur(?:e|a|ar|em)|busc(?:a|ar)|busqu(?:e|em)|consult(?:e|a|ar|em)|"
    r"olh(?:e|a|ar|em|ada)|ve(?:ja|jam|r|rifique|rificar)?|faca uma (?:pesquisa|busca)|googl\w+)"
    r"(?:\W+(?:para mim|pra mim|por favor|ai|isso|isto|sobre|por))*\W+(?:(?:n[ao]s?|pel[ao]|em) )?"
    r"(?:internet|web|google|sites?|paginas? publicas?|online)\b"
)
_MENTIONED = re.compile(r"\b(?:internet|web|google|online|sites?)\b")
# “Não quero que pesquise na internet”: o que pode haver entre a negação e o pedido, sem ser outro assunto.
_DENIED = re.compile(
    r"\b(?:nao|sem|nem|nunca)(?: (?:quero|queria|precisa\w*|necessario|adianta|deve\w*|pode|vale|va|e|que|para|pra|"
    r"voce|usar|use|me|mais|faca|uma|pesquisa|busca))* $"
)
# “Vi na internet que ela serve” conta de onde a pessoa tirou, e não pede nada.
_ALREADY = re.compile(
    r"\b(?:vi|li|viu|leu|vimos|lemos|ach(?:ei|ou|amos)|encontr(?:ei|ou)|pesquis(?:ei|ou)|procur(?:ei|ou)|olh(?:ei|ou)|"
    r"busquei|consultei|compr(?:ei|ou|amos))\b(?:[^.!?;,]*|, *)$"
)
_HOUSE = re.compile(
    r"\b(?:n?a|com a|pela) (?:nossa )?(?:base (?:tecnica|de conhecimento)|base(?=\s*(?:$|[,.;?]|e\b|se\b))|biblioteca)"
    r"(?: da (?:loja|empresa))?\b"
)
_LINK = re.compile(r"\bhttps?:|\bwww\.|\b[\w-]+\.(?:com|net|org|gov|br|io|info|local|internal)\b")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+")
_SECRET = re.compile(
    r"\b(?:senhas?|tokens?|api.?keys?|chaves? de (?:acesso|api)|credencia\w+|secret\w*|bearer|codigo de verificacao)\b"
    r"|\b(?:sk|pk|rk|gh[a-z]|github_pat|glpat|xox[a-z])[-_][\w-]{8,}|\bakia\w{12,}|\beyj[\w-]{10,}"
    r"|\b(?=[\w-]*\d)(?=[\w-]*[a-z])[\w-]{25,}"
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
    r"estoques?|saldos?|depositos?|faturamento|fatur(?:amos|ei|ou)|vend(?:emos|i|eu|eram|as?)|sairam|compramos|pedidos?|"
    r"orcamentos? d[eo]|"
    r"notas? fisca\w+|nf-?e|boletos?|contas? a (?:pagar|receber)|margem|margens|custos?|comiss\w+|lucros?|"
    r"fornecedor\w*|inadimplen\w+|devedor\w*)\b"
)
_AMOUNT = re.compile(r"r\$\s*[\d.,]+|\b[\d.,]+\s*(?:reais|mil reais)\b")
_FILLER = listed(
    """
    a o as os um uma uns umas de do da dos das em no na nos nas por pelo pela para pra pro com e ou que qual
    quais quem onde como quando quanto se me te isso isto este esta esse essa aquele aquela sobre favor porfavor
    voce pode poderia consegue gostaria queria quero preciso saber dizer diga fale mostre veja ver procure
    pesquise busque pesquisar procurar buscar acha ache achar encontre encontrar tem ter existe ha eh sao foi ser
    esta estao estava ai oi ola bom boa dia tarde noite obrigado obrigada mim eu sim ainda ja agora tambem
    entao
    """
)
_ASIDE = re.compile(r"\bnao (?:sei|entend[io]|entendo|achei|encontrei|lembro|consigo (?:achar|encontrar))\b")
# “E quanto custa?” e “procure de novo”: sozinhas, não dizem de que se fala.
_VAGUE = listed(
    """
    nao sem custa custam custo preco precos valor novo nova novamente mais menos outra outro outras outros mesma mesmo
    coisa peca pecas produto aparelho modelo marca informacao informacoes detalhe detalhes melhor barato assunto
    pergunta resposta serve servem
    """
)
_POINTS = re.compile(r"\b(?:ela|ele|elas|eles|del[ae]s?|nel[ae]s?|iss[oa]|isto|ess[ae]|est[ae]|aquel[ae])\b")
_BRANDS = listed(
    """
    electrolux brastemp consul samsung panasonic midea philco esmaltec continental bosch whirlpool mueller colormaq
    suggar britania mondial arno walita atlas dako fischer tramontina elgin gree springer carrier embraco tecumseh
    """
)
_WORD = re.compile(r"[^\W_][\w./+-]*", re.UNICODE)
_APPLIANCES = frozenset(re.findall(r"\w{4,}", fold(" ".join(CATEGORIES.values())))) - {"agua"}
# Sem um pedido, só estas palavras, as marcas e os códigos saem. Um nome de gente não está entre elas.
_TECHNICAL = (
    _APPLIANCES
    | frozenset(re.findall(r"\w{3,}", fold(" ".join(PART_TYPES.values()))))
    | listed(
        """
        erro codigo falha defeito problema causa significa significado manual esquema eletrico eletrica diagrama teste
        testar medir medida medidas tamanho diametro largura altura capacidade peso limpar limpeza instalar instalacao
        barulho ruido vibra vibrando vazamento vaza vazando drena drenar drenagem drenando centrifuga centrifugar
        centrifugacao enxagua enxague lava lavar lavagem seca secar gela gelar gelando degelo congela aquece aquecer
        esquenta esfria liga ligar desliga desligar acende apaga pisca piscando trava travada travado abre fecha gira
        girar queima queimou queimado queimada entope entupida entupido entra sai agua gas porta tampa painel display
        luz led placa bomba motor compressor rele termico termica termostato sensor resistencia capacitor correia polia
        rolamento retentor vedacao gaxeta borracha mola suspensao amortecedor eixo cruzeta tambor cesto mangueira filtro
        valvula pressostato timer interruptor ventoinha helice evaporador condensador inverter voltagem tensao corrente
        potencia volts ampere amperes watts ohms bivolt frequencia rotacao pressao temperatura split cooktop forno
        fogao freezer frigobar adega cervejeira bebedouro climatizador coifa depurador exaustor cafeteira batedeira
        refrigerador lava-loucas lava-roupas micro-ondas serve compativel equivalente substitui
        """
    )
)
_CODE = re.compile(r"[a-z]{0,5}[-./]?\d[\w./-]{0,19}")
_DATE = re.compile(r"\d{1,2}[/.-]\d{1,2}(?:[/.-]\d{2,4})?")
_SERIAL = re.compile(r"\b(?:n(?:umero|o|\.)? de serie|serie|serial|sn|imei|lote)\W+(?:e\W+)?[\w./-]+")
# Uma regra desta loja não está na internet: a de outra enganaria quem pergunta.
_RULES = re.compile(
    r"\b(?:prazos?|garantias?|devol\w+|reembols\w+|descontos?|politicas?|aceit\w+ troca|parcel\w+|"
    r"troc(?:a|ar|as) (?:do|da|de|o|a|um|uma) (?:produto|mercadoria|compra))\b"
)
_LONG_ENOUGH = 40  # algarismos: uma chave de nota, inteira ou em grupos
_PHONES = ((2, 9), (2, 8), (2, 5, 4), (2, 4, 4), (2, 1, 4, 4), (5, 4))
_GROUPED = (*_PHONES, (3, 3, 3, 2))


def asks(message: str) -> bool:
    """Se a pessoa pediu a internet com todas as letras. “Quanto vendemos pela internet?” é uma consulta à loja."""
    said = fold(message)
    if any(_is_a_request(said, one.start()) for one in _VERB.finditer(said)):
        return True
    rest = _VERB.sub(" . ", said)  # “não pesquise na internet” não vira um pedido pelo que sobra dela
    return _INTERNAL.search(said) is None and any(_is_a_request(rest, one.start()) for one in _BARE.finditer(rest))


def _is_a_request(said: str, at: int) -> bool:
    before = re.split(r"[.!?;:,]", said[:at])[-1]
    return _DENIED.search(before) is None and _ALREADY.search(said[:at]) is None


def asks_both(message: str) -> bool:
    """“Veja na base técnica e na internet”: a internet não toma o lugar da casa."""
    return asks(message) and _HOUSE.search(fold(message)) is not None


def names_something(message: str) -> bool:
    """Se há um aparelho, uma marca ou um código: sem isso, “ela” e “isso” não dizem de que se fala."""
    said = {part for one in _WORD.findall(fold(message)) for part in (one.strip("./+-"), *re.split(r"[/-]", one))}
    return any(one in _BRANDS or one in _APPLIANCES or any(char.isdigit() for char in one) for one in said)


def _is_a_person(digits: str) -> bool:
    """CPF, celular ou fixo, com ou sem o 55 do país. Um código de peça parecido pode ser recusado por engano."""
    if len(digits) in (12, 13) and digits.startswith("55"):
        digits = digits[2:]
    if len(digits) == 9:  # um celular sem DDD: os códigos de produto que começam com 9 costumam seguir com 0 a 5
        return digits[0] == "9" and digits[1] in "6789"
    if len(digits) == 10:
        return "0" not in digits[:2] and digits[2] in "2345"
    if len(digits) != 11:
        return False
    if digits[2] == "9" and "0" not in digits[:2]:
        return True
    numbers = [int(one) for one in digits]
    for size in (9, 10):
        total = sum(one * (size + 1 - place) for place, one in enumerate(numbers[:size]))
        if total * 10 % 11 % 10 != numbers[size]:
            return False
    return True


def _has_a_person(folded: str) -> bool:
    """Cada número, e os vizinhos quando juntos têm o desenho de um documento ou telefone."""
    for run in re.findall(r"(?<![\w])\+?\(?\d[\d.()/ -]*", folded):
        groups = [found for one in run.split() if (found := re.sub(r"\D", "", one))]
        if sum(map(len, groups)) >= _LONG_ENOUGH or any(map(_is_a_person, groups)):
            return True
        sizes = [len(one) for one in groups]
        for shape in _GROUPED:
            for at in range(len(groups) - len(shape) + 1):
                if tuple(sizes[at : at + len(shape)]) == shape and _is_a_person("".join(groups[at : at + len(shape)])):
                    return True
    return False


def _is_technical(word: str) -> bool:
    if word in ("nao", "sem") or word in _BRANDS:
        return True
    if any(char.isdigit() for char in word):
        return _CODE.fullmatch(word) is not None and _DATE.fullmatch(word) is None and len(word) > 1
    return word in _TECHNICAL or all(part in _TECHNICAL for part in re.split(r"[/-]", word))


def public(message: str, unasked: bool = False) -> str | Refused:
    """As palavras que saem, na ordem em que foram escritas. `unasked`: a pessoa não pediu a internet.

    Os nomes da empresa, das unidades e da equipe quem confere é o banco, em `reserve_web_search`. O de um cliente sem
    nada que o apresente não tem como ser reconhecido: por isso a tela mostra o que foi enviado. Quando ninguém pediu a
    pesquisa, a frase não sai: só as palavras técnicas conhecidas, as marcas e os códigos que estão nela.
    """
    folded = fold(message)
    if _LINK.search(folded) and not _EMAIL.search(folded):
        return Refused(LINK)
    if _SECRET.search(folded):
        return Refused(SECRET)
    if _EMAIL.search(folded) or _DOCUMENT.search(folded) or _PLACE.search(folded) or _has_a_person(folded):
        return Refused(PERSONAL)
    if not unasked and _SOMEONE.search(folded):
        return Refused(PERSONAL)
    if unasked and (_MENTIONED.search(folded) or _RULES.search(folded)):  # falou da internet, e não a pediu
        return Refused(EMPTY)
    # “Pesquise na internet o preço de venda” fala do mercado; “nossas vendas”, da empresa. Não se sabe: nada sai.
    asked = _AMOUNT.sub(" ", _BARE.sub(" ", _VERB.sub(" ", _HOUSE.sub(" ", folded))))
    if _INTERNAL.search(asked):
        return Refused(INTERNAL)
    asked = _ASIDE.sub(" ", asked)
    if unasked:
        asked = _SERIAL.sub(" ", asked)
    words = [one.strip("./+-") for one in _WORD.findall(asked)]
    kept = list(dict.fromkeys(one for one in words if one and one not in _FILLER))
    if unasked:
        kept = [one for one in kept if _is_technical(one)]
    subject = [one for one in kept if len(one) > 2 and one not in _VAGUE]
    if not subject or (unasked and len(subject) < 2):
        return Refused(EMPTY)
    if _POINTS.search(asked) and not names_something(asked):
        return Refused(EMPTY)
    if len(kept) > MOST_WORDS:  # o código e a marca costumam vir no fim de uma pergunta longa
        first = sorted(kept, key=lambda one: not (one in _BRANDS or any(char.isdigit() for char in one)))[:MOST_WORDS]
        kept = [one for one in kept if one in first]
    text = ""
    for one in kept:
        if len(text) + len(one) + 1 > MOST_CHARS:
            break
        text = f"{text} {one}".strip()
    return text or Refused(EMPTY)
