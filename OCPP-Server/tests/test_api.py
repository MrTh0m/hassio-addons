"""
Tests d'intégration pour app/api.py.
Utilise une base SQLite en mémoire et le client de test FastAPI.
"""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest
from datetime import datetime
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

os.environ["OCPP_DATA_DIR"] = "/tmp/test_ocpp"
os.environ["OCPP_ADMIN_PASSWORD"] = "testpass"
os.environ.setdefault("OCPP_SECRET_KEY", "test-secret")

from app.models import Base, Charger, ChargerMode, Transaction, TariffPlan, TariffPeriod, Vehicle
import app.db as _app_db
from app.main import app

# Base SQLite en mémoire partagée entre les tests et l'app
TEST_ENGINE = create_engine(
    "sqlite:///file:testdb?mode=memory&cache=shared&uri=true",
    connect_args={"check_same_thread": False}
)
TestingSession = sessionmaker(bind=TEST_ENGINE, autoflush=False, autocommit=False)

# Patcher l'engine et la session de l'app
_app_db.engine = TEST_ENGINE
_app_db.SessionLocal = TestingSession

def override_get_db():
    db = TestingSession()
    try:
        yield db
    finally:
        db.close()

from app.db import get_db
app.dependency_overrides[get_db] = override_get_db


@pytest.fixture(autouse=True)
def setup_db():
    Base.metadata.create_all(TEST_ENGINE)
    from app.auth import hash_password
    from app.models import User, UserRole, UserPermission
    db = TestingSession()
    admin = User(username="admin", password_hash=hash_password("testpass"), role=UserRole.admin)
    db.add(admin)
    db.flush()
    db.add(UserPermission(user_id=admin.id))
    db.commit()
    db.close()
    yield
    Base.metadata.drop_all(TEST_ENGINE)

@pytest.fixture
def client():
    return TestClient(app)

@pytest.fixture
def token(client):
    r = client.post("/api/auth/login", data={"username": "admin", "password": "testpass"})
    assert r.status_code == 200
    return r.json()["access_token"]

@pytest.fixture
def auth(token):
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

def test_login_ok(client):
    r = client.post("/api/auth/login", data={"username": "admin", "password": "testpass"})
    assert r.status_code == 200
    assert "access_token" in r.json()

def test_login_bad_password(client):
    r = client.post("/api/auth/login", data={"username": "admin", "password": "wrong"})
    assert r.status_code == 401

def test_protected_endpoint_no_token(client):
    r = client.get("/api/chargers")
    assert r.status_code == 401

def test_me(client, auth):
    r = client.get("/api/auth/me", headers=auth)
    assert r.status_code == 200
    assert r.json()["role"] == "admin"


# ---------------------------------------------------------------------------
# Chargers
# ---------------------------------------------------------------------------

def test_list_chargers_empty(client, auth):
    r = client.get("/api/chargers", headers=auth)
    assert r.status_code == 200
    assert r.json() == []

def test_charger_display_name(client, auth):
    db = TestingSession()
    db.add(Charger(id="test-id", mode=ChargerMode.local))
    db.commit()
    db.close()

    r = client.put("/api/chargers/test-id/display-name",
                   json={"display_name": "Maison"}, headers=auth)
    assert r.status_code == 200

    r = client.get("/api/chargers/test-id", headers=auth)
    assert r.json()["display_name"] == "Maison"

def test_charger_display_name_clear(client, auth):
    db = TestingSession()
    db.add(Charger(id="test-id", mode=ChargerMode.local, display_name="Maison"))
    db.commit()
    db.close()

    r = client.put("/api/chargers/test-id/display-name",
                   json={"display_name": ""}, headers=auth)
    assert r.status_code == 200
    r = client.get("/api/chargers/test-id", headers=auth)
    assert r.json()["display_name"] is None

def test_delete_charger(client, auth):
    """Suppression logique (soft-delete) : la borne reste visible dans la
    liste, grisée (active=False), pas de suppression physique."""
    db = TestingSession()
    db.add(Charger(id="del-id", mode=ChargerMode.local))
    db.commit()
    db.close()

    r = client.delete("/api/chargers/del-id", headers=auth)
    assert r.status_code == 200
    r = client.get("/api/chargers", headers=auth)
    chargers = r.json()
    deleted = next(c for c in chargers if c["id"] == "del-id")
    assert deleted["active"] is False


# ---------------------------------------------------------------------------
# Sessions / recalcul
# ---------------------------------------------------------------------------

def _make_completed_session(db, meter_start, meter_stop, energy_wh=None):
    charger = Charger(id="c1", mode=ChargerMode.local)
    db.add(charger)
    txn = Transaction(
        charger_id="c1", connector_id=1,
        meter_start=meter_start, meter_stop=meter_stop,
        start_time=datetime(2026, 8, 6, 17, 0),
        stop_time=datetime(2026, 8, 6, 17, 30),
        status="completed",
        energy_wh=energy_wh,
    )
    db.add(txn)
    db.commit()
    db.refresh(txn)
    return txn.id

def test_recalculate_session_corrige_energie(client, auth):
    """Recalcul depuis meter_start/stop corrige une energy_wh corrompue."""
    db = TestingSession()
    txn_id = _make_completed_session(db, meter_start=95972, meter_stop=98075, energy_wh=98075.0)
    db.close()

    r = client.post(f"/api/sessions/{txn_id}/recalculate", headers=auth)
    assert r.status_code == 200
    data = r.json()
    assert data["energy_wh"] == pytest.approx(2103.0)

def test_recalculate_session_active_refuse(client, auth):
    """Recalcul refusé sur une session active."""
    db = TestingSession()
    charger = Charger(id="c2", mode=ChargerMode.local)
    db.add(charger)
    txn = Transaction(
        charger_id="c2", connector_id=1,
        meter_start=98075, meter_stop=None,
        start_time=datetime(2026, 8, 7, 10, 0),
        status="active",
    )
    db.add(txn)
    db.commit()
    txn_id = txn.id
    db.close()

    r = client.post(f"/api/sessions/{txn_id}/recalculate", headers=auth)
    assert r.status_code == 400

def test_recalculate_sans_meter_stop_refuse(client, auth):
    """Recalcul refusé si meter_stop absent."""
    db = TestingSession()
    charger = Charger(id="c3", mode=ChargerMode.local)
    db.add(charger)
    txn = Transaction(
        charger_id="c3", connector_id=1,
        meter_start=98075, meter_stop=None,
        start_time=datetime(2026, 8, 7, 10, 0),
        stop_time=datetime(2026, 8, 7, 11, 0),
        status="completed",
    )
    db.add(txn)
    db.commit()
    txn_id = txn.id
    db.close()

    r = client.post(f"/api/sessions/{txn_id}/recalculate", headers=auth)
    assert r.status_code == 400

def test_recalculate_avec_tarif(client, auth):
    """Recalcul inclut le coût si un tarif est associé."""
    db = TestingSession()
    plan = TariffPlan(name="Test", is_default=True, fixed_price=0.20)
    db.add(plan)
    db.flush()
    period = TariffPeriod(
        tariff_plan_id=plan.id, name="Plein", price=0.20,
        days_of_week="0,1,2,3,4,5,6", start_time="00:00", end_time="23:59"
    )
    db.add(period)
    txn_id = _make_completed_session(db, meter_start=0, meter_stop=10000, energy_wh=98075.0)
    db.close()

    r = client.post(f"/api/sessions/{txn_id}/recalculate", headers=auth)
    assert r.status_code == 200
    data = r.json()
    assert data["energy_wh"] == pytest.approx(10000.0)
    assert data["cost"] == pytest.approx(10000 / 1000 * 0.20, rel=1e-3)


# ---------------------------------------------------------------------------
# Véhicules
# ---------------------------------------------------------------------------

def test_create_vehicle(client, auth):
    r = client.post("/api/vehicles", json={"name": "Panda", "battery_capacity_kwh": 44.0}, headers=auth)
    assert r.status_code == 200
    vid = r.json()["id"]

    r = client.get("/api/vehicles", headers=auth)
    vehicles = r.json()
    assert any(v["id"] == vid and v["name"] == "Panda" for v in vehicles)

def test_vehicle_idtag_unique(client, auth):
    client.post("/api/vehicles", json={"name": "V1", "id_tag": "TAG1"}, headers=auth)
    r = client.post("/api/vehicles", json={"name": "V2", "id_tag": "TAG1"}, headers=auth)
    assert r.status_code == 400

def test_delete_vehicle(client, auth):
    """Suppression logique (soft-delete) : le véhicule reste visible dans la
    liste, grisé (active=False), pas de suppression physique."""
    r = client.post("/api/vehicles", json={"name": "ToDelete"}, headers=auth)
    vid = r.json()["id"]
    r = client.delete(f"/api/vehicles/{vid}", headers=auth)
    assert r.status_code == 200
    r = client.get("/api/vehicles", headers=auth)
    vehicles = r.json()
    deleted = next(v for v in vehicles if v["id"] == vid)
    assert deleted["active"] is False

def test_reactivate_vehicle(client, auth):
    """Réactiver un véhicule désactivé annule le soft-delete."""
    r = client.post("/api/vehicles", json={"name": "ToReactivate"}, headers=auth)
    vid = r.json()["id"]
    client.delete(f"/api/vehicles/{vid}", headers=auth)
    r = client.post(f"/api/vehicles/{vid}/reactivate", headers=auth)
    assert r.status_code == 200
    r = client.get("/api/vehicles", headers=auth)
    reactivated = next(v for v in r.json() if v["id"] == vid)
    assert reactivated["active"] is True

def test_hard_delete_vehicle(client, auth):
    """Suppression définitive : le véhicule disparait vraiment de la liste."""
    r = client.post("/api/vehicles", json={"name": "ToHardDelete"}, headers=auth)
    vid = r.json()["id"]
    r = client.delete(f"/api/vehicles/{vid}/permanent", headers=auth)
    assert r.status_code == 200
    r = client.get("/api/vehicles", headers=auth)
    assert all(v["id"] != vid for v in r.json())


# ---------------------------------------------------------------------------
# Tarifs
# ---------------------------------------------------------------------------

def test_create_tariff(client, auth):
    r = client.post("/api/tariffs", json={"name": "HP/HC", "is_default": True}, headers=auth)
    assert r.status_code == 200
    plan_id = r.json()["id"]

    r = client.post(f"/api/tariffs/{plan_id}/periods", json={
        "name": "HC", "price": 0.15,
        "days_of_week": "0,1,2,3,4,5,6",
        "start_time": "22:00", "end_time": "06:00"
    }, headers=auth)
    assert r.status_code == 200

    r = client.get("/api/tariffs", headers=auth)
    plans = r.json()
    plan = next(p for p in plans if p["id"] == plan_id)
    assert plan["is_default"] is True
    assert len(plan["periods"]) == 1
    assert plan["periods"][0]["price"] == 0.15

def test_only_one_default_tariff(client, auth):
    """Définir un nouveau tarif par défaut retire l'ancien."""
    r1 = client.post("/api/tariffs", json={"name": "A", "is_default": True}, headers=auth)
    r2 = client.post("/api/tariffs", json={"name": "B", "is_default": True}, headers=auth)
    id1, id2 = r1.json()["id"], r2.json()["id"]

    r = client.get("/api/tariffs", headers=auth)
    plans = {p["id"]: p for p in r.json()}
    assert plans[id1]["is_default"] is False
    assert plans[id2]["is_default"] is True


# ---------------------------------------------------------------------------
# Historique
# ---------------------------------------------------------------------------

def test_history_empty(client, auth):
    r = client.get("/api/history", headers=auth)
    assert r.status_code == 200
    assert r.json() == []

def test_history_contient_charger_display_name(client, auth):
    """La sérialisation des sessions inclut charger_display_name."""
    db = TestingSession()
    charger = Charger(id="named-id", mode=ChargerMode.local, display_name="Maison")
    db.add(charger)
    txn = Transaction(
        charger_id="named-id", connector_id=1,
        meter_start=0, meter_stop=5000,
        start_time=datetime(2026, 8, 7, 10, 0),
        stop_time=datetime(2026, 8, 7, 11, 0),
        status="completed",
    )
    db.add(txn)
    db.commit()
    db.close()

    r = client.get("/api/history", headers=auth)
    assert r.status_code == 200
    sessions = r.json()
    assert len(sessions) == 1
    assert sessions[0]["charger_display_name"] == "Maison"

def test_session_active_ignore_meter_stop(client, auth):
    """Session active : energy_wh calculé sans meter_stop parasite."""
    db = TestingSession()
    charger = Charger(id="c-active", mode=ChargerMode.local)
    db.add(charger)
    txn = Transaction(
        charger_id="c-active", connector_id=1,
        meter_start=98075, meter_stop=196155,  # meter_stop parasite
        start_time=datetime(2026, 8, 7, 10, 0),
        status="active",
    )
    db.add(txn)
    db.commit()
    db.close()

    r = client.get("/api/chargers/c-active/sessions", headers=auth)
    assert r.status_code == 200
    sessions = r.json()
    assert len(sessions) == 1
    # Sans MeterValues et avec ignore_meter_stop → 0.0
    assert sessions[0]["energy_wh"] == 0.0


# ---------------------------------------------------------------------------
# Suppression totale de l'historique : doit aussi nettoyer les MeterValues
# ---------------------------------------------------------------------------

def test_delete_all_history_supprime_metervalues(client, auth):
    """La suppression totale de l'historique doit supprimer les MeterValues
    en même temps que les transactions. Sinon ils restent orphelins et
    peuvent fausser le calcul d'une future session qui hériterait du même id
    SQLite (voir bug découvert en prod : energy_wh=98075 au lieu de 1532)."""
    from app.models import MeterValue
    db = TestingSession()
    charger = Charger(id="c-hist", mode=ChargerMode.local)
    db.add(charger)
    txn = Transaction(
        charger_id="c-hist", connector_id=1,
        meter_start=0, meter_stop=5000,
        start_time=datetime(2026, 8, 7, 10, 0),
        stop_time=datetime(2026, 8, 7, 11, 0),
        status="completed",
    )
    db.add(txn)
    db.flush()
    db.add(MeterValue(
        charger_id="c-hist", transaction_id=txn.id, connector_id=1,
        measurand="Energy.Active.Import.Register", value=2500.0, unit="Wh",
        timestamp=datetime(2026, 8, 7, 10, 30),
    ))
    db.commit()
    db.close()

    r = client.delete("/api/history/all", headers=auth)
    assert r.status_code == 200
    data = r.json()
    assert data["deleted"] == 1
    assert data["meter_values_deleted"] == 1

    db = TestingSession()
    remaining = db.query(MeterValue).count()
    db.close()
    assert remaining == 0


def test_id_reutilise_ne_pollue_pas_nouvelle_session(client, auth):
    """Reproduction exacte du bug de prod : si un MeterValue orphelin (d'une
    session supprimée sans passer par /history/all, ou d'avant ce fix)
    partage le même transaction_id qu'une nouvelle session sur UNE AUTRE
    borne, il ne doit pas polluer son calcul grâce au filtre charger_id."""
    from app.models import MeterValue
    db = TestingSession()
    db.add(Charger(id="charger-A", mode=ChargerMode.local))
    db.add(Charger(id="charger-B", mode=ChargerMode.local))
    txn = Transaction(
        charger_id="charger-B", connector_id=1,
        meter_start=98075, meter_stop=98075,
        start_time=datetime(2026, 8, 6, 15, 57),
        stop_time=datetime(2026, 8, 7, 6, 21),
        status="completed",
    )
    db.add(txn)
    db.flush()
    # MeterValue orphelin : même transaction_id mais autre borne, autre date
    db.add(MeterValue(
        charger_id="charger-A", transaction_id=txn.id, connector_id=2,
        measurand="Energy.Active.Import.Register", value=0.0, unit="Wh",
        timestamp=datetime(2026, 8, 1, 13, 17),
    ))
    db.commit()
    txn_id = txn.id
    db.close()

    r = client.post(f"/api/sessions/{txn_id}/recalculate", headers=auth)
    assert r.status_code == 200
    data = r.json()
    # meter_start == meter_stop == 98075 : la vraie énergie est 0, pas 98075
    # (ce qui se produirait si l'orphelin charger-A était pris en compte)
    assert data["energy_wh"] == 0.0


if __name__ == "__main__":
    pytest.main([__file__, "-v"])


# --- Surveillance de la file de la borne (queue_watch) ---------------------

@pytest.fixture
def qw_db():
    import app.queue_watch as qw, app.diagnostics as dg, app.csms_local as cl
    saved = (qw.SessionLocal, dg.SessionLocal, cl.SessionLocal)
    qw.SessionLocal = dg.SessionLocal = cl.SessionLocal = TestingSession
    yield
    qw.SessionLocal, dg.SessionLocal, cl.SessionLocal = saved


def test_queue_watch_setting_default_off_and_toggle(client, auth, qw_db):
    r = client.get("/api/settings/queue-watch", headers=auth)
    assert r.status_code == 200
    assert r.json()["auto_reset"] is False
    r = client.put("/api/settings/queue-watch", json={"auto_reset": True}, headers=auth)
    assert r.status_code == 200 and r.json()["auto_reset"] is True
    assert client.get("/api/settings/queue-watch", headers=auth).json()["auto_reset"] is True


def test_chargers_expose_uptime_and_queue_blocked(client, auth, qw_db):
    db = TestingSession()
    db.add(Charger(id="cq", mode=ChargerMode.local))
    db.commit()
    db.close()
    r = client.get("/api/chargers", headers=auth)
    assert r.status_code == 200
    c = next(x for x in r.json() if x["id"] == "cq")
    assert "uptime_s" in c and c["queue_blocked"] is None


def test_dump_accepts_range_and_contains_readme(client, auth, qw_db):
    import io, zipfile
    r = client.get("/api/diagnostics/dump?hours=6&max_rows=1000", headers=auth)
    assert r.status_code == 200
    names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert "LISEZMOI.txt" in names and "file-borne.json" in names
    r = client.get("/api/diagnostics/dump?since=2026-10-12T22:00:00Z&until=2026-10-13T01:00:00Z", headers=auth)
    assert r.status_code == 200


# ---------------------------------------------------------------------------
# Réglage des relances après un démarrage avorté (0.19.44)
# ---------------------------------------------------------------------------

def test_start_retry_setting_roundtrip(client, auth, monkeypatch):
    import app.csms_local as _csms
    monkeypatch.setattr(_csms, "SessionLocal", TestingSession)
    r = client.get("/api/settings/start-retry", headers=auth)
    assert r.status_code == 200
    assert r.json() == {"max_retries": 3, "default": 3, "limit": 5}
    r = client.put("/api/settings/start-retry", headers=auth, json={"max_retries": 1})
    assert r.status_code == 200 and r.json()["max_retries"] == 1
    assert client.get("/api/settings/start-retry", headers=auth).json()["max_retries"] == 1
    assert client.put("/api/settings/start-retry", headers=auth, json={"max_retries": 6}).status_code == 400
    assert client.put("/api/settings/start-retry", headers=auth, json={"max_retries": -1}).status_code == 400


def test_start_retry_setting_requires_admin(client):
    assert client.get("/api/settings/start-retry").status_code == 401
    assert client.put("/api/settings/start-retry", json={"max_retries": 1}).status_code == 401


# ---------------------------------------------------------------------------
# Notifications par utilisateur (0.19.45)
# ---------------------------------------------------------------------------

def test_notification_settings_roundtrip(client, auth, monkeypatch):
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    r = client.get("/api/notifications/settings", headers=auth)
    assert r.status_code == 200
    d = r.json()
    assert d["categories"] == ["charge", "idle", "interrupted", "charger", "unauthorized"]
    assert d["push_devices"] == 0 and len(d["vapid_public_key"]) >= 86
    assert d["ha_available"] is False and d["ha_allowed"] is True
    r = client.put("/api/notifications/settings", headers=auth,
                   json={"categories": ["charger"], "push_enabled": True,
                         "ha_services": ["notify.mobile_app_pixel", "mobile_app_ipad", "mobile_app_pixel", ""]})
    assert r.status_code == 200
    assert r.json()["categories"] == ["charger"]
    assert r.json()["ha_services"] == ["mobile_app_pixel", "mobile_app_ipad"]
    # Ancien format (un seul service) toujours accepté.
    r = client.put("/api/notifications/settings", headers=auth, json={"categories": [], "ha_service": "notify.famille"})
    assert r.json()["ha_services"] == ["famille"]
    r = client.put("/api/notifications/settings", headers=auth, json={"categories": [], "ha_services": []})
    assert r.json()["ha_services"] == []
    assert client.put("/api/notifications/settings", headers=auth, json={"categories": ["nope"]}).status_code == 400
    assert client.put("/api/notifications/settings", headers=auth,
                      json={"categories": [], "ha_services": ["ok", "x/../y"]}).status_code == 400
    ha = client.get("/api/notifications/ha-services", headers=auth).json()
    assert ha["available"] is False


def test_push_subscribe_unsubscribe(client, auth):
    sub = {"endpoint": "https://fcm.googleapis.com/fcm/send/abc", "keys": {"p256dh": "k", "auth": "a"}}
    r = client.post("/api/notifications/push/subscribe", headers=auth, json=sub)
    assert r.status_code == 200 and r.json()["push_devices"] == 1
    assert client.post("/api/notifications/push/subscribe", headers=auth, json=sub).json()["push_devices"] == 1
    assert client.post("/api/notifications/push/subscribe", headers=auth,
                       json={"endpoint": "http://x", "keys": {}}).status_code == 400
    r = client.post("/api/notifications/push/unsubscribe", headers=auth, json={"endpoint": sub["endpoint"]})
    assert r.json()["push_devices"] == 0


def test_notification_test_route(client, auth, monkeypatch):
    import app.notifications as notif
    calls = []
    monkeypatch.setattr(notif, "_send_push", lambda info, payload, pem: calls.append(info["endpoint"]))
    client.post("/api/notifications/push/subscribe", headers=auth,
                json={"endpoint": "https://push.example/1", "keys": {"p256dh": "k", "auth": "a"}})
    r = client.post("/api/notifications/test", headers=auth)
    assert r.status_code == 200 and r.json()["push"] == 1
    assert calls == ["https://push.example/1"]


def test_notification_routes_require_login(client):
    assert client.get("/api/notifications/settings").status_code == 401
    assert client.post("/api/notifications/test").status_code == 401


def test_home_assistant_notifications_admin_only(client, auth):
    """Un utilisateur non administrateur n'a pas accès au canal Home Assistant."""
    from app.models import User, UserRole
    from app.auth import hash_password
    db = TestingSession()
    db.add(User(username="bob", password_hash=hash_password("bobpass"), role=UserRole.user))
    db.commit(); db.close()
    tok = client.post("/api/auth/login", data={"username": "bob", "password": "bobpass"}).json()["access_token"]
    bob = {"Authorization": f"Bearer {tok}"}
    d = client.get("/api/notifications/settings", headers=bob).json()
    assert d["ha_allowed"] is False and d["ha_services"] == []
    assert client.get("/api/notifications/ha-services", headers=bob).status_code == 403
    assert client.put("/api/notifications/settings", headers=bob,
                      json={"categories": ["charge"], "ha_services": ["mobile_app_x"]}).status_code == 403
    assert client.put("/api/notifications/settings", headers=bob, json={"categories": ["charge"]}).status_code == 200


def test_plugged_idle_setting(client, auth):
    assert client.get("/api/settings/plugged-idle", headers=auth).json()["minutes"] == 15
    assert client.put("/api/settings/plugged-idle", headers=auth, json={"minutes": 30}).json()["minutes"] == 30
    assert client.get("/api/settings/plugged-idle", headers=auth).json()["minutes"] == 30
    assert client.put("/api/settings/plugged-idle", headers=auth, json={"minutes": 7}).status_code == 400
