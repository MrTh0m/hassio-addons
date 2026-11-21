"""
Tests des notifications par utilisateur (0.19.45) : destinataires selon les
droits, catégories, canaux push et Home Assistant, événement MQTT, et
branchement sur les gestionnaires OCPP (début, fin, interruption, non
autorisée, défaut, borne hors ligne).
"""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import asyncio
from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

os.environ.setdefault("OCPP_DATA_DIR", "/tmp/test_ocpp")
os.environ.setdefault("OCPP_ADMIN_PASSWORD", "testpass")
os.environ.setdefault("OCPP_SECRET_KEY", "test-secret")

import app.db as _app_db
import app.csms_local as _csms
import app.notifications as notif
import app.mqtt_bridge as _mqtt
from app.models import (
    Base, Charger, ChargerMode, AuthMode, Transaction, Vehicle, User, UserRole,
    UserVehicle, UserCharger, NotificationSetting, PushSubscription, ConnectorStatus,
)
from app.csms_local import LocalChargePoint

TEST_ENGINE = create_engine(
    "sqlite:///file:notiftests?mode=memory&cache=shared&uri=true",
    connect_args={"check_same_thread": False},
)
TestingSession = sessionmaker(bind=TEST_ENGINE, autoflush=False, autocommit=False)


class Sent:
    def __init__(self):
        self.push, self.ha, self.mqtt = [], [], []


@pytest.fixture
def sent(monkeypatch):
    monkeypatch.setattr(_app_db, "SessionLocal", TestingSession)
    monkeypatch.setattr(_csms, "SessionLocal", TestingSession)
    s = Sent()

    def fake_push(info, payload, pem):
        if info["endpoint"].endswith("/gone"):
            raise notif.PushGone()
        s.push.append((info["endpoint"], payload))

    def fake_ha(service, title, message, tag):
        s.ha.append((service, title, message))

    async def fake_mqtt(charger_id, event, attrs):
        s.mqtt.append((charger_id, event, attrs))

    monkeypatch.setattr(notif, "_send_push", fake_push)
    monkeypatch.setattr(notif, "_send_ha", fake_ha)
    monkeypatch.setattr(_mqtt, "publish_charger_event", fake_mqtt)
    notif.STARTED_NOTIFIED.clear()
    notif.OFFLINE_NOTIFIED.clear()
    _csms.START_RETRIES.clear()
    _csms.PENDING_REMOTE_STARTS.clear()
    Base.metadata.create_all(TEST_ENGINE)
    yield s
    Base.metadata.drop_all(TEST_ENGINE)


def _world():
    """Deux bornes, deux véhicules ; admin, Sandie (Zoé + borne Maison),
    Paul (véhicule ID.3 seulement). Chacun a un appareil push et un service HA."""
    db = TestingSession()
    db.add_all([
        Charger(id="maison", display_name="Maison", mode=ChargerMode.local, auth_mode=AuthMode.authorized),
        Charger(id="garage", display_name="Garage", mode=ChargerMode.local, auth_mode=AuthMode.authorized),
    ])
    zoe, id3 = Vehicle(name="Zoé"), Vehicle(name="ID.3")
    admin = User(username="admin", password_hash="x", role=UserRole.admin)
    sandie = User(username="sandie", password_hash="x", role=UserRole.user)
    paul = User(username="paul", password_hash="x", role=UserRole.user)
    db.add_all([zoe, id3, admin, sandie, paul])
    db.flush()
    db.add_all([
        UserVehicle(user_id=sandie.id, vehicle_id=zoe.id),
        UserCharger(user_id=sandie.id, charger_id="maison"),
        UserVehicle(user_id=paul.id, vehicle_id=id3.id),
    ])
    for u in (admin, sandie, paul):
        db.add(PushSubscription(user_id=u.id, endpoint=f"https://push.example/{u.username}", p256dh="k", auth="a"))
        db.add(NotificationSetting(user_id=u.id, categories="charge,interrupted,charger,unauthorized",
                                   ha_service=f"mobile_app_{u.username}"))
    db.commit()
    ids = {"zoe": zoe.id, "id3": id3.id, "admin": admin.id, "sandie": sandie.id, "paul": paul.id}
    db.close()
    return ids


def _run(coro):
    async def wrapper():
        r = await coro
        await notif.drain()
        return r
    return asyncio.run(wrapper())


def _push_users(s):
    return sorted(e.rsplit("/", 1)[1] for e, _ in s.push)


def test_charge_event_goes_to_vehicle_owner_and_admin(sent):
    ids = _world()

    async def go():
        notif.notify("charge_completed", "maison", 1, ids["zoe"], energy_wh=23400, cost=4.85, duration_min=192)
    _run(go())
    assert _push_users(sent) == ["admin", "sandie"]
    # Home Assistant : canal réservé aux administrateurs, même si un
    # utilisateur avait un service enregistré.
    assert sorted(s for s, _, _ in sent.ha) == ["mobile_app_admin"]
    title, msg = sent.ha[0][1], sent.ha[0][2]
    assert title == "Charge terminée"
    assert "Zoé" in msg and "23,4 kWh" in msg and "4,85 €" in msg and "3 h 12" in msg and "Maison" in msg
    assert sent.mqtt and sent.mqtt[0][1] == "charge_completed"
    assert sent.mqtt[0][2]["energy_kwh"] == 23.4


def test_charger_event_goes_to_charger_users_only(sent):
    _world()

    async def go():
        notif.notify("charger_offline", "maison")
        notif.notify("charger_offline", "garage")
    _run(go())
    # Maison : admin + sandie ; Garage : admin seulement. Paul n'a aucune borne.
    assert _push_users(sent) == ["admin", "admin", "sandie"]


def test_categories_filter_per_user(sent):
    ids = _world()
    db = TestingSession()
    st = db.query(NotificationSetting).filter(NotificationSetting.user_id == ids["sandie"]).first()
    st.categories = "charger"
    st.ha_service = None
    db.commit()
    db.close()

    async def go():
        notif.notify("charge_started", "maison", 1, ids["zoe"])
    _run(go())
    assert _push_users(sent) == ["admin"]


def test_expired_push_subscription_is_deleted(sent):
    ids = _world()
    db = TestingSession()
    db.add(PushSubscription(user_id=ids["admin"], endpoint="https://push.example/gone", p256dh="k", auth="a"))
    db.commit()
    db.close()

    async def go():
        notif.notify("charger_online", "garage")
    _run(go())
    db = TestingSession()
    assert db.query(PushSubscription).filter(PushSubscription.endpoint.like("%/gone")).count() == 0
    assert db.query(PushSubscription).filter(PushSubscription.user_id == ids["admin"]).first().last_success_at is not None
    db.close()


def test_several_home_assistant_services_per_user(sent):
    """Plusieurs services notify pour un même utilisateur : chacun reçoit,
    un service partagé par deux utilisateurs n'est appelé qu'une fois."""
    ids = _world()
    db = TestingSession()
    db.query(NotificationSetting).filter(NotificationSetting.user_id == ids["sandie"]).first().ha_service = \
        "mobile_app_sandie,mobile_app_ipad,famille"
    db.query(NotificationSetting).filter(NotificationSetting.user_id == ids["admin"]).first().ha_service = \
        "mobile_app_admin,famille"
    db.commit()
    db.close()

    async def go():
        notif.notify("charger_offline", "maison")
    _run(go())
    # Sandie n'est pas administratrice : ses services ne sont pas utilisés.
    assert sorted(s for s, _, _ in sent.ha) == ["famille", "mobile_app_admin"]


def test_failing_channel_does_not_break_others(sent, monkeypatch):
    _world()

    def boom(*a, **k):
        raise RuntimeError("HA injoignable")
    monkeypatch.setattr(notif, "_send_ha", boom)

    async def go():
        return await notif._dispatch("charger_offline", "garage", None, None, None, {})
    r = asyncio.run(go())
    assert r["push"] == 1 and r["ha_failed"] == 1 and r["errors"]


def test_test_notification_only_to_caller_and_ignores_categories(sent):
    ids = _world()
    db = TestingSession()
    db.query(NotificationSetting).filter(NotificationSetting.user_id == ids["paul"]).first().categories = ""
    db.commit()
    db.close()
    r = asyncio.run(notif._dispatch("test", None, None, None, ids["paul"], {}))
    assert r["push"] == 1 and r["ha"] == 0  # pas de Home Assistant pour un non-admin
    assert _push_users(sent) == ["paul"]
    assert sent.mqtt == []


def test_vapid_keys_generated_once(sent):
    db = TestingSession()
    pem1, pub1 = notif.vapid_keys(db)
    pem2, pub2 = notif.vapid_keys(db)
    db.close()
    assert pem1 == pem2 and pub1 == pub2
    assert "PRIVATE KEY" in pem1
    assert len(pub1) >= 86  # point P-256 non compressé (65 octets) en base64url


# --- Branchement OCPP -------------------------------------------------------

def _iso(dt):
    return dt.replace(microsecond=0).isoformat() + "Z"


def _events(s):
    return [e for _, e, _ in s.mqtt]


def test_ocpp_flow_started_once_then_ended(sent):
    ids = _world()

    async def go():
        cp = LocalChargePoint("maison", connection=object())
        _csms.PENDING_REMOTE_STARTS[("maison", 1)] = ids["zoe"]
        r = await cp.on_start_transaction(connector_id=1, id_tag=f"REMOTE-{ids['zoe']}", meter_start=1000,
                                          timestamp=_iso(datetime.utcnow() - timedelta(hours=1)))
        await cp.on_status_notification(connector_id=1, status="Charging", error_code="NoError")
        await cp.on_status_notification(connector_id=1, status="SuspendedEV", error_code="NoError")
        await cp.on_status_notification(connector_id=1, status="Charging", error_code="NoError")
        await cp.on_stop_transaction(transaction_id=r.transaction_id, meter_stop=6000,
                                     timestamp=_iso(datetime.utcnow()), reason="EVDisconnected")
        # Arrêt rejoué une seconde fois (file de la borne) : pas de doublon.
        await cp.on_stop_transaction(transaction_id=r.transaction_id, meter_stop=6000,
                                     timestamp=_iso(datetime.utcnow()), reason="EVDisconnected")
    _run(go())
    assert _events(sent) == ["charge_started", "charge_ended"]


def test_ocpp_power_loss_is_interrupted(sent):
    ids = _world()

    async def go():
        cp = LocalChargePoint("maison", connection=object())
        _csms.PENDING_REMOTE_STARTS[("maison", 1)] = ids["zoe"]
        r = await cp.on_start_transaction(connector_id=1, id_tag=f"REMOTE-{ids['zoe']}", meter_start=1000,
                                          timestamp=_iso(datetime.utcnow() - timedelta(minutes=20)))
        await cp.on_stop_transaction(transaction_id=r.transaction_id, meter_stop=3000,
                                     timestamp=_iso(datetime.utcnow()), reason="PowerLoss")
    _run(go())
    assert _events(sent) == ["charge_interrupted"]
    assert "coupure de courant" in sent.ha[0][2]


def test_ocpp_aborted_start_is_silent_until_outcome(sent, monkeypatch):
    """Démarrage avorté puis relancé : ni fin ni interruption pour la
    tentative fusionnée."""
    ids = _world()
    monkeypatch.setattr(_csms, "START_RETRY_DELAY_S", 0)

    async def fake_remote_start(self, connector_id, id_tag):
        from types import SimpleNamespace
        return SimpleNamespace(status="Accepted")
    monkeypatch.setattr(LocalChargePoint, "trigger_remote_start", fake_remote_start)

    async def go():
        cp = LocalChargePoint("maison", connection=object())
        t0 = datetime.utcnow() - timedelta(seconds=10)
        _csms.PENDING_REMOTE_STARTS[("maison", 1)] = ids["zoe"]
        r = await cp.on_start_transaction(connector_id=1, id_tag=f"REMOTE-{ids['zoe']}", meter_start=1000, timestamp=_iso(t0))
        await cp.on_status_notification(connector_id=1, status="Available", error_code="NoError")
        await cp.on_status_notification(connector_id=1, status="Preparing", error_code="NoError")
        await cp.on_stop_transaction(transaction_id=r.transaction_id, meter_stop=1000,
                                     timestamp=_iso(t0 + timedelta(seconds=6)), reason="EVDisconnected")
        await asyncio.sleep(0.2)
        r2 = await cp.on_start_transaction(connector_id=1, id_tag=f"REMOTE-{ids['zoe']}", meter_start=1000,
                                           timestamp=_iso(datetime.utcnow()))
        await cp.on_status_notification(connector_id=1, status="Charging", error_code="NoError")
        return r2
    _run(go())
    assert _events(sent) == ["charge_started"]


def test_ocpp_unauthorized_and_fault(sent):
    _world()

    async def go():
        cp = LocalChargePoint("maison", connection=object())
        await cp.on_start_transaction(connector_id=1, id_tag="freeCharge", meter_start=1000,
                                      timestamp=_iso(datetime.utcnow()))
        await cp.on_status_notification(connector_id=1, status="Faulted", error_code="GroundFailure")
        await cp.on_status_notification(connector_id=1, status="Faulted", error_code="GroundFailure")  # répété : pas de doublon
    _run(go())
    # Envois en parallèle : l'ordre d'arrivée n'est pas garanti.
    assert sorted(_events(sent)) == ["connector_fault", "unauthorized_charge"]
    faults = [a for _, e, a in sent.mqtt if e == "connector_fault"]
    assert "GroundFailure" in faults[0]["message"]


def test_offline_after_delay_then_online(sent, monkeypatch):
    _world()
    monkeypatch.setattr(notif, "OFFLINE_NOTIFY_DELAY_S", 0)
    _csms.CONNECTED_CHARGERS.pop("maison", None)

    async def go():
        notif.charger_disconnected("maison")
        await asyncio.sleep(0.05)
        await notif.drain()
        notif.charger_connected("maison")
    _run(go())
    assert _events(sent) == ["charger_offline", "charger_online"]


def test_brief_disconnect_does_not_notify(sent, monkeypatch):
    _world()
    monkeypatch.setattr(notif, "OFFLINE_NOTIFY_DELAY_S", 0.2)

    async def go():
        notif.charger_disconnected("maison")
        await asyncio.sleep(0.05)
        notif.charger_connected("maison")
        await asyncio.sleep(0.3)
    _run(go())
    assert sent.mqtt == []


def test_home_assistant_request_format(monkeypatch):
    """Appel au service notify via l'API Supervisor, et lecture de la liste
    des services notify."""
    import io, json as _json
    calls = []

    class Resp(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def fake_urlopen(req, timeout=None):
        calls.append((req.get_method(), req.full_url, dict(req.header_items()), req.data))
        if req.full_url.endswith("/services"):
            return Resp(_json.dumps([{"domain": "light", "services": {"turn_on": {}}},
                                     {"domain": "notify", "services": {
                                         "mobile_app_pixel_7": {"name": "Send a notification via mobile_app_pixel_7"},
                                         "mobile_app_ipad": {},
                                         "send_message": {}, "persistent_notification": {"name": "Persistent notification"},
                                         "famille": {}}}]).encode())
        if req.full_url.endswith("/states"):
            return Resp(_json.dumps([{"entity_id": "device_tracker.pixel_7", "attributes": {"friendly_name": "Pixel 7 de Thomas"}},
                                     {"entity_id": "sensor.x", "attributes": {"friendly_name": "X"}}]).encode())
        return Resp(b"[]")

    monkeypatch.setenv("SUPERVISOR_TOKEN", "tok")
    monkeypatch.setattr(notif.urllib.request, "urlopen", fake_urlopen)
    notif._send_ha("notify.mobile_app_pixel", "Charge terminée", "Zoé : 23,4 kWh", "ocpp-charge_ended-maison-1")
    method, url, headers, data = calls[0]
    assert method == "POST" and url == "http://supervisor/core/api/services/notify/mobile_app_pixel"
    assert headers["Authorization"] == "Bearer tok"
    body = _json.loads(data)
    assert body["title"] == "Charge terminée" and body["data"]["tag"] == "ocpp-charge_ended-maison-1"
    assert notif.list_ha_notify_services() == [
        {"service": "mobile_app_ipad", "label": "Ipad", "kind": "Application Home Assistant"},
        {"service": "mobile_app_pixel_7", "label": "Pixel 7 de Thomas", "kind": "Application Home Assistant"},
        {"service": "famille", "label": "Famille", "kind": None},
        {"service": "persistent_notification", "label": "Persistent notification", "kind": None},
    ]


def test_home_assistant_unavailable_without_token(monkeypatch):
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    assert notif.supervisor_available() is False
    with pytest.raises(RuntimeError):
        notif._send_ha("mobile_app_pixel", "t", "m", "tag")


# --- Fin de charge détectée sur le courant (0.19.47) -----------------------

def _txn(db, vid, start, meter_start=1000):
    t = Transaction(charger_id="maison", connector_id=1, id_tag=f"REMOTE-{vid}", vehicle_id=vid,
                    meter_start=meter_start, start_time=start, status="active")
    db.add(t)
    db.commit()
    return t


def _feed(db, txn, t0, minutes, current, offered=27.0, wh_start=0.0, wh_step=0.0, should=True, now_offset=0):
    """Relevés minute par minute ; renvoie les événements émis."""
    out = []
    for m in range(minutes):
        ts = t0 + timedelta(minutes=m)
        ev = notif.evaluate_charge_progress(db, txn, ts, current, offered, None,
                                            wh_start + wh_step * m, 4.85, should, now=ts + timedelta(seconds=now_offset))
        if ev:
            out.append(ev)
    return out


def test_charge_completed_when_current_drops_and_no_duplicate_on_unplug(sent):
    """Cas du 7/11 : 3 h de charge, puis 0 A avec 27 A offerts. « Charge
    terminée » 10 min après, une seule fois ; rien de plus au débranchement."""
    ids = _world()
    db = TestingSession()
    t0 = datetime.utcnow() - timedelta(hours=5)
    txn = _txn(db, ids["zoe"], t0)

    async def go():
        evs = _feed(db, txn, t0, 180, current=27.8, wh_step=100)          # charge
        evs += _feed(db, txn, t0 + timedelta(minutes=180), 9, current=0.0, wh_start=18000)
        assert evs == []                                                   # 9 min : trop tôt
        evs += _feed(db, txn, t0 + timedelta(minutes=189), 120, current=0.0, wh_start=18000)
        assert evs == ["charge_completed"]                                 # une seule fois
        db.commit()
        txn.stop_time = datetime.utcnow(); txn.status = "completed"; txn.energy_wh = 18000
        notif.notify_session_end(txn, "EVDisconnected")                    # débranchement le lendemain
    _run(go())
    db.close()
    assert _events(sent) == ["charge_completed"]
    msg = [a["message"] for _, e, a in sent.mqtt if e == "charge_completed"][0]
    assert "18,0 kWh" in msg and "3 h 00" in msg


def test_short_dip_or_balancing_does_not_renotify(sent):
    ids = _world()
    db = TestingSession()
    t0 = datetime.utcnow() - timedelta(hours=4)
    txn = _txn(db, ids["zoe"], t0)

    async def go():
        evs = _feed(db, txn, t0, 60, current=16, wh_step=60)
        evs += _feed(db, txn, t0 + timedelta(minutes=60), 5, current=0.2, wh_start=3600)   # creux de 5 min
        evs += _feed(db, txn, t0 + timedelta(minutes=65), 30, current=16, wh_start=3600, wh_step=60)
        assert evs == []
        evs += _feed(db, txn, t0 + timedelta(minutes=95), 15, current=0, wh_start=5400)
        evs += _feed(db, txn, t0 + timedelta(minutes=110), 5, current=3, wh_start=5400, wh_step=40)  # équilibrage 200 Wh
        evs += _feed(db, txn, t0 + timedelta(minutes=115), 30, current=0, wh_start=5600)
        return evs
    evs = _run(go())
    db.close()
    assert evs == ["charge_completed"]


def test_scheduled_pause_or_low_offer_is_not_a_completion(sent):
    """Pause programmée (heures creuses) ou borne qui n'offre plus de courant
    (délestage TIC) : le véhicule ne consomme pas, mais ce n'est pas une fin."""
    ids = _world()
    db = TestingSession()
    t0 = datetime.utcnow() - timedelta(hours=3)
    txn = _txn(db, ids["zoe"], t0)

    async def go():
        evs = _feed(db, txn, t0, 30, current=16, wh_step=60)
        evs += _feed(db, txn, t0 + timedelta(minutes=30), 40, current=0, wh_start=1800, should=False)
        evs += _feed(db, txn, t0 + timedelta(minutes=70), 40, current=0, offered=0, wh_start=1800)
        return evs
    assert _run(go()) == []
    db.close()


def test_replayed_old_samples_are_ignored(sent):
    ids = _world()
    db = TestingSession()
    t0 = datetime.utcnow() - timedelta(days=2)
    txn = _txn(db, ids["zoe"], t0)

    async def go():
        return _feed(db, txn, t0, 60, current=0, wh_start=5000, now_offset=86400)
    assert _run(go()) == []
    db.close()


def test_charge_started_but_vehicle_not_drawing(sent):
    """Charge lancée, borne qui offre du courant, véhicule qui ne consomme
    pas : alerte après le délai (15 min par défaut), une seule fois."""
    ids = _world()
    db = TestingSession()
    t0 = datetime.utcnow() - timedelta(hours=1)
    txn = _txn(db, ids["zoe"], t0)

    async def go():
        evs = _feed(db, txn, t0, 14, current=0)
        assert evs == []
        evs += _feed(db, txn, t0 + timedelta(minutes=14), 30, current=0)
        return evs
    assert _run(go()) == ["plugged_idle"]
    db.close()
    msg = [a["message"] for _, e, a in sent.mqtt if e == "plugged_idle"][0]
    assert "ne consomme pas" in msg


def test_plugged_without_charge_after_delay(sent, monkeypatch):
    """Véhicule branché (Preparing) sans charge lancée : alerte après le
    délai ; rien si la charge est lancée ou le véhicule débranché avant."""
    _world()
    monkeypatch.setattr(notif, "plugged_idle_minutes", lambda db=None: 0.002)  # ~0,1 s

    async def scenario(final_status, start_txn):
        cp = LocalChargePoint("maison", connection=object())
        await cp.on_status_notification(connector_id=1, status="Available", error_code="NoError")
        await cp.on_status_notification(connector_id=1, status="Preparing", error_code="NoError")
        if start_txn:
            await cp.on_start_transaction(connector_id=1, id_tag="REMOTE-1", meter_start=1,
                                          timestamp=_iso(datetime.utcnow()))
        if final_status:
            await cp.on_status_notification(connector_id=1, status=final_status, error_code="NoError")
        await asyncio.sleep(0.4)

    _run(scenario(None, False))
    assert _events(sent) == ["plugged_idle"]
    assert "aucune charge n'a été lancée" in sent.mqtt[0][2]["message"]
    sent.mqtt.clear()
    _run(scenario(None, True))           # charge lancée à temps
    _run(scenario("Available", False))   # débranché avant le délai
    assert [e for e in _events(sent) if e == "plugged_idle"] == []


def test_new_category_added_once_for_existing_users(sent):
    import app.db as appdb
    ids = _world()
    db = TestingSession()
    db.query(NotificationSetting).filter(NotificationSetting.user_id == ids["paul"]).first().categories = "charger"
    db.commit()
    appdb._add_new_notification_categories(db)
    assert "idle" in db.query(NotificationSetting).filter(NotificationSetting.user_id == ids["paul"]).first().categories
    # L'utilisateur la décoche : elle n'est pas réactivée au démarrage suivant.
    db.query(NotificationSetting).filter(NotificationSetting.user_id == ids["paul"]).first().categories = "charger"
    db.commit()
    appdb._add_new_notification_categories(db)
    assert db.query(NotificationSetting).filter(NotificationSetting.user_id == ids["paul"]).first().categories == "charger"
    db.close()


def test_completion_through_real_meter_values_handler(sent, monkeypatch):
    """Même détection, mais en passant par on_meter_values (relevés OCPP
    réels de la Schneider : Current.Import, Current.Offered, registre).
    Les relevés datés du passé arrivent ici en rafale : le garde-fou contre
    les files rejouées est élargi pour ce test."""
    monkeypatch.setattr(notif, "MAX_SAMPLE_AGE_MIN", 120)
    ids = _world()
    t0 = datetime.utcnow() - timedelta(minutes=40)

    def mv(ts, current, register):
        return [{"timestamp": _iso(ts), "sampled_value": [
            {"measurand": "Current.Import", "value": str(current), "unit": "A"},
            {"measurand": "Current.Offered", "value": "27.0", "unit": "A"},
            {"measurand": "Power.Active.Import", "value": str(current * 230), "unit": "W"},
            {"measurand": "Energy.Active.Import.Register", "value": str(register), "unit": "Wh"},
        ]}]

    async def go():
        cp = LocalChargePoint("maison", connection=object())
        _csms.PENDING_REMOTE_STARTS[("maison", 1)] = ids["zoe"]
        r = await cp.on_start_transaction(connector_id=1, id_tag=f"REMOTE-{ids['zoe']}", meter_start=1000, timestamp=_iso(t0))
        await cp.on_status_notification(connector_id=1, status="Charging", error_code="NoError")
        for m in range(20):
            await cp.on_meter_values(connector_id=1, transaction_id=r.transaction_id, meter_value=mv(t0 + timedelta(minutes=m), 27.8, 1000 + 100 * m))
        for m in range(20, 40):
            await cp.on_meter_values(connector_id=1, transaction_id=r.transaction_id, meter_value=mv(t0 + timedelta(minutes=m), 0.0, 3000))
        return r.transaction_id
    tid = _run(go())
    assert _events(sent) == ["charge_started", "charge_completed"]
    db = TestingSession()
    t = db.query(Transaction).filter(Transaction.id == tid).first()
    assert t.charge_completed_at is not None and t.status == "active"
    db.close()
