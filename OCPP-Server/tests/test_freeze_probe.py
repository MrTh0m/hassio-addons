"""Sondes de diagnostic des gels : pile de la boucle bloquée, requêtes SQLite lentes."""
import asyncio
import logging
import time

from sqlalchemy import create_engine, text

from app import freeze_probe


def test_slow_query_is_logged(caplog, monkeypatch):
    monkeypatch.setattr(freeze_probe, "SLOW_QUERY_WARN_S", 0.05)
    eng = create_engine("sqlite://")

    @__import__("sqlalchemy").event.listens_for(eng, "connect")
    def _fn(dbapi_conn, _rec):
        dbapi_conn.create_function("pause", 1, lambda s: time.sleep(s) or 0)

    freeze_probe.instrument_engine(eng)
    freeze_probe.instrument_engine(eng)  # deuxième appel sans effet
    with caplog.at_level(logging.WARNING, logger="ocpp-server"):
        with eng.connect() as conn:
            conn.execute(text("SELECT 1")).fetchall()
            conn.execute(text("SELECT pause(0.1)")).fetchall()
    slow = [r for r in caplog.records if "Requête SQLite lente" in r.getMessage()]
    assert len(slow) == 1
    assert "pause" in slow[0].getMessage()


def test_blocked_loop_stack_is_logged(caplog, monkeypatch):
    monkeypatch.setattr(freeze_probe, "STACK_DUMP_AFTER_S", 0.3)

    def blocking_call_under_test():
        time.sleep(1.0)

    async def scenario():
        task = asyncio.create_task(freeze_probe.run_heartbeat(interval=0.05))
        await asyncio.sleep(0.2)
        blocking_call_under_test()
        await asyncio.sleep(0.1)
        task.cancel()

    with caplog.at_level(logging.WARNING, logger="ocpp-server"):
        asyncio.run(scenario())
    dumps = [r.getMessage() for r in caplog.records if "pile d'appels" in r.getMessage()]
    assert dumps, "aucune pile écrite pendant le gel"
    assert "blocking_call_under_test" in dumps[0]
