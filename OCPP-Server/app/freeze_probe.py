"""Diagnostic des gels de la boucle asyncio.

Le chien de garde de main.py mesure la durée d'un gel, mais seulement une fois
la boucle repartie : il ne peut pas dire ce qui la bloquait. Ce module ajoute
deux sondes qui, elles, tournent hors de la boucle :

- un thread de surveillance qui, quand la boucle ne répond plus depuis
  STACK_DUMP_AFTER_S, écrit dans les logs serveur la pile d'appels du thread
  de la boucle à cet instant (la ligne exacte qui bloque), puis une seconde
  pile si le gel dure encore STACK_DUMP_AGAIN_S plus tard ;
- une mesure de chaque requête SQLite : celles qui dépassent
  SLOW_QUERY_WARN_S sont signalées avec leur durée, le thread qui les a
  lancées et le début de la requête. Une attente de verrou SQLite
  (busy_timeout) apparaît ainsi comme une requête lente.
"""
import logging
import sys
import threading
import time
import traceback

from sqlalchemy import event

logger = logging.getLogger("ocpp-server")

# Gel au-delà duquel la pile de la boucle est écrite dans les logs.
STACK_DUMP_AFTER_S = 4.0
# Pile supplémentaire si le gel dure encore ce délai après la première.
STACK_DUMP_AGAIN_S = 15.0
# Requête SQLite signalée au-delà de cette durée.
SLOW_QUERY_WARN_S = 1.0
# Nombre maximal de cadres de pile écrits (les plus proches du blocage).
MAX_FRAMES = 25

_heartbeat = time.monotonic()
_loop_thread_id: int | None = None
_started = False


def _format_stack(thread_id: int) -> str:
    frame = sys._current_frames().get(thread_id)
    if frame is None:
        return "(pile indisponible)"
    lines = traceback.format_stack(frame)[-MAX_FRAMES:]
    return "".join(lines).rstrip()


def _watch(interval: float = 0.5):
    dumped_at = None
    while True:
        time.sleep(interval)
        stalled = time.monotonic() - _heartbeat
        if stalled < STACK_DUMP_AFTER_S:
            dumped_at = None
            continue
        if dumped_at is not None and stalled - dumped_at < STACK_DUMP_AGAIN_S:
            continue
        dumped_at = stalled
        if _loop_thread_id is None:
            continue
        logger.warning("Boucle asyncio bloquée depuis %.1f s, pile d'appels en cours :\n%s",
                       stalled, _format_stack(_loop_thread_id))


async def run_heartbeat(interval: float = 0.25):
    """Tâche asyncio : signale au thread de surveillance que la boucle tourne."""
    import asyncio
    global _heartbeat, _loop_thread_id, _started
    _loop_thread_id = threading.get_ident()
    _heartbeat = time.monotonic()
    if not _started:
        _started = True
        threading.Thread(target=_watch, name="freeze-probe", daemon=True).start()
    while True:
        _heartbeat = time.monotonic()
        await asyncio.sleep(interval)


def _before_execute(conn, cursor, statement, parameters, context, executemany):
    conn.info.setdefault("_probe_start", []).append(time.monotonic())


def _after_execute(conn, cursor, statement, parameters, context, executemany):
    starts = conn.info.get("_probe_start")
    if not starts:
        return
    elapsed = time.monotonic() - starts.pop()
    if elapsed >= SLOW_QUERY_WARN_S:
        thread = threading.current_thread()
        where = "boucle asyncio" if thread.ident == _loop_thread_id else f"thread {thread.name}"
        logger.warning("Requête SQLite lente : %.2f s (%s) : %s",
                       elapsed, where, " ".join(str(statement).split())[:300])


def _on_error(exception_context):
    conn = exception_context.connection
    if conn is not None:
        starts = conn.info.get("_probe_start")
        if starts:
            elapsed = time.monotonic() - starts.pop()
            if elapsed >= SLOW_QUERY_WARN_S:
                logger.warning("Requête SQLite en échec après %.2f s : %s", elapsed,
                               exception_context.original_exception)


def instrument_engine(engine) -> None:
    """Branche la mesure des requêtes lentes sur un moteur SQLAlchemy."""
    if event.contains(engine, "before_cursor_execute", _before_execute):
        return
    event.listen(engine, "before_cursor_execute", _before_execute)
    event.listen(engine, "after_cursor_execute", _after_execute)
    event.listen(engine, "handle_error", _on_error)
