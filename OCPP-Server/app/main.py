import asyncio
import logging
import os
from datetime import datetime

from fastapi import FastAPI, WebSocket
from fastapi.responses import FileResponse, Response, StreamingResponse
from starlette.websockets import WebSocketDisconnect
from sqlalchemy.orm import Session
from ocpp.v16 import call
from ocpp.v16.enums import MessageTrigger

from .db import init_db, SessionLocal, engine
from .models import Charger, ChargerMode, Transaction, ConnectorStatus
from .pricing import freeze_transaction_cost
from .api import router as api_router
from .ws_adapter import StarletteWebSocketAdapter
from .csms_local import LocalChargePoint, CONNECTED_CHARGERS
from .relay import run_relay
from .scheduler import run_scheduler
from . import mqtt_bridge
from . import server_logs
from . import queue_watch
from . import notifications
from . import freeze_probe
from .sse import sse_stream
from .auth import get_current_user, oauth2_scheme
from fastapi import Depends

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("ocpp-server")
server_logs.install()

app = FastAPI(title="OCPP Server")
app.include_router(api_router)

STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
ROOT_DIR = os.path.dirname(os.path.dirname(__file__))


@app.get("/")
@app.get("/admin")
def admin_page():
    return FileResponse(os.path.join(STATIC_DIR, "admin.html"))


def _static_file(filename: str, media_type: str, base: str = STATIC_DIR,
                 extra_headers: dict | None = None):
    path = os.path.join(base, filename)
    if not os.path.exists(path):
        return Response(status_code=404)
    resp = FileResponse(path, media_type=media_type)
    for k, v in (extra_headers or {}).items():
        resp.headers[k] = v
    return resp


@app.get("/manifest.webmanifest")
def pwa_manifest():
    return _static_file("manifest.webmanifest", "application/manifest+json")


@app.get("/sw.js")
def pwa_service_worker():
    return _static_file(
        "sw.js", "application/javascript",
        extra_headers={"Service-Worker-Allowed": "./", "Cache-Control": "no-cache"},
    )


@app.get("/icon.svg")
def pwa_icon_svg():
    return _static_file("icon.svg", "image/svg+xml")


@app.get("/icon.png")
def pwa_icon_png():
    return _static_file("icon.png", "image/png", base=ROOT_DIR)


@app.get("/icon-192.png")
def pwa_icon_192():
    return _static_file("icon-192.png", "image/png")


@app.get("/icon-512.png")
def pwa_icon_512():
    return _static_file("icon-512.png", "image/png")


@app.get("/icon-512-maskable.png")
def pwa_icon_512_maskable():
    return _static_file("icon-512-maskable.png", "image/png")


# --- SSE : flux d'événements temps-réel ---

@app.get("/api/events")
async def events_stream(token: str = ""):
    """Flux Server-Sent Events. Authentification via query param ?token=...
    (EventSource du navigateur ne supporte pas les headers Authorization)."""
    from fastapi import Query
    if not token:
        from fastapi.responses import Response as _Resp
        return _Resp(status_code=401, content="Token manquant")
    # Valide le token avant d'ouvrir le flux
    try:
        get_current_user(token)
    except Exception:
        from fastapi.responses import Response as _Resp
        return _Resp(status_code=401, content="Token invalide")
    return StreamingResponse(
        sse_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


def _reconcile_stale_transactions():
    db = SessionLocal()
    try:
        active_transactions = db.query(Transaction).filter(Transaction.status == "active").all()
        closed = 0
        for txn in active_transactions:
            status_row = db.query(ConnectorStatus).filter(
                ConnectorStatus.charger_id == txn.charger_id,
                ConnectorStatus.connector_id == txn.connector_id,
            ).first()
            if status_row and status_row.status == "Available":
                txn.stop_time = datetime.utcnow()
                if txn.meter_stop is None:
                    txn.meter_stop = txn.meter_start
                txn.status = "completed"
                db.flush()
                freeze_transaction_cost(db, txn)
                closed += 1
        if closed:
            db.commit()
            logger.info("Rattrapage au démarrage : %d session(s) restée(s) active(s) à tort clôturée(s)", closed)
    finally:
        db.close()


# Seuil au-delà duquel un gel de la boucle asyncio est signalé dans les logs
# serveur. Tout le trafic OCPP passe par cette boucle : gelée plus de
# quelques secondes, la borne ne reçoit plus de réponse et finit par se
# déconnecter (un gel de plusieurs minutes s'est déjà produit).
LOOP_LAG_WARN_S = 3.0


async def _loop_watchdog(interval: float = 1.0):
    """Mesure le retard de la boucle asyncio et le signale (WARNING) quand il
    dépasse LOOP_LAG_WARN_S, avec sa durée : sans cette trace, un gel du
    serveur ne se voyait qu'à ses conséquences (borne déconnectée)."""
    loop = asyncio.get_running_loop()
    while True:
        before = loop.time()
        await asyncio.sleep(interval)
        lag = loop.time() - before - interval
        if lag > LOOP_LAG_WARN_S:
            logger.warning("Serveur gelé pendant %.1f s (boucle asyncio bloquée) : "
                           "les bornes n'ont reçu aucune réponse pendant ce temps", lag)


@app.on_event("startup")
async def on_startup():
    freeze_probe.instrument_engine(engine)
    init_db()
    _reconcile_stale_transactions()
    asyncio.create_task(mqtt_bridge.run_mqtt_bridge())
    asyncio.create_task(run_scheduler())
    asyncio.create_task(_loop_watchdog())
    asyncio.create_task(freeze_probe.run_heartbeat())


APP_VERSION = "0.19.48"


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.get("/api/version")
def get_version():
    return {"version": APP_VERSION}


def _pick_subprotocol(websocket: WebSocket) -> str | None:
    offered = websocket.headers.get("sec-websocket-protocol", "")
    offered_list = [p.strip() for p in offered.split(",") if p.strip()]
    for preferred in ("ocpp1.6", "ocpp2.0.1", "ocpp2.0"):
        if preferred in offered_list:
            return preferred
    return offered_list[0] if offered_list else None


async def _refresh_connector_statuses(cp, charger_id: str):
    db = SessionLocal()
    try:
        connector_ids = [
            row[0] for row in
            db.query(ConnectorStatus.connector_id).filter(
                ConnectorStatus.charger_id == charger_id, ConnectorStatus.connector_id != 0
            ).distinct().all()
        ]
    finally:
        db.close()
    for connector_id in connector_ids:
        try:
            await cp.call(call.TriggerMessage(
                requested_message=MessageTrigger.status_notification, connector_id=connector_id
            ))
        except Exception:
            logger.debug("TriggerMessage StatusNotification non supporté par %s", charger_id, exc_info=True)


@app.websocket("/ocpp/{charge_point_id}")
async def ocpp_endpoint(websocket: WebSocket, charge_point_id: str):
    subprotocol = _pick_subprotocol(websocket)
    await websocket.accept(subprotocol=subprotocol)
    logger.info("Nouvelle connexion OCPP : %s (sous-protocole %s)", charge_point_id, subprotocol)

    db: Session = SessionLocal()
    try:
        charger = db.query(Charger).filter(Charger.id == charge_point_id).first()
        if not charger:
            charger = Charger(id=charge_point_id, mode=ChargerMode.local)
            db.add(charger)
            db.commit()
        elif charger.deleted_at is not None:
            charger.deleted_at = None
            db.commit()
        mode = charger.mode
        relay_url = charger.relay_url
        display_name = charger.display_name
    finally:
        db.close()

    await mqtt_bridge.publish_discovery(charge_point_id, mode.value, display_name)

    try:
        if mode == ChargerMode.relay:
            if not relay_url:
                logger.error("Borne %s en mode relais sans relay_url configurée", charge_point_id)
                await websocket.close()
                return
            await mqtt_bridge.publish_online(charge_point_id, True)
            try:
                await run_relay(charge_point_id, relay_url, websocket, subprotocol,
                                incoming_headers=websocket.headers)
            finally:
                await mqtt_bridge.publish_online(charge_point_id, False)
        else:
            connection = StarletteWebSocketAdapter(websocket)
            cp = LocalChargePoint(charge_point_id, connection)
            old_cp = CONNECTED_CHARGERS.get(charge_point_id)
            if old_cp is not None and old_cp is not cp:
                # Une connexion précédente existe encore pour cette borne (ex.
                # coupure réseau brève : la borne rouvre une nouvelle connexion
                # avant que le serveur ait détecté que l'ancienne était morte).
                # Sans ça, l'ancienne tâche peut encore tenter d'envoyer sur son
                # socket au même moment où celui-ci se ferme, ce qui plantait
                # avec "Unexpected ASGI message 'websocket.send', after sending
                # 'websocket.close'" (observé en prod, plusieurs reconnexions
                # rapprochées en l'espace d'une minute). On ferme explicitement
                # l'ancien socket pour qu'elle se termine proprement à la place
                # (WebSocketDisconnect, déjà géré plus bas).
                try:
                    await old_cp._connection._ws.close()
                except Exception:
                    pass
            CONNECTED_CHARGERS[charge_point_id] = cp
            queue_watch.note_connect(charge_point_id)
            notifications.charger_connected(charge_point_id)
            await mqtt_bridge.publish_online(charge_point_id, True)
            try:
                asyncio.create_task(_refresh_connector_statuses(cp, charge_point_id))
                await cp.start()
            finally:
                # Ne retire l'entrée que si c'est bien CETTE connexion qui y est
                # encore : sinon, la connexion qui vient de se terminer est
                # l'ancienne (cf. ci-dessus) et retirer l'entrée effacerait à
                # tort la borne comme déconnectée alors que la nouvelle tourne.
                if CONNECTED_CHARGERS.get(charge_point_id) is cp:
                    CONNECTED_CHARGERS.pop(charge_point_id, None)
                    from .sse import sse_notify
                    sse_notify("charger_disconnected", {"charger_id": charge_point_id})
                    notifications.charger_disconnected(charge_point_id)
                    await mqtt_bridge.publish_online(charge_point_id, False)
    except (ConnectionError, WebSocketDisconnect):
        logger.info("Borne %s déconnectée", charge_point_id)
    except Exception:
        logger.exception("Erreur sur la connexion OCPP de %s", charge_point_id)
