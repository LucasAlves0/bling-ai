"""O que pode sair daqui para um buscador: poucas palavras públicas, tiradas só da mensagem de agora.

O histórico, a memória, os arquivos, os dados do Bling e a proposta do modelo nunca entram. Só sai o que está em uma
lista de palavras públicas, mesmo quando a pessoa pede a pesquisa: um nome não precisa ser reconhecido para ficar.

Na dúvida, nada sai, e a pessoa é avisada: um texto recusado custa uma frase a mais, e um dado enviado não volta.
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
UNKNOWN = "só envio palavras que reconheço como públicas, e as desta mensagem não bastam"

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
    r"\b(?:clientes?|sr|sra|srs|dona|senhora?|vendedor\w*|funcionari[oa]s?|colega|(?<!mau )contato|fulan[oa])\b"
    r"|\bseu (?!(?:aparelho|manual|modelo|motor|compressor|painel|display|filtro|consumo|uso|funcionamento)\b)\w"
)
_INTERNAL = re.compile(
    r"\b(?:noss[oa]s?|minhas? (?:loja|empresa|vendas?|contas?)|da loja|na loja|da empresa|bling|"
    r"estoques?|saldos?|depositos?(?! d[eo] (?:agua|gelo|sabao|amaciante|po))|faturamento|fatur(?:amos|ei|ou)|"
    r"vend(?:emos|i|eu|eram|as?)|sairam|compramos|pedidos?|"
    r"orcamentos? d[eo]|"
    r"notas? fisca\w+|nf-?e|boletos?|contas? a (?:pagar|receber)|margem|margens|custos?|comiss\w+|lucros?|"
    r"fornecedor\w*|inadimplen\w+|devedor\w*)\b"
)
_UNIT = (
    r"(?!\s*(?:mm|cm|m|v|a|w|kg|g|l|hp|cv|uf|mf|hz|psi|rpm|btus?|metros?|centimetros?|milimetros?|polegadas?|litros?|"
    r"volts?|amperes?|watts?|ohms?|graus|horas?|minutos?|dias?)\b)"
)
_AMOUNT = re.compile(
    r"r\$\s*[\d.,]+|\b[\d.,]+\s*(?:reais|mil reais)\b|\b\d[\d.]*,\d{2}\b" + _UNIT + r"|"
    r"\b(?:custa\w*|paguei|cobr\w+|sai(?:u)? (?:a|por)) \d[\d.,]*\b" + _UNIT
)
_DECIMAL = re.compile(r"\b\d{1,3},\d{1,2}(?!\d)")  # partido na vírgula, “12,50 milímetros” viraria “12 50”
_FOR = re.compile(r"\bpor \d[\d.,]*\b" + _UNIT)
_SWAPS = re.compile(r"\b(?:troc\w+|substitu\w+|equival\w+|compative\w+)\b")  # “trocar o 6203 por 6204” não é preço
# O número que vem depois é da loja, e não de uma peça: “OS 48213”, “compra nº 48213”.
_OURS = re.compile(
    r"\b(?:o\.? ?s\.?|ordem(?: de servico)?|chamado|protocolo|ticket|atendimento|visita|nf|nota|recibo|compra|venda|"
    r"cadastro|ficha|casa|apto|ap|bloco|sala|ramal|lig(?:ar|ue)(?: para| pra)?)"
    r"\s*(?:n(?:[.o]|umero)?\.?\s*)?[:#./-]?\s*"
    r"\d[\w./-]*"
)
# “A OS da lavadora LTD09 é 48213”: não se sabe qual número é da loja, e nenhum número solto sai. O artigo “os” se
# escreve igual: conta a sigla em maiúsculas, ou “a os”.
_OURS_SAID = re.compile(
    r"\bOS\b|\bO\.\s?S\.|\b(?i:nf-?(?:[cs]?-?e)?)\b|\b(?i:(?:a|as|da|das|na|nas|uma|essa|esta|minha) os|os d[aeo])\b|"
    r"\b(?i:ordem de servi[cç]o|chamado|protocolo|ticket|nota|recibo|cadastro)\b"
)
_LOOSE = re.compile(r"(?<![\w./-])(?:\d{3,}|\d{1,3}(?:\.\d{3})+)(?:[/.-]\w+)*(?!\w)")
_OUR_CODE = re.compile(
    r"(?:no?|os|nf[cs]?e?|ped|pedido|orc|oc|pv|ov)[-./]?\d{3,}(?:[-./]\d+)*"
)  # “OS-48213/26”, “NFe48213”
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
_ASIDE = re.compile(
    r"\bnao (?:sei|entend[io]|entendo|achei|achamos|encontrei|encontramos|lembro|conheco|conhecemos|"
    r"sabemos|(?:tenho|temos)(?= (?:os?|as?|uma?) )|consigo (?:achar|encontrar))\b"
)
# “E quanto custa?” e “procure de novo”: sozinhas, não dizem de que se fala.
_VAGUE = listed(
    """
    nao sem custa custam custo preco precos valor novo nova novamente mais menos outra outro outras outros mesma mesmo
    coisa peca pecas produto aparelho modelo marca informacao informacoes detalhe detalhes melhor barato assunto
    pergunta resposta serve servem
    """
)
_POINTS = re.compile(r"\b(?:ela|ele|elas|eles|del[ae]s?|nel[ae]s?|iss[oa]|isto|ess[ae]|est[ae]|aquel[ae])\b")
BRANDS = listed(
    """
    lg electrolux brastemp consul samsung panasonic midea philco esmaltec continental bosch whirlpool mueller colormaq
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
        ar frost free enche enchendo gelo choque cheiro fumaca escorre pinga goteja estala treme molha btu btus hp cv
        refrigerador lava-loucas lava-roupas micro-ondas serve compativel equivalente substitui
        """
    )
)
# O que mais uma pessoa pede à internet, sem ser um nome. Só vale quando ela pede.
_GENERAL = listed(
    """
    preco precos valor custa comprar compra venda onde loja lojas mercado marca modelo modelos fabricante
    fabricantes original originais genuino genuina paralelo paralela similar similares equivalencia
    compatibilidade substituto substituta substituicao trocar troca montar montagem desmontar desmontagem conserto
    consertar reparo reparar arrumar peca pecas lista catalogo explodida explodido vista pdf foto imagem video
    ficha especificacao especificacoes dados datasheet pnc revisao versao serve recall aviso norma normas abnt
    inmetro procel selo certificado certificacao consumo energia eficiencia energetica economia economica garantia
    fabrica assistencia autorizada autorizadas tecnica tecnico tecnicos oficial site lancamento lancamentos ano
    novo nova usado usada antigo antiga universal nacional importado importada diferenca comparar comparacao
    melhor melhores recomendado recomendada opcoes como funciona funcionamento funcao ciclo ciclos programa
    programas passo passos resolver solucao solucoes corrigir ajustar ajuste regular regulagem calibrar resetar
    reset reiniciar configurar modo botao botoes tecla teclado cabo fio fios conector chicote tomada disjuntor
    fusivel ligacao aterramento gas fluido refrigerante oleo graxa lubrificante silicone cola parafuso parafusos
    chave ferramenta ferramentas inox aluminio cobre plastico quente fria frio alto alta baixo baixa forte fraco
    grande pequeno pequena cheio vazio aberta aberto fechada fechado parado parada lento lenta rapido rapida
    externo externa interno interna superior inferior dianteiro traseiro lateral esquerdo direito
    """
)
# “erro OE”, “código dE”: só letras, e é o que se quer saber. Precisa vir em maiúscula, ou a frase diz outra coisa.
# Só os que se conhecem: “erro ANA” seria um nome.
_LETTERS = re.compile(
    r"\b(?:erros?|c[oó]digos?|falhas?)\s*:?\s+(?:d[eo]\s+(?:erro|falha)\s+)?[“\"']?([A-Za-z]{2,3})\b", re.I
)
_LETTER_CODES = listed(
    """
    oe ie ue de le fe pe te ce se ae be he cl pf dl dc lc sc hc ec hr nf nd ub tc eh ch dhe tcl sud hot
    """
)
_FRACTION = re.compile(r"[1-7]/(?:2|3|4|5|6|8|10|12|16)")  # de polegada ou de HP. Uma data dessas também é possível
_CODE = re.compile(r"[a-z]{0,5}[-./]?\d[\w./-]{0,19}")
_MOST_CODE, _MOST_DIGITS = 12, 9  # de peça ou de modelo; mais do que isso costuma ser série, pedido ou nota
_SPEAKS_ALONE = 8  # um modelo, como LTD09, diz o que é. Só algarismos, ou um código mais longo, precisam de contexto
# Uma palavra com uma letra trocada por um algarismo, ou um nome colado a um número: “302fernanda”, “joana302”.
_DISGUISED = re.compile(
    r"[a-z]*\d+(?!(?:volts?|litros?|watts?|metros?)$)[a-z]{4,}|(?=[a-z]{4})[^aeiou\d]*[aeiou][^aeiou\d]*[aeiou][a-z]*\d+"
)
_DATE = re.compile(r"\d{1,2}[/.-]\d{1,2}(?:[/.-]\d{2,4})?")
_SERIAL = re.compile(r"\b(?:n(?:umero|o|\.)? de serie|serie|serial|sn|imei|lote)\W+(?:e\W+)?[\w./-]+")
# Uma regra desta loja não está na internet: a de outra enganaria quem pergunta.
_RULES = re.compile(
    r"\b(?:prazos?|garantias?|devol\w+|reembols\w+|descontos?|politicas?|aceit\w+ troca|parcel\w+|"
    r"troc(?:a|ar|as) (?:do|da|de|o|a|um|uma) (?:produto|mercadoria|compra))\b"
)
_NONE: frozenset[str] = frozenset()
_NUMBERED = frozenset(re.findall(r"\w{3,}", fold(" ".join(PART_TYPES.values())))) | {"codigo", "peca", "pnc", "modelo"}
_THINGS = _APPLIANCES | _NUMBERED | BRANDS  # negar um aparelho ou uma peça não inverte um defeito
_LONG_ENOUGH = 40  # algarismos: uma chave de nota, inteira ou em grupos
_PHONES = ((2, 9), (2, 8), (2, 5, 4), (2, 4, 4), (2, 1, 4, 4), (5, 4))
_LIKE_A_PHONE = re.compile(r"[2-5]\d{7}")  # pode ser um telefone fixo ou uma peça: só ao lado do nome dela
_SHORT_PHONE = re.compile(r"(?<![\w./-])[2-5]\d{3}[-. ]\d{4}(?![\w/-]|\.\w)")
# Um “não” sai preso ao que ele nega, como “nao+gela”, ou nada sai: “não está mais gelando” não pode virar “gelando”,
# e “não para de gelar” é o contrário de “não gela”.
_NEVER_STOPS = re.compile(r"\b(?:nao|nunca|nem) (?:para|parou|parava|esta parando|deixa|deixou|deixava) de (\w+)")
_STOPPED = re.compile(r"\b(?:parou|para|deixou|deixa) de (\w+)")
_NOT = re.compile(r"\b(nao|nunca|nem|sem)\b(?!\+)([^.,;:!?()]*)")
_HELPING = listed(
    """
    a o ta tah tava to mais quer queria vai vem fica ficou ficando anda consegue conseguiu esta estava estao foi e eh
    ha tem tinha da dao deu faz esse isso me se nem nao direito bem quase
    """
)
_BUT = listed("mas porem porque pois so entao e")  # começa outro assunto
_JOINED = re.compile(r"(?:nao|sem)\+(?:para\+de\+)?|parou\+de\+")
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
    return any(one in BRANDS or one in _APPLIANCES or any(char.isdigit() for char in one) for one in said)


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


def _is_code(word: str, listed_ones: frozenset[str]) -> bool:
    letters = re.sub(r"[\W_]", "", word)
    most = _MOST_DIGITS if letters.isdigit() else _MOST_CODE
    if not 1 < len(letters) <= most or _DISGUISED.fullmatch(letters):
        return False
    # “Joana-302”: um nome colado a um número não vira código. Uma parte só de letras é curta, ou é conhecida.
    parts = re.split(r"[/.-]", word)
    if any(len(one) > 2 and one.isalpha() and not _is_known(one, listed_ones) for one in parts):
        return False
    if _OUR_CODE.fullmatch(word):
        return False
    return _CODE.fullmatch(word) is not None and _DATE.fullmatch(word) is None


def error_codes(message: str) -> set[str]:
    """“erro OE”, “código dE”: os códigos só de letras, como a pessoa os escreveu. Em “erro da lavadora” não há um."""
    found = set()
    for match in _LETTERS.finditer(message):
        one, after = match[1], re.match(r"\W+(\w{3,})", message[match.end() :])
        if not one[-1].isupper() or fold(one) not in _LETTER_CODES:
            continue
        shouting = after is not None and after[1].isupper()  # “ERRO DA LAVADORA”
        if not (fold(one) in _FILLER and shouting):
            found.add(fold(one))
    return found


def letter_codes(sent: str) -> set[str]:
    """Os mesmos códigos, no texto que saiu: nele, depois de “erro”, só um código tem duas ou três letras."""
    return _LETTER_CODES & {*_LETTERS.findall(sent)}


def _is_known(word: str, listed_ones: frozenset[str]) -> bool:
    if word in BRANDS:
        return True
    return all(part in listed_ones or part.removesuffix("s") in listed_ones for part in re.split(r"[/-]", word))


def _public_ones(words: list[str], unasked: bool, errors: set[str]) -> list[str]:
    """As que podem sair. Um número só vale ao lado do que ele numera: “Beltrano 48213” não diz o que é."""
    listed_ones, kept, before = _TECHNICAL if unasked else _TECHNICAL | _GENERAL, [], None
    said = [one for one in words if one not in _FILLER or one in listed_ones or one in errors]
    for place, whole in enumerate(said):
        one = _JOINED.sub("", whole)
        if one in errors or (_FRACTION.fullmatch(one) and before):
            fits = True
        elif any(char.isdigit() for char in one):
            after = said[place + 1] if place + 1 < len(said) else ""
            beside = before if before is not None else _is_known(after, listed_ones) if after else False
            letters = re.sub(r"[\W_]", "", one)
            fits = _is_code(one, listed_ones) and (beside or not (letters.isdigit() or len(letters) > _SPEAKS_ALONE))
            if _LIKE_A_PHONE.fullmatch(one) and (place == 0 or said[place - 1] not in _NUMBERED):
                fits = False
        else:
            fits = _is_known(one, listed_ones)
        if fits:
            kept.append(whole)
        before = fits
    return kept


def _is_a_swap(before: str, price: str) -> bool:
    """“trocar o 6203 por 6204”: outro número do mesmo tamanho veio antes. Em “trocar o motor por 350”, é o preço."""
    digits = len(re.sub(r"\D", "", price))
    return _SWAPS.search(before) is not None and any(len(one) == digits for one in re.findall(r"\d+", before))


def _negated(asked: str) -> tuple[str, int] | None:
    """Cada “não” preso à palavra que ele nega, e quantos ficaram. None quando o resto diria o contrário."""
    asked = _NEVER_STOPS.sub(r"nao+para+de+\1", asked)
    asked = _STOPPED.sub(r"parou+de+\1", asked)
    if re.search(r"\b(?:nao|nunca|nem) para\b", asked):  # “não para, gela demais”
        return None
    parts, at, left = [], 0, 0
    while found := _NOT.search(asked, at):
        parts.append(asked[at : found.start()])
        after = list(re.finditer(r"[\w/+-]+", found[2]))
        while after and after[0][0] in _HELPING:
            after.pop(0)
        start = found.start(2)
        said = re.split(r"[.,;:!?()]", asked[: found.start()])[-1].split()
        if not after and said and said[-1] not in ("ou", "e"):  # “gela em cima, embaixo não”
            return None
        if after and (_is_known(_JOINED.sub("", after[0][0]), _TECHNICAL | _GENERAL) or _is_code(after[0][0], _NONE)):
            word = after[0][0]
            if word.startswith("parou+"):  # “não parou de vez de gelar”
                return None
            parts.append(word if "+" in word else f"{'sem' if found[1] == 'sem' else 'nao'}+{word}")
            at = start + after[0].end()
            continue
        for one in after[1:4]:
            if one[0] in _BUT:
                break
            if one[0] in _TECHNICAL and one[0] not in _THINGS:
                return None
        at, left = start, left + bool(after)
    return "".join((*parts, asked[at:])), left


def _size(one: str) -> int:
    return one.count("+") + 1


def public(message: str, unasked: bool = False) -> str | Refused:
    return chosen(message, unasked)[0]


def chosen(message: str, unasked: bool = False) -> tuple[str | Refused, bool]:
    """As palavras que saem, na ordem em que foram escritas, e se alguma ficou. `unasked`: ninguém pediu a internet.

    Só saem palavras conhecidas, marcas e códigos com jeito de peça ou modelo. O resto fica, sem que se precise saber o
    que é: o nome de um cliente, solto na frase, não tem como ser reconhecido. Os nomes da empresa, das unidades e da
    equipe, que podem ser feitos de palavras comuns, quem confere é o banco, em `reserve_web_search`.
    """
    folded = fold(message)
    if _LINK.search(folded) and not _EMAIL.search(folded):
        return Refused(LINK), False
    if _SECRET.search(folded):
        return Refused(SECRET), False
    if _EMAIL.search(folded) or _DOCUMENT.search(folded) or _PLACE.search(folded) or _has_a_person(folded):
        return Refused(PERSONAL), False
    if _SHORT_PHONE.search(folded):
        return Refused(PERSONAL), False
    if not unasked and _SOMEONE.search(folded):
        return Refused(PERSONAL), False
    if unasked and (_MENTIONED.search(folded) or _RULES.search(folded)):  # falou da internet, e não a pediu
        return Refused(EMPTY), False
    # “Pesquise na internet o preço de venda” fala do mercado; “nossas vendas”, da empresa. Não se sabe: nada sai.
    asked, amounts = _AMOUNT.subn(" ", _BARE.sub(" ", _VERB.sub(" ", _HOUSE.sub(" ", folded))))
    for price in reversed([*_FOR.finditer(asked)]):
        if not _is_a_swap(asked[: price.start()], price[0]):
            asked, amounts = f"{asked[: price.start()]} {asked[price.end() :]}", amounts + 1
    asked, more = _DECIMAL.subn(" ", asked)
    amounts += more
    if _INTERNAL.search(asked):
        return Refused(INTERNAL), False
    asked, ours = _OURS.subn(" ", asked)
    if _OURS_SAID.search(message):
        asked, more = _LOOSE.subn(" ", asked)
        ours += more
    negated = _negated(_SERIAL.sub(" ", _ASIDE.sub(" ", asked.replace("+", " "))))  # o “+” é só nosso
    if negated is None:
        return Refused(UNKNOWN if not unasked else EMPTY), False
    asked, left = negated
    errors = error_codes(message)
    words = [word for one in _WORD.findall(asked) if (word := one.strip("./+-"))]
    kept = list(dict.fromkeys(_public_ones(words, unasked, errors)))
    if any("+de+" in one and one not in kept for one in words):  # “não para de xablau”
        return Refused(UNKNOWN if not unasked else EMPTY), False
    stayed = ours + amounts + left > 0 or any(one not in kept and one not in _FILLER for one in words)
    subject = [one for one in kept if len(one) > 2 and _JOINED.sub("", one) not in _VAGUE]
    if _POINTS.search(asked) and not names_something(asked):
        return Refused(EMPTY), False
    # Com algo que ficou, uma palavra só já não é a pergunta da pessoa.
    if len(subject) < (2 if unasked or stayed else 1):
        return Refused(UNKNOWN if stayed and not unasked else EMPTY), False
    if sum(map(_size, kept)) > MOST_WORDS:  # o código e a marca costumam vir no fim de uma pergunta longa
        first, room = set(), MOST_WORDS
        for one in sorted(kept, key=lambda one: not (one in BRANDS or any(char.isdigit() for char in one))):
            if _size(one) <= room:
                first.add(one)
                room -= _size(one)
        kept = [one for one in kept if one in first]
    text = ""
    for one in kept:
        longer = f"{text} {one.replace('+', ' ')}".strip()
        if len(longer) > MOST_CHARS or len(longer.split()) > MOST_WORDS:
            break
        text = longer
    return text, stayed
