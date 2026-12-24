"""Os códigos do segundo fator, sem banco: a chave do aplicativo, o código do momento e os de emergência.

O cálculo do código é do PyOTP (RFC 6238), e o desenho do QR, da biblioteca qrcode. Aqui ficam só as regras:
seis dígitos, passos de 30 segundos e um passo de tolerância para cada lado.
"""

import base64
import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime

import pyotp
import qrcode

from app.access.tokens import hash_token

# O nome que aparece no aplicativo autenticador. Quem se cadastrou antes continua vendo o anterior: a chave é a mesma.
ISSUER = "Teseu"
STEP_SECONDS = 30
TOLERANCE = 1  # relógios de celular adiantam e atrasam; mais que isto dobraria a chance de um palpite
RECOVERY_CODES = 10
_RECOVERY_BYTES = 15  # 120 bits: ninguém os adivinha, então o SHA-256 basta para guardá-los
_RECOVERY = re.compile(r"[A-Z2-7]{24}")
_NOT_IN_CODES = str.maketrans("", "", "- \t\u00a0")


@dataclass(frozen=True)
class Enrollment:
    """O que a pessoa leva para o aplicativo. Aparece uma vez, e nunca em um log."""

    key: str = field(repr=False)
    qr_size: int  # em quadradinhos, já com a margem
    qr_path: str = field(repr=False)


def new_secret() -> str:
    return pyotp.random_base32()


def counter_at(moment: datetime) -> int:
    """O número do intervalo de 30 segundos. A hora é a do banco, igual para todos os processos."""
    return int(moment.timestamp()) // STEP_SECONDS


def matching_counter(secret: str, code: str, now: int) -> int | None:
    """O intervalo a que o código pertence, se for o atual ou um vizinho."""
    totp = pyotp.TOTP(secret, interval=STEP_SECONDS)
    # Todos são calculados, sem parar no primeiro acerto: o tempo da resposta não diz qual foi.
    matches = [
        counter
        for counter in range(now - TOLERANCE, now + TOLERANCE + 1)
        if pyotp.utils.strings_equal(totp.generate_otp(counter), code)
    ]
    return max(matches, default=None)


def describe(secret: str, email: str) -> Enrollment:
    """O QR vai como um traçado, que a página desenha: nenhuma imagem é gravada nem pedida a outro serviço."""
    uri = pyotp.TOTP(secret, interval=STEP_SECONDS).provisioning_uri(name=email, issuer_name=ISSUER)
    code = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M)
    code.add_data(uri)
    rows = code.get_matrix()
    path = "".join(
        f"M{column} {line}h1v1h-1z" for line, row in enumerate(rows) for column, dark in enumerate(row) if dark
    )
    return Enrollment(secret, len(rows), path)


def new_recovery_codes() -> list[str]:
    def code() -> str:
        text = base64.b32encode(secrets.token_bytes(_RECOVERY_BYTES)).decode()
        return "-".join(text[start : start + 4] for start in range(0, len(text), 4))

    return [code() for _ in range(RECOVERY_CODES)]


def hash_recovery_code(code: str) -> bytes:
    return hash_token(code.replace("-", ""))


@dataclass(frozen=True)
class Presented:
    """O que a pessoa digitou: seis dígitos do aplicativo ou um código de emergência, nunca os dois."""

    digits: str = field(default="", repr=False)
    recovery: bytes | None = field(default=None, repr=False)


def read_code(typed: str) -> Presented | None:
    """None se não tiver o formato de nenhum dos dois."""
    text = typed.translate(_NOT_IN_CODES).upper()
    if re.fullmatch(r"[0-9]{6}", text):
        return Presented(digits=text)
    # Quem copia do papel confunde 0 com O e 1 com I, e os códigos não têm 0 nem 1.
    text = text.replace("0", "O").replace("1", "I")
    return Presented(recovery=hash_token(text)) if _RECOVERY.fullmatch(text) else None
