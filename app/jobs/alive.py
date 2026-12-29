"""Há um worker trabalhando? É o que o contêiner pergunta de tempos em tempos: python -m app.jobs.alive

Separado de `app.jobs check` por dois motivos. Aquele carrega o worker inteiro, o que é caro para repetir a cada meio
minuto. E ele também avisa de tarefas atrasadas ou que falharam, o que alguém precisa ver, mas reiniciar não resolve.
"""

import psycopg

from app.config import DatabaseConfigurationError, WorkerDatabase, require_database_settings

SILENCE_SECONDS = 60  # o worker dá sinal a cada 10
_ALIVE = """
SELECT EXISTS (SELECT FROM fila.procrastinate_workers WHERE last_heartbeat > now() - make_interval(secs => %s))
"""


def main() -> None:
    try:
        settings = require_database_settings(WorkerDatabase)
        with psycopg.connect(**settings.connection("bling-ai-saude")) as connection:
            alive = connection.execute(_ALIVE, [SILENCE_SECONDS]).fetchone()[0]
    except (DatabaseConfigurationError, psycopg.Error) as exc:
        raise SystemExit(f"Sem resposta do banco ({type(exc).__name__}).") from None  # o erro pode citar o endereço
    if not alive:
        raise SystemExit("Nenhum worker deu sinal no último minuto.")


if __name__ == "__main__":
    main()
