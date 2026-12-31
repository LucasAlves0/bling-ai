"""O acerto do gasto quando a resposta é cancelada."""

import asyncio
import unittest
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import patch

from app.assistant import ledger

MODEL = SimpleNamespace(provider="simulado", key="modelo", simulated=True, price=SimpleNamespace(version="1"))


class Session:
    async def scalar(self, *_):
        return None


class SettlingTests(unittest.IsolatedAsyncioTestCase):
    async def test_leaving_during_the_settling_does_not_lose_what_was_spent(self):
        begun, go, kept = asyncio.Event(), asyncio.Event(), []

        @asynccontextmanager
        async def transaction(*_):
            yield SimpleNamespace(session=Session())

        async def settle(*given):
            begun.set()
            await go.wait()
            kept.append(given[-1].usage)

        async def call():
            async with ledger.spending(None, None, None, uuid.uuid4(), MODEL, 10, 5) as spent:
                spent.usage = "contado"

        with patch.multiple(ledger, company_transaction=transaction, _settle=settle):
            answer = asyncio.create_task(call())
            await asyncio.wait_for(begun.wait(), 5)
            answer.cancel()
            await asyncio.sleep(0)
            go.set()
            with self.assertRaises(asyncio.CancelledError):
                await answer
        self.assertEqual(kept, ["contado"])


if __name__ == "__main__":
    unittest.main()
