"""Publicações fictícias da base técnica, assinadas de novo por uma chave do teste e válidas agora."""

import base64
import hashlib
import json
import shutil
import tempfile
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from app_support import app
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from knowledge_shelf import FIXTURES
from test_answers_about_the_store import AnswerTestCase

from app.assistant.engine import ChatAssistant
from app.assistant.simulated import SimulatedProvider
from app.config import KnowledgeSettings, WorkerDatabase
from app.knowledge import contract, intake
from app.knowledge.contract import Channel, canonical

BASE_ROUTE = "/base-tecnica"


class Publisher:
    """Faz o papel da base: uma pasta por canal e uma chave que ninguém mais tem."""

    def __init__(self, root: Path) -> None:
        self.root, self.key = root, Ed25519PrivateKey.generate()

    @property
    def public(self) -> str:
        return base64.b64encode(self.key.public_key().public_bytes_raw()).decode()

    def folder(self, channel: Channel) -> Path:
        return self.root / channel.value

    def publish(
        self,
        source: str = "first",
        *,
        minutes_ago: float = 10,
        valid_for: timedelta = timedelta(days=20),
        change: Callable[[dict], None] = lambda _: None,
        key: Ed25519PrivateKey | None = None,
    ) -> uuid.UUID:
        channel = Channel.EXPLORATORY if source == "exploratory" else Channel.VERIFIED
        origin = FIXTURES / source / "snapshots" / (FIXTURES / source / "CURRENT").read_text("ascii").strip()
        content = json.loads((origin / contract.FILES[channel]).read_bytes())
        header = json.loads((origin / "manifest.json").read_bytes())
        published = datetime.now(UTC) - timedelta(minutes=minutes_ago)
        new = {
            "snapshot_id": str(uuid.uuid4()),
            "published_at_utc": published.isoformat().replace("+00:00", "Z"),
            "valid_until_utc": (published + valid_for).isoformat().replace("+00:00", "Z"),
        }
        content |= new
        change(content)
        artifact, key = canonical(content), key or self.key
        header |= {name: content[name] for name in header if name in content}
        shape = contract.Exploratory if channel is Channel.EXPLORATORY else contract.Snapshot
        header["record_counts"] = shape.model_validate_json(canonical(content)).counts()
        header |= {"artifact_sha256": hashlib.sha256(artifact).hexdigest(), "artifact_bytes": len(artifact)}
        header["key_id"] = contract.key_id(key.public_key().public_bytes_raw())
        header.pop("signature", None)
        header["signature"] = base64.b64encode(key.sign(canonical(header))).decode()
        folder = self.folder(channel)
        place = folder / "snapshots" / new["snapshot_id"]
        place.mkdir(parents=True)
        (place / contract.FILES[channel]).write_bytes(artifact)
        (place / "manifest.json").write_bytes(canonical(header))
        (folder / "CURRENT").write_text(new["snapshot_id"], "ascii")
        return uuid.UUID(new["snapshot_id"])


def without_the_namesake(content: dict) -> None:
    """Sem a peça de outra marca com o mesmo código: aí o código basta."""
    content["catalog"]["parts"].pop(3)


class KnowledgeTestCase(AnswerTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        self.publisher = Publisher(root)
        self.knowledge = self.knowledge_of()
        self.worker = self.open(WorkerDatabase)
        self.query("DELETE FROM knowledge_publications")
        self.addCleanup(self.query, "DELETE FROM knowledge_publications")
        self.use(self.knowledge)
        app.state.assistant = ChatAssistant([SimulatedProvider()], self.products, knowledge=True)

    def knowledge_of(self, **changes) -> KnowledgeSettings:
        known = {
            "enabled": True,
            "folder": self.publisher.folder(Channel.VERIFIED),
            "exploratory_folder": self.publisher.folder(Channel.EXPLORATORY),
            "keys": self.publisher.public,
            "synthetic": True,
        }
        return KnowledgeSettings(_env_file=None, **(known | changes))

    def use(self, settings: KnowledgeSettings) -> None:
        self.knowledge = settings
        changed = patch.object(app.state, "knowledge", settings)
        changed.start()
        self.addCleanup(changed.stop)

    async def refresh(self, channel: Channel = Channel.VERIFIED, **more) -> intake.Result:
        return (await intake.refresh(self.worker, self.knowledge, channel, **more))[0]

    async def published(self, source: str = "first", **more) -> uuid.UUID:
        made = self.publisher.publish(source, **more)
        channel = Channel.EXPLORATORY if source == "exploratory" else Channel.VERIFIED
        self.assertEqual(await self.refresh(channel), intake.Result.RECEIVED)
        return made

    async def got(self, tab, path: str, status: int = 200) -> dict:
        answer = await tab.get(f"{BASE_ROUTE}{path}")
        self.assertEqual(answer.status_code, status, answer.text)
        return answer.json()

    async def sent(self, tab, path: str, status: int = 200, **body) -> dict:
        answer = await tab.post(f"{BASE_ROUTE}{path}", **body)
        self.assertEqual(answer.status_code, status, answer.text)
        return answer.json()
