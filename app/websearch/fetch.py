"""Abre uma página pública, e nada além disso.

O endereço vem de fora, então cada passo desconfia dele: só HTTPS na porta de sempre, só um endereço IP público, e a
conexão é feita com o IP que foi conferido. Perguntar o nome de novo na hora de conectar deixaria o DNS trocar a
resposta. Um redirecionamento recomeça todas as conferências. Não há cookies, senhas, scripts nem arquivos baixados.
"""

import asyncio
import ipaddress
import re
import socket
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from urllib.parse import unquote, urljoin, urlsplit

import httpx2

AGENT = "TeseuLeitor/1.0"
MOST_BYTES, ROBOTS_BYTES = 1_000_000, 100_000
MOST_HOPS = 3
SECONDS = 8.0
_REDIRECTS = (301, 302, 303, 307, 308)
_KINDS = ("text/html", "application/xhtml+xml", "text/plain")
_HOST = re.compile(r"(?=.{4,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]\Z")
# Nomes que só existem dentro de uma rede. O IP seria recusado também: aqui, nem o DNS fica sabendo.
_INSIDE = (".local", ".localhost", ".internal", ".intranet", ".lan", ".home", ".corp", ".test", ".example", ".invalid")

Resolve = Callable[[str], Awaitable[Sequence[str]]]


class NotRead(Exception):
    """A página não foi lida. O motivo é uma palavra desta aplicação, e nunca o que o site disse."""


@dataclass(frozen=True)
class Page:
    url: str
    text: str
    html: bool


async def resolve(host: str) -> Sequence[str]:
    found = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return [one[4][0] for one in found]


def is_public(address: str) -> bool:
    """Se é um computador da internet, e não desta rede, deste computador ou da infraestrutura da hospedagem."""
    try:
        ip = ipaddress.ip_address(address.partition("%")[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        # Um IPv4 escondido em um IPv6 vale pelo que ele é. Túneis e tradutores levam a qualquer lugar: recusados.
        if ip.ipv4_mapped:
            return is_public(str(ip.ipv4_mapped))
        if ip.sixtofour or ip.teredo or ip in _NAT64 or ip in _NAT64_LOCAL or ip not in _GLOBAL_V6:
            return False
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_unspecified or ip.is_loopback)


_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_NAT64_LOCAL = ipaddress.ip_network("64:ff9b:1::/48")
_GLOBAL_V6 = ipaddress.ip_network("2000::/3")


def checked(url: str) -> tuple[str, str]:
    """O nome do site e o caminho, se o endereço for de uma página pública."""
    if len(url) > 2000 or re.search(r"[\x00-\x20\x7f\\]", url):
        raise NotRead("endereço")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise NotRead("endereço") from None
    host = (parts.hostname or "").rstrip(".").lower()
    if parts.scheme != "https" or port not in (None, 443) or parts.username is not None or parts.password is not None:
        raise NotRead("endereço")
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        raise NotRead("endereço") from None
    if not _HOST.match(host) or host.endswith(_INSIDE):  # um IP escrito direto não é um nome, em nenhum formato
        raise NotRead("endereço")
    return host, (parts.path or "/") + (f"?{parts.query}" if parts.query else "")


Rules = tuple[tuple[bool, str], ...]


def rules_of(robots: str) -> Rules:
    """As regras que valem para este leitor: as dele, se o site o cita, ou as de todos. O `robotparser` do Python
    ignora os curingas e usa a primeira regra que casa, e abriria páginas que o site proíbe."""
    own = AGENT.partition("/")[0].lower()
    mine: dict[str, dict[tuple[bool, str], None]] = {}  # sem repetidas: o tamanho do arquivo limita o trabalho
    agents: set[str] = set()
    naming = False
    for line in robots.splitlines():
        name, _, value = line.partition("#")[0].partition(":")
        name, value = name.strip().lower(), value.strip()
        if name == "user-agent":
            agents = (agents if naming else set()) | ({value.lower()} & {own, "*"})
            naming = True
            for one in agents:
                mine.setdefault(one, {})
        elif name in ("allow", "disallow"):
            naming = False
            if value:  # vazia, não diz nada
                for one in agents:
                    mine[one][name == "allow", unquote(value)] = None
    return tuple(mine.get(own, mine.get("*", {})))


def lets(rules: Rules, path: str) -> bool:
    """Vale a regra mais comprida entre as que casam. Empatadas, a que permite."""
    path = unquote(path)
    found = [(len(pattern), allowed) for allowed, pattern in rules if _covers(pattern, path)]
    return max(found, default=(0, True))[1]


def _covers(pattern: str, path: str) -> bool:
    """`*` é qualquer coisa, e `$` é o fim. Sem expressão regular: quem escreve o padrão é o site."""
    first, *others = pattern.removesuffix("$").split("*")
    if not path.startswith(first):
        return False
    at = len(first)
    last = others.pop() if pattern.endswith("$") and others else None
    for one in others:
        at = path.find(one, at)
        if at < 0:
            return False
        at += len(one)
    if last is not None:
        return path.endswith(last) and len(path) - len(last) >= at
    return at == len(path) if pattern.endswith("$") else True


class Reader:
    def __init__(self, transport: httpx2.AsyncBaseTransport | None = None, resolver: Resolve = resolve) -> None:
        self._transport, self._resolve = transport, resolver

    async def read(self, url: str) -> Page:
        try:
            async with asyncio.timeout(SECONDS):
                return await self._read(url)
        except (
            httpx2.HTTPError,
            httpx2.InvalidURL,
            httpx2.StreamError,
            OSError,
            UnicodeError,
        ):  # também o prazo, que é um OSError
            raise NotRead("sem resposta") from None

    async def _read(self, url: str) -> Page:
        allowed: dict[str, Rules | None] = {}
        for _ in range(MOST_HOPS + 1):
            host, path = checked(url)
            if host not in allowed:
                allowed[host] = await self._robots(host)
            rules = allowed[host]
            if rules is None or not lets(rules, path):
                raise NotRead("o site não permite")
            status, headers, body = await self._get(host, path, MOST_BYTES)
            if status in _REDIRECTS:
                url = urljoin(f"https://{host}{path}", headers.get("location", ""))
                continue
            kind = headers.get("content-type", "").partition(";")[0].strip().lower()
            if status != 200:
                raise NotRead("sem resposta" if status == 429 or status >= 500 else "não abre")
            if kind not in _KINDS:
                raise NotRead("não é uma página")
            return Page(f"https://{host}{path}", _decoded(body, headers.get("content-type", "")), kind != "text/plain")
        raise NotRead("voltas demais")

    async def _robots(self, host: str) -> Rules | None:
        """O que o site deixa um programa ler. Sem o arquivo, tudo; se ele não pôde ser lido, None, que é nada."""
        where = host, "/robots.txt"
        for _ in range(MOST_HOPS + 1):  # quase sempre para o “www” do mesmo site
            status, headers, body = await self._get(*where, ROBOTS_BYTES)
            if status not in _REDIRECTS:
                break
            where = checked(urljoin(f"https://{where[0]}{where[1]}", headers.get("location", "")))
        if status == 200:
            return rules_of(body.decode("utf-8", "replace"))
        return () if 400 <= status < 500 and status not in (401, 403, 429) else None

    async def _get(self, host: str, path: str, most: int) -> tuple[int, httpx2.Headers, bytes]:
        addresses = list(dict.fromkeys(await self._resolve(host)))
        # Um só endereço de dentro condena o nome: escolher o público entre eles seria confiar em quem os misturou.
        if not addresses or not all(is_public(one) for one in addresses):
            raise NotRead("endereço")
        address = addresses[0]
        shown = f"[{address}]" if ":" in address else address
        headers = {
            "Host": host, "User-Agent": AGENT, "Accept": "text/html, text/plain;q=0.8",
            "Accept-Language": "pt-BR, pt;q=0.9, en;q=0.5", "Accept-Encoding": "identity",
        }  # fmt: skip
        # `trust_env` leria um proxy do ambiente, e um proxy resolveria o nome por conta própria.
        async with httpx2.AsyncClient(
            transport=self._transport, follow_redirects=False, trust_env=False, timeout=SECONDS, cookies=None
        ) as client:
            # O certificado é conferido pelo nome do site, e a conexão vai ao IP já conferido.
            request = client.build_request(
                "GET", f"https://{shown}{path}", headers=headers, extensions={"sni_hostname": host}
            )
            answer = await client.send(request, stream=True)
            try:
                if answer.headers.get("content-encoding", "identity").strip().lower() not in ("", "identity"):
                    raise NotRead("formato")  # comprimida, uma página pequena viraria uma enorme
                body = bytearray()
                if answer.status_code == 200:
                    async for part in answer.aiter_raw():
                        body += part
                        if len(body) > most:
                            raise NotRead("grande demais")
                return answer.status_code, answer.headers, bytes(body)
            finally:
                await answer.aclose()


def _decoded(body: bytes, kind: str) -> str:
    found = re.search(r"charset=[\"']?([\w-]{2,20})", kind, re.I) or re.search(
        rb"<meta[^>]{0,200}charset=[\"']?([\w-]{2,20})", body[:2048], re.I
    )
    name = found[1] if found else "utf-8"
    name = (name.decode("ascii") if isinstance(name, bytes) else name).lower()
    # Só codificações de texto comuns: o Python aceita outras que transformam os dados.
    known = {"utf-8", "utf8", "iso-8859-1", "latin1", "latin-1", "windows-1252", "cp1252", "us-ascii", "iso-8859-15"}
    return body.decode(name if name in known else "utf-8", "replace")
