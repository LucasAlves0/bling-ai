"""Logs sem segredos: bibliotecas de MCP, HTTP, OpenAI, banco e fila, e log de acesso do Uvicorn.

O SDK MCP pode registrar exceções com o texto original (por exemplo, o corpo de uma
resposta de token ou o state divergente). Aqui os registros dessas bibliotecas passam
por um handler próprio que escreve só o nível, o logger e o tipo da exceção.

O log de acesso perde a query string, que no callback do OAuth traz code e state.
"""

import logging
import sys
from typing import TextIO

# "client" é o nome que o SDK 2.3.0 usa em mcp/client/session.py.
_HTTP_LOGGERS = ("mcp", "client", "mcp_types", "httpx2", "httpcore2", "httpx", "httpcore", "openai")
# As mensagens do banco trazem endereço e usuário; as da fila, os argumentos das tarefas.
_DATABASE_LOGGERS = ("sqlalchemy", "psycopg", "procrastinate")
# O asyncio escreve o traceback de uma tarefa que falhou sem ninguém esperar por ela.
SDK_LOGGERS = (*_HTTP_LOGGERS, *_DATABASE_LOGGERS, "asyncio")


class RedactingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        line = f"{record.levelname}:     [{record.name}] evento registrado; detalhes omitidos"
        if record.exc_info and record.exc_info[0] is not None:
            line += f" (exceção: {record.exc_info[0].__name__})"
        return line


class _RedactingHandler(logging.StreamHandler):
    pass


def install_sdk_log_redaction(stream: TextIO | None = None) -> logging.Handler:
    """Instala (ou reinstala) o handler seguro nos loggers das bibliotecas."""
    handler = _RedactingHandler(stream or sys.stderr)
    handler.setFormatter(RedactingFormatter())
    for name in SDK_LOGGERS:
        lib_logger = logging.getLogger(name)
        for old in [h for h in lib_logger.handlers if isinstance(h, _RedactingHandler)]:
            lib_logger.removeHandler(old)
        lib_logger.addHandler(handler)
        lib_logger.setLevel(logging.WARNING)
        lib_logger.propagate = False
    return handler


class _QueryStringFilter(logging.Filter):
    """Corta a query string do caminho, terceiro argumento dos registros de acesso do Uvicorn."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple) and len(record.args) == 5:
            client, method, path, *rest = record.args
            record.args = (client, method, str(path).split("?", 1)[0], *rest)
            return True
        return False  # formato desconhecido: melhor não registrar do que expor a query string


def install_access_log_redaction() -> None:
    access_logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(item, _QueryStringFilter) for item in access_logger.filters):
        access_logger.addFilter(_QueryStringFilter())
