"""O que não se sabe da conexão deixa de ser tratado como certo. Correções da revisão da entrega 6.

Revisão: 0025
Anterior: 0024

As migrações 0022 a 0024 já foram publicadas e não mudam. Aqui as funções delas são trocadas, e cada troca mostra só o
trecho que muda.

- Uma renovação que não terminou pode ter gasto o código: ninguém a assume, e a empresa conecta de novo (D6-01).
- Desconectar durante uma renovação não confirma nada no Bling até o código novo também ser desligado (D6-02).
- Um evento diz em qual geração foi aceito, e só encontra um destino nela (D6-03).
- Confirmar um vínculo devolve o registro que ficou gravado (D6-04).
- A pausa pedida pelo Bling vale inteira, também para quem já tinha a vez, e só para a conexão que a recebeu (D6-05).
"""

import sqlalchemy as sa
from alembic import context, op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None

_API, _WORKER = "bling_ai_api", "bling_ai_worker"
_NEW_FAILURE = "'renewal_lost'"


def _previous(number: str):
    return context.script.get_revision(number).module


def _change(source: str, *changes: tuple[str, str]) -> str:
    """A função publicada, com os trechos trocados. Cada um precisa existir uma vez só."""
    for old, new in changes:
        if source.count(old) != 1:
            raise RuntimeError("O trecho a trocar não é único na função publicada.")
        source = source.replace(old, new)
    return source


# Um arrendamento vencido é de alguém que parou no meio, talvez depois de o Bling trocar o código. Usar o anterior de
# novo faria um servidor rigoroso cortar tudo, e guardá-lo não adiantaria.
_ABANDONED = """
    ELSIF known.renewal_id IS NOT NULL THEN
        UPDATE public.bling_connections c
            SET status = 'reconnect', ended_at = clock_timestamp(), renewal_id = NULL, renewal_until = NULL
            WHERE c.id = known.id;
        DELETE FROM public.bling_credentials k
            WHERE k.company_id = known.company_id AND k.connector = known.connector;
        RETURN 'lost';
    END IF;
    UPDATE public.bling_connections c
        SET renewal_id = p_renewal"""

# Quem renovava recebeu, ou ainda vai receber, um código que ninguém guardou. Só ele pode desligá-lo e dizer isso.
_SETTLE_RENEWAL = """
CREATE FUNCTION settle_bling_renewal(p_renewal uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    UPDATE public.bling_connections c SET remote_revocation = 'done', interrupted_renewal = NULL
        WHERE c.interrupted_renewal = p_renewal AND c.status = 'disconnected';
    RETURN FOUND;
END $$
"""

# Quanto falta da pausa pedida pelo Bling. Quem reservou a vez antes dela pergunta de novo depois de esperar.
_PAUSE = """
CREATE FUNCTION bling_pause(p_connector text) RETURNS double precision
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    IF public.actor_role() IS NULL THEN
        RAISE EXCEPTION 'Só quem participa da empresa consulta o Bling.' USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN (
        SELECT coalesce(greatest(extract(epoch FROM max(t.held_until) - clock_timestamp()), 0), 0)
        FROM public.bling_turns t
        WHERE t.queue = ANY(public.bling_turn_keys(public.actor_company(), p_connector)));
END $$
"""

# Um dia é o teto: um valor absurdo na resposta não pode parar a empresa para sempre.
_LONGEST_PAUSE = 86400


def _new() -> tuple[dict[str, str], dict[str, str]]:
    base, links, health = _previous("0022"), _previous("0023"), _previous("0024")
    link_changes = (
        (
            "uuid,\n                                 p_new uuid) RETURNS text",
            "uuid,\n                                 OUT outcome text, OUT link uuid)",
        ),
    )
    person_changes = (
        (
            "uuid,\n                                  p_new uuid) RETURNS text",
            "uuid,\n                                  OUT outcome text, OUT link uuid)",
        ),
    )
    common = (
        ("        RETURN 'changed';", "        outcome := 'changed';\n        RETURN;"),
        (
            "        RETURN 'taken';\n    ELSIF known.id IS NOT NULL THEN",
            "        outcome := 'taken';\n        link := known.id;\n        RETURN;\n"
            "    ELSIF known.id IS NOT NULL THEN\n        link := known.id;",
        ),
        ("            (id, company_id, connector,", "            (company_id, connector,"),
        ("            VALUES (p_new, company,", "            VALUES (company,"),
        (
            "                    clock_timestamp());\n    END IF;",
            "                    clock_timestamp())\n            RETURNING id INTO link;\n    END IF;",
        ),
        ("    RETURN 'confirmed';", "    outcome := 'confirmed';"),
    )
    for_api = {
        "begin_bling_renewal(text, integer, integer, uuid, integer)": _change(
            base._BEGIN_RENEWAL,
            ("\n    END IF;\n    UPDATE public.bling_connections c\n        SET renewal_id = p_renewal", _ABANDONED),
        ),
        "disconnect_bling(text)": _change(
            base._DISCONNECT,
            ("OUT connection uuid,", "OUT connection uuid, OUT renewing boolean,"),
            (
                "            renewal_id = NULL, renewal_until = NULL",
                "            renewal_id = NULL, renewal_until = NULL, interrupted_renewal = known.renewal_id",
            ),
            (
                "INTO connection, generation;",
                "INTO connection, generation;\n    renewing := known.renewal_id IS NOT NULL;",
            ),
        ),
        "settle_bling_revocation(uuid, integer)": _change(
            base._SETTLE,
            (
                "AND c.status = 'disconnected';",
                "AND c.status = 'disconnected'\n          AND c.interrupted_renewal IS NULL;",
            ),
        ),
        "settle_bling_renewal(uuid)": _SETTLE_RENEWAL,
        "link_bling_store(text, integer, text, uuid)": _change(
            links._LINK_STORE,
            *link_changes,
            *common,
            ("        RETURN 'no_unit';", "        outcome := 'no_unit';\n        RETURN;"),
        ),
        "link_bling_person(text, integer, text, text, uuid)": _change(links._LINK_PERSON, *person_changes, *common),
        "hold_bling(text, integer, double precision)": _change(
            health._HOLD,
            ("hold_bling(p_connector text, p_seconds", "hold_bling(p_connector text, p_generation integer, p_seconds"),
            ("least(greatest(p_seconds, 0), 60)", f"least(greatest(p_seconds, 0), {_LONGEST_PAUSE})"),
            (
                "    -- Na ordem de take_bling_turn",
                "    -- O pedido foi à conexão que consultou. Se a empresa já usa outra, ela que ouça do Bling.\n"
                "    IF NOT EXISTS (SELECT FROM public.bling_connections c\n"
                "                   WHERE c.company_id = public.actor_company() AND c.connector = p_connector\n"
                "                     AND c.generation = p_generation) THEN\n"
                "        RETURN;\n    END IF;\n    -- Na ordem de take_bling_turn",
            ),
            (
                "(queue, lane, next_at) VALUES (wanted, kind, until)",
                "(queue, lane, next_at, held_until) VALUES (wanted, kind, until, until)",
            ),
            (
                "SET next_at = greatest(t.next_at, until);",
                "SET next_at = greatest(t.next_at, until),\n"
                "                    held_until = greatest(t.held_until, until);",
            ),
        ),
        "bling_pause(text)": _PAUSE,
    }
    for_worker = {
        "resolve_bling_destination(uuid, text, integer, text, text, text, integer, integer)": _change(
            links._RESOLVE,
            ("p_connector text, p_store text,", "p_connector text, p_generation integer, p_store text,"),
            (
                "    SELECT * INTO store FROM",
                "    -- O evento foi aceito em outra conexão: os mesmos códigos podem ser de outra conta.\n"
                "    IF NOT EXISTS (\n"
                "        SELECT FROM public.bling_connections c\n"
                "        WHERE c.company_id = p_company AND c.connector = p_connector AND c.generation = p_generation)"
                " THEN\n        outcome := 'old_connection';\n        RETURN;\n    END IF;\n"
                "    SELECT * INTO store FROM",
            ),
        )
    }
    return for_api, for_worker


def _old() -> tuple[dict[str, str], dict[str, str]]:
    """As mesmas funções, como foram publicadas."""
    known = {**_previous("0022")._FOR_API, **_previous("0023")._FOR_API, **_previous("0024")._FOR_API}
    names = (
        "begin_bling_renewal",
        "disconnect_bling",
        "settle_bling_revocation",
        "link_bling_store",
        "link_bling_person",
        "hold_bling",
    )
    return {k: v for k, v in known.items() if k.split("(")[0] in names}, _previous("0023")._FOR_WORKER


def _swap(before: tuple[dict[str, str], dict[str, str]], after: tuple[dict[str, str], dict[str, str]]) -> None:
    op.execute(f"DROP FUNCTION {', '.join((*before[0], *before[1]))}")
    for statement in (*after[0].values(), *after[1].values()):
        op.execute(statement)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {', '.join((*after[0], *after[1]))} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {', '.join(after[0])} TO {_API}")
    op.execute(f"GRANT EXECUTE ON FUNCTION {', '.join(after[1])} TO {_WORKER}")


def _known_failures() -> str:
    return f"{_previous('0022')._FAILURES}, {_previous('0024')._NEW_FAILURES}"


def _failures(names: str) -> None:
    for table in ("bling_attempts", "bling_health"):
        _previous("0016")._check(f"ck_{table}_failure_known", table, f"failure::text IN ({names})")


def upgrade() -> None:
    # Só tem sentido com a conexão desligada: a renovação que ela interrompeu.
    op.add_column("bling_connections", sa.Column("interrupted_renewal", sa.Uuid(), nullable=True))
    op.add_column("bling_turns", sa.Column("held_until", sa.DateTime(timezone=True), nullable=True))
    _failures(f"{_known_failures()}, {_NEW_FAILURE}")
    _swap(_old(), _new())


def downgrade() -> None:
    _swap(_new(), _old())
    for table in ("bling_attempts", "bling_health"):
        op.execute(f"UPDATE {table} SET failure = 'renewal' WHERE failure::text = {_NEW_FAILURE}")  # noqa: S608
    _failures(_known_failures())
    op.drop_column("bling_turns", "held_until")
    op.drop_column("bling_connections", "interrupted_renewal")
