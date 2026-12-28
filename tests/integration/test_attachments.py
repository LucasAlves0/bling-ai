"""O envio de fotos e documentos com o banco real: o que entra, de quem é e o que ninguém abre antes da análise."""

import asyncio
import unittest
import uuid
from unittest.mock import patch
from urllib.parse import quote

from access_support import BRUNO, DAVI, HUGO, identity
from app_support import app
from session_support import ANA, FABIO, A, B
from sqlalchemy import text
from starlette.requests import ClientDisconnect
from test_conversations import ConversationTestCase
from test_session_routes import Browser

from app.attachments import files, store
from app.attachments.files import FileKind
from app.config import WorkerDatabase
from app.database.errors import DatabaseFailure

PNG = b"\x89PNG\r\n\x1a\nfoto inventada"
PDF = b"%PDF-1.7\ndocumento inventado"


class AttachmentTestCase(ConversationTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        for name, value in (("attachments", True), ("uploads", asyncio.Semaphore(4))):
            changed = patch.object(app.state, name, value)
            changed.start()
            self.addCleanup(changed.stop)
        self.ana = await self.signed_in(ANA)
        self.place = await self.talk("Que peça é esta?")

    async def send(self, content=PNG, name="foto.png", *, tab=None, place=None, key=None, status=200) -> dict:
        path = f"/conversas/{place or self.place}/anexos"
        headers = {"x-anexo-chave": str(key or uuid.uuid4()), "x-anexo-nome": quote(name)}
        answer = await (tab or self.ana).upload(path, content, **headers)
        self.assertEqual(answer.status_code, status, answer.text)
        return answer.json()

    async def kept(self, tab: Browser | None = None, place=None) -> list[dict]:
        return (await (tab or self.ana).get(f"/conversas/{place or self.place}/anexos")).json()["anexos"]

    def approve(self, attachment) -> None:
        """Como se a análise tivesse terminado bem."""
        self.query("UPDATE attachments SET state = 'ready', ended_at = now() WHERE id = %s", attachment)
        self.query("UPDATE attachment_contents SET approved = true WHERE attachment_id = %s", attachment)

    def count(self) -> tuple[int, int]:
        return self.query("SELECT (SELECT count(*) FROM attachments), (SELECT count(*) FROM attachment_contents)")[0]


class SendingTests(AttachmentTestCase):
    async def test_a_file_waits_in_quarantine_and_is_served_only_after_it(self):
        found = await self.send(name="Etiqueta da máquina.PNG")
        self.assertEqual(
            (found["estado"], found["nome"], found["tamanho"]), ("em_analise", "Etiqueta da máquina.png", len(PNG))
        )
        path = f"/anexos/{found['id']}/conteudo"
        self.refused(await self.ana.get(path), 404, "nao_se_aplica")
        async with self.raw(ANA, A) as session:  # nem a API, lendo direto
            self.assertEqual(await session.scalar(text("SELECT count(*) FROM attachment_contents")), 0)
        self.approve(found["id"])
        answer = await self.ana.get(path)
        self.assertEqual((answer.content, answer.headers["content-type"]), (PNG, "image/png"))
        for name, value in (
            ("cache-control", "no-store"),
            ("x-content-type-options", "nosniff"),
            ("content-security-policy", "default-src 'none'; sandbox"),
            ("cross-origin-resource-policy", "same-origin"),
        ):
            self.assertEqual(answer.headers[name], value)
        self.assertTrue(answer.headers["content-disposition"].startswith("inline; filename*=UTF-8''Etiqueta"))
        document = await self.send(PDF, "manual.pdf")
        self.approve(document["id"])
        answer = await self.ana.get(f"/anexos/{document['id']}/conteudo")
        self.assertTrue(answer.headers["content-disposition"].startswith("attachment;"))  # nunca aberto na página

    async def test_the_kind_comes_from_the_bytes(self):
        found = await self.send(PDF, "foto.png")
        self.assertEqual((found["tipo"], found["nome"]), ("pdf", "foto.pdf"))
        for content in (b"<html><script>", b"GIF89a", b"MZ\x90", b" %PDF-1.7", b"\x89PNG", b"PK\x03\x04"):
            await self.send(content, "foto.png", status=409)
        await self.send(b"", status=409)
        with self.assertRaises(store.Refused):  # nem pulando a rota
            await store.add(
                self.database, identity(ANA), self.place, uuid.uuid4(), "a.png", FileKind.PNG, b"%PDF-1.7 falso"
            )
        self.assertEqual(self.count(), (1, 1))

    async def test_a_name_is_only_text(self):
        for given, expected in (
            ("../../etc/passwd", "passwd.png"),
            (r"C:\pasta\nota.exe", "nota.png"),
            ("foto\u202egnp.exe", "foto gnp.png"),
            ('a"b\r\nSet-Cookie: x=1.png', "a b Set-Cookie x=1.png"),
            ("...", "arquivo.png"),
            ("ç" * 300 + ".png", "ç" * 116 + ".png"),
        ):
            with self.subTest(given=given):
                found = await self.send(name=given)
                self.assertEqual(found["nome"], expected)
                await self.ana.post(f"/anexos/{found['id']}/exclusao")

    async def test_the_size_is_measured_and_not_believed(self):
        sent = 0

        async def endless():
            nonlocal sent
            while True:
                sent += 1
                yield PNG + b"x" * (1024 * 1024)

        await self.send(endless(), status=413)
        self.assertLess(sent, 14)  # parou de ler logo depois do limite
        path, headers = f"/conversas/{self.place}/anexos", {"x-anexo-chave": str(uuid.uuid4())}
        self.assertEqual(
            (await self.ana.upload(path, PNG, **headers, **{"content-length": "99999999"})).status_code, 413
        )
        self.assertEqual(self.count(), (0, 0))
        # As outras rotas continuam com o limite delas.
        for other in ("/conversas", f"/conversas/{self.place}/anexos/", f"/conversas/{self.place}/perguntas"):
            self.assertEqual((await self.ana.upload(other, b"x" * 20_000)).status_code, 413, other)

    async def test_a_slow_or_broken_transfer_leaves_nothing(self):
        async def slow():
            yield PNG
            await asyncio.sleep(5)

        with patch.object(files, "SECONDS", 0.05), patch.object(files.receive, "__defaults__", (files.MAX_BYTES, 0.05)):
            await self.send(slow(), status=408)

        async def broken():
            yield PNG
            raise ClientDisconnect

        await self.send(broken(), status=400)
        self.assertEqual(self.count(), (0, 0))
        self.assertFalse(app.state.uploads.locked())

    async def test_who_left_while_sending_stores_nothing(self):
        for change in (
            "UPDATE sessions SET ended_at = now(), end_reason = 'signed_out' WHERE user_id = %s",
            "UPDATE company_memberships SET deactivated_at = now() WHERE user_id = %s",
        ):
            tab = await self.signed_in(FABIO, A)
            place = await self.talk("Oi", who=identity(FABIO))

            async def leaving(change=change):
                yield PNG
                await asyncio.to_thread(self.query, change, FABIO)
                yield b"o resto"

            await self.send(leaving(), tab=tab, place=place, status=401)
        self.assertEqual(self.count(), (0, 0))

    async def test_repeating_returns_the_same_one(self):
        key = uuid.uuid4()
        first, *others = await asyncio.gather(*(self.send(key=key) for _ in range(4)))
        self.assertEqual({one["id"] for one in others}, {first["id"]})
        await self.send(PDF, key=key, status=409)
        self.assertEqual(self.count(), (1, 1))

    async def test_the_limits_hold_with_everything_at_once(self):
        with patch.object(app.state, "uploads", asyncio.Semaphore(20)):
            path = f"/conversas/{self.place}/anexos"
            answers = await asyncio.gather(
                *(self.ana.upload(path, PNG + bytes([n]), **{"x-anexo-chave": str(uuid.uuid4())}) for n in range(12))
            )
        self.assertEqual(sorted(one.status_code for one in answers), [200] * 5 + [409] * 7)
        grow = (
            "INSERT INTO attachments"
            " (company_id, user_id, conversation_id, request_key, name, kind, size, sha256, state, created_at)"
            " SELECT %s, %s, %s, uuidv7(), 'x', 'png', 10485760, 'x', 'quarantine', now() - interval '1 day'"
            " FROM generate_series(1, %s)"
        )
        full = await self.talk("Outra")
        self.query("DELETE FROM attachments")
        self.query(grow, A, ANA, self.place, 10)
        self.assertIn("100 MB", (await self.send(place=full, status=409))["detail"])
        self.query("DELETE FROM attachments")
        self.query(grow, A, FABIO, await self.talk("Dele", who=identity(FABIO)), 103)
        self.assertIn("empresa", (await self.send(place=full, status=409))["detail"])
        self.query("DELETE FROM attachments")
        self.query(grow.replace("interval '1 day'", "interval '1 minute'"), A, ANA, self.place, 20)
        self.query("UPDATE attachments SET size = 1")
        self.assertIn("pouco tempo", (await self.send(place=full, status=409))["detail"])

    async def test_a_full_house_answers_at_once_and_an_installation_without_analysis_refuses(self):
        with patch.object(app.state, "uploads", asyncio.Semaphore(0)):
            await self.send(status=503)
        with patch.object(app.state, "attachments", False):
            await self.send(status=503)
            self.assertIs((await self.ana.get("/assistente/modelos")).json()["anexos"], False)
        self.assertEqual(self.count(), (0, 0))


class OwnershipTests(AttachmentTestCase):
    async def test_nobody_else_reaches_a_file(self):
        """Nem o proprietário, nem o administrador, nem a mesma pessoa em outra empresa."""
        tab = await self.signed_in(FABIO, A)
        place = await self.talk("Minha", who=identity(FABIO))
        mine = await self.send(tab=tab, place=place)
        self.approve(mine["id"])
        for person, company in ((ANA, A), (HUGO, A), (BRUNO, A), (DAVI, B), (FABIO, B)):
            with self.subTest(person=person, company=company):
                other = await self.signed_in(person, company)
                self.refused(await other.get(f"/anexos/{mine['id']}/conteudo"), 404, "nao_se_aplica")
                self.assertEqual(await self.kept(other, place), [])
                await self.send(tab=other, place=place, status=404)
                self.assertEqual((await other.post(f"/anexos/{mine['id']}/exclusao")).status_code, 200)
                async with self.raw(person, company) as session:
                    for table in ("attachments", "attachment_contents"):
                        self.assertEqual(await session.scalar(text(f"SELECT count(*) FROM {table}")), 0)  # noqa: S608
        self.assertEqual(self.count(), (1, 1))
        with self.assertRaises(DatabaseFailure):  # o worker também não lê a tabela
            async with self.open(WorkerDatabase).transaction() as session:
                await session.execute(text("SELECT FROM attachment_contents"))
        for forbidden in (
            "UPDATE attachment_contents SET approved = true",
            "UPDATE attachments SET state = 'ready', ended_at = now()",
            "INSERT INTO attachment_contents SELECT * FROM attachment_contents",
        ):
            with self.assertRaises(DatabaseFailure):
                async with self.raw(FABIO, A) as session:
                    await session.execute(text(forbidden))

    async def test_a_file_goes_with_one_question_and_only_when_ready(self):
        waiting, ready = await self.send(), await self.send(PDF)
        elsewhere = await self.send(place=await self.talk("Outra"))
        for one in (ready, elsewhere):
            self.approve(one["id"])

        async def ask(*chosen):
            ids = [uuid.UUID(one["id"]) for one in chosen]
            begun = await self.ask_with(ids)
            return begun.question

        for wrong in ((waiting,), (ready, waiting), (elsewhere,), (ready, {"id": str(uuid.uuid4())})):
            with self.assertRaises(self.conflict):
                await ask(*wrong)
        question = await ask(ready)
        self.assertEqual({one["id"]: one["pergunta"] for one in await self.kept()}, {
            waiting["id"]: None, ready["id"]: str(question)
        })  # fmt: skip
        with self.assertRaises(self.conflict):
            await ask(ready)

    async def ask_with(self, ids):
        from app.assistant import conversations

        self.query("UPDATE chat_answers SET state = 'stopped', ended_at = now() WHERE state = 'running'")
        return await conversations.ask(
            self.database, identity(ANA), self.place, uuid.uuid4(), "E esta?", attachments=ids
        )

    @property
    def conflict(self):
        from app.assistant.conversations import Conflict

        return Conflict

    async def test_erasing_the_conversation_erases_the_files(self):
        one = await self.send()
        await self.send(PDF)
        self.assertEqual((await self.ana.post(f"/anexos/{one['id']}/exclusao")).status_code, 200)
        self.assertEqual((await self.ana.post(f"/anexos/{one['id']}/exclusao")).status_code, 200)  # repetir não é erro
        self.assertEqual(self.count(), (1, 1))
        await self.ana.post(f"/conversas/{self.place}/exclusao")
        self.assertEqual(self.count(), (0, 0))


if __name__ == "__main__":
    unittest.main()
