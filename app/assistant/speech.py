"""O que o modelo escreve, antes de aparecer.

Um dado da loja só pode vir de uma consulta. O modelo não tem nenhum, mas pode inventar: um saldo antes de propor a
consulta, ou no lugar dela. Dizer nas orientações que ele não deve não impede, e nenhuma leitura de frases reconhece
todas as formas de afirmar. Por isso o **texto livre de um modelo de verdade nunca aparece** (`engine.py`): ele escolhe
uma consulta ou uma orientação pronta, e quem escreve é a aplicação.

O que está aqui vale para o modelo da demonstração, cujos textos são nossos:

- Se a pergunta fala da loja, nada aparece enquanto o modelo escreve. Com uma consulta, o texto é descartado.
  Sem ela, só passa o que é pergunta ou recusa; o resto dá lugar a uma frase da aplicação.
- Se pergunta se uma peça serve, o texto espera o fim, e só passa se orientar sem afirmar.
- Nas outras perguntas, o texto sai frase por frase, e para na primeira que afirmar um dado da loja.

Isto reduz o que sobra, e não prova que um texto geral esteja certo. Não abra o texto livre para um modelo de verdade
confiando nestas listas.
"""

import re
from collections.abc import Collection
from enum import Enum, auto

from app.assistant import heard
from app.assistant.context import Before
from app.assistant.phrases import fold

_STORE = re.compile(
    r"\b(?:estoques?|saldos?|precos?|quanto (?:custa|sai|e|fica|esta)|custam?|faturamento|receita|"
    r"pedidos?|vendas?|vendemos|vendeu|vendi|disponive(?:l|is)|disponibilidade|em aberto|cancelad[oa]s?)\b"
)
_HAVE = re.compile(
    r"(?:^|[.,!?;]\s*|\b(?:voces?|ai|loja|ainda|sera que|se|e)\s+)(?:tem|temos|ha|sobrou|resta)\s+"
    r"(?!como|jeito|problema|alguma? (?:problema|jeito|dica|risco|defeito)|que|risco|perigo|conserto|solucao|a ver)\w"
)
_CONTINUING = re.compile(r"^\W*(?:e|agora|so|somente|entao|continue|continua|mais|outr[ao]|na|no|nas|nos|a|o)\b")

_SENTENCE = re.compile(r"(?<=[^\d\s][.!?…])(?=\s|$)\s*|(?<=\d[.!?…])\s+|\n+")
_NUMBER = (
    r"(?:\d+(?:[.,]\d+)*|dois|duas|tres|quatro|cinco|seis|sete|oito|nove|dez|onze|doze|treze|quatorze|catorze|"
    r"quinze|dezesseis|dezessete|dezoito|dezenove|vinte|trinta|quarenta|cinquenta|sessenta|setenta|oitenta|noventa|"
    r"cem|cento|duzent[oa]s|trezent[oa]s|quinhent[oa]s|mil|meia duzia|duzias?|dezenas?|centenas?|"
    r"alguns|algumas|varios|varias|muitos|muitas|poucos|poucas|bastante|nenhum|nenhuma)"
)
# Só uma consulta sabe isto. Nenhuma cautela na mesma frase, nem uma interrogação no fim, torna aceitável.
_FACTS = re.compile(
    r"r\$|%|\b(?:reais|centavos|por cento|desconto|promocao|frete|garantia|garantid[oa]s?|a vista|parcel\w+)\b|"
    r"(?<![\d.,])\d+[.,]\d{2}(?![\d.,])|"
    rf"\b{_NUMBER} (?:\w+ )?(?:pedidos?|vendas?|unidades?|pecas?|itens|item|dess[ea]s?|dest[ea]s?|del[ea]s)\b|"
    r"\bpedido (?:n\S* )?\d|\btotal (?:de|das) vendas? (?:foi|e|esta|ficou|soma|:)|\b(?:foram|foi) vendid|"
    r"\b(?:temos|tenho|possuimos|vendemos|entregamos|cobramos|recebemos|trabalhamos com|fazemos por)\b|"
    r"\b(?:acabou|acabaram|esgotad\w+|sobr(?:ou|aram)|restam?|cheg(?:ou|aram|ando)|disponive(?:l|is))\b|"
    r"\b(?:pode (?:vender|levar|separar)|separe|na prateleira|no balcao|a loja (?:da|tem|vende|faz)|nosso|nossa)\b|"
    r"\b(?:custa|custam|sai por|sai a|fica (?:em|por) \d)\b"
)
_LIMITS = re.compile(r"\bnao (?:tenho|temos) (?:acesso|como|certeza|ess[ea]s? (?:dados?|informac\w+)|uma consulta)\b")
_AVAILABILITY = re.compile(r"\b(?:em|no|do|de|o|seu) estoque\b")
_CLAUSE = re.compile(r"[,;:]|\b(?:mas|porem|pois|porque|e|ja que)\b")
_FITS = re.compile(r"\b(?:serve[m]?|encaixam?|compative(?:l|is)|funciona[m]? (?:n[oa]s?|com|em))\b")
_CAREFUL = re.compile(
    r"\b(?:confira|confirme|verifique|compare|veja|procure|consulte|pergunte|informe|depende|talvez|pode|podem|podera|"
    r"posso|se|caso|antes|nao (?:posso|consigo|tenho como|sei|afirmo|garanto|e possivel)|sem consultar|para saber)\b"
)
_ASKS = re.compile(
    r"\b(?:informe|diga|me (?:diga|informe|passe)|qual|quais|preciso (?:do|da|de|que|saber)|"
    r"(?:ainda )?nao (?:consigo|posso|tenho (?:acesso|como|esse|essa|esses|essas|uma consulta)|faco|sei|e possivel))\b"
)

_VERDICT = re.compile(r"^\W*(?:sim|nao\b(?! (?:posso|consigo|tenho|sei|da para))|claro|com certeza|serve|pode)\b")

NOT_LOOKED = "Não consultei os dados da loja para responder, então não posso afirmar nada sobre eles."
_HELD_BACK = "Parei aqui: para falar dos dados da loja, eu preciso consultá-los."
_HINTS = (
    ("procurar_produto", "Para um produto, informe o código ou parte da descrição."),
    ("consultar_base_tecnica", "Para saber se uma peça serve, informe o código dela e o modelo do aparelho."),
    ("pesquisar_na_internet", "Para procurar em páginas públicas, comece com “pesquise na internet”."),
    ("consultar_pedidos_de_venda", "Para pedidos e totais, informe a data inicial e a final, com o ano."),
)


class Subject(Enum):
    GENERAL = auto()
    FITTING = auto()  # se uma peça serve: dá para orientar, e nunca para afirmar
    STORE = auto()  # um dado da loja, ou a possível continuação de uma consulta


def subject(message: str, before: Before) -> Subject:
    """Do que a pergunta fala. Na dúvida, da loja."""
    said = fold(message)
    if _STORE.search(said) or _HAVE.search(said) or heard.has_a_code(message):
        return Subject.STORE
    if (before.lookup is not None or before.lost) and _CONTINUING.search(said):
        return Subject.STORE
    return Subject.FITTING if _FITS.search(said) else Subject.GENERAL


def claims_store_data(sentence: str) -> bool:
    """A frase afirma preço, quantidade, estoque, venda ou compatibilidade."""
    said = _LIMITS.sub("", fold(sentence))
    if _FACTS.search(said):
        return True
    if said.rstrip().endswith("?"):
        return False
    # A cautela só vale para a parte da frase em que está: "verifique a etiqueta, mas ela serve" afirma.
    return any(
        (_AVAILABILITY.search(part) or _FITS.search(part)) and not _CAREFUL.search(part) for part in _CLAUSE.split(said)
    )


def instead(offered: Collection[str]) -> str:
    """O que a aplicação diz no lugar de um texto sem fonte, com o que esta pessoa pode consultar."""
    return " ".join([NOT_LOOKED, *(hint for tool, hint in _HINTS if tool in offered)])


def only_asks(text: str) -> bool:
    """Todas as frases perguntam ou recusam, e nenhuma traz um dado."""
    return all(
        not claims_store_data(one) and (one.rstrip().endswith("?") or _ASKS.search(fold(one)) is not None)
        for one in _sentences(text)
    )


def only_guides(text: str) -> bool:
    """Orienta sem responder “sim” ou “não”, e sem afirmar que uma peça serve."""
    return not _VERDICT.search(fold(text)) and not any(claims_store_data(one) for one in _sentences(text))


class Speech:
    """O texto de uma resposta, do que chega do modelo ao que pode aparecer."""

    def __init__(self, about: Subject) -> None:
        self._about, self._held = about, about is not Subject.GENERAL
        self._waiting, self._shown, self.stopped = "", "", False

    def hear(self, text: str) -> str:
        """O que já pode aparecer: só frases inteiras, e nenhuma depois da primeira recusada."""
        if self._held or self.stopped:
            return ""
        self._waiting += text
        *whole, self._waiting = _cut(self._waiting)
        return self._let(whole)

    def end(self) -> str:
        if self._held or self.stopped:
            return ""
        left, self._waiting = self._waiting, ""
        return self._let([left]) if left else ""

    def _let(self, sentences: list[str]) -> str:
        passed = ""
        for one in sentences:
            if claims_store_data(one):
                self.stopped = True
                break
            passed += one
        self._shown += passed
        return passed

    def said(self, text: str, offered: Collection[str]) -> tuple[str, bool]:
        """A resposta inteira, e se ela é do modelo. `text` é tudo o que ele escreveu."""
        if self._held:
            passes = only_guides if self._about is Subject.FITTING else only_asks
            return (text.strip(), True) if passes(text) else (instead(offered), False)
        if self.stopped:
            kept = self._shown.strip()
            return (f"{kept}\n\n{_HELD_BACK}" if kept else instead(offered)), False
        return text.strip(), True


def _cut(text: str) -> list[str]:
    """As frases, com o espaço do fim em cada uma. A última pode estar pela metade."""
    found, start = [], 0
    for end in _SENTENCE.finditer(text):
        if end.end() > start:
            found.append(text[start : end.end()])
            start = end.end()
    return [*found, text[start:]]


def _sentences(text: str) -> list[str]:
    return [one for one in _cut(text) if one.strip()]
