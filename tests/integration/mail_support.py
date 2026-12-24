"""O envio nos testes: na memória, pelo caminho do worker, ou no simulador do compose.yaml, por SMTP."""

import uuid

import httpx
from support import VARIABLES

from app.database.engine import Database
from app.jobs.mail import deliver
from app.mail import Mail

PUBLIC_URL = "http://bling-ai.localhost:8000"


class MemoryMailer:
    """`failure` é lançada depois de guardar a mensagem: como um servidor que caiu ao responder."""

    def __init__(self) -> None:
        self.sent: list[Mail] = []
        self.failure: Exception | None = None

    async def send(self, mail: Mail) -> None:
        self.sent.append(mail)
        if self.failure:
            raise self.failure


def code_of(mail: Mail) -> str:
    return mail.link.partition("#")[2]


async def code_for(worker: Database, message: uuid.UUID) -> str:
    """Envia de novo esta mensagem e devolve o código do link. Vazio se ela não deve mais ser enviada."""
    mailer = MemoryMailer()
    await deliver(worker, mailer, PUBLIC_URL, message, last=False)
    return code_of(mailer.sent[0]) if mailer.sent else ""


def simulator_messages(address: str) -> list[dict]:
    """O que o Mailpit recebeu para este endereço, da mais nova para a mais antiga."""
    base = f"http://127.0.0.1:{VARIABLES['MAIL_UI_PORT']}/api/v1"
    with httpx.Client(timeout=10, trust_env=False) as http:
        found = http.get(f"{base}/search", params={"query": f'to:"{address}"'}).raise_for_status().json()["messages"]
        return [http.get(f"{base}/message/{message['ID']}").raise_for_status().json() for message in found]
