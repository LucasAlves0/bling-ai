"""As mensagens que a aplicação envia, e o envio por SMTP. Quem chama é o worker: app/jobs/mail.py.

SMTP, e não a API de um provedor, porque o simulador do desenvolvimento e todos os provedores avaliados o
aceitam: trocar de um para outro é só configuração.
"""

import asyncio
import smtplib
import ssl
from dataclasses import dataclass, field
from datetime import datetime
from email.message import EmailMessage
from html import escape
from typing import Protocol
from zoneinfo import ZoneInfo

from app.config import MailSettings

# Só para mostrar o prazo na mensagem. Os prazos valem pelo relógio do banco, em UTC.
_LOCAL = ZoneInfo("America/Sao_Paulo")


@dataclass(frozen=True)
class Mail:
    to: str = field(repr=False)
    subject: str
    paragraphs: tuple[str, ...] = field(repr=False)
    link: str = field(default="", repr=False)  # leva o código: nunca em um log
    link_label: str = ""


class DeliveryRefused(Exception):
    """Tentar de novo não resolve: o endereço ou a mensagem foi recusado."""


class DeliveryFailed(Exception):
    """O serviço não respondeu ou pediu para tentar mais tarde. Pode até ter enviado."""


class Mailer(Protocol):
    async def send(self, mail: Mail) -> None:
        """Volta quando o servidor aceitou a mensagem. DeliveryRefused ou DeliveryFailed, se não."""
        ...


def _until(moment: datetime) -> str:
    return moment.astimezone(_LOCAL).strftime("%d/%m/%Y às %H:%M")


_NOT_YOU = "Se não foi você, avise agora quem administra a empresa: alguém pode ter entrado na sua conta."
# O que mudou na proteção da conta. Sem link: uma mensagem que pede para clicar parece um golpe.
_NOTICES = {
    "factor_enabled": (
        "Verificação em duas etapas cadastrada no Bling AI",
        "A verificação em duas etapas da sua conta foi cadastrada em um aplicativo autenticador",
    ),
    "factor_disabled": (
        "Verificação em duas etapas desativada no Bling AI",
        "A verificação em duas etapas da sua conta foi desativada",
    ),
    "codes_renewed": (
        "Novos códigos de emergência no Bling AI",
        "Os códigos de emergência da sua conta foram trocados, e os anteriores deixaram de valer",
    ),
    "password_changed": ("Senha trocada no Bling AI", "A senha da sua conta foi trocada"),
    "password_locked": (
        "Senha suspensa no Bling AI",
        "A senha da sua conta foi suspensa depois de muitas tentativas erradas. Para voltar a entrar, abra a página "
        "do Bling AI e use “Esqueci minha senha”",
    ),
    "factor_locked": (
        "Aplicativo autenticador suspenso no Bling AI",
        "O aplicativo autenticador da sua conta foi suspenso depois de muitos códigos errados. Entre com um código de "
        "emergência e cadastre-o de novo; se não tiver mais nenhum, fale com quem administra a empresa. Alguém pode "
        "saber a sua senha ou ler o seu e-mail: troque as duas senhas",
    ),
    "reset_locked": (
        "Recuperação de senha suspensa no Bling AI",
        "Alguém abriu um link de recuperação da sua conta e errou o código do aplicativo muitas vezes. A recuperação "
        "por e-mail foi suspensa, e a sua senha continua valendo. Entre com ela e com o aplicativo para a recuperação "
        "voltar a funcionar, e troque a senha do seu e-mail",
    ),
    "email_changed": (
        "E-mail da conta trocado no Bling AI",
        "Sua conta passou a usar outro e-mail. Este endereço não entra mais nela nem recupera a senha",
    ),
    "recovery_used": (
        "Código de emergência usado no Bling AI",
        "Alguém entrou na sua conta com um código de emergência",
    ),
}


def compose(
    kind: str,
    to: str,
    *,
    public_url: str,
    token: str,
    expires_at: datetime,
    company: str | None,
    requested_at: datetime | None = None,
) -> Mail:
    """O código vai depois do "#": o navegador não o envia ao servidor, então nenhum log o recebe."""
    if kind == "invitation":
        return Mail(
            to,
            "Convite para acessar o Bling AI",
            (
                f"Você foi convidado para acessar o Bling AI na empresa {company}.",
                f"O convite vale até {_until(expires_at)} e só pode ser usado uma vez.",
                "Se você não esperava este convite, ignore esta mensagem. Não encaminhe o link para ninguém.",
            ),
            f"{public_url}/convite#{token}",
            "Abrir o convite",
        )
    if kind == "verify":
        return Mail(
            to,
            "Confirme seu e-mail no Bling AI",
            (
                "Use o link para confirmar que este e-mail é seu. Depois, entre com a sua senha.",
                f"O link vale até {_until(expires_at)} e só pode ser usado uma vez.",
                "Se você não pediu esta confirmação, ignore esta mensagem.",
            ),
            f"{public_url}/confirmar-email#{token}",
            "Confirmar meu e-mail",
        )
    if kind == "change_email":
        return Mail(
            to,
            "Confirme seu novo e-mail no Bling AI",
            (
                "Alguém pediu para usar este endereço em uma conta do Bling AI. Se foi você, entre nela e confirme.",
                f"O link vale até {_until(expires_at)} e só pode ser usado uma vez.",
                "Se você não fez este pedido, ignore esta mensagem: sem a sua confirmação, nada muda.",
            ),
            f"{public_url}/novo-email#{token}",
            "Usar este e-mail",
        )
    if kind == "reset":
        return Mail(
            to,
            "Redefina sua senha do Bling AI",
            (
                "Use o link para escolher uma senha nova. A atual continua valendo até você concluir.",
                f"O link vale até {_until(expires_at)} e só pode ser usado uma vez.",
                "Se você não fez este pedido, ignore esta mensagem e não encaminhe o link para ninguém.",
            ),
            f"{public_url}/redefinir-senha#{token}",
            "Escolher uma senha nova",
        )
    if kind in _NOTICES and requested_at:
        subject, happened = _NOTICES[kind]
        return Mail(to, subject, (f"{happened}, em {_until(requested_at)}.", _NOT_YOU))
    raise ValueError("Mensagem desconhecida.")


def as_message(mail: Mail, sender: str) -> EmailMessage:
    """Texto e HTML mínimo, sem imagens nem rastreamento. Os nomes entram escapados."""
    message = EmailMessage()
    message["From"], message["To"], message["Subject"] = sender, mail.to, mail.subject
    link = f"\n\n{mail.link_label}:\n{mail.link}" if mail.link else ""
    message.set_content("\n\n".join(mail.paragraphs) + link + "\n")
    body = "".join(f"<p>{escape(paragraph)}</p>" for paragraph in mail.paragraphs)
    if mail.link:
        body += f'<p><a href="{escape(mail.link)}">{escape(mail.link_label)}</a></p>'
    message.add_alternative(f'<!doctype html><html lang="pt-BR"><body>{body}</body></html>', subtype="html")
    return message


def _is_fictitious(address: str) -> bool:
    domain = address.rpartition("@")[2]
    return domain == "example" or domain.endswith(".example")


class SmtpMailer:
    def __init__(self, settings: MailSettings) -> None:
        self._settings = settings

    async def send(self, mail: Mail) -> None:
        if self._settings.simulated and not _is_fictitious(mail.to):
            # O simulador não entrega a ninguém. Isto protege o dia em que alguém apontar para outro lugar.
            raise DeliveryRefused("Fora de produção, só endereços terminados em .example.")
        # A smtplib para a thread em que roda. Em outra, o worker continua atendendo as demais tarefas.
        await asyncio.to_thread(self._deliver, as_message(mail, self._settings.sender))

    def _deliver(self, message: EmailMessage) -> None:
        # O texto do servidor pode repetir o endereço: a exceção original não segue adiante.
        try:
            with self._connect() as server:
                server.send_message(message)
        except smtplib.SMTPRecipientsRefused as exc:
            codes = [code for code, _ in exc.recipients.values()]
            reason = DeliveryRefused if codes and all(code >= 500 for code in codes) else DeliveryFailed
            raise reason("O endereço foi recusado.") from None
        except smtplib.SMTPNotSupportedError:
            raise DeliveryRefused("O servidor não aceita esta mensagem.") from None
        except smtplib.SMTPResponseException as exc:
            # Uma senha errada do provedor também é 5xx, mas é da configuração: volta quando corrigirem.
            permanent = exc.smtp_code >= 500 and not isinstance(exc, smtplib.SMTPAuthenticationError)
            raise (DeliveryRefused if permanent else DeliveryFailed)("O servidor recusou a mensagem.") from None
        except (smtplib.SMTPException, OSError):
            raise DeliveryFailed("O servidor de e-mail não respondeu.") from None

    def _connect(self) -> smtplib.SMTP:
        settings = self._settings
        if settings.security == "tls":
            context = ssl.create_default_context()
            server = smtplib.SMTP_SSL(settings.host, settings.port, timeout=settings.timeout_seconds, context=context)
        else:
            server = smtplib.SMTP(settings.host, settings.port, timeout=settings.timeout_seconds)
        try:
            if settings.security == "starttls":
                server.starttls(context=ssl.create_default_context())
            if settings.user:
                server.login(settings.user, settings.password.get_secret_value())
        except BaseException:
            server.close()
            raise
        return server
