"""O contrato de publicação da base de conhecimento: a cópia do Teseu, a assinatura e cada recusa.

As publicações de `tests/knowledge_contract` são fictícias e foram assinadas por uma chave que não existe mais. As que
este arquivo altera são assinadas de novo por uma chave criada aqui.
"""

import base64
import hashlib
import json
import shutil
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.knowledge import contract
from app.knowledge.contract import Channel, Refused, canonical, receive

FIXTURES = Path(__file__).with_name("knowledge_contract")
TRUSTED = contract.read_public_keys((FIXTURES / "trusted-key.txt").read_text("ascii"))
FIRST_AT = datetime(2026, 12, 1, 12, tzinfo=UTC)
NOW = datetime(2026, 12, 9, 12, tzinfo=UTC)


def _plain(schema, definitions):
    """O esquema sem o que não muda o que é aceito: nomes, descrições e valores padrão."""
    if isinstance(schema, list):
        return [_plain(one, definitions) for one in schema]
    if not isinstance(schema, dict):
        return schema
    if "$ref" in schema:
        return _plain(definitions[schema["$ref"].rsplit("/", 1)[1]], definitions)
    found = {}
    for key, value in schema.items():
        if key == "properties":
            found[key] = {name: _plain(one, definitions) for name, one in value.items()}
        elif key == "const":
            found["enum"] = [value]
        elif key in {"enum", "required"}:
            found[key] = sorted(value)
        elif key not in {"title", "description", "default", "$defs"}:
            found[key] = _plain(value, definitions)
    return found


class ParityTests(unittest.TestCase):
    """Se um destes falhar, o contrato mudou: o Teseu precisa de uma versão nova, e não de um campo tolerado."""

    published = json.loads((FIXTURES / "schemas.json").read_text("utf-8"))

    def assert_same(self, name, model, **narrower):
        theirs, ours = self.published[name], model.model_json_schema()
        theirs, ours = _plain(theirs, theirs.get("$defs", {})), _plain(ours, ours.get("$defs", {}))
        for path, expected in narrower.items():
            place = ours
            for step in path.split("__"):
                place = place["properties"][step]
            self.assertEqual(place, expected)
            place.clear()
            place["type"] = "string"
        self.assertEqual(ours, theirs)

    def test_every_field_and_every_allowed_value_is_the_published_one(self):
        self.assert_same("manifest", contract.Manifest)
        # Aqui o Teseu é mais estrito: diz quais versões conhece.
        versions = {"type": "string", "enum": ["1.0.0", "1.1.0"]}
        self.assert_same("snapshot", contract.Snapshot, catalog__schema_version=versions)
        self.assert_same("exploratory", contract.Exploratory)

    def test_codes_are_normalized_as_the_base_does(self):
        self.assertEqual(contract.normalize(" 00.12-34 ab/ç"), "001234AB")


class ReceivingTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "base"
        self.key = Ed25519PrivateKey.generate()
        public = self.key.public_key().public_bytes_raw()
        self.trusted = {contract.key_id(public): public}

    def forge(self, channel=Channel.VERIFIED, *, manifest=None, source=None, **changes):
        """Uma publicação alterada e assinada de novo, como faria quem tem uma chave aceita."""
        source = source or ("first" if channel is Channel.VERIFIED else "exploratory")
        shutil.rmtree(self.root, ignore_errors=True)
        shutil.copytree(FIXTURES / source, self.root)
        folder = self.root / "snapshots" / (self.root / "CURRENT").read_text("ascii").strip()
        content = json.loads((folder / contract.FILES[channel]).read_bytes())
        header = json.loads((folder / "manifest.json").read_bytes())
        for path, value in changes.items():
            place = content
            *steps, last = path.split("__")
            for step in steps:
                place = place[int(step) if step.isdigit() else step]
            place[int(last) if last.isdigit() else last] = value
            if path in header:
                header[path] = value
        artifact = canonical(content)
        (folder / contract.FILES[channel]).write_bytes(artifact)
        header |= {"artifact_sha256": hashlib.sha256(artifact).hexdigest(), "artifact_bytes": len(artifact)}
        header |= {"key_id": next(iter(self.trusted))} | (manifest or {})
        header.pop("signature", None)
        header["signature"] = base64.b64encode(self.key.sign(canonical(header))).decode()
        (folder / "manifest.json").write_bytes(canonical(header))
        return folder

    def refusal(self, channel=Channel.VERIFIED, now=NOW, **more):
        with self.assertRaises(Refused) as refused:
            receive(self.root, channel, self.trusted, now, **{"synthetic": True} | more)
        return refused.exception.code

    def test_the_published_fixtures_are_received(self):
        first = receive(FIXTURES / "first", Channel.VERIFIED, TRUSTED, NOW, synthetic=True)
        second = receive(FIXTURES / "second", Channel.VERIFIED, TRUSTED, NOW, synthetic=True, since=FIRST_AT)
        self.assertEqual(second.content.previous_snapshot_id, first.content.snapshot_id)
        self.assertEqual(len(second.content.revocations.entity_ids), 2)
        self.assertEqual(first.content.counts()["parts"] - second.content.counts()["parts"], 1)
        self.assertEqual({first.key_id}, set(TRUSTED))
        exploratory = receive(FIXTURES / "exploratory", Channel.EXPLORATORY, TRUSTED, NOW, synthetic=True)
        self.assertEqual(exploratory.content.counts(), {"candidate": 2, "conflicting": 1, "incomplete": 1})

    def test_nothing_published_is_not_an_error(self):
        self.assertIsNone(receive(self.root, Channel.VERIFIED, self.trusted, NOW))

    def test_an_explicitly_empty_publication_is_received(self):
        empty = {"parts": [], "compatibilities": [], "equivalences": [], "error_codes": [], "document_references": []}
        content = json.loads(next((FIXTURES / "first").rglob("snapshot.json")).read_bytes())
        self.forge(
            appliance_models=[],
            technical_variants=[],
            catalog=content["catalog"] | empty,
            manifest={"record_counts": dict.fromkeys(content_counts(), 0)},
        )
        found = receive(self.root, Channel.VERIFIED, self.trusted, NOW, synthetic=True)
        self.assertEqual(set(found.content.counts().values()), {0})

    def test_only_an_accepted_key_opens_a_publication(self):
        self.forge()
        self.assertIsNotNone(receive(self.root, Channel.VERIFIED, self.trusted, NOW, synthetic=True))
        with self.assertRaisesRegex(Refused, "UNTRUSTED_KEY"):
            receive(self.root, Channel.VERIFIED, TRUSTED, NOW, synthetic=True)
        self.forge(manifest={"signature_algorithm": "HMAC-SHA256"})
        self.assertEqual(self.refusal(), "BAD_SIGNATURE")
        folder = self.forge()
        header = json.loads((folder / "manifest.json").read_bytes())
        (folder / "manifest.json").write_bytes(canonical(header | {"valid_until_utc": "2027-01-31T12:00:00Z"}))
        self.assertEqual(self.refusal(), "BAD_SIGNATURE")
        (folder / "manifest.json").write_bytes(canonical(header | {"signature": "não é base64"}))
        self.assertEqual(self.refusal(), "BAD_SIGNATURE")

    def test_a_changed_file_is_refused(self):
        folder = self.forge()
        artifact = (folder / "snapshot.json").read_bytes()
        (folder / "snapshot.json").write_bytes(artifact.replace(b"127V", b"220V", 1))
        self.assertEqual(self.refusal(), "HASH_MISMATCH")
        (folder / "snapshot.json").write_bytes(artifact[:-1])
        self.assertEqual(self.refusal(), "HASH_MISMATCH")
        (folder / "snapshot.json").unlink()
        self.assertEqual(self.refusal(), "UNREADABLE_PUBLICATION")
        for broken in (b"{", b"[]", b"[" * 100_000):
            (folder / "manifest.json").write_bytes(broken)
            self.assertEqual(self.refusal(), "UNREADABLE_PUBLICATION")

    def test_the_pointer_never_leaves_the_folder(self):
        self.forge()
        for pointer in ("../../fora", "395591da", "", "é", "0" * 200):
            (self.root / "CURRENT").write_text(pointer, "utf-8")
            self.assertEqual(self.refusal(), "INVALID_POINTER", pointer)

    def test_time_decides(self):
        self.forge()
        self.assertEqual(self.refusal(now=datetime(2026, 12, 31, 12, tzinfo=UTC)), "EXPIRED")
        self.assertEqual(self.refusal(now=FIRST_AT - timedelta(minutes=6)), "PUBLISHED_IN_THE_FUTURE")
        self.assertEqual(self.refusal(since=FIRST_AT + timedelta(seconds=1)), "ROLLBACK")
        self.assertIsNotNone(
            receive(self.root, Channel.VERIFIED, self.trusted, NOW, synthetic=True, since=FIRST_AT)
        )  # a mesma, de novo
        self.forge(valid_until_utc="2027-03-02T12:00:00Z")
        self.assertEqual(self.refusal(), "INVALID_VALIDITY")
        self.forge(Channel.EXPLORATORY, valid_until_utc="2027-01-01T12:00:00Z")
        self.assertEqual(self.refusal(Channel.EXPLORATORY), "INVALID_VALIDITY")

    def test_a_signed_publication_still_has_to_make_sense(self):
        cases = {
            "UNSUPPORTED_VERSION": {"schema_version": "2.1.0"},
            "HEADER_MISMATCH": {"manifest": {"record_counts": dict.fromkeys(content_counts(), 0)}},
            "SNAPSHOT_ID_MISMATCH": {"manifest": {"snapshot_id": "00000000-0000-4000-8000-000000000000"}},
            "ARTIFACT_TOO_LARGE": {"manifest": {"artifact_bytes": contract.MAX_BYTES + 1}},
            "SCHEMA_VIOLATION": {"um_campo_novo": True},
            "PURPOSE_MISMATCH": {"export_purpose": "internal_audit"},
        }
        for code, changes in cases.items():
            with self.subTest(code):
                self.forge(**changes)
                self.assertEqual(self.refusal(), code)
        self.forge()
        self.assertEqual(self.refusal(synthetic=False), "SYNTHETIC_FORBIDDEN")

    def test_one_record_out_of_the_rules_refuses_everything(self):
        first = json.loads(next((FIXTURES / "first").rglob("snapshot.json")).read_bytes())
        part = first["catalog"]["parts"][0]["part_id"]
        fixed = next(i for i, one in enumerate(first["catalog"]["compatibilities"]) if one["variant_voltage"] == "127V")
        cases = {
            "não verificado": {"catalog__parts__0__validation_status": "pending"},
            "modelo não verificado": {"appliance_models__0__validation_status": "needs_info"},
            "revogado presente": {"revocations": {"source_codes": [], "document_ids": [], "entity_ids": [part]}},
            "fonte revogada": {"revocations": {"source_codes": ["SYN-CONTRACT"], "document_ids": [], "entity_ids": []}},
            "sem prova": {"catalog__parts__0__provenance": []},
            "finalidade": {"catalog__export_purpose": "internal_audit"},
            "sintético não declarado": {"catalog__contains_synthetic_data": False},
            "repetido": {"catalog__parts__1__part_id": part},
            "tensão trocada": {f"catalog__compatibilities__{fixed}__variant_voltage": "220V"},
            "peça que não existe": {
                "catalog__compatibilities__0__part_id": "00000000-0000-4000-8000-000000000000",
            },
            "equivalência consigo": {
                "catalog__equivalences__0__target_part_id": first["catalog"]["equivalences"][0]["source_part_id"],
            },
            "condição que falta": {
                "catalog__equivalences__0__is_conditional": True,
                "catalog__equivalences__0__condition_details": " ",
            },
            "variante sem modelo": {"technical_variants__0__model_id": "00000000-0000-4000-8000-000000000000"},
        }
        for name, changes in cases.items():
            with self.subTest(name):
                self.forge(**changes)
                self.assertEqual(self.refusal(), "SEMANTIC_VIOLATION")

    def test_candidates_never_enter_by_the_door_of_the_verified(self):
        self.forge(Channel.EXPLORATORY)
        self.assertEqual(self.refusal(Channel.VERIFIED), "UNSUPPORTED_VERSION")
        self.forge()
        self.assertEqual(self.refusal(Channel.EXPLORATORY), "UNSUPPORTED_VERSION")
        self.forge(Channel.EXPLORATORY, records__0__confidence="verified")
        self.assertEqual(self.refusal(Channel.EXPLORATORY), "SCHEMA_VIOLATION")

    def test_keys_are_public_and_have_a_size(self):
        self.assertEqual(contract.read_public_keys(" , "), {})
        for wrong in ("não", base64.b64encode(b"curta").decode()):
            with self.assertRaises(ValueError):
                contract.read_public_keys(wrong)


def content_counts():
    return ["appliance_models", "technical_variants", "parts", "compatibilities", "equivalences", "error_codes"]


if __name__ == "__main__":
    unittest.main()
