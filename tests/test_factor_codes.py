"""Códigos do segundo fator e a cifra dos segredos, com o tempo escolhido pelo teste."""

import re
import unittest
import unittest.mock
import uuid
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlparse

import pyotp
from cryptography.fernet import Fernet
from pydantic import ValidationError

from app.access.factor_codes import (
    counter_at,
    describe,
    hash_recovery_code,
    matching_counter,
    new_recovery_codes,
    new_secret,
    read_code,
)
from app.access.factor_keys import FactorKeys, FactorUnavailable
from app.config import AccessConfigurationError, AccessSettings, load_access_settings
from app.keyring import parse_keys

# Do apêndice B da RFC 6238, com os seis últimos dígitos: (hora em segundos, código).
RFC_SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
RFC_CODES = ((59, "287082"), (1111111109, "081804"), (1234567890, "005924"), (20000000000, "353130"))
PERSON, OTHER = uuid.uuid4(), uuid.uuid4()


def key(version: int = 1) -> str:
    return f"{version}:{Fernet.generate_key().decode()}"


class TotpTests(unittest.TestCase):
    def test_codes_are_the_ones_of_the_standard(self):
        for seconds, code in RFC_CODES:
            counter = counter_at(datetime.fromtimestamp(seconds, UTC))
            self.assertEqual((counter, matching_counter(RFC_SECRET, code, counter)), (seconds // 30, seconds // 30))

    def test_interval_changes_exactly_every_thirty_seconds(self):
        moments = [
            datetime(2026, 12, 23, 10, 0, second, micro, UTC) for second, micro in ((0, 0), (29, 999_999), (30, 0))
        ]
        first, last, following = map(counter_at, moments)
        self.assertEqual((last, following), (first, first + 1))

    def test_only_the_neighbours_are_accepted(self):
        secret = new_secret()
        code = pyotp.TOTP(secret).generate_otp(1000)
        found = {now: matching_counter(secret, code, now) for now in range(997, 1004)}
        self.assertEqual(found, {997: None, 998: None, 999: 1000, 1000: 1000, 1001: 1000, 1002: None, 1003: None})
        self.assertIsNone(matching_counter(new_secret(), code, 1000))

    def test_enrollment_carries_the_key_and_never_shows_it_in_a_log(self):
        secret = new_secret()
        with unittest.mock.patch("app.access.factor_codes.qrcode.QRCode.add_data", autospec=True) as drawn:
            drawn.side_effect = lambda code, uri: setattr(code, "uri", uri)
            with unittest.mock.patch("app.access.factor_codes.qrcode.QRCode.get_matrix", return_value=[[True, False]]):
                shown = describe(secret, "ana@demo.example")
        address = urlparse(drawn.call_args.args[1])
        query = parse_qs(address.query)
        self.assertEqual(
            (address.scheme, address.netloc, address.path), ("otpauth", "totp", "/Teseu:ana%40demo.example")
        )
        self.assertEqual((query["secret"], query["issuer"]), ([secret], ["Teseu"]))
        self.assertEqual((shown.key, shown.qr_size, shown.qr_path), (secret, 1, "M0 0h1v1h-1z"))
        self.assertNotIn(secret, repr(shown))

    def test_qr_is_a_square_with_its_margin(self):
        shown = describe(new_secret(), "ana@demo.example")
        points = [(int(x), int(y)) for x, y in re.findall(r"M(\d+) (\d+)h", shown.qr_path)]
        self.assertEqual({min(axis) for axis in zip(*points, strict=True)}, {4})  # quatro quadrados de margem
        self.assertEqual({max(axis) for axis in zip(*points, strict=True)}, {shown.qr_size - 5})


class RecoveryCodeTests(unittest.TestCase):
    def test_ten_long_codes_that_never_repeat(self):
        codes = new_recovery_codes()
        self.assertEqual((len(codes), len(set(codes))), (10, 10))
        for code in codes:
            self.assertRegex(code, r"^([A-Z2-7]{4}-){5}[A-Z2-7]{4}$")

    def test_what_a_person_types_is_recognised(self):
        code = "OIAB-CDEF-GH23-4567-OOII-ABCD"
        for typed in (
            code,
            code.lower(),
            code.replace("-", " "),
            f"  {code}\t",
            code.replace("O", "0").replace("I", "1"),
        ):
            with self.subTest(typed=typed):
                self.assertEqual(read_code(typed).recovery, hash_recovery_code(code))
        for typed, digits in (("123456", "123456"), (" 123 456 ", "123456"), ("123-456", "123456")):
            self.assertEqual((read_code(typed).digits, read_code(typed).recovery), (digits, None))

    def test_anything_else_is_not_a_code(self):
        for typed in ("", "12345", "1234567", "١٢٣٤٥٦", "abc", "ABCD-EFGH", "A" * 25, "ABCD-EFGH-IJKL-MNOP-QRST-UV89"):
            with self.subTest(typed=typed):
                self.assertIsNone(read_code(typed))
        self.assertNotIn("123456", repr(read_code("123456")))


class FactorKeyTests(unittest.TestCase):
    def test_secret_opens_only_for_its_owner_and_its_key(self):
        keys = FactorKeys(parse_keys(key()))
        version, sealed = keys.seal(PERSON, RFC_SECRET)
        self.assertEqual((version, keys.open(PERSON, version, sealed)), (1, RFC_SECRET))
        self.assertNotIn(RFC_SECRET.encode(), sealed)
        changed = sealed[:-10] + bytes([sealed[-10] ^ 1]) + sealed[-9:]
        for reason, attempt in (
            ("de outra pessoa", lambda: keys.open(OTHER, version, sealed)),
            ("alterado", lambda: keys.open(PERSON, version, changed)),
            ("chave trocada", lambda: FactorKeys(parse_keys(key())).open(PERSON, version, sealed)),
            ("versão ausente", lambda: keys.open(PERSON, 2, sealed)),
            ("sem chave", lambda: FactorKeys({}).open(PERSON, 1, sealed)),
            ("sem chave para cifrar", lambda: FactorKeys({}).seal(PERSON, RFC_SECRET)),
        ):
            with self.subTest(reason=reason), self.assertLogs("app.access", "ERROR") as logs:
                with self.assertRaises(FactorUnavailable):
                    attempt()
                self.assertNotIn(str(PERSON), "".join(logs.output))

    def test_newest_key_seals_and_the_old_one_still_opens(self):
        old = key(1)
        version, sealed = FactorKeys(parse_keys(old)).seal(PERSON, RFC_SECRET)
        both = FactorKeys(parse_keys(f"{key(2)}, {old}"))
        self.assertEqual((both.newest, both.open(PERSON, version, sealed)), (2, RFC_SECRET))
        self.assertEqual(both.seal(PERSON, RFC_SECRET)[0], 2)

    def test_a_wrong_key_stops_the_server_without_showing_it(self):
        repeated = f"{key(1)},{key(1)}"
        for value in ("chave-curta", "1:chave-curta", key()[2:], f"0:{key()[2:]}", f"40000:{key()[2:]}", repeated):
            with self.subTest(value=value[:12]):
                with self.assertRaises(ValidationError) as caught:
                    AccessSettings(_env_file=None, factor_keys=value)
                self.assertNotIn(value[3:20], str(caught.exception))
                with (
                    unittest.mock.patch.dict("os.environ", {"ACCESS_FACTOR_KEYS": value}),
                    self.assertRaises(AccessConfigurationError) as explained,
                ):
                    load_access_settings(None)
                self.assertIn("ACCESS_FACTOR_KEYS", str(explained.exception))
                self.assertNotIn(value[3:20], str(explained.exception))
        settings = AccessSettings(_env_file=None, factor_keys=key())
        self.assertNotIn(settings.factor_keys.get_secret_value(), repr(settings))


if __name__ == "__main__":
    unittest.main()
