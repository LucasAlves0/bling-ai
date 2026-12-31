"""O que o Uvicorn inicia: app.main:app. A montagem está em app/application.py."""

from app.application import create_app
from app.assistant.assembly import assemble
from app.config import (
    WebSearchSettings,
    load_access_settings,
    load_assistant_settings,
    load_bling_settings,
    load_knowledge_settings,
    load_pos_settings,
)
from app.log_safety import install_access_log_redaction, install_sdk_log_redaction

install_sdk_log_redaction()
install_access_log_redaction()

access, bling, knowledge = load_access_settings(), load_bling_settings(), load_knowledge_settings()
app = create_app(
    access,
    bling,
    pos=load_pos_settings(),
    knowledge=knowledge,
    assistant=assemble(load_assistant_settings(), access, bling, knowledge, WebSearchSettings()),
)
