from fastapi import FastAPI
from app.routers import bling_auth

app = FastAPI(title="Bling AI API")
app.include_router(bling_auth.router)

@app.get("/health")
async def root():
    return {"status": "OK"}