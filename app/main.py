from fastapi import FastAPI
from app.log_safety import install_sdk_log_redaction
from app.routers import bling_auth, chat, sales_orders

install_sdk_log_redaction()

app = FastAPI(title="Bling AI API")
app.include_router(bling_auth.router)
app.include_router(sales_orders.router)
app.include_router(chat.router)

@app.get("/health")
async def root():
    return {"status": "OK"}