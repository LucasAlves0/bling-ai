from fastapi import FastAPI

app = FastAPI(title="Bling AI API")

@app.get("/health")
async def root():
    return {"status": "OK"}