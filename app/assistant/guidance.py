"""As orientações gerais, escritas por nós. O modelo só escolhe uma pelo nome.

São as únicas respostas gerais que um modelo de verdade pode dar. Nenhuma traz preço, saldo, prazo, marca ou diz que uma
peça serve: isso ou vem de uma consulta, ou não é dito. Os textos são técnicos e simples de propósito, e quem conhece o
balcão precisa revisá-los antes do uso real.
"""

from enum import StrEnum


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
    Topic.VOLTAGE: "Confira a tensão na etiqueta do aparelho e na peça antiga: precisam ser iguais. Ligar em outra "
    "tensão pode queimar a peça e é perigoso.",
}
ELSE = "Não tenho uma orientação pronta sobre isso. Posso ajudar a identificar uma peça ou explicar o que eu consulto."
