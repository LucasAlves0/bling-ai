"""O que o Uvicorn inicia: app.main:app. A montagem está em app/application.py."""

from app.application import create_app
from app.config import load_access_settings, load_bling_settings, load_knowledge_settings, load_pos_settings
from app.log_safety import install_access_log_redaction, install_sdk_log_redaction

install_sdk_log_redaction()
install_access_log_redaction()

app = create_app(
    load_access_settings(), load_bling_settings(), pos=load_pos_settings(), knowledge=load_knowledge_settings()
)
