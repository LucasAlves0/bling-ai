"""Um aviso do navegador toca uma vez, para quem o pediu, e um de cada vez. Desenho em docs/OFFERS.md.

Revisão: 0039
Anterior: 0038

Correções da auditoria das entregas 6 a 9 (D9-04, Issue 95):

- Só o primeiro recebimento de um aviso que saiu pode mostrá-lo, e só pela inscrição para a qual ele foi enviado. Um
  aviso repetido, atrasado ou de uma inscrição encerrada fica em silêncio. A sugestão continua na página.
- O intervalo entre dois avisos da mesma pessoa é decidido por um worker de cada vez, e uma nova tentativa também conta.
"""

from alembic import context, op

revision = "0039"
down_revision = "0038"
branch_labels = None
depends_on = None


def _previous(number: str):
    return context.script.get_revision(number).module


def _change(source: str, *changes: tuple[str, str]) -> str:
    return _previous("0025")._change(source, *changes)


def _receive(once: bool) -> str:
    text = _change(_previous("0035")._RECEIVE, ("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION"))
    if not once:
        return text
    return _change(
        text,
        ("    offer public.offers;\n", "    offer public.offers;\n    first boolean;\n"),
        (
            "AND p.sent_at IS NOT NULL;\n",
            # `created` com data de envio é uma tentativa sem resposta: o aviso pode ter chegado mesmo assim.
            "AND p.sent_at IS NOT NULL\n"
            "          AND p.state IN ('created', 'sending', 'accepted', 'failed')\n"
            "          AND EXISTS (SELECT FROM public.push_subscriptions s WHERE s.id = p.subscription_id\n"
            "              AND s.computer_id = who.computer AND s.user_id = who.person AND s.ended_at IS NULL);\n"
            "    first := FOUND;\n",
        ),
        ("    show := public.check_offer", "    show := first AND public.check_offer"),
    )


def _claim(one: bool) -> str:
    text = _previous("0038")._push(strict=True)
    if not one:
        return text
    return _change(
        text,
        (
            "        SELECT * INTO target FROM",
            # Dois workers com dois avisos da mesma pessoa não veriam o envio um do outro. Quem chega depois deixa o
            # dele para a próxima passada, sem esperar: segurar a vez de uma pessoa e pedir a de outra seria um impasse.
            "        IF NOT pg_try_advisory_xact_lock(\n"
            "                hashtextextended(concat_ws(':', 'aviso', offer.company_id, offer.user_id), 0)) THEN\n"
            "            RETURN;\n        END IF;\n"
            "        SELECT * INTO target FROM",
        ),
        (
            "AND p.sent_at > moment",
            "AND p.sent_at IS NOT NULL\n                  AND greatest(p.sent_at, p.claimed_at) > moment",
        ),
    )


def upgrade() -> None:
    op.execute(_receive(once=True))
    op.execute(_claim(one=True))


def downgrade() -> None:
    op.execute(_claim(one=False))
    op.execute(_receive(once=False))
