"""Regras das senhas, custo do cálculo, limites e prazos, sem banco."""

import asyncio
import io
import threading
import traceback
import unittest
from unittest.mock import patch

from argon2 import PasswordHasher, extract_parameters

from app.access import passwords, prompt
from app.access.accounts import InvalidEmail, normalize_email
from app.access.passwords import PasswordRejected, PasswordsBusy, check_policy
from app.access.tokens import hash_token, new_token
from app.config import AccessConfigurationError, AccessSettings, load_access_settings

CONTEXT = "ana.exemplo@demo.example", "Ana Exemplo da Silva", "Peças Aurora do Centro"
CHEAP = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)


class PolicyTests(unittest.TestCase):
    def refused(self, password: str, reason: str) -> None:
        with self.subTest(password=ascii(password)):
            with self.assertRaisesRegex(PasswordRejected, reason) as caught:
                check_policy(password, *CONTEXT)
            shown = "".join(traceback.format_exception(caught.exception))
            self.assertNotIn(password, shown)

    def test_length_counts_characters_and_nothing_is_cut(self):
        self.refused("a b c d e f g ", "pelo menos 15")  # 14
        self.assertEqual(len(check_policy("a b c d e f g h")), 15)
        long = "frase longa com 64 caracteres ou mais, sem nenhum corte no final!"
        self.assertGreaterEqual(len(long), 64)
        self.assertEqual(check_policy(long), long)
        self.refused("ab c" * 32 + "x", "no máximo 128")
        # Quinze símbolos de quatro bytes são quinze caracteres.
        check_policy("🔑🚪🪟🧰🔧🔩🪛🧲🧪🧯🧵🧶🪡🧷🧹")

    def test_no_composition_rule_and_spaces_and_unicode_are_kept(self):
        for password in ("cavalo bateria grampo", "  com espaços nas pontas  ", "829374650192837", "ação é reação já"):
            self.assertEqual(check_policy(password, *CONTEXT), password)

    def test_same_password_typed_on_another_keyboard(self):
        composed, decomposed = "coração valente 9", "corac\u0327a\u0303o valente 9"
        self.assertEqual(check_policy(decomposed), composed)
        with patch.object(passwords, "_HASHER", CHEAP):
            self.assertTrue(passwords._matches(passwords.compute_hash(composed), decomposed))

    def test_predictable_passwords(self):
        for password in ("a" * 15, "abcabcabcabcabc", "123456789012345", "qwertyuiopasdfgh", "zyxwvutsrqponmlk"):
            self.refused(password, "repetição ou sequência")
        for password in (
            "password12345678",
            "Senha!123456789",
            "corinthians2026",
            "P@ssw0rd1234567",
            "deusnocomando 1",
        ):
            self.refused(password, "muito usada")
        self.refused("superman superman", "repetição ou sequência")

    def test_known_list_has_a_source_and_only_what_the_policy_uses(self):
        with patch("socket.socket", side_effect=AssertionError("a política nunca usa a rede")):
            for password in ("Dragon!2024 !!!!", "football1234567", "1qazxsw23edcvfr4"):
                self.refused(password, "muito usada")
        lines = passwords.KNOWN.read_text(encoding="utf-8").splitlines()
        self.assertRegex("\n".join(lines[:3]), r"zxcvbn 4.5.0[\s\S]*Licença MIT")
        words = lines[3:]
        self.assertEqual(words, sorted(set(words)))
        self.assertGreater(len(words), 20_000)
        useless = [word for word in words if len(word) < 15 and passwords.core_of(word) != word]
        self.assertEqual(useless, [])

    def test_personal_data_only_matters_as_the_whole_password(self):
        for password in (CONTEXT[0], CONTEXT[1], "ana exemplo da silva!", "pecas aurora", "PEÇAS AURORA DO CENTRO"):
            if len(password) >= 15:
                self.refused(password, "não pode ser o seu e-mail")
        for password in ("Ana Exemplo gosta de uva", "senha do cofre azul", "Peças Aurora abre às 9"):
            self.assertEqual(check_policy(password, *CONTEXT), password)

    def test_text_that_cannot_be_stored(self):
        self.refused("metade \ud800 de um símbolo", "não pode ser usado")


class HashTests(unittest.IsolatedAsyncioTestCase):
    def test_cost_is_above_the_recommended_minimum(self):
        used = extract_parameters(passwords.compute_hash("cavalo bateria grampo"))
        self.assertEqual((used.type.name, used.memory_cost, used.time_cost, used.parallelism), ("ID", 65536, 3, 1))
        self.assertTrue(used.memory_cost >= 19 * 1024 and used.time_cost >= 2)  # OWASP

    async def test_verification_and_future_cost(self):
        old = CHEAP.hash("cavalo bateria grampo")
        self.assertTrue(await passwords.verify_password(old, "cavalo bateria grampo"))
        self.assertTrue(passwords.needs_renewal(old))
        new = await passwords.hash_password("cavalo bateria grampo")
        self.assertFalse(passwords.needs_renewal(new))
        for stored in (new, None):
            self.assertFalse(await passwords.verify_password(stored, "cavalo bateria prego"))
        self.assertFalse(await passwords.verify_password(None, "nenhuma conta tem esta senha"))
        self.assertFalse(await passwords.verify_password(new, "\ud800"))

    async def test_missing_account_costs_the_same_calculation(self):
        with (
            patch.object(passwords, "_HASHER", CHEAP),
            patch.object(type(CHEAP), "verify", return_value=True) as verify,
        ):
            passwords._decoy.cache_clear()
            await passwords.verify_password(None, "qualquer")
            await passwords.verify_password(CHEAP.hash("x"), "qualquer")
        passwords._decoy.cache_clear()
        self.assertEqual(verify.call_count, 2)

    async def test_simultaneous_calculations_are_limited(self):
        running, peak, lock, release = 0, 0, threading.Lock(), threading.Event()

        def slow(password: str) -> str:
            nonlocal running, peak
            with lock:
                running += 1
                peak = max(peak, running)
            release.wait(10)
            with lock:
                running -= 1
            return password

        async def one() -> str:
            with passwords.slot():
                return await passwords.hash_password("x")

        with patch.object(passwords, "compute_hash", slow):
            tasks = [asyncio.create_task(one()) for _ in range(30)]
            await asyncio.sleep(0.3)  # a aplicação continua respondendo enquanto calcula
            refused = [task for task in tasks if task.done()]
            release.set()
            results = await asyncio.gather(*tasks, return_exceptions=True)
        self.assertEqual((peak, len(refused)), (2, 12))
        self.assertEqual(sum(isinstance(result, PasswordsBusy) for result in results), 12)
        with passwords.slot():  # as vagas foram devolvidas
            self.assertEqual(passwords._in_use, 1)


class LinkTests(unittest.TestCase):
    def test_code_is_long_random_and_stored_as_a_hash(self):
        token, stored = new_token()
        self.assertEqual((len(token), stored), (43, hash_token(token)))
        self.assertNotEqual(new_token()[0], token)

    def test_lifetimes_are_configurable_within_limits(self):
        standard = AccessSettings(_env_file=None)
        self.assertEqual((standard.activation_hours, standard.invitation_hours), (24, 72))
        with patch.dict("os.environ", {"ACCESS_ACTIVATION_HOURS": "2", "ACCESS_INVITATION_HOURS": "5"}):
            changed = load_access_settings(None)
        self.assertEqual((changed.activation_hours, changed.invitation_hours), (2, 5))
        for name, value in (
            ("INVITATION_HOURS", "0"),
            ("ACTIVATION_HOURS", "999"),
            ("PUBLIC_URL", "http://loja.example"),
        ):
            with self.subTest(name=name), patch.dict("os.environ", {f"ACCESS_{name}": value}):
                with self.assertRaisesRegex(AccessConfigurationError, f"ACCESS_{name}") as caught:
                    load_access_settings(None)
                self.assertNotIn("loja", str(caught.exception))

    def test_public_address_is_written_as_the_browser_sends_it(self):
        """O navegador omite a porta padrão. Com ela na configuração, nenhum endereço seria o certo."""
        for address in ("https://loja.example:443", "http://bling-ai.localhost:80", "https://loja.example:99999"):
            with (
                patch.dict("os.environ", {"ACCESS_PUBLIC_URL": address}),
                self.assertRaisesRegex(AccessConfigurationError, "ACCESS_PUBLIC_URL", msg=address),
            ):
                load_access_settings(None)
        for address in ("https://loja.example", "https://loja.example:8443", "http://bling-ai.localhost:443"):
            self.assertEqual(AccessSettings(_env_file=None, public_url=address).public_url, address)

    def test_email_is_normalized_and_not_repeated_in_the_error(self):
        self.assertEqual(normalize_email(" Ana@Demo.EXAMPLE "), "ana@demo.example")
        with self.assertRaises(InvalidEmail) as caught:
            normalize_email("ana segredo@")
        self.assertNotIn("segredo", "".join(traceback.format_exception(caught.exception)))


class PromptTests(unittest.TestCase):
    def test_password_needs_a_terminal_and_the_new_one_is_repeated(self):
        with patch("sys.stdin", io.StringIO("x\n")), self.assertRaisesRegex(prompt.PromptRefused, "Abra um terminal"):
            prompt.ask_password("Senha")
        with patch.object(prompt.sys, "stdin") as stdin:
            stdin.isatty.return_value = True
            with patch.object(prompt, "getpass", side_effect=["uma", "uma", "uma", "outra"]):
                self.assertEqual(prompt.ask_new_password(), "uma")
                with self.assertRaisesRegex(prompt.PromptRefused, "não são iguais"):
                    prompt.ask_new_password()


if __name__ == "__main__":
    unittest.main()
