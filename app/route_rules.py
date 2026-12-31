"""Quem pode usar cada rota. A API não inicia se uma delas não estiver escrita aqui.

Quem aplica estas regras, a cada requisição, é app/routers/guard.py.

Uma tabela só, e não uma marca em cada rota, porque a documentação automática, os arquivos estáticos
e as aplicações montadas não passam pelos decoradores nem pelas dependências do FastAPI.
"""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.routing import APIRoute, iter_route_contexts
from fastapi.staticfiles import StaticFiles
from starlette.routing import Mount, Route

from app.access.permissions import Permission
from app.access.sessions import Step
from app.web import STATIC_DIR


class RouteAccess(StrEnum):
    PUBLIC = "public"
    # Outro sistema, e não uma pessoa. Quem confere a assinatura da mensagem é a própria rota.
    SIGNED = "signed"
    # Sair. Não lê a sessão antes: um código que outra aba acabou de trocar não passaria, e a função de
    # encerrar o aceita. Quem confere o código é ela, no banco. Só POST, com a origem comprovada.
    LEAVING = "leaving"
    ANY_SESSION = "any_session"  # mesmo incompleta, e só nas etapas escritas em `Rule.steps`
    READY = "ready"  # a própria conta, com a entrada concluída
    COMPANY = "company"  # na empresa escolhida, com a permissão escrita em `Rule.permission`
    DEVELOPMENT = "development"  # não existe em produção


_WITHOUT_SESSION = frozenset({RouteAccess.PUBLIC, RouteAccess.SIGNED, RouteAccess.DEVELOPMENT})


@dataclass(frozen=True)
class Rule:
    access: RouteAccess
    reason: str
    activity: bool = True  # False se a página a chama sozinha: não pode prolongar a sessão
    recent_password: bool = False
    steps: frozenset[Step] = frozenset()  # em quais etapas da entrada a rota serve
    permission: Permission | None = None  # a matriz diz quais perfis a têm (app/access/permissions.py)
    # Toda rota com sessão confere em que empresa a aba está. Uma exceção traz escrito por que ela não faz falta.
    without_context: str = ""

    def __post_init__(self) -> None:
        if not self.reason.strip():
            raise ValueError("Toda rota precisa de um motivo escrito.")
        if self.recent_password and (not self.needs_session or self.access is RouteAccess.LEAVING):
            raise ValueError("Só uma rota com sessão pode pedir a senha de novo.")
        if (self.access is RouteAccess.ANY_SESSION) != bool(self.steps):
            raise ValueError("Uma rota da entrada diz em quais etapas vale, e só ela.")
        if (self.access is RouteAccess.COMPANY) != (self.permission is not None):
            raise ValueError("Uma rota da empresa diz qual permissão exige, e só ela.")
        if self.without_context and (not self.needs_session or self.access is RouteAccess.LEAVING):
            raise ValueError("Só uma rota que lê a sessão pode dispensar o contexto.")
        if not all(step.alive for step in self.steps):
            raise ValueError("Uma etapa sem sessão aberta não dá acesso a nada.")

    @property
    def needs_session(self) -> bool:
        """Se a rota precisa passar por SessionGuard. Vale também para sair, que tem um tratamento próprio."""
        return self.access not in _WITHOUT_SESSION


def _public(reason: str) -> Rule:
    return Rule(RouteAccess.PUBLIC, reason)


def _company(permission: Permission, reason: str, *, activity: bool = True, recent_password: bool = False) -> Rule:
    return Rule(RouteAccess.COMPANY, reason, activity, recent_password, permission=permission)


def _entrance(reason: str, *steps: Step, activity: bool = True, recent_password: bool = False) -> Rule:
    return Rule(RouteAccess.ANY_SESSION, reason, activity, recent_password, frozenset(steps))


_DOCS = Rule(RouteAccess.DEVELOPMENT, "Descreve a API, sem dados")

RULES: Mapping[str, Rule] = {
    "GET /": _public("Só HTML, sem dados"),
    "GET /convite": _public("Quem recebe o link ainda não tem conta"),
    "GET /confirmar-email": _public("Só HTML; o link pode ser aberto antes de entrar"),
    "GET /novo-email": _public("Só HTML; o link pode ser aberto antes de entrar"),
    "GET /redefinir-senha": _public("Só HTML; quem esqueceu a senha não tem sessão"),
    "GET /health": _public("Só diz que o processo está vivo"),
    "GET /ready": _public("Só diz se o banco responde"),
    "POST /convites/consulta": _public("O código do link é a credencial"),
    "POST /convites/aceite": _public("O código do link é a credencial"),
    "GET /auth/bling/callback": _public("Volta do Bling, protegida pelo state de uso único"),
    "POST /eventos/bling/{origem}": Rule(RouteAccess.SIGNED, "Avisos do Bling, conferidos pela assinatura"),
    "POST /sessao": _public("Ainda não há sessão; as tentativas são limitadas por conta"),
    "POST /senha/recuperacao": _public("A resposta é a mesma para qualquer endereço"),
    "POST /senha/consulta": _public("O código do link é a credencial"),
    "POST /senha/redefinicao": _public("O código do link é a credencial, com o segundo fator de quem o tem"),
    "GET /sessao": Rule(
        RouteAccess.ANY_SESSION,
        "Diz à página quem entrou e o que falta",
        activity=False,
        steps=frozenset(step for step in Step if step.alive),
        without_context="É a rota que o informa",
    ),
    "POST /sessao/email/envio": _entrance("Pede o link que comprova o e-mail da própria conta", Step.EMAIL),
    "POST /sessao/email/confirmacao": _entrance("Usa o link na sessão da própria pessoa", Step.EMAIL),
    "POST /sessao/fator": _entrance("Apresenta o segundo fator para continuar a entrada", Step.SECOND_FACTOR),
    # Cadastrar serve a quem é obrigado, no meio da entrada, e a quem já entrou e quer aderir ou trocar.
    "POST /sessao/fator/cadastro": _entrance(
        "Mostra uma chave nova à própria pessoa, uma vez", Step.ENROLLMENT, Step.READY, recent_password=True
    ),
    "POST /sessao/fator/ativacao": _entrance(
        "O código prova que o aplicativo guardou a chave", Step.ENROLLMENT, Step.READY
    ),
    "POST /sessao/fator/codigos": Rule(
        RouteAccess.READY, "Troca os códigos de emergência da própria conta", recent_password=True
    ),
    "POST /sessao/fator/codigos/guardados": _entrance("A pessoa diz que guardou os códigos", Step.COMPANY, Step.READY),
    "POST /sessao/fator/remocao": Rule(
        RouteAccess.READY, "Remove o segundo fator de quem não é obrigado a ter", recent_password=True
    ),
    "POST /sessao/empresa": _entrance("Escolher a empresa conclui a entrada", Step.COMPANY, Step.READY),
    # Sem contar como atividade: se a senha estiver errada, a sessão não ganha tempo.
    "POST /sessao/confirmacao": _entrance(
        "A pessoa já identificada confirma", Step.ENROLLMENT, Step.COMPANY, Step.READY, activity=False
    ),
    # Também sem contar como atividade, pelo mesmo motivo.
    "POST /sessao/senha": _entrance(
        "Troca a própria senha, com a atual e o segundo fator", Step.COMPANY, Step.READY, activity=False
    ),
    "POST /sessao/nome": Rule(RouteAccess.READY, "Muda o próprio nome"),
    "POST /sessao/preferencias": Rule(RouteAccess.READY, "Guarda as próprias preferências"),
    "POST /sessao/apelido": Rule(RouteAccess.READY, "Dá um apelido à própria sessão"),
    # A página o faz sozinha ao abrir: não conta como uso.
    "POST /sessao/computador": Rule(RouteAccess.READY, "Diz o que este computador é para a pessoa", activity=False),
    "POST /sessao/computador/pedido": Rule(RouteAccess.READY, "Pede a autorização deste computador"),
    "POST /sessao/computador/remocao": Rule(RouteAccess.READY, "Retira o computador em que a pessoa está"),
    "GET /sessao/abertas": Rule(RouteAccess.READY, "As sessões da própria pessoa"),
    "POST /sessao/abertas/{id_sessao}/encerramento": Rule(RouteAccess.READY, "Encerra outra sessão da própria pessoa"),
    "GET /sessao/novo-email": Rule(RouteAccess.READY, "A troca de e-mail que a própria pessoa pediu"),
    "POST /sessao/novo-email": Rule(
        RouteAccess.READY,
        "Pede a troca do próprio e-mail, com a senha e o segundo fator recentes",
        recent_password=True,
    ),
    "POST /sessao/novo-email/confirmacao": Rule(RouteAccess.READY, "Usa o link na sessão da própria pessoa"),
    "POST /sessao/novo-email/cancelamento": Rule(RouteAccess.READY, "Desiste da troca do próprio e-mail"),
    "POST /sessao/saida": Rule(RouteAccess.LEAVING, "Encerra esta sessão"),
    "POST /sessao/saida-geral": Rule(RouteAccess.LEAVING, "Encerra todas as da pessoa, com o código atual"),
    # Gestão de acesso. O alvo e o que quem pede pode conceder são conferidos na operação, e de novo pelo banco. O que
    # amplia ou retira um acesso pede a senha recente; o que só contém um problema, como encerrar sessões, não espera.
    "POST /equipe/pessoas/consulta": _company(Permission.MANAGE_PEOPLE, "Pessoas da empresa"),
    "GET /equipe/pessoas/{id_pessoa}": _company(Permission.MANAGE_PEOPLE, "Uma pessoa da empresa"),
    "POST /equipe/pessoas/{id_pessoa}/acesso": _company(
        Permission.MANAGE_PEOPLE, "Muda perfil, unidades e permissões", recent_password=True
    ),
    "POST /equipe/pessoas/{id_pessoa}/desligamento": _company(
        Permission.MANAGE_PEOPLE, "Encerra o acesso à empresa", recent_password=True
    ),
    "POST /equipe/pessoas/{id_pessoa}/sessoes/encerramento": _company(
        Permission.MANAGE_PEOPLE, "Encerra as sessões da pessoa nesta empresa"
    ),
    "GET /equipe/convites": _company(Permission.MANAGE_PEOPLE, "Convites em aberto, sem o link"),
    "POST /equipe/convites": _company(Permission.MANAGE_PEOPLE, "Convida uma pessoa", recent_password=True),
    "POST /equipe/convites/{id_convite}/reenvio": _company(
        Permission.MANAGE_PEOPLE, "Envia outro link do mesmo convite", recent_password=True
    ),
    "POST /equipe/convites/{id_convite}/cancelamento": _company(Permission.MANAGE_PEOPLE, "Inutiliza um convite"),
    "GET /equipe/unidades": _company(Permission.MANAGE_PEOPLE, "Unidades, também para escolher onde alguém atua"),
    "POST /equipe/unidades": _company(Permission.MANAGE_UNITS, "Cria uma unidade", recent_password=True),
    "POST /equipe/unidades/{id_unidade}/nome": _company(
        Permission.MANAGE_UNITS, "Renomeia uma unidade", recent_password=True
    ),
    "POST /equipe/unidades/{id_unidade}/desativacao": _company(
        Permission.MANAGE_UNITS, "Desativa uma unidade", recent_password=True
    ),
    "GET /equipe/vinculos": _company(Permission.MANAGE_PEOPLE, "Lojas e vendedores do Bling ligados à empresa"),
    "POST /equipe/vinculos/lojas": _company(
        Permission.MANAGE_UNITS, "Liga uma loja do Bling a uma unidade", recent_password=True
    ),
    "POST /equipe/vinculos/lojas/{id_vinculo}/remocao": _company(
        Permission.MANAGE_UNITS, "Desfaz a ligação de uma loja", recent_password=True
    ),
    "POST /equipe/vinculos/depositos": _company(
        Permission.MANAGE_UNITS, "Diz de qual unidade é um depósito do Bling", recent_password=True
    ),
    "POST /equipe/vinculos/depositos/{id_vinculo}/remocao": _company(
        Permission.MANAGE_UNITS, "Desfaz a ligação de um depósito", recent_password=True
    ),
    "GET /conversas": _company(Permission.USE_CHAT, "As conversas da própria pessoa, e de mais ninguém"),
    "POST /conversas": _company(Permission.USE_CHAT, "Começa uma conversa da própria pessoa"),
    "GET /conversas/{id_conversa}": _company(Permission.USE_CHAT, "Abre uma conversa da própria pessoa"),
    "POST /conversas/{id_conversa}": _company(Permission.USE_CHAT, "Muda o título, fixa ou arquiva a própria conversa"),
    "POST /conversas/{id_conversa}/exclusao": _company(Permission.USE_CHAT, "Apaga a própria conversa"),
    "POST /conversas/{id_conversa}/perguntas": _company(Permission.USE_CHAT, "Pergunta na própria conversa"),
    "POST /conversas/{id_conversa}/perguntas/{id_pergunta}/tentativa": _company(
        Permission.USE_CHAT, "Tenta de novo a última pergunta da própria conversa"
    ),
    "POST /conversas/{id_conversa}/perguntas/{id_pergunta}/versao": _company(
        Permission.USE_CHAT, "Escolhe qual versão da resposta vale na própria conversa"
    ),
    "GET /conversas/{id_conversa}/anexos": _company(
        Permission.USE_CHAT, "A página confere sozinha a análise dos próprios arquivos", activity=False
    ),
    "POST /conversas/{id_conversa}/anexos": _company(Permission.USE_CHAT, "Envia um arquivo à própria conversa"),
    "GET /anexos/{id_anexo}/conteudo": Rule(
        RouteAccess.COMPANY,
        "Abre um arquivo próprio já analisado",
        permission=Permission.USE_CHAT,
        without_context="O navegador o abre por um link. Só lê, e o banco só o acha na empresa e na pessoa dele",
    ),
    "POST /anexos/{id_anexo}/dados": _company(Permission.USE_CHAT, "Confere os dados lidos em um arquivo próprio"),
    "POST /anexos/{id_anexo}/exclusao": _company(Permission.USE_CHAT, "Apaga um arquivo próprio"),
    "POST /conversas/respostas/{id_resposta}/parada": _company(Permission.USE_CHAT, "Para a própria resposta"),
    "POST /conversas/respostas/{id_resposta}/avaliacao": _company(Permission.USE_CHAT, "Avalia a própria resposta"),
    "GET /memoria": _company(Permission.USE_CHAT, "O que a própria pessoa mandou lembrar, e de mais ninguém"),
    "POST /memoria/situacao": _company(Permission.USE_CHAT, "Liga ou desliga a própria memória"),
    "POST /memoria/itens": _company(Permission.USE_CHAT, "Guarda algo na própria memória"),
    "POST /memoria/itens/{id_item}": _company(Permission.USE_CHAT, "Corrige um item da própria memória"),
    "POST /memoria/itens/{id_item}/exclusao": _company(Permission.USE_CHAT, "Apaga um item da própria memória"),
    "POST /memoria/exclusao": _company(Permission.USE_CHAT, "Apaga a própria memória"),
    "POST /conversa-temporaria": _company(Permission.USE_CHAT, "Pergunta sem guardar a conversa"),
    "POST /conversa-temporaria/{id_resposta}/parada": _company(
        Permission.USE_CHAT, "Para a própria resposta temporária"
    ),
    "GET /produtos": _company(Permission.VIEW_STOCK, "Procura produtos e o estoque ao alcance da pessoa"),
    "GET /produtos/situacao": _company(Permission.VIEW_STOCK, "Diz se produtos e estoque podem ser consultados"),
    "GET /sugestoes/regras": _company(Permission.CURATE, "As regras de sugestão de venda da empresa"),
    "GET /sugestoes/regras/{id_regra}/versoes": _company(Permission.CURATE, "O histórico de uma regra"),
    "POST /sugestoes/regras": _company(Permission.CURATE, "Grava o rascunho de uma regra"),
    "POST /sugestoes/regras/simulacao": _company(Permission.CURATE, "Mostra o que as regras fariam, sem avisar"),
    "POST /sugestoes/regras/{id_regra}/publicacao": _company(Permission.CURATE, "Põe uma regra em vigor"),
    "POST /sugestoes/regras/{id_regra}/pausa": _company(Permission.CURATE, "Pausa ou retoma uma regra"),
    "POST /sugestoes/regras/{id_regra}/arquivamento": _company(Permission.CURATE, "Tira uma regra de vigor"),
    "GET /aprendizado": _company(Permission.CURATE, "As análises das vendas passadas e o que está em vigor"),
    "POST /aprendizado/analises": _company(Permission.CURATE, "Pede uma análise das vendas passadas"),
    "GET /aprendizado/analises/{id_analise}": _company(Permission.CURATE, "Os pares de uma análise, em contagens"),
    "POST /aprendizado/pares/{id_par}/decisao": _company(Permission.CURATE, "Aceita, corrige ou rejeita um par"),
    "POST /aprendizado/publicacao": _company(Permission.CURATE, "Põe em vigor as decisões aceitas"),
    "POST /aprendizado/publicacao/restauracao": _company(Permission.CURATE, "Volta a uma publicação anterior"),
    "POST /aprendizado/publicacao/reversao": _company(Permission.CURATE, "Tira de vigor as regras aprendidas"),
    "GET /aprendizado/experimento": _company(Permission.CURATE, "O ensaio do experimento, com vendas inventadas"),
    "GET /base-tecnica": _company(Permission.USE_CHAT, "A situação da base técnica e os formulários de contribuição"),
    "GET /base-tecnica/busca": _company(
        Permission.USE_CHAT, "Procura registros verificados pelo código ou pelas palavras"
    ),
    "POST /base-tecnica/consulta": _company(
        Permission.USE_CHAT, "Se uma peça serve, o que a substitui ou o que é um erro. Só lê"
    ),
    "GET /base-tecnica/biblioteca": _company(Permission.USE_CHAT, "Os documentos da loja que a pessoa alcança"),
    "GET /base-tecnica/biblioteca/busca": _company(Permission.USE_CHAT, "Procura trechos nos documentos da loja"),
    "GET /base-tecnica/biblioteca/{id_documento}": _company(
        Permission.USE_CHAT, "Um documento, em trechos, com a história para quem cuida da curadoria"
    ),
    "POST /base-tecnica/biblioteca": _company(Permission.CURATE, "Põe um documento, sozinho no corpo"),
    "POST /base-tecnica/biblioteca/{id_documento}/versao": _company(Permission.CURATE, "Troca por outra versão"),
    "POST /base-tecnica/biblioteca/{id_documento}/retirada": _company(
        Permission.CURATE, "Apaga os trechos e os vetores de um documento"
    ),
    "GET /base-tecnica/candidatos": _company(Permission.CURATE, "O que ninguém verificou, separado da busca"),
    "GET /base-tecnica/contribuicoes": _company(
        Permission.USE_CHAT, "As da própria pessoa; as da empresa, para quem cuida da curadoria"
    ),
    "POST /base-tecnica/contribuicoes": _company(Permission.USE_CHAT, "Propõe um conhecimento, com a evidência"),
    "POST /base-tecnica/contribuicoes/exportacao": _company(Permission.CURATE, "As aceitas, em um arquivo para a base"),
    "POST /base-tecnica/contribuicoes/{id_contribuicao}/correcao": _company(
        Permission.USE_CHAT, "Outra versão, de quem escreveu"
    ),
    "POST /base-tecnica/contribuicoes/{id_contribuicao}/retirada": _company(
        Permission.USE_CHAT, "Desiste da própria contribuição"
    ),
    "POST /base-tecnica/contribuicoes/{id_contribuicao}/decisao": _company(
        Permission.CURATE, "Aceita, devolve ou recusa uma contribuição"
    ),
    "GET /sugestoes": _company(
        Permission.RECEIVE_RECOMMENDATIONS, "As sugestões da própria pessoa, neste computador", activity=False
    ),
    "POST /sugestoes/vistas": _company(
        Permission.RECEIVE_RECOMMENDATIONS, "A página mostrou as sugestões", activity=False
    ),
    "POST /sugestoes/{id_sugestao}/resposta": _company(
        Permission.RECEIVE_RECOMMENDATIONS, "O que a pessoa fez com a sugestão"
    ),
    "GET /sugestoes/resultados": _company(
        Permission.VIEW_OFFER_RESULTS, "O que aconteceu com as sugestões, ao alcance da pessoa"
    ),
    "GET /painel/visao": _company(Permission.VIEW_OFFER_RESULTS, "Os indicadores do que a pessoa alcança"),
    "GET /painel/saude": _company(Permission.VIEW_AUDIT, "A saúde de cada parte, em contagens e tempos"),
    "GET /painel/uso": _company(Permission.MANAGE_ASSISTANT, "O uso de IA da empresa, sem nenhum texto"),
    "POST /painel/uso/aviso": _company(Permission.MANAGE_ASSISTANT, "A partir de quanto do limite a tela avisa"),
    "GET /painel/alertas": _company(
        Permission.VIEW_OFFER_RESULTS, "Os alertas que valem agora para a pessoa", activity=False
    ),
    "POST /painel/alertas/vistos": _company(Permission.VIEW_OFFER_RESULTS, "A própria pessoa viu os alertas"),
    "GET /painel/alertas/regras": _company(Permission.MANAGE_RULES, "As regras que criam alertas"),
    "POST /painel/alertas/regras": _company(Permission.MANAGE_RULES, "Grava uma versão, ainda parada"),
    "POST /painel/alertas/regras/simulacao": _company(Permission.MANAGE_RULES, "Conta as vendas que se encaixariam"),
    "POST /painel/alertas/regras/ativacao": _company(Permission.MANAGE_RULES, "Põe uma versão em vigor"),
    "POST /painel/alertas/regras/{id_regra}/pausa": _company(Permission.MANAGE_RULES, "Para uma regra na hora"),
    "POST /painel/alertas/regras/{id_regra}/arquivamento": _company(Permission.MANAGE_RULES, "Tira uma regra da lista"),
    "POST /painel/alertas/ligacao": _company(Permission.MANAGE_RULES, "Liga ou desliga os alertas da empresa"),
    "GET /painel/controles": _company(Permission.VIEW_AUDIT, "O que está ligado e quantas mudanças houve"),
    "POST /painel/controles/avisos/desligamento": _company(
        Permission.MANAGE_UNITS, "Para de aceitar os avisos de venda do Bling", recent_password=True
    ),
    "POST /sugestoes/pausa": _company(Permission.RECEIVE_RECOMMENDATIONS, "A própria pessoa para de receber"),
    "POST /sugestoes/navegador": _company(Permission.RECEIVE_RECOMMENDATIONS, "Liga os avisos deste navegador"),
    "POST /sugestoes/navegador/desligamento": _company(
        Permission.RECEIVE_RECOMMENDATIONS, "Desliga os avisos deste navegador"
    ),
    "POST /sugestoes/navegador/{id_aviso}/recebimento": Rule(
        RouteAccess.COMPANY,
        "O navegador pergunta se ainda mostra um aviso",
        activity=False,
        permission=Permission.RECEIVE_RECOMMENDATIONS,
        without_context="Não há aba: quem pergunta é o navegador. O aviso só vale para a pessoa e a empresa dele",
    ),
    "GET /sugestoes/avaliacao": _company(Permission.VIEW_AUDIT, "O que a avaliação das vendas fez, em números"),
    "GET /sugestoes/modo": _company(Permission.RECEIVE_RECOMMENDATIONS, "Se as vendas são avaliadas"),
    "POST /sugestoes/modo": _company(Permission.MANAGE_RULES, "Liga ou desliga a avaliação das vendas"),
    "GET /operacoes": _company(Permission.VIEW_OPERATIONS, "As vendas acompanhadas ao alcance da pessoa"),
    "GET /operacoes/atualizacoes": _company(
        Permission.VIEW_OPERATIONS, "As mudanças nas vendas acompanhadas", activity=False
    ),
    "POST /operacoes/inatividade": _company(Permission.MANAGE_RULES, "Muda quando uma venda aparece como parada"),
    "POST /operacoes/{id_venda}/conferencia": _company(
        Permission.VIEW_OPERATIONS, "Pede que a venda seja lida de novo"
    ),
    "POST /equipe/vinculos/pessoas": _company(
        Permission.MANAGE_PEOPLE, "Liga um vendedor ou operador do Bling a uma pessoa", recent_password=True
    ),
    "POST /equipe/vinculos/pessoas/{id_vinculo}/remocao": _company(
        Permission.MANAGE_PEOPLE, "Desfaz a ligação de uma pessoa", recent_password=True
    ),
    "GET /equipe/computadores": _company(Permission.MANAGE_PEOPLE, "Computadores autorizados e pedidos em aberto"),
    "POST /equipe/computadores/{id_computador}/autorizacao": _company(
        Permission.MANAGE_PEOPLE, "Autoriza um computador em uma unidade", recent_password=True
    ),
    "POST /equipe/computadores/{id_computador}/remocao": _company(
        Permission.MANAGE_PEOPLE, "Retira um computador. Sem senha recente: contém um problema"
    ),
    "GET /equipe/auditoria": _company(Permission.VIEW_AUDIT, "Trilha administrativa da empresa"),
    "POST /auth/bling/connect": _company(Permission.MANAGE_BLING, "Inicia a conexão da empresa"),
    "POST /auth/bling/cancel": _company(Permission.MANAGE_BLING, "Desiste da conexão em andamento da empresa"),
    "POST /auth/bling/disconnect": _company(
        Permission.MANAGE_BLING, "Desliga a empresa do Bling", recent_password=True
    ),
    "GET /auth/bling/status": _company(Permission.MANAGE_BLING, "Situação da conexão", activity=False),
    "GET /auth/bling/tools": _company(Permission.MANAGE_BLING, "Ferramentas do Bling"),
    # A página a relê sozinha enquanto alguém conecta.
    "GET /integracoes": _company(Permission.MANAGE_BLING, "Situação da integração", activity=False),
    "POST /integracoes/bling/verificacao": _company(Permission.MANAGE_BLING, "Pergunta ao Bling se está tudo certo"),
    # Quem vê um total precisa poder ver a regra que o produziu. Mudá-la é uma decisão do proprietário.
    "GET /regras": _company(Permission.VIEW_REVENUE, "Regras de negócio da empresa e as versões antigas"),
    "POST /regras/rascunho": _company(Permission.MANAGE_RULES, "Grava o rascunho, que não vale para nada ainda"),
    "POST /regras/rascunho/descarte": _company(Permission.MANAGE_RULES, "Apaga o rascunho"),
    "POST /regras/rascunho/simulacao": _company(Permission.MANAGE_RULES, "Compara o rascunho com a regra em vigor"),
    "POST /regras/rascunho/publicacao": _company(
        Permission.MANAGE_RULES, "Muda o que conta como venda para toda a empresa", recent_password=True
    ),
    "POST /regras/{id_versao}/restauracao": _company(Permission.MANAGE_RULES, "Copia uma versão antiga ao rascunho"),
    "GET /pedidos/vendas": _company(Permission.VIEW_ORDERS, "Pedidos"),
    "GET /pedidos/vendas/situacoes": _company(Permission.VIEW_ORDERS, "Nomes das situações", activity=False),
    "GET /pedidos/vendas/total": _company(Permission.VIEW_REVENUE, "Totais"),
    "GET /pedidos/vendas/comparacao": _company(Permission.VIEW_REVENUE, "Dois períodos, pela mesma regra"),
    "GET /pedidos/vendas/periodos": _company(
        Permission.VIEW_ORDERS, "As datas de hoje, da semana e do mês, sem falar com o Bling", activity=False
    ),
    "GET /pedidos/vendas/{id_pedido}": _company(Permission.VIEW_ORDERS, "Detalhe de um pedido"),
    "GET /assistente/modelos": _company(Permission.USE_CHAT, "Os modelos que a pessoa pode escolher", activity=False),
    "GET /assistente/configuracao": _company(Permission.MANAGE_ASSISTANT, "Os modelos conhecidos e os aprovados"),
    "POST /assistente/configuracao": _company(
        Permission.MANAGE_ASSISTANT, "Decide para quem as perguntas da equipe são enviadas", recent_password=True
    ),
    "GET /assistente/pesquisa": _company(
        Permission.MANAGE_ASSISTANT, "Se a empresa pesquisa na internet, e até quanto"
    ),
    "POST /assistente/pesquisa": _company(
        Permission.MANAGE_ASSISTANT, "Decide se palavras das perguntas saem para um buscador", recent_password=True
    ),
    "GET /assistente/consumo": _company(Permission.MANAGE_ASSISTANT, "O uso e o custo estimado, sem nenhum texto"),
    "POST /assistente/desligamento": _company(
        Permission.MANAGE_ASSISTANT, "Desliga na hora. Sem senha recente: contém um problema"
    ),
    "POST /chat": _company(
        Permission.USE_CHAT, "Perguntar não dá acesso a dados: cada consulta proposta é conferida de novo"
    ),
    "GET /docs": _DOCS,
    "GET /docs/oauth2-redirect": _DOCS,
    "GET /redoc": _DOCS,
    "GET /openapi.json": _DOCS,
}

# Uma aplicação montada responde sozinha por tudo o que está abaixo dela. Só arquivos públicos.
MOUNTS: Mapping[str, Path] = {"/static": STATIC_DIR}


class RoutesNotClassified(RuntimeError):
    def __init__(self, problems: list[str]) -> None:
        self.problems = problems
        super().__init__("A API não pode iniciar (app/route_rules.py):\n  " + "\n  ".join(problems))


class RouteMap:
    """A regra de cada rota, encontrada pelo próprio objeto da rota.

    Não pelo caminho: em routers aninhados, o FastAPI mostra a uma dependência o caminho sem o prefixo.
    """

    def __init__(self) -> None:
        # Guardar a rota impede que o Python reaproveite o id dela para outro objeto.
        self._rules: dict[tuple[int, str], tuple[object, Rule]] = {}

    def add(self, route: object, method: str, rule: Rule) -> bool:
        key = id(route), method
        if key in self._rules:
            return False
        self._rules[key] = route, rule
        return True

    def find(self, route: object, method: str) -> Rule | None:
        """None para uma rota criada depois da verificação: quem confere deve recusar.

        Sem nenhuma conversão: vale exatamente o que a verificação aprovou para este método.
        """
        found = self._rules.get((id(route), method))
        return found[1] if found else None

    def __len__(self) -> int:
        return len(self._rules)


def _hidden_routes(app: FastAPI) -> Iterator[Any]:
    """As páginas de `app.frontend()`, que o FastAPI 0.165 não põe em `app.routes`.

    Único ponto do projeto que usa um nome interno do FastAPI: não há forma pública de listá-las. Se ele
    mudar, a API deixa de iniciar, em vez de ignorar uma página sem classificação.
    """
    listing = getattr(app.router, "_iter_low_priority_routes", None)
    if listing is None:
        raise RoutesNotClassified(
            ["esta versão do FastAPI guarda as rotas de outro modo: reveja _hidden_routes antes de atualizar"]
        )
    return iter(listing())


def _mount_problem(path: str, mount: Mount, mounts: Mapping[str, Path]) -> str | None:
    if path not in mounts:
        return f"{path}: aplicação montada sem classificação"
    directory = getattr(mount.app, "directory", None)
    if not isinstance(mount.app, StaticFiles) or directory is None or Path(directory) != mounts[path]:
        return f"{path}: só a pasta {mounts[path].name} pode ser montada aqui"
    return None


def check_routes(app: FastAPI, rules: Mapping[str, Rule] = RULES, mounts: Mapping[str, Path] = MOUNTS) -> RouteMap:
    """Compara a tabela com a aplicação, nos dois sentidos. Chame depois de registrar todas as rotas."""
    problems, seen, routes = [], set(), RouteMap()
    for context in iter_route_contexts(app.routes):
        route, path = context.original_route, context.path
        if isinstance(route, Mount):
            seen.add(path)
            problems.append(_mount_problem(path, route, mounts))
            continue
        if not isinstance(route, Route) or not context.methods or path is None:
            # WebSocket, domínio próprio ou algo que ainda não existe: sem tratamento, não entra.
            problems.append(f"{path or '(sem caminho)'}: rota do tipo {type(route).__name__}, sem tratamento")
            continue
        for method in sorted(context.methods):
            name = f"{method} {path}"
            # HEAD na mesma rota de GET é a mesma função, sem o corpo; o Starlette o acrescenta sozinho.
            follows_get = method == "HEAD" and "GET" in context.methods
            rule = rules.get(f"GET {path}" if follows_get else name)
            if name in seen:
                problems.append(f"{name}: registrada duas vezes, e a primeira esconde a outra")
            elif follows_get and name in rules:
                problems.append(f"{name}: é a mesma rota de GET, e não pode ter outra classificação")
            elif follows_get and rule is None:
                pass  # o problema já aparece no GET
            elif rule is None:
                problems.append(f"{name}: sem classificação")
            elif rule.access is RouteAccess.LEAVING and method != "POST":
                # A origem só é conferida em ações: um link ou uma imagem de outro site encerraria a sessão.
                problems.append(f"{name}: sair só pode ser POST")
            elif not isinstance(route, APIRoute) and rule.needs_session:
                problems.append(f"{name}: fora dos routers do FastAPI, não teria a sessão conferida")
            elif not routes.add(route, method, rule):
                problems.append(f"{name}: a mesma rota aparece com outro caminho")
            seen.add(name)
    problems += [f"{type(route).__name__}: página de app.frontend(), sem tratamento" for route in _hidden_routes(app)]
    problems += [f"{name}: classificada, mas não existe" for name in sorted({*rules, *mounts} - seen)]
    found = [problem for problem in problems if problem]
    if found:
        raise RoutesNotClassified(found)
    return routes
