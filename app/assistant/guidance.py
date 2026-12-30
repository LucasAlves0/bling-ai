"""As orientações gerais, escritas por nós. O modelo só escolhe uma pelo nome.

São as únicas respostas gerais que um modelo de verdade pode dar. Nenhuma traz preço, saldo, prazo, marca ou diz que uma
peça serve: isso ou vem de uma consulta, ou não é dito. Os textos são técnicos e simples de propósito, e quem conhece o
balcão precisa revisá-los antes do uso real.
"""

import re
from dataclasses import dataclass
from enum import StrEnum

from app.assistant.phrases import fold


@dataclass(frozen=True)
class Source:
    """De onde vem um texto geral. Uma resposta geral nunca sai sem isto, e é o que uma base futura precisa trazer."""

    name: str
    version: int
    reviewed: bool  # por quem conhece o assunto. Sem revisão, a página diz

    def shown(self) -> dict[str, object]:
        return {"nome": self.name, "versao": self.version, "revisada": self.reviewed}


OURS = Source("orientação escrita para o Teseu", 1, reviewed=False)  # só o proprietário pode dizer que foi revisada


class Topic(StrEnum):
    HELLO = "saudacao"
    ABILITIES = "o_que_faco"
    IDENTIFY = "identificar_peca"
    FITTING = "compatibilidade"
    NO_POWER = "aparelho_nao_liga"
    LEAK = "vazamento"
    NOISE = "barulho"
    DRAIN = "nao_drena_ou_nao_centrifuga"
    CLEANING = "limpeza"
    SAFETY = "seguranca"
    VOLTAGE = "tensao"
    CONFIRM = "antes_de_recomendar"


WHEN = {
    Topic.HELLO: "cumprimento ou agradecimento",
    Topic.ABILITIES: "o que o assistente faz, ou um pedido que ele não atende",
    Topic.IDENTIFY: "como achar o código ou identificar uma peça",
    Topic.FITTING: "se uma peça serve em um aparelho",
    Topic.NO_POWER: "aparelho que não liga",
    Topic.LEAK: "vazamento de água",
    Topic.NOISE: "barulho ou vibração",
    Topic.DRAIN: "lavadora que não esvazia ou não centrifuga",
    Topic.CLEANING: "limpeza de filtro, gaveta ou borracha",
    Topic.SAFETY: "cuidados antes de mexer no aparelho",
    Topic.VOLTAGE: "tensão elétrica",
    Topic.CONFIRM: "o que conferir antes de recomendar ou vender uma peça",
}

TEXTS = {
    Topic.HELLO: "Olá! Como posso ajudar? Posso consultar os dados da loja e dar orientações gerais sobre peças.",
    Topic.ABILITIES: "Eu consulto pedidos, totais e produtos da loja, conforme o seu acesso, e dou orientações gerais "
    "sobre peças. Não altero nada no Bling e não faço vendas.",
    Topic.IDENTIFY: "Procure o código gravado ou impresso na peça antiga. Se não houver, veja o modelo na etiqueta do "
    "aparelho, que costuma ficar atrás, embaixo ou na parte de dentro da porta. Uma foto e as medidas da peça antiga "
    "ajudam a comparar.",
    Topic.FITTING: "Não posso dizer se uma peça serve em um aparelho. Compare o código, as medidas, os encaixes e a "
    "tensão com os da peça antiga, e confirme o modelo na etiqueta do aparelho.",
    Topic.NO_POWER: "Comece pelo mais simples: teste a tomada com outro aparelho, confira o disjuntor e o cabo. "
    "Depois, veja se a porta ou a tampa fecha até o fim. Se nada disso resolver, procure um técnico.",
    Topic.LEAK: "Desligue o aparelho da tomada e feche a torneira. Depois, confira o aperto das mangueiras, a borracha "
    "da porta e a mangueira de saída. Água perto da parte elétrica é caso para um técnico.",
    Topic.NOISE: "Veja se o aparelho está nivelado e se há algum objeto solto por dentro. Em uma lavadora, distribua "
    "melhor as roupas. Um barulho que continua com o aparelho vazio costuma pedir a avaliação de um técnico.",
    Topic.DRAIN: "Confira se a mangueira de saída está dobrada ou entupida e limpe o filtro, se houver. Depois, "
    "veja se a tampa fecha até o fim e se as roupas estão bem distribuídas. Se continuar, procure um técnico.",
    Topic.CLEANING: "Desligue da tomada antes de limpar. Lave o filtro e a gaveta com água e uma escova macia, e passe "
    "um pano úmido na borracha. Evite produtos abrasivos e siga o manual do aparelho.",
    Topic.SAFETY: "Antes de mexer, desligue o aparelho da tomada e feche a água, se houver. Não toque em partes "
    "elétricas com as mãos molhadas. Na dúvida, ou em aparelhos a gás, chame um técnico.",
    Topic.VOLTAGE: "Confira a tensão na etiqueta do aparelho e na peça antiga: precisam ser iguais. Motor, bomba, "
    "resistência e placa costumam ter uma versão para cada tensão, com códigos diferentes. Ligar em outra tensão pode "
    "queimar a peça e é perigoso.",
    Topic.CONFIRM: "Antes de recomendar uma peça, confira: o modelo completo na etiqueta do aparelho; o PNC, o SKU ou "
    "a versão, se houver; a tensão; e o código gravado na peça antiga. Compare as medidas e os encaixes. Verifique na "
    "base técnica se ela serve naquele aparelho. Se faltar algum destes, não confirme que serve.",
}
WITH_THE_BASE = {  # quando a instalação tem a base técnica
    Topic.FITTING: "Para dizer se uma peça serve, eu consulto a base técnica. Informe o código da peça e o modelo que "
    "está na etiqueta do aparelho. Se a base não tiver esse caso, eu digo que não há prova.",
    Topic.ABILITIES: "Eu consulto pedidos, totais e produtos da loja, conforme o seu acesso. Também consulto a base "
    "técnica para dizer se uma peça serve em um aparelho, e a biblioteca da loja, com manuais e procedimentos. Não "
    "altero nada no Bling e não faço vendas.",
}
ELSE = "Não tenho uma orientação pronta sobre isso. Posso ajudar a identificar uma peça ou explicar o que eu consulto."

# Para que serve um tipo de peça, pelo nome no cadastro. Só o que vale para qualquer aparelho em que ela exista: nada de
# modelo, medida ou compatibilidade.
_PARTS: tuple[tuple[str, str], ...] = (
    (r"borrachas?|gaxetas?", "veda a porta ou a tampa, para a água ou o ar frio não escaparem"),
    (r"retentor(?:es)?", "veda a passagem de um eixo, para a água não chegar ao mecanismo"),
    (r"rolamentos?", "apoia um eixo e deixa que ele gire com pouco atrito e sem folga"),
    (r"correias?", "leva o movimento do motor até a parte que gira"),
    (r"bombas?|eletrobombas?", "retira ou circula a água do aparelho"),
    (r"resistencias?", "aquece a água, o ar ou a chapa quando recebe energia"),
    (r"termostatos?", "liga e desliga o aquecimento ou o resfriamento conforme a temperatura"),
    (r"pressostatos?", "percebe o nível da água e avisa o aparelho de quando parar de encher"),
    (r"valvulas?|eletrovalvulas?", "abre e fecha a passagem de água ou de gás"),
    (r"capacitor(?:es)?", "ajuda o motor a partir e a manter o giro"),
    (r"compressor(?:es)?", "comprime e circula o gás que resfria o aparelho"),
    (r"placas?", "comanda as funções do aparelho e recebe o que os sensores informam"),
    (r"filtros?", "retém sujeira ou fiapos, para não chegarem às outras partes"),
    (r"mangueiras?", "conduz a água na entrada, na saída ou entre partes do aparelho"),
    (r"helices?|ventoinhas?|ventilador(?:es)?", "movimenta o ar para resfriar, secar ou espalhar o calor"),
    (r"sensor(?:es)?", "mede algo, como a temperatura, e informa a placa do aparelho"),
    (r"motor(?:es)?", "transforma a energia elétrica no movimento do aparelho"),
)
PURPOSE_LIMIT = (
    "É uma orientação geral, pelo tipo da peça no cadastro. Ela não diz em qual aparelho a peça serve: confira o "
    "código e as medidas."
)


def purpose(description: str) -> str | None:
    """Para que serve uma peça com esta descrição, ou nada: um nome desconhecido não é adivinhado."""
    said = fold(description)
    found = [(place.start(), text) for shape, text in _PARTS if (place := re.search(rf"\b(?:{shape})\b", said))]
    return min(found)[1] if found else None  # o que vem primeiro no nome: “borracha do filtro” é uma borracha
