from fastapi import FastAPI

from app.database.engine import database_lifespan, install_database
from app.http_security import install_http_security
from app.log_safety import install_access_log_redaction, install_sdk_log_redaction
from app.route_rules import check_routes
from app.routers import bling_auth, chat, invitations, sales_orders
from app.web import install_web_interface

install_sdk_log_redaction()
install_access_log_redaction()

app = FastAPI(title="Bling AI API", lifespan=database_lifespan)
install_http_security(app)
install_database(app)
app.include_router(bling_auth.router)
app.include_router(sales_orders.router)
app.include_router(chat.router)
app.include_router(invitations.router)
install_web_interface(app)


@app.get("/health")
async def root():
    return {"status": "OK"}


# Por último, com todas as rotas registradas. Só confere se cada uma tem uma classificação: nenhuma
# passa a ser protegida por isto antes da entrega 4.2.2.
app.state.routes = check_routes(app)
