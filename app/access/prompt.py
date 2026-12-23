"""Senha digitada no terminal, sem aparecer na tela, no histórico nem na lista de processos."""

import sys
from getpass import getpass


class PromptRefused(Exception):
    """Diz por que a senha não pode ser pedida aqui."""


def ask_password(label: str) -> str:
    # Sem um terminal de verdade, o getpass mostraria o que é digitado.
    if not sys.stdin.isatty():
        raise PromptRefused("Abra um terminal para digitar a senha. Ela não é aceita por argumento nem por arquivo.")
    return getpass(f"{label}: ")


def ask_new_password() -> str:
    password = ask_password("Senha nova (15 caracteres ou mais)")
    if ask_password("Repita a senha") != password:
        raise PromptRefused("As duas senhas não são iguais. Nada foi alterado.")
    return password
