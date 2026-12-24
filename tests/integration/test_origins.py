"""O limite por origem: percebe muitas contas, ignora quem erra só a própria senha e nunca bloqueia o loopback."""

import asyncio
import unittest
from types import SimpleNamespace

from invitation_support import SETTINGS
from session_support import SessionTestCase

from app.access.accounts import SignInRefused, TooManyAttempts
from app.access.origins import watched

LIMITED = SETTINGS.model_copy(update={"origin_limit": 3})


def come_from(host: str | None, **headers: str) -> SimpleNamespace:
    return SimpleNamespace(client=SimpleNamespace(host=host) if host else None, headers=headers)


class OriginTests(SessionTestCase):
    async def attempt(self, host: str, subject: str, *, refused: bool = True, settings=LIMITED, **headers) -> None:
        async with watched(self.database, settings, come_from(host, **headers), subject):
            if refused:
                raise SignInRefused(0)

    async def fail(self, host: str, *subjects: str, **options) -> None:  # noqa: A003
        for subject in subjects:
            with self.assertRaises(SignInRefused):
                await self.attempt(host, subject, **options)

    async def test_many_accounts_from_one_place(self):
        await self.fail("203.0.113.7", "a", "b", "c")
        with self.assertRaises(TooManyAttempts) as caught:
            await self.attempt("203.0.113.7", "d")
        self.assertGreater(caught.exception.seconds, 800)
        await self.fail("203.0.113.8", "d")  # outro lugar continua

    async def test_one_account_never_fills_the_limit(self):
        for _ in range(6):
            await self.fail("203.0.113.7", "a")
        await self.attempt("203.0.113.7", "b", refused=False)

    async def test_success_does_not_count_and_the_limit_passes(self):
        for subject in "abcdef":
            await self.attempt("203.0.113.7", subject, refused=False)
        self.assertEqual(self.value("SELECT count(*) FROM origin_attempts"), 0)
        await self.fail("203.0.113.7", "a", "b", "c")
        self.query("UPDATE origin_attempts SET last_at = last_at - interval '15 minutes'")
        await self.attempt("203.0.113.7", "d", refused=False)

    async def test_loopback_unknown_and_disabled(self):
        for host in ("127.0.0.1", "::1", "::ffff:127.0.0.1", "testclient", None):
            await self.fail(host, *"abcdef")
        await self.fail("203.0.113.7", *"abcdef", settings=SETTINGS)
        self.assertEqual(self.value("SELECT count(*) FROM origin_attempts"), 0)

    async def test_header_does_not_change_the_origin(self):
        for number, subject in enumerate("abc"):
            await self.fail("203.0.113.7", subject, **{"x-forwarded-for": f"198.51.100.{number}"})
        with self.assertRaises(TooManyAttempts):
            await self.attempt("203.0.113.7", "d", **{"x-forwarded-for": "198.51.100.9"})

    async def test_one_house_in_ipv6(self):
        await self.fail("2001:db8:1:2::1", "a")
        await self.fail("2001:db8:1:2:ffff::9", "b")
        self.assertEqual(self.value("SELECT count(DISTINCT origin_hash) FROM origin_attempts"), 1)
        rows = self.query("SELECT origin_hash FROM origin_attempts")
        self.assertNotIn(b"2001", b"".join(bytes(row[0]) for row in rows))

    async def test_two_processes_at_once_do_not_pass_together(self):
        await self.fail("203.0.113.7", "a", "b")
        results = await asyncio.gather(
            *(self.attempt("203.0.113.7", subject) for subject in "cdefg"), return_exceptions=True
        )
        self.assertEqual(sum(isinstance(result, SignInRefused) for result in results), 1, results)

    async def test_interruption_is_not_a_refusal(self):
        for subject in "abc":
            with self.assertRaises(asyncio.CancelledError):
                async with watched(self.database, LIMITED, come_from("203.0.113.7"), subject):
                    raise asyncio.CancelledError
        with self.assertRaises(TooManyAttempts) as caught:
            await self.attempt("203.0.113.7", "d")
        self.assertLessEqual(caught.exception.seconds, 30)
        self.query("UPDATE origin_attempts SET last_at = last_at - interval '30 seconds'")
        await self.attempt("203.0.113.7", "d", refused=False)


if __name__ == "__main__":
    unittest.main()
