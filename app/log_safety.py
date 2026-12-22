"""Logs das bibliotecas de MCP, HTTP e OpenAI sem mensagens brutas.

O SDK MCP pode registrar exceções com o texto original (por exemplo, o corpo de uma
resposta de token ou o state divergente). Aqui os registros dessas bibliotecas passam
por um handler próprio que escreve só o nível, o logger e o tipo da exceção.
"""

import logging
import sys
from typing import TextIO

# "client" é o nome que o SDK 2.3.0 usa em mcp/client/session.py.
SDK_LOGGERS = ("mcp", "client", "mcp_types", "httpx2", "httpcore2", "httpx", "httpcore", "openai")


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
