"""O ensaio da pior situação: o servidor se perdeu com o banco dentro. Chamado por ops.homologation rehearse.

Cria um servidor fictício, faz o backup e as cópias, apaga coisas depois dele, destrói o servidor com o volume e
recupera tudo em outro, com outras senhas. Cada passo confere o que promete e para no primeiro que não cumprir.

Nada aqui é o banco de uso: os projetos têm nome sorteado, as portas são livres e tudo é apagado no fim.
"""

import contextlib
import os
import secrets
import socket
import tempfile
import time
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path

import psycopg

from app.access.factor_keys import FactorKeys
from app.config import AdminDatabase, ApiDatabase, BackupDatabase, WorkerDatabase
from app.database.seed import demo_id
from app.keyring import new_key, parse_keys
from ops import backup, erasures, homologation, offsite, quarantine
from ops.homologation import IMAGE, Environment
from ops.server import OpsError, connect

AURORA = demo_id("empresa", "Peças Aurora (fictícia)")
ANA, BRUNO, DAVI = (demo_id("pessoa", name) for name in ("Ana Exemplo", "Bruno Exemplo", "Davi Exemplo"))
RESTORED = "teseu_restore_ensaio"
BAD_SECONDS = 15


def must(kept: bool, promise: str) -> None:
    if not kept:
        raise OpsError(f"O ensaio falhou: {promise}.")


@contextlib.contextmanager
def step(name: str) -> Iterator[None]:
    began = time.monotonic()
    yield
    print(f"  ok em {time.monotonic() - began:5.1f} s · {name}", flush=True)


def free_ports() -> dict[str, int]:
    """Fora da faixa que o sistema dá a qualquer conexão: ali, outra poderia tomar a porta antes do Docker."""
    with contextlib.ExitStack() as stack:  # abertas juntas, para não sair a mesma duas vezes
        opened = []
        while len(opened) < len(homologation.PORTS):
            one = stack.enter_context(socket.socket())
            with contextlib.suppress(OSError):
                one.bind(("127.0.0.1", 20_000 + secrets.randbelow(12_000)))
                opened.append(one)
        return dict(zip(homologation.PORTS, (one.getsockname()[1] for one in opened), strict=True))


def rehearse() -> None:
    began = time.monotonic()
    mark = uuid.uuid4().hex[:8]
    with tempfile.TemporaryDirectory(prefix="teseu-ensaio-", ignore_cleanup_errors=True) as name:
        root = Path(name)
        lost = Environment.create(f"teseu-ensaio-{mark}-a", root / "servidor-a", free_ports())
        try:
            with step("servidor fictício no ar, com a imagem da aplicação"):
                _start(lost)
            with step("só esta máquina alcança, e só o endereço certo é atendido"):
                _check_doors(lost)
            with step("a estrutura volta uma versão e avança, sem mudar nenhum dado"):
                _migrate_back_and_forth(lost)
            with step("nenhuma senha ou chave nos logs, até aqui"):
                _quiet(lost)  # a troca de versão, a seguir, recria os contêineres, e os logs deles somem
            with step("uma versão que não inicia é percebida, e a anterior volta"):
                _bad_release(lost, f"ruim-{mark}")
            copies = _Copies(root)
            with step("backup, cópia cifrada em outro lugar e, depois, exclusões"):
                kept, erased = _save(lost, copies)
            with step("nenhuma senha ou chave nos logs"):
                _quiet(lost)
        finally:
            lost.stop(erase=True)  # o desastre: contêineres e volume
        # Senhas novas: a recuperação não pode depender das que se perderam com o servidor.
        found = Environment.create(f"teseu-ensaio-{mark}-b", root / "servidor-b", free_ports())
        try:
            with step("cópias alteradas, cortadas ou com outra chave são recusadas"):
                _refuse_bad_copies(copies)
            with step("servidor novo, e o backup restaurado igual ao original"):
                found.start_database()
                _restore(found, copies)
            with step("em quarentena: a API e o worker não entram, e sem o diário não há liberação"):
                _closed(found)
            with step("liberado: o que foi apagado não volta, nem quem não foi confirmado"):
                _release(found, copies, kept, erased)
            with step("a aplicação no banco recuperado"):
                live = found.with_values(POSTGRES_DB=RESTORED)
                live.start_application()
                must(live.answer("/ready") == 200, "a API não respondeu com o banco recuperado")
                _quiet(live)
        finally:
            found.stop(erase=True)
    print(f"Ensaio completo em {time.monotonic() - began:.0f} s. Os dois servidores fictícios foram apagados.")


class _Copies:
    """Três lugares diferentes, como em docs/BACKUP.md: as cópias, o diário e as chaves."""

    def __init__(self, root: Path) -> None:
        self.local, self.away, self.journals, self.back = (
            root / name for name in ("servidor-a/backups", "cofre-copias", "cofre-diario", "volta")
        )
        self.keys = {1: os.urandom(32)}
        self.journal_keys = parse_keys(new_key(0))
        self.sealed = self.journal = Path()


def _start(place: Environment) -> None:
    place.start_database()
    place.migrate()
    place.fill()
    place.start_application()


# De dentro da API, sem senha e com a errada, como cada papel e como o administrador.
_KNOCK = """
import os, psycopg
place = {"host": "127.0.0.1", "dbname": os.environ["POSTGRES_DB"], "connect_timeout": 5}
for user in ("teseu_admin", "bling_ai_api", "bling_ai_worker", "bling_ai_migracao", "bling_ai_backup"):
    for password in ({}, {"password": "errada"}):
        try:
            psycopg.connect(**place, user=user, **password)
            raise SystemExit(f"{user} entrou")
        except psycopg.OperationalError:
            pass
print("recusadas")
"""


def _check_doors(place: Environment) -> None:
    right = f"http://teseu-homologacao.localhost:{place.values['API_PORT']}"
    host = right.removeprefix("http://")
    must(place.answer("/health") == place.answer("/ready") == 200, "a API não está pronta")
    must(place.answer("/", Host=host) == 200, "a página não abriu no endereço configurado")
    must(place.answer("/", Host="outro.example") == 400, "um endereço de fora foi atendido")
    elsewhere = place.answer("/sessao", "POST", Host=host, Origin="http://outro.example")
    must(elsewhere == 403, "uma ação vinda de outra página foi aceita")
    services = place.compose("ps", "--format", "{{.Service}} {{.Ports}}").stdout
    must(place.compose("exec", "-T", "api", "python", "-c", _KNOCK).stdout.strip() == "recusadas", "o banco abriu")
    must("0.0.0.0" not in services and "[::]" not in services, "uma porta está aberta para a rede")  # noqa: S104


def _quiet(place: Environment, *services: str) -> None:
    must(not place.leaks(*services), "um log tem uma senha ou chave")


def _migrate_back_and_forth(place: Environment) -> None:
    def look() -> dict:
        with connect(place.settings(AdminDatabase)) as connection:
            return backup.describe(connection)

    place.compose("stop", "api", "worker")  # antes do primeiro retrato: o worker muda a fila ao parar
    before = look()
    place.migrate("python", "-m", "alembic", "downgrade", "-1")
    _went_back(before, look())
    place.migrate()
    changed = backup.differences(before, look())
    must(not changed, f"a ida e a volta mudaram {changed}")
    place.start_application()


def _went_back(before: dict, after: dict) -> None:
    """Só a estrutura prova. O número da versão muda em uma tabela até quando a volta não faz nada."""
    must(after["estrutura"] != before["estrutura"], "voltar uma versão não mudou a estrutura")


def _bad_release(place: Environment, tag: str) -> None:
    """Sem `app/main.py`, o processo cai ao iniciar: é o que uma versão quebrada faz."""
    with tempfile.TemporaryDirectory() as folder:
        recipe = f"FROM {IMAGE}:{place.values['TESEU_RELEASE']}\nUSER root\nRUN rm app/main.py\nUSER 10001:10001\n"
        (Path(folder) / "Dockerfile").write_text(recipe, encoding="utf-8")
        homologation.build(tag, Path(folder))
    try:
        broken = place.with_values(TESEU_RELEASE=tag)
        must(not broken.start_application(check=False, seconds=BAD_SECONDS), "uma versão quebrada passou por pronta")
        must(place.answer("/ready") != 200, "a versão quebrada respondeu")
        _quiet(broken, "api")  # é ela que cai; o worker pode nem ter escrito
        place.start_application()
        must(place.answer("/ready") == 200, "a versão anterior não voltou")
    finally:
        homologation._run([homologation._docker(), "rmi", "--force", f"{IMAGE}:{tag}"], check=False)


def _save(place: Environment, copies: _Copies) -> tuple[uuid.UUID, uuid.UUID]:
    kept, erased = uuid.uuid4(), uuid.uuid4()
    settings = place.settings(AdminDatabase)
    with connect(settings) as connection:
        for conversation in (kept, erased):
            connection.execute(
                "INSERT INTO conversations (id, company_id, user_id, request_key, title) VALUES (%s, %s, %s, %s, %s)",
                [conversation, AURORA, ANA, uuid.uuid4(), "Conversa fictícia do ensaio"],
            )
    saved = backup.create(place.server(BackupDatabase), copies.local)
    copies.sealed = offsite.seal(saved, copies.away, copies.keys)
    with connect(settings) as connection:  # a vida continua depois do backup
        connection.execute("DELETE FROM conversations WHERE id = %s", [erased])
        connection.execute("UPDATE company_memberships SET deactivated_at = now() WHERE user_id = %s", [BRUNO])
    copies.journal, _ = erasures.export(place.server(), copies.journals, copies.journal_keys)
    return kept, erased


def _refuses(action: Callable[[], object]) -> bool:
    try:
        action()
    except OpsError:
        return True
    return False


def _refuse_bad_copies(copies: _Copies) -> None:
    content = copies.sealed.read_bytes()
    middle = len(content) // 2
    bad = copies.sealed.with_name(f"ruim{offsite.SUFFIX}")
    for changed in (content[:middle] + bytes([content[middle] ^ 1]) + content[middle + 1 :], content[:-1], b""):
        bad.write_bytes(changed)
        must(_refuses(lambda: offsite.open_copy(bad, copies.back, copies.keys)), "uma cópia alterada foi aceita")
    bad.unlink()
    must(_refuses(lambda: offsite.check(copies.sealed, {1: os.urandom(32)})), "outra chave abriu a cópia")
    other = parse_keys(new_key(0))
    must(_refuses(lambda: erasures.open_file(copies.journal, other)), "outra chave abriu o diário")


def _restore(place: Environment, copies: _Copies) -> None:
    opened = offsite.open_copy(copies.sealed, copies.back, copies.keys)
    _, changed = backup.restore(place.server(), opened, RESTORED)
    must(not changed, f"o restaurado difere em {changed}")


def _keys(place: Environment) -> FactorKeys:
    return FactorKeys(parse_keys(place.values["ACCESS_FACTOR_KEYS"]))


def _closed(place: Environment) -> None:
    for kind in (ApiDatabase, WorkerDatabase, BackupDatabase):
        with contextlib.suppress(psycopg.OperationalError):
            psycopg.connect(**place.settings(kind, RESTORED).connection("ensaio")).close()
            raise OpsError(f"O ensaio falhou: {kind.role} entrou em um banco em quarentena.")
    server, keys = place.server(), _keys(place)
    found = quarantine.review(server, RESTORED, keys, trust=False)
    keep = _confirmed(found)
    release = lambda: quarantine.release(server, RESTORED, keys, found.code, keep, trust=False, emails=keep)  # noqa: E731
    must(_refuses(release), "um banco foi liberado sem se saber o que tinha sido apagado")


def _confirmed(found: quarantine.Review) -> set[int]:
    """As respostas de uma pessoa fictícia: só os dois proprietários continuam."""
    return {number for number, (access, *_) in enumerate(found.lines, 1) if access.person in (ANA, DAVI)}


def _release(place: Environment, copies: _Copies, kept: uuid.UUID, erased: uuid.UUID) -> None:
    server, keys = place.server(), _keys(place)
    found = quarantine.review(server, RESTORED, keys, trust=False)
    keep = _confirmed(found)
    journal = erasures.open_file(copies.journal, copies.journal_keys)
    quarantine.release(server, RESTORED, keys, found.code, keep, trust=False, emails=keep, erased=journal)
    with connect(place.settings(AdminDatabase, RESTORED)) as connection:
        conversations = {one for (one,) in connection.execute("SELECT id FROM conversations").fetchall()}
        people = connection.execute(
            "SELECT DISTINCT user_id FROM company_memberships WHERE deactivated_at IS NULL"
        ).fetchall()
    must(conversations == {kept} and erased not in conversations, "uma conversa apagada voltou")
    must({one for (one,) in people} == {ANA, DAVI}, "alguém que não foi confirmado voltou")
