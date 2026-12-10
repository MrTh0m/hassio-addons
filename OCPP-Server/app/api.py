import asyncio
import csv
import io
import json
import logging
import os
import urllib.request
from typing import Optional
from datetime import datetime
from zoneinfo import ZoneInfo, available_timezones

from fastapi import APIRouter, Depends, HTTPException, status, Response
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel
from sqlalchemy.orm import Session
from sqlalchemy import func

from .db import get_db
from .models import (
    Charger, ChargerMode, AuthMode, Transaction, MeterValue, User, UserRole,
    UserVehicle, UserCharger, UserPermission, ConnectorStatus,
    Vehicle, VehicleCharger, TariffPlan, TariffPeriod, ChargeCondition, ChargeConditionType, ConfigurationKey,
    AppSetting,
)
from .pricing import (
    compute_session_cost, resolve_plan_for_charger, freeze_transaction_cost, price_at,
)
from .auth import (
    verify_password, hash_password, create_access_token,
    get_current_user, require_admin, is_admin, get_user_id,
)
from .csms_local import (
    CONNECTED_CHARGERS, PENDING_REMOTE_STARTS, SMART_CHARGING_SUPPORT, PENDING_REBOOT_KEYS,
    sync_local_auth_list,
)
from . import mqtt_bridge
from . import queue_watch


def _rows_to_csv_bytes(rows: list, tz: Optional[ZoneInfo] = None) -> bytes:
    """Convertit une liste de dicts plats en octets CSV (UTF-8 avec BOM, pour
    qu'Excel/LibreOffice ouvrent les accents correctement). Gère le marqueur
    {"__dt__": iso} utilisé par _serialize_row pour les datetimes, et
    convertit les valeurs dict/list restantes (ex. payload de log) en JSON
    compact plutôt que de planter sur un type non scalaire.

    Si `tz` est fourni, un marqueur {"__dt__": iso} est converti dans ce
    fuseau avec son abréviation explicite (ex. "2026-09-18 08:08:04 CEST")
    plutôt que laissé en UTC brut. Extrait de _to_csv_response pour être
    réutilisable dans un zip multi-fichiers (voir diagnostics_dump)."""
    columns: list = []
    for r in rows:
        for k in r.keys():
            if k not in columns:
                columns.append(k)
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    for r in rows:
        flat = {}
        for k, v in r.items():
            if isinstance(v, dict) and "__dt__" in v:
                flat[k] = _format_dt_for_export(v["__dt__"], tz) if tz else v["__dt__"]
            elif isinstance(v, (dict, list)):
                flat[k] = json.dumps(v, ensure_ascii=False)
            elif v is None:
                flat[k] = ""
            else:
                flat[k] = v
        writer.writerow(flat)
    return output.getvalue().encode("utf-8-sig")


def _to_csv_response(rows: list, filename: str, tz: Optional[ZoneInfo] = None) -> Response:
    """Convertit une liste de dicts plats en réponse CSV téléchargeable (voir
    _rows_to_csv_bytes pour le détail de la conversion)."""
    csv_bytes = _rows_to_csv_bytes(rows, tz)
    return Response(
        content=csv_bytes, media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _format_dt_for_export(value, tz: Optional[ZoneInfo]) -> str:
    """Convertit un datetime (naïf, supposé UTC comme partout dans ce projet)
    ou une chaîne ISO UTC vers le fuseau `tz`, avec son abréviation explicite
    (ex. "2026-09-18 08:08:04 CEST"). Sans `tz`, renvoie la valeur telle
    quelle (UTC brut, comportement historique)."""
    if value is None:
        return ""
    if isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value.replace("Z", ""))
        except ValueError:
            return value
    else:
        dt = value
    if tz is None:
        return dt.isoformat() if not isinstance(value, str) else value
    dt_utc = dt.replace(tzinfo=ZoneInfo("UTC"))
    localized = dt_utc.astimezone(tz)
    return localized.strftime("%Y-%m-%d %H:%M:%S %Z")


def _export_filename(base: str, tz: Optional[ZoneInfo], ext: str = "csv") -> str:
    """Nom de fichier horodaté au moment de l'export (dans le fuseau
    d'affichage configuré), pour ne plus dépendre du "(2)" ajouté par le
    navigateur à chaque nouveau téléchargement du même nom, qui ne dit rien du
    moment réel de l'export."""
    now = datetime.utcnow().replace(tzinfo=ZoneInfo("UTC"))
    local = now.astimezone(tz) if tz else now
    return f"{base}_{local.strftime('%Y-%m-%d_%Hh%M')}.{ext}"


router = APIRouter(prefix="/api")


# --- Auth ---

DEBUG_MODE_KEY = "debug_mode"
DISPLAY_TZ_KEY = "display_timezone"
DEFAULT_DISPLAY_TZ = "Europe/Paris"


def _get_setting(db: Session, key: str, default: str = "false") -> str:
    row = db.query(AppSetting).filter(AppSetting.key == key).first()
    return row.value if row and row.value is not None else default


def _set_setting(db: Session, key: str, value: str) -> None:
    row = db.query(AppSetting).filter(AppSetting.key == key).first()
    if row:
        row.value = value
    else:
        db.add(AppSetting(key=key, value=value))
    db.commit()


def _is_debug_mode(db: Session) -> bool:
    return _get_setting(db, DEBUG_MODE_KEY, "false") == "true"


def _get_display_tz_name(db: Session) -> str:
    return _get_setting(db, DISPLAY_TZ_KEY, DEFAULT_DISPLAY_TZ)


def _get_display_tz(db: Session) -> ZoneInfo:
    """Fuseau horaire configuré pour l'affichage et l'export (réglage global,
    voir set_display_timezone). Retombe sur Europe/Paris si la valeur stockée
    n'est plus une zone IANA valide (ne devrait pas arriver, set_display_timezone
    valide déjà à l'écriture, mais on ne veut jamais planter un export pour
    autant)."""
    name = _get_display_tz_name(db)
    try:
        return ZoneInfo(name)
    except Exception:
        return ZoneInfo(DEFAULT_DISPLAY_TZ)


@router.post("/auth/login")
def login(form: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    user = db.query(User).filter(
        User.username == form.username, User.deleted_at.is_(None)
    ).first()
    if not user or not verify_password(form.password, user.password_hash):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Identifiants invalides")
    token = create_access_token(user.id, user.username, user.role.value)
    return {"access_token": token, "token_type": "bearer"}


@router.get("/auth/me")
def get_me(db: Session = Depends(get_db), user=Depends(get_current_user)):
    """Retourne le profil complet du user connecté (rôle + permissions)."""
    debug_mode = _is_debug_mode(db)
    display_timezone = _get_display_tz_name(db)
    uid = get_user_id(user)
    u = db.query(User).filter(User.id == uid).first() if uid else None
    if not u:
        return {"role": user.get("role", "user"), "permissions": {}, "debug_mode": debug_mode, "display_timezone": display_timezone}
    perms = u.permissions
    vehicle_ids = [lnk.vehicle_id for lnk in u.vehicle_links]
    charger_ids = [lnk.charger_id for lnk in u.charger_links]
    return {
        "id": u.id,
        "username": u.username,
        "role": u.role.value,
        "vehicle_ids": vehicle_ids,
        "charger_ids": charger_ids,
        "debug_mode": debug_mode,
        "display_timezone": display_timezone,
        "permissions": {
            "can_manage_chargers": is_admin(user) or (perms.can_manage_chargers if perms else False),
            "can_manage_tariffs": is_admin(user) or (perms.can_manage_tariffs if perms else False),
            "can_manage_vehicles": is_admin(user) or (perms.can_manage_vehicles if perms else False),
            "can_view_logs": is_admin(user) or (perms.can_view_logs if perms else False),
            "can_export_import": is_admin(user) or (perms.can_export_import if perms else False),
        },
    }


class DebugModeUpdate(BaseModel):
    enabled: bool


@router.put("/settings/debug")
def set_debug_mode(body: DebugModeUpdate, db: Session = Depends(get_db), user=Depends(require_admin)):
    """Active/désactive l'onglet de diagnostic « Base de données » (réservé admin,
    indépendamment de ce réglage : celui-ci ne fait que masquer/afficher l'onglet)."""
    _set_setting(db, DEBUG_MODE_KEY, "true" if body.enabled else "false")
    return {"debug_mode": body.enabled}


@router.get("/settings/timezones")
def list_timezones(user=Depends(get_current_user)):
    """Liste des fuseaux horaires IANA valides (format Région/Ville), pour
    peupler la liste déroulante de Réglages → Avancé. Exclut les alias courts
    hérités (ex. 'CET', 'EST') au profit de leurs équivalents Région/Ville,
    plus lisibles ; UTC est ajouté explicitement puisqu'il n'a pas de '/'."""
    names = sorted(z for z in available_timezones() if "/" in z)
    return {"timezones": ["UTC"] + names}


class TimezoneUpdate(BaseModel):
    timezone: str


@router.put("/settings/timezone")
def set_display_timezone(body: TimezoneUpdate, db: Session = Depends(get_db), user=Depends(require_admin)):
    """Fuseau horaire utilisé pour l'affichage (Logs OCPP/serveur) et l'export
    (CSV) partout dans l'app. Réglage global (pas par utilisateur), comme le
    mode débug. Les timestamps restent stockés en UTC en base : ce réglage ne
    change que la présentation."""
    if body.timezone not in available_timezones():
        raise HTTPException(status_code=400, detail=f"Fuseau horaire inconnu : {body.timezone}")
    _set_setting(db, DISPLAY_TZ_KEY, body.timezone)
    return {"display_timezone": body.timezone}


class QueueWatchSettings(BaseModel):
    auto_reset: bool


@router.get("/settings/queue-watch")
def get_queue_watch_settings(user=Depends(require_admin)):
    """Réglage du redémarrage automatique d'une borne dont la file de messages
    est bloquée (voir queue_watch.py). Désactivé par défaut."""
    return {"auto_reset": queue_watch.auto_reset_enabled(),
            "cooldown_min": queue_watch.AUTO_RESET_COOLDOWN_S // 60}


@router.put("/settings/queue-watch")
def set_queue_watch_settings(body: QueueWatchSettings, user=Depends(require_admin)):
    queue_watch.set_auto_reset(body.auto_reset)
    return {"auto_reset": queue_watch.auto_reset_enabled()}


class StartRetrySettings(BaseModel):
    max_retries: int


@router.get("/settings/start-retry")
def get_start_retry_settings(user=Depends(require_admin)):
    """Nombre de relances automatiques d'une charge coupée par la borne
    quelques secondes après son démarrage (voir csms_local.ABORTED_START_MAX_S).
    0 désactive la relance."""
    from .csms_local import start_retry_max, START_RETRY_MAX, START_RETRY_MAX_LIMIT
    return {"max_retries": start_retry_max(), "default": START_RETRY_MAX, "limit": START_RETRY_MAX_LIMIT}


@router.put("/settings/start-retry")
def set_start_retry_settings(body: StartRetrySettings, user=Depends(require_admin)):
    from .csms_local import set_start_retry_max, START_RETRY_MAX_LIMIT
    if body.max_retries < 0 or body.max_retries > START_RETRY_MAX_LIMIT:
        raise HTTPException(status_code=400, detail=f"Valeur attendue entre 0 et {START_RETRY_MAX_LIMIT}")
    return {"max_retries": set_start_retry_max(body.max_retries)}


class ServerRestartBody(BaseModel):
    force: bool = False


_restart_logger = logging.getLogger("ocpp-server.restart")
_SUPERVISOR_URL = "http://supervisor"
# Référence forte vers la tâche de redémarrage : sans ça, asyncio peut la
# collecter avant qu'elle ne s'exécute (create_task ne garde qu'une
# référence faible).
_restart_tasks: set = set()


async def _supervisor_restart_later(token: str, delay: float = 1.5):
    """Attend un court instant (le temps que la réponse HTTP parte vers le
    navigateur), puis demande au Supervisor de redémarrer cet add-on. La
    requête a de bonnes chances de ne jamais « revenir » puisque le conteneur
    est arrêté pendant qu'elle est traitée : une exception ici est donc
    attendue et sans gravité."""
    await asyncio.sleep(delay)

    def _call() -> int:
        req = urllib.request.Request(
            f"{_SUPERVISOR_URL}/addons/self/restart", method="POST",
            headers={"Authorization": f"Bearer {token}"},
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status

    try:
        status_code = await asyncio.to_thread(_call)
        _restart_logger.info("Supervisor : redémarrage de l'add-on demandé (HTTP %s)", status_code)
    except Exception as exc:
        _restart_logger.warning("Supervisor : appel de redémarrage interrompu ou en échec (%s)", exc)


@router.post("/server/restart")
async def restart_server(body: ServerRestartBody, db: Session = Depends(get_db), user=Depends(require_admin)):
    """Redémarre l'add-on (serveur CSMS) via l'API Supervisor de Home
    Assistant, sans passer par l'interface HA. Nécessite `hassio_api: true`
    dans config.json (fournit SUPERVISOR_TOKEN). Les bornes se déconnectent
    puis se reconnectent d'elles-mêmes au redémarrage.

    Si une charge est en cours et que `force` n'est pas demandé, ne fait rien
    et renvoie le nombre de sessions actives pour que l'UI demande
    confirmation (même logique que le redémarrage d'une borne)."""
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        raise HTTPException(
            status_code=503,
            detail="Redémarrage indisponible : le serveur ne tourne pas en add-on Home Assistant "
                   "avec accès au Supervisor (SUPERVISOR_TOKEN absent).",
        )
    active = db.query(Transaction).filter(Transaction.status == "active").count()
    if active and not body.force:
        return {"status": "confirm_required", "active_transactions": active}
    _restart_logger.warning(
        "Redémarrage du serveur demandé par %s (%d charge(s) en cours)",
        user.get("sub") if isinstance(user, dict) else user, active,
    )
    task = asyncio.create_task(_supervisor_restart_later(token))
    _restart_tasks.add(task)
    task.add_done_callback(_restart_tasks.discard)
    return {"status": "restarting", "active_transactions": active}


@router.get("/diagnostics/health")
def diagnostics_health(user=Depends(require_admin)):
    """Bandeau état de santé de l'onglet Débug : détecte des anomalies passées
    ou en cours (statuts bloqués, sessions fantômes, instabilité réseau,
    démarrages refusés, etc.) à partir de ce qui est déjà en base ou dans les
    journaux en mémoire, sans nouvelle collecte de données. Voir
    diagnostics.py pour le détail de chaque contrôle."""
    from . import diagnostics
    return diagnostics.compute_health()


@router.get("/diagnostics/packages")
def list_installed_packages(user=Depends(require_admin)):
    """Liste les paquets Python réellement installés dans le conteneur, avec
    leur version exacte. Sert à figer requirements.txt sur les versions qui
    tournent actuellement, plutôt que de deviner. Lecture seule, ne dépend pas
    de pip (lit les métadonnées d'installation directement)."""
    import importlib.metadata as _im
    pkgs = sorted(
        (
            {"name": dist.metadata["Name"], "version": dist.version}
            for dist in _im.distributions()
            if dist.metadata.get("Name")
        ),
        key=lambda p: p["name"].lower(),
    )
    return pkgs


DUMP_DEFAULT_HOURS = 72
DUMP_HARD_CAP_ROWS = 500_000


def _in_range(ts_iso: str, since: Optional[datetime], until: Optional[datetime]) -> bool:
    try:
        ts = datetime.fromisoformat(ts_iso.replace("Z", ""))
    except (ValueError, AttributeError):
        return True
    return (since is None or ts >= since) and (until is None or ts <= until)


@router.get("/diagnostics/dump")
def diagnostics_dump(
    hours: Optional[float] = None, since: Optional[str] = None, until: Optional[str] = None,
    max_rows: Optional[int] = None,
    db: Session = Depends(get_db), user=Depends(require_admin),
):
    """Regroupe en un seul zip tout ce qui sert habituellement à diagnostiquer
    un problème (logs OCPP, logs serveur, statuts connecteurs, transactions,
    clés de config, bornes, relevés de compteur, état de la surveillance de la
    file de la borne), pour ne plus avoir à exporter chaque fichier
    séparément à la main.

    Étendue au choix de l'appelant :
    - ``hours`` : les N dernières heures ;
    - ``since`` / ``until`` : plage de dates ISO 8601 (UTC, suffixe Z) ;
    - ``max_rows`` : nombre maximal de lignes PAR FICHIER (les plus récentes),
      applicable seul ou en plus d'une plage.
    Sans aucun paramètre : les DUMP_DEFAULT_HOURS dernières heures, sans limite
    de lignes. Un fichier LISEZMOI.txt du zip rappelle l'étendue réellement
    appliquée et signale toute troncature, y compris celle des journaux OCPP et
    serveur, qui ne vivent qu'en mémoire (tampon circulaire)."""
    import zipfile

    tz = _get_display_tz(db)
    until_dt = _parse_iso(until)
    since_dt = _parse_iso(since)
    if since_dt is None and hours is None and max_rows is None:
        hours = DUMP_DEFAULT_HOURS
    if since_dt is None and hours is not None:
        from datetime import timedelta as _td
        since_dt = datetime.utcnow() - _td(hours=max(0.0, hours))
    cap = min(max_rows, DUMP_HARD_CAP_ROWS) if max_rows and max_rows > 0 else DUMP_HARD_CAP_ROWS
    notes: list[str] = []

    def _fmt(dt):
        return _format_dt_for_export(dt.isoformat(), tz) if dt else "(aucune borne)"

    def _log_rows(entries: list, name: str, buffer_label: str) -> list:
        kept = [e for e in entries if _in_range(e["ts"], since_dt, until_dt)]
        truncated = len(kept) > cap
        kept = kept[:cap]
        oldest_in_buffer = entries[-1]["ts"] if entries else None
        line = f"{name} : {len(kept)} ligne(s)"
        if truncated:
            line += f" (tronqué à {cap} lignes, les plus récentes)"
        if oldest_in_buffer and since_dt is not None and _in_range(oldest_in_buffer, since_dt, None):
            line += (f" ; ATTENTION le journal en mémoire ne remonte que jusqu'au "
                     f"{_format_dt_for_export(oldest_in_buffer, tz)}, plus récent que le début demandé")
        notes.append(line)
        return [{**e, "ts": _format_dt_for_export(e["ts"], tz)} for e in kept]

    ocpp_entries = _log_rows(ocpp_logs.get_entries(limit=10**7), "ocpp-logs.csv", "OCPP")
    srv_entries = _log_rows(server_logs.get_entries(limit=10**7), "logs-serveur.csv", "serveur")

    def _db_rows(model, column, order_col, name):
        q = db.query(model)
        if since_dt is not None:
            q = q.filter(column >= since_dt)
        if until_dt is not None:
            q = q.filter(column <= until_dt)
        total = q.count()
        rows = q.order_by(order_col.desc()).limit(cap).all()
        line = f"{name} : {len(rows)} ligne(s)"
        if total > len(rows):
            line += f" (tronqué : {total} dans la plage, les {len(rows)} plus récentes conservées)"
        notes.append(line)
        return rows

    connector_rows = db.query(ConnectorStatus).order_by(_order_column(ConnectorStatus)).all()
    txn_rows = _db_rows(Transaction, Transaction.start_time, Transaction.id, "transactions.csv")
    config_rows = db.query(ConfigurationKey).order_by(_order_column(ConfigurationKey)).all()
    charger_rows = db.query(Charger).all()
    mv_rows = _db_rows(MeterValue, MeterValue.timestamp, MeterValue.id, "meter_values.csv")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("ocpp-logs.csv", _rows_to_csv_bytes(ocpp_entries))
        zf.writestr("logs-serveur.csv", _rows_to_csv_bytes(srv_entries))
        zf.writestr("connector_statuses.csv", _rows_to_csv_bytes([_serialize_row(r) for r in connector_rows], tz=tz))
        zf.writestr("transactions.csv", _rows_to_csv_bytes([_serialize_row(r) for r in txn_rows], tz=tz))
        zf.writestr("configuration_keys.csv", _rows_to_csv_bytes([_serialize_row(r) for r in config_rows]))
        zf.writestr("chargers.csv", _rows_to_csv_bytes([_serialize_row(r) for r in charger_rows], tz=tz))
        zf.writestr("meter_values.csv", _rows_to_csv_bytes([_serialize_row(r) for r in mv_rows], tz=tz))
        zf.writestr("file-borne.json", json.dumps(queue_watch.snapshot(), ensure_ascii=False, indent=2))
        readme = [
            "Dump de diagnostic OCPP-Server",
            f"Généré le : {_fmt(datetime.utcnow())} ({tz.key if hasattr(tz, 'key') else tz})",
            f"Début de plage : {_fmt(since_dt) if since_dt else 'aucun (tout)'}",
            f"Fin de plage : {_fmt(until_dt) if until_dt else 'maintenant'}",
            f"Lignes max par fichier : {cap if (max_rows and max_rows > 0) else 'aucune limite choisie (plafond de sécurité ' + str(DUMP_HARD_CAP_ROWS) + ')'}",
            "",
            "Contenu :",
            *notes,
            "connector_statuses.csv, configuration_keys.csv, chargers.csv : état courant complet",
            "file-borne.json : état de la surveillance de la file de la borne (blocage détecté, heure de démarrage, compteurs de relevés par connecteur)",
            "",
            "Rappel : les journaux OCPP et serveur sont gardés en mémoire (tampon circulaire) et perdus au redémarrage de l'add-on ; "
            "les MeterValues ne figurent dans ocpp-logs.csv que si leur capture est activée (Débug > Logs OCPP), "
            "mais ils sont toujours dans meter_values.csv (base de données).",
        ]
        zf.writestr("LISEZMOI.txt", "\n".join(readme))
    buf.seek(0)
    filename = _export_filename("dump-diagnostic", tz, ext="zip")
    return Response(
        content=buf.read(), media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


class ChangePasswordBody(BaseModel):
    current_password: str
    new_password: str


@router.post("/auth/change-password")
def change_password(
    body: ChangePasswordBody,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    """Permet à n'importe quel user de changer son propre mot de passe."""
    uid = get_user_id(user)
    u = db.query(User).filter(User.id == uid).first() if uid else None
    if not u:
        raise HTTPException(status_code=404, detail="Utilisateur introuvable")
    if u.username == "admin":
        raise HTTPException(status_code=400, detail="Le mot de passe du compte admin est géré par la configuration de l'add-on Home Assistant")
    if not verify_password(body.current_password, u.password_hash):
        raise HTTPException(status_code=400, detail="Mot de passe actuel incorrect")
    if len(body.new_password) < 6:
        raise HTTPException(status_code=400, detail="Le nouveau mot de passe doit faire au moins 6 caractères")
    u.password_hash = hash_password(body.new_password)
    db.commit()
    return {"status": "ok"}


# --- Chargers ---

class ChargerModeUpdate(BaseModel):
    mode: ChargerMode
    relay_url: Optional[str] = None


def _user_charger_ids(db: Session, user: dict) -> Optional[list]:
    """Retourne la liste des charger_ids accessibles à l'user, ou None si admin."""
    if is_admin(user):
        return None
    uid = get_user_id(user)
    if uid is None:
        return []
    links = db.query(UserCharger).filter(UserCharger.user_id == uid).all()
    return [lnk.charger_id for lnk in links]


def _user_vehicle_ids(db: Session, user: dict) -> Optional[list]:
    """Retourne la liste des vehicle_ids accessibles à l'user, ou None si admin."""
    if is_admin(user):
        return None
    uid = get_user_id(user)
    if uid is None:
        return []
    links = db.query(UserVehicle).filter(UserVehicle.user_id == uid).all()
    return [lnk.vehicle_id for lnk in links]


@router.get("/chargers")
def list_chargers(db: Session = Depends(get_db), user=Depends(get_current_user)):
    """Renvoie aussi les bornes désactivées (deleted_at rempli), avec le champ
    `active`, pour que l'UI les affiche grisées plutôt que de les cacher. Une
    borne désactivée se réactive automatiquement toute seule si elle se
    reconnecte physiquement (voir LocalChargePoint._get_or_create_charger)."""
    chargers = db.query(Charger).order_by(Charger.deleted_at.is_not(None)).all()
    allowed_ids = _user_charger_ids(db, user)
    if allowed_ids is not None:
        chargers = [c for c in chargers if c.id in allowed_ids]
    return [
        {
            "id": c.id, "display_name": c.display_name,
            "vendor": c.vendor, "model": c.model,
            "ocpp_version": c.ocpp_version, "mode": c.mode.value,
            "auth_mode": c.auth_mode.value if c.auth_mode else "free",
            "status": c.status, "connected": c.id in CONNECTED_CHARGERS,
            "smart_charging": SMART_CHARGING_SUPPORT.get(c.id),
            "relay_url": c.relay_url,
            "tariff_plan_id": c.tariff_plan_id,
            "active": c.deleted_at is None,
            # Visibles par tous les utilisateurs (l'accueil les affiche) : temps
            # écoulé depuis le dernier démarrage de la borne, et blocage
            # probable de sa file de messages (voir queue_watch.py).
            "uptime_s": queue_watch.uptime_seconds(c.id),
            "connected_s": queue_watch.connected_seconds(c.id) if c.id in CONNECTED_CHARGERS else None,
            "queue_blocked": queue_watch.blocked_for(c.id) if c.id in CONNECTED_CHARGERS else None,
        }
        for c in chargers
    ]


def _require_active_charger(charger: "Charger"):
    """La seule action autorisée sur une borne désactivée est de renommer son
    nom d'affichage (voir set_charger_display_name). Toute autre modification
    est bloquée ; elle redevient pleinement pilotable automatiquement si elle
    se reconnecte physiquement."""
    if charger.deleted_at is not None:
        raise HTTPException(
            status_code=400,
            detail="Borne désactivée : seule la modification du nom d'affichage est possible. Reconnectez-la physiquement pour la réactiver.",
        )


@router.delete("/chargers/{charger_id}")
def delete_charger(charger_id: str, db: Session = Depends(get_db), user=Depends(require_admin)):
    """Désactive une borne (suppression LOGIQUE, réversible) sans perdre son
    historique : les transactions déjà enregistrées restent en base et
    continuent d'alimenter l'historique et les statistiques des véhicules ;
    la borne apparaît grisée dans la liste et n'est plus pilotable. Si elle se
    reconnecte physiquement (BootNotification), elle est réactivée
    automatiquement avec le même id, pas besoin d'action manuelle."""
    charger = db.query(Charger).filter(Charger.id == charger_id).first()
    if not charger:
        raise HTTPException(status_code=404, detail="Borne inconnue")
    charger.deleted_at = datetime.utcnow()
    # On coupe aussi ses conditions de charge et son statut de connecteurs
    # pour qu'elle ne soit plus pilotée ni affichée comme disponible.
    db.query(ChargeCondition).filter(ChargeCondition.charger_id == charger_id).delete()
    db.commit()
    CONNECTED_CHARGERS.pop(charger_id, None)
    return {"status": "ok"}


@router.delete("/chargers/{charger_id}/permanent")
async def hard_delete_charger(
    charger_id: str, db: Session = Depends(get_db), user=Depends(require_admin),
):
    """Suppression DÉFINITIVE d'une borne (contrairement à la désactivation
    ci-dessus, réversible). Ses sessions de charge ne sont PAS supprimées : le
    lien vers cette borne (charger_id) est détaché (mis à NULL), mais le nom
    de la borne au moment de la suppression est conservé sur chaque session
    (charger_display_name_snapshot) pour rester lisible dans l'historique et
    les statistiques du véhicule, exactement comme un renommage figé. Les
    MeterValues détaillés de cette borne sont en revanche supprimés (ils ne
    servent qu'au graphique de puissance dans le temps ; l'énergie et le coût
    de chaque session, eux, sont déjà figés sur la ligne Transaction et ne
    dépendent pas des MeterValues bruts). L'UI doit avertir explicitement
    l'utilisateur avant d'appeler cette route."""
    charger = db.query(Charger).filter(Charger.id == charger_id).first()
    if not charger:
        raise HTTPException(status_code=404, detail="Borne inconnue")
    label = charger.display_name or charger.id
    connector_ids = [
        row[0] for row in db.query(ConnectorStatus.connector_id).filter(
            ConnectorStatus.charger_id == charger_id
        ).distinct().all()
    ]
    txn_count = db.query(Transaction).filter(Transaction.charger_id == charger_id).update(
        {Transaction.charger_id: None, Transaction.charger_display_name_snapshot: label}
    )
    db.query(MeterValue).filter(MeterValue.charger_id == charger_id).delete()
    db.query(ConnectorStatus).filter(ConnectorStatus.charger_id == charger_id).delete()
    db.query(ConfigurationKey).filter(ConfigurationKey.charger_id == charger_id).delete()
    db.query(UserCharger).filter(UserCharger.charger_id == charger_id).delete()
    db.delete(charger)
    db.commit()
    CONNECTED_CHARGERS.pop(charger_id, None)
    await mqtt_bridge.unpublish_charger_discovery(charger_id, connector_ids)
    return {"status": "ok", "detached_sessions": txn_count}


@router.get("/chargers/{charger_id}")
def get_charger(charger_id: str, db: Session = Depends(get_db), user=Depends(get_current_user)):
    charger = db.query(Charger).filter(Charger.id == charger_id).first()
    if not charger:
        raise HTTPException(status_code=404, detail="Borne inconnue")
    return {
        "id": charger.id, "display_name": charger.display_name,
        "vendor": charger.vendor, "model": charger.model,
        "serial": charger.serial, "ocpp_version": charger.ocpp_version,
        "mode": charger.mode.value, "relay_url": charger.relay_url,
        "auth_mode": charger.auth_mode.value if charger.auth_mode else "free",
        "status": charger.status, "connected": charger.id in CONNECTED_CHARGERS,
        "tariff_plan_id": charger.tariff_plan_id,
        "smart_charging": SMART_CHARGING_SUPPORT.get(charger.id),
        "active": charger.deleted_at is None,
    }


@router.put("/chargers/{charger_id}/mode")
def set_charger_mode(
    charger_id: str, update: ChargerModeUpdate,
    db: Session = Depends(get_db), user=Depends(require_admin),
):
    charger = db.query(Charger).filter(Charger.id == charger_id).first()
    if not charger:
        charger = Charger(id=charger_id)
        db.add(charger)
    else:
        _require_active_charger(charger)
    if update.mode == ChargerMode.relay and not update.relay_url:
        raise HTTPException(status_code=400, detail="relay_url requis en mode relais")
    charger.mode = update.mode
    charger.relay_url = update.relay_url if update.mode == ChargerMode.relay else None
    db.commit()
    return {"status": "ok"}


class AuthModeUpdate(BaseModel):
    auth_mode: AuthMode


@router.put("/chargers/{charger_id}/auth-mode")
def set_charger_auth_mode(
    charger_id: str, update: AuthModeUpdate,
    db: Session = Depends(get_db), user=Depends(require_admin),
):
    """Définit la politique de déclenchement de la charge pour cette borne :
    'free' (sans autorisation, démarrage automatique au branchement) ou
    'authorized' (badge connu ou bouton requis). N'a de sens qu'en mode local."""
    charger = db.query(Charger).filter(Charger.id == charger_id).first()
    if not charger:
        raise HTTPException(status_code=404, detail="Borne inconnue")
    _require_active_charger(charger)
    charger.auth_mode = update.auth_mode
    db.commit()
    return {"status": "ok"}


class DisplayNameUpdate(BaseModel):
    display_name: Optional[str] = None


@router.put("/chargers/{charger_id}/display-name")
async def set_charger_display_name(
    charger_id: str, body: DisplayNameUpdate,
    db: Session = Depends(get_db), user=Depends(require_admin),
):
    """Définit un nom d'affichage lisible pour la borne (ex. 'Garage').
    N'affecte pas le chargePointId OCPP, utilisé uniquement dans l'interface."""
    charger = db.query(Charger).filter(Charger.id == charger_id).first()
    if not charger:
        raise HTTPException(status_code=404, detail="Borne inconnue")
    charger.display_name = body.display_name or None
    db.commit()
    # Republie immédiatement la découverte MQTT (borne + tous ses connecteurs) :
    # l'appareil côté HA doit suivre le renommage sans attendre une
    # reconnexion ou le prochain redémarrage du pont MQTT.
    connector_ids = [
        row[0] for row in db.query(ConnectorStatus.connector_id).filter(
            ConnectorStatus.charger_id == charger_id, ConnectorStatus.connector_id != 0
        ).distinct().all()
    ]
    await mqtt_bridge.publish_discovery(charger_id, charger.mode.value, charger.display_name)
    for cid in connector_ids:
        await mqtt_bridge.publish_connector_discovery(charger_id, cid, charger.mode.value, charger.display_name)
    return {"status": "ok"}


def _require_local_and_connected(charger_id: str, db: Session):
    charger = db.query(Charger).filter(Charger.id == charger_id).first()
    if not charger:
        raise HTTPException(status_code=404, detail="Borne inconnue")
    if charger.deleted_at is not None:
        raise HTTPException(status_code=400, detail="Borne désactivée : reconnectez-la physiquement pour la réactiver")
    if charger.mode != ChargerMode.local:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Action indisponible : cette borne est en mode relais, "
                   "seul le serveur officiel peut la piloter.",
        )
    cp = CONNECTED_CHARGERS.get(charger_id)
    if not cp:
        raise HTTPException(status_code=503, detail="Borne non connectée")
    return cp


# --- Contrôle (mode local uniquement) ---

class StartChargeRequest(BaseModel):
    vehicle_id: Optional[int] = None
    id_tag: Optional[str] = None


class StopChargeRequest(BaseModel):
    transaction_id: int


@router.post("/chargers/{charger_id}/connectors/{connector_id}/start")
async def start_charge(
    charger_id: str, connector_id: int, body: StartChargeRequest,
    db: Session = Depends(get_db), user=Depends(get_current_user),
):
    # Contrôle d'accès : la borne ET le véhicule doivent être associés au user
    allowed_chargers = _user_charger_ids(db, user)
    if allowed_chargers is not None and charger_id not in allowed_chargers:
        raise HTTPException(status_code=403, detail="Borne non associée à votre compte")
    allowed_vehicles = _user_vehicle_ids(db, user)
    if allowed_vehicles is not None and body.vehicle_id is not None and body.vehicle_id not in allowed_vehicles:
        raise HTTPException(status_code=403, detail="Véhicule non associé à votre compte")

    cp = _require_local_and_connected(charger_id, db)

    id_tag = body.id_tag
    vehicle = None
    if body.vehicle_id is not None:
        vehicle = db.query(Vehicle).filter(Vehicle.id == body.vehicle_id).first()
        if not vehicle:
            raise HTTPException(status_code=404, detail="Véhicule inconnu")
        if vehicle.deleted_at is not None:
            raise HTTPException(status_code=400, detail="Véhicule désactivé : réactivez-le avant de démarrer une charge")
        if not id_tag:
            id_tag = vehicle.id_tag or f"REMOTE-{vehicle.id}"
    if not id_tag:
        id_tag = "WEBADMIN"

    if vehicle is not None:
        PENDING_REMOTE_STARTS[(charger_id, connector_id)] = vehicle.id

    result = await cp.trigger_remote_start(connector_id, id_tag)
    return {"status": result.status}


@router.post("/chargers/{charger_id}/connectors/{connector_id}/stop")
async def stop_charge(
    charger_id: str, connector_id: int, body: StopChargeRequest,
    db: Session = Depends(get_db), user=Depends(get_current_user),
):
    # Contrôle d'accès : la borne ET la voiture en cours doivent être associées
    allowed_chargers = _user_charger_ids(db, user)
    if allowed_chargers is not None and charger_id not in allowed_chargers:
        raise HTTPException(status_code=403, detail="Borne non associée à votre compte")
    # Vérifier que la voiture de la transaction active est bien associée au user
    allowed_vehicles = _user_vehicle_ids(db, user)
    if allowed_vehicles is not None:
        txn = db.query(Transaction).filter(
            Transaction.id == body.transaction_id,
            Transaction.status == "active",
        ).first()
        if txn and txn.vehicle_id not in allowed_vehicles:
            raise HTTPException(status_code=403, detail="Véhicule non associé à votre compte")

    cp = _require_local_and_connected(charger_id, db)
    result = await cp.trigger_remote_stop(body.transaction_id)
    return {"status": result.status}


# --- Configuration (mode local uniquement) ---

class ConfigValueUpdate(BaseModel):
    value: str


@router.get("/chargers/{charger_id}/config")
async def get_configuration(charger_id: str, db: Session = Depends(get_db), user=Depends(get_current_user)):
    charger = db.query(Charger).filter(Charger.id == charger_id).first()
    if not charger:
        raise HTTPException(status_code=404, detail="Borne inconnue")
    if charger.mode != ChargerMode.local:
        raise HTTPException(status_code=409, detail="Indisponible en mode relais")
    cp = CONNECTED_CHARGERS.get(charger_id)
    if cp:
        keys = await cp.fetch_configuration()
    else:
        keys = [
            {"key": k.key, "value": k.value, "readonly": k.readonly}
            for k in charger.config_keys
        ]
    # Clés dont la borne a accepté la nouvelle valeur mais qui attendent un
    # redémarrage pour être réellement appliquées (voir push_configuration).
    pending = sorted(PENDING_REBOOT_KEYS.get(charger_id, {}))
    return {"keys": keys, "pending_reboot_keys": pending}


@router.get("/chargers/{charger_id}/config/export")
async def export_configuration(
    charger_id: str, db: Session = Depends(get_db), user=Depends(require_admin),
):
    """Export CSV de toutes les clés de configuration OCPP d'une borne (telles
    qu'affichées dans l'onglet Configuration OCPP), pour archivage ou
    comparaison avant/après une modification."""
    data = await get_configuration(charger_id, db, user)
    charger = db.query(Charger).filter(Charger.id == charger_id).first()
    rows = [
        {"cle": k["key"], "valeur": k["value"], "lecture_seule": "oui" if k["readonly"] else "non"}
        for k in data["keys"]
    ]
    label = (charger.display_name if charger else None) or charger_id
    tz = _get_display_tz(db)
    filename = _export_filename(f"config-ocpp-{label}".replace(" ", "_"), tz)
    return _to_csv_response(rows, filename)


@router.put("/chargers/{charger_id}/config/{key}")
async def set_configuration(
    charger_id: str, key: str, body: ConfigValueUpdate,
    db: Session = Depends(get_db), user=Depends(require_admin),
):
    cp = _require_local_and_connected(charger_id, db)
    status_result = await cp.push_configuration(key, body.value)
    return {"status": status_result, "reboot_required": status_result == "RebootRequired"}


class ResetRequest(BaseModel):
    type: str = "Soft"  # "Soft" (redémarrage logiciel) ou "Hard" (redémarrage matériel)


@router.post("/chargers/{charger_id}/reset")
async def reset_charger(
    charger_id: str, body: ResetRequest,
    db: Session = Depends(get_db), user=Depends(require_admin),
):
    """Déclenche un redémarrage à distance de la borne via OCPP (Reset.req).
    Utile notamment pour appliquer une clé de configuration répondue en
    RebootRequired. Peut interrompre une charge en cours : c'est à l'UI de
    prévenir l'utilisateur avant l'appel."""
    cp = _require_local_and_connected(charger_id, db)
    result = await cp.trigger_reset(body.type)
    return {"status": result.status}


class LightSettingsUpdate(BaseModel):
    mode: str  # "fixed" | "auto"
    auto_charge_value: Optional[int] = None
    auto_free_value: Optional[int] = None
    night_enabled: bool = False
    night_reduction: Optional[int] = None
    night_start: Optional[str] = None
    night_end: Optional[str] = None


@router.get("/chargers/{charger_id}/light-settings")
def get_light_settings(charger_id: str, db: Session = Depends(get_db), user=Depends(get_current_user)):
    """Réglages du pilotage de la clé OCPP LightIntensity (luminosité). N'a
    d'effet que si la borne possède réellement cette clé ; ces valeurs
    peuvent exister même sans que la clé soit détectée (réglage mémorisé par
    avance ou pour une borne temporairement hors ligne)."""
    charger = db.query(Charger).filter(Charger.id == charger_id).first()
    if not charger:
        raise HTTPException(status_code=404, detail="Borne inconnue")
    return {
        "mode": charger.light_mode or "fixed",
        "fixed_value": charger.light_fixed_value,
        "auto_charge_value": charger.light_auto_charge_value,
        "auto_free_value": charger.light_auto_free_value,
        "night_enabled": bool(charger.light_night_enabled),
        "night_reduction": charger.light_night_reduction,
        "night_start": charger.light_night_start,
        "night_end": charger.light_night_end,
        "zero_supported": charger.light_zero_supported,
    }


@router.put("/chargers/{charger_id}/light-settings")
async def set_light_settings(
    charger_id: str, body: LightSettingsUpdate,
    db: Session = Depends(get_db), user=Depends(require_admin),
):
    """Configure le pilotage automatique de LightIntensity : mode "fixed"
    (comportement historique, réglage manuel uniquement via le curseur, aucune
    automatisation) ou "auto" (valeur poussée selon l'occupation du
    connecteur, avec réduction nocturne optionnelle). La valeur fixe elle-même
    n'est pas modifiée ici : elle continue de passer par le curseur existant
    (PUT /config/LightIntensity), qui la mémorise automatiquement."""
    charger = db.query(Charger).filter(Charger.id == charger_id).first()
    if not charger:
        raise HTTPException(status_code=404, detail="Borne inconnue")
    if body.mode not in ("fixed", "auto"):
        raise HTTPException(status_code=422, detail="mode doit être 'fixed' ou 'auto'")
    charger.light_mode = body.mode
    charger.light_auto_charge_value = body.auto_charge_value
    charger.light_auto_free_value = body.auto_free_value
    charger.light_night_enabled = body.night_enabled
    charger.light_night_reduction = body.night_reduction
    charger.light_night_start = body.night_start
    charger.light_night_end = body.night_end
    db.commit()
    # Applique immédiatement si la borne est connectée, pour un retour visuel
    # sans attendre la prochaine transition de connecteur ou le tick du
    # planificateur. Le réglage reste enregistré même si la borne est hors
    # ligne ou si cette application immédiate échoue.
    cp = CONNECTED_CHARGERS.get(charger_id)
    if cp:
        try:
            await cp.apply_light_intensity()
        except Exception:
            pass
    return {"status": "ok"}


@router.get("/chargers/{charger_id}/connectors")
def list_connector_statuses(charger_id: str, db: Session = Depends(get_db), user=Depends(get_current_user)):
    entries = db.query(ConnectorStatus).filter(ConnectorStatus.charger_id == charger_id).order_by(
        ConnectorStatus.connector_id
    ).all()
    return [
        {
            "connector_id": e.connector_id, "status": e.status,
            "error_code": e.error_code,
            "updated_at": e.updated_at.isoformat() if e.updated_at else None,
        }
        for e in entries
    ]


# --- Métriques et historique (disponibles quel que soit le mode) ---

def _session_power_max_w(db: Session, s: Transaction) -> Optional[float]:
    """Puissance maximale relevée pendant la session (Power.Active.Import),
    ou None si aucun relevé de puissance n'est disponible (ex. charge externe,
    ou borne qui ne remonte que l'énergie)."""
    if s.id is None:
        return None
    rows = db.query(MeterValue.value).filter(
        MeterValue.transaction_id == s.id,
        MeterValue.measurand == "Power.Active.Import",
    ).all()
    values = [r[0] for r in rows if r[0] is not None]
    return round(max(values), 1) if values else None


def _serialize_session(s: Transaction, db: Session, prev_odometer: Optional[float] = None) -> dict:
    # energy_wh_known : la vraie valeur telle qu'enregistrée, potentiellement
    # None (charge externe dont l'énergie n'a jamais été renseignée à la
    # création). Les calculs dérivés ci-dessous utilisent `energy_wh` (jamais
    # None, 0.0 par défaut) pour ne pas planter, mais c'est bien
    # energy_wh_known qui est renvoyé au client : afficher "0.00 kWh" pour une
    # valeur en réalité inconnue serait trompeur, à ne pas confondre avec une
    # charge qui a réellement délivré zéro kWh.
    if s.is_external:
        # Charge externe : énergie et coût saisis à la main, jamais recalculés.
        cost, energy_wh_known, tariff_plan_name = s.cost, s.energy_wh, s.tariff_plan_name
    elif s.status == "completed":
        if s.cost is None and s.energy_wh is None:
            # Ancienne session (créée avant l'introduction du gel de coût) :
            # on la fige maintenant, une seule fois, pour ne plus jamais la
            # recalculer à partir d'un tarif qui aura pu changer depuis.
            freeze_transaction_cost(db, s)
            db.commit()
        cost, energy_wh_known, tariff_plan_name = s.cost, s.energy_wh, s.tariff_plan_name
    else:
        # Session encore active : calcul en direct, forcément amené à changer
        # au fil de la charge, donc jamais figé.
        charger = db.query(Charger).filter(Charger.id == s.charger_id).first()
        plan = resolve_plan_for_charger(db, charger)
        # Filtre aussi par charger_id + connector_id (pas seulement transaction_id) :
        # une réutilisation d'id SQLite après suppression peut sinon faire hériter
        # les MeterValues d'une toute autre session (voir freeze_transaction_cost).
        meter_values = db.query(MeterValue).filter(
            MeterValue.transaction_id == s.id,
            MeterValue.charger_id == s.charger_id,
            MeterValue.connector_id == s.connector_id,
        ).all()
        cost_info = compute_session_cost(s, meter_values, plan, ignore_meter_stop=True)
        cost, energy_wh_known = cost_info["cost"], cost_info["energy_wh"]
        tariff_plan_name = plan.name if plan else None

    energy_wh = energy_wh_known or 0.0

    vehicle = db.query(Vehicle).filter(Vehicle.id == s.vehicle_id).first() if s.vehicle_id else None

    duration_min = None
    if s.start_time:
        end = s.stop_time or datetime.utcnow()
        duration_min = round((end - s.start_time).total_seconds() / 60, 1)

    # Temps de charge EFFECTIF (statut "Charging" uniquement), à distinguer de
    # duration_min ci-dessus qui inclut les périodes de suspension (voir
    # Transaction.charging_seconds/charging_since). None tant qu'aucune vraie
    # période de charge n'a encore été observée (ex. charge externe, ou toute
    # vieille session créée avant l'introduction de ce suivi).
    charging_duration_min = None
    if s.charging_seconds is not None or s.charging_since is not None:
        total_s = s.charging_seconds or 0.0
        if s.charging_since and s.status == "active":
            total_s += (datetime.utcnow() - s.charging_since).total_seconds()
        charging_duration_min = round(total_s / 60, 1)

    power_max_w = None if s.is_external else _session_power_max_w(db, s)

    # --- Indicateurs dérivés ------------------------------------------------
    # % de recharge : énergie injectée rapportée à la capacité batterie.
    battery_recharge_percent = None
    battery_percent_end_est = None
    if vehicle and vehicle.battery_capacity_kwh:
        battery_recharge_percent = round((energy_wh / 1000.0) / vehicle.battery_capacity_kwh * 100, 1)
        if s.battery_percent_start is not None:
            est = s.battery_percent_start + battery_recharge_percent
            battery_percent_end_est = round(min(est, 100.0), 1)

    # km depuis la charge précédente (même véhicule) et kWh/100km.
    km_since_last = None
    kwh_per_100km = None
    if s.odometer_km is not None and prev_odometer is not None:
        delta = s.odometer_km - prev_odometer
        if delta > 0:
            km_since_last = round(delta, 1)
            if energy_wh:
                kwh_per_100km = round((energy_wh / 1000.0) / delta * 100, 2)

    charger_obj = db.query(Charger).filter(Charger.id == s.charger_id).first() if s.charger_id else None
    # Borne supprimée DÉFINITIVEMENT (voir hard_delete_charger) : charger_id
    # est à NULL mais le nom est conservé sur la session elle-même, distinct
    # d'une charge externe (is_external reste False ici).
    charger_deleted = s.charger_id is None and not s.is_external and bool(s.charger_display_name_snapshot)
    charger_display_name = (
        charger_obj.display_name if charger_obj
        else s.charger_display_name_snapshot if charger_deleted
        else None
    )
    # Véhicule supprimé DÉFINITIVEMENT (voir hard_delete_vehicle) : vehicle_id
    # est à NULL mais le nom est conservé sur la session elle-même, quand
    # cette session a été gardée pour ne pas perdre l'historique de sa borne.
    vehicle_deleted = s.vehicle_id is None and bool(s.vehicle_display_name_snapshot)
    vehicle_name = vehicle.name if vehicle else (s.vehicle_display_name_snapshot if vehicle_deleted else None)
    return {
        "id": s.id, "charger_id": s.charger_id,
        "charger_display_name": charger_display_name,
        "charger_deleted": charger_deleted,
        "connector_id": s.connector_id, "id_tag": s.id_tag,
        "vehicle_id": s.vehicle_id, "vehicle_name": vehicle_name,
        "vehicle_deleted": vehicle_deleted,
        "meter_start": s.meter_start, "meter_stop": s.meter_stop,
        "start_time": s.start_time.isoformat() if s.start_time else None,
        "stop_time": s.stop_time.isoformat() if s.stop_time else None,
        "status": s.status, "duration_min": duration_min,
        "charging_duration_min": charging_duration_min,
        "energy_wh": energy_wh_known, "cost": cost,
        "tariff_plan_name": tariff_plan_name,
        "odometer_km": s.odometer_km,
        "battery_percent_start": s.battery_percent_start,
        "battery_percent_end": s.battery_percent_end,
        "is_external": bool(s.is_external),
        "location_label": s.location_label,
        "power_max_w": power_max_w,
        "battery_recharge_percent": battery_recharge_percent,
        "battery_percent_end_est": battery_percent_end_est,
        "km_since_last": km_since_last,
        "kwh_per_100km": kwh_per_100km,
        # Charge intentionnellement suspendue en attente d'une programmation :
        # la transaction est ouverte (câble verrouillé) mais aucun kWh ne transite.
        "deferred_until": getattr(s, "deferred_until", None),
        # "reconciled" | "finishing" : clôturée par le serveur faute de
        # StopTransaction, données de fin possiblement incomplètes.
        "close_reason": s.close_reason,
        # Nombre de tentatives de démarrage regroupées dans cette charge
        # (plus de 1 : un démarrage avorté a été relancé puis fusionné).
        "start_attempts": getattr(s, "start_attempts", None) or 1,
    }


def _serialize_sessions_with_km(sessions, db: Session) -> list[dict]:
    """Sérialise une liste de sessions en calculant, par véhicule, les km
    parcourus depuis la charge précédente (nécessite de connaître l'odomètre
    de la charge antérieure du même véhicule, dans l'ordre chronologique)."""
    # Odomètre précédent connu par véhicule, en parcourant du plus ancien au
    # plus récent, puis on rétablit l'ordre d'entrée.
    ordered = sorted(
        [s for s in sessions if s.start_time],
        key=lambda s: s.start_time,
    )
    # Amorçage : pour chaque véhicule présent dans la fenêtre, on récupère en
    # base l'odomètre de la DERNIÈRE charge ANTÉRIEURE à la plus ancienne charge
    # affichée. Sans cela, la première charge de la fenêtre n'aurait jamais de
    # "km parcourus" (sa précédente étant hors limite d'affichage).
    last_odo: dict[int, float] = {}
    seen_first: set[int] = set()
    for s in ordered:
        if not s.vehicle_id or s.vehicle_id in seen_first:
            continue
        seen_first.add(s.vehicle_id)
        prior = (
            db.query(Transaction)
            .filter(
                Transaction.vehicle_id == s.vehicle_id,
                Transaction.odometer_km.isnot(None),
                Transaction.start_time.isnot(None),
                Transaction.start_time < s.start_time,
            )
            .order_by(Transaction.start_time.desc())
            .first()
        )
        if prior and prior.odometer_km is not None:
            last_odo[s.vehicle_id] = prior.odometer_km

    prev_by_id: dict[int, Optional[float]] = {}
    for s in ordered:
        prev = last_odo.get(s.vehicle_id) if s.vehicle_id else None
        prev_by_id[s.id] = prev
        if s.vehicle_id and s.odometer_km is not None:
            last_odo[s.vehicle_id] = s.odometer_km
    return [_serialize_session(s, db, prev_by_id.get(s.id)) for s in sessions]


# --- Agrégats mensuels / annuels (fiches voiture et borne, accueil) ---

def _monthly_from_rows(rows: list, tz: ZoneInfo) -> list:
    """Regroupe des charges terminées par mois CIVIL dans le fuseau d'affichage.

    `rows` : dicts {start (datetime UTC naïf), energy_wh, cost, charging_min,
    km, external, power_max_w}. Les mois sans charge entre la première charge et
    le mois courant sont renvoyés à zéro, pour que « mois précédent » soit
    toujours le mois calendaire précédent. Les km d'une charge sont ceux
    parcourus depuis la charge précédente du véhicule (rattachés au mois de la
    charge qui les révèle). kwh_per_100km n'utilise que l'énergie des charges
    pour lesquelles un kilométrage est connu, pour rester cohérent."""
    def _zero():
        return {"charge_count": 0, "external_count": 0, "energy_wh": 0.0, "cost": 0.0,
                "charging_min": 0.0, "km": 0.0, "km_energy_wh": 0.0, "power_max_w": None}

    buckets: dict = {}
    for r in rows:
        d = r["start"].replace(tzinfo=ZoneInfo("UTC")).astimezone(tz)
        b = buckets.setdefault((d.year, d.month), _zero())
        b["charge_count"] += 1
        if r.get("external"):
            b["external_count"] += 1
        energy = r.get("energy_wh") or 0.0
        b["energy_wh"] += energy
        b["cost"] += r.get("cost") or 0.0
        b["charging_min"] += r.get("charging_min") or 0.0
        if r.get("km"):
            b["km"] += r["km"]
            b["km_energy_wh"] += energy
        pm = r.get("power_max_w")
        if pm and (b["power_max_w"] is None or pm > b["power_max_w"]):
            b["power_max_w"] = pm
    if not buckets:
        return []
    now = datetime.utcnow().replace(tzinfo=ZoneInfo("UTC")).astimezone(tz)
    first, last = min(buckets), max(max(buckets), (now.year, now.month))
    out = []
    y, m = first
    while (y, m) <= last:
        b = buckets.get((y, m)) or _zero()
        out.append({
            "month": f"{y:04d}-{m:02d}",
            "charge_count": b["charge_count"],
            "external_count": b["external_count"],
            "energy_kwh": round(b["energy_wh"] / 1000.0, 2),
            "cost": round(b["cost"], 2),
            "charging_min": round(b["charging_min"], 1),
            "km": round(b["km"], 1),
            "kwh_per_100km": round(b["km_energy_wh"] / 1000.0 / b["km"] * 100, 2) if b["km"] else None,
            "power_max_w": round(b["power_max_w"], 1) if b["power_max_w"] else None,
        })
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return out


def _monthly_from_serialized(serialized: list, tz: ZoneInfo) -> list:
    """Agrégat mensuel à partir de sessions déjà sérialisées (charges terminées)."""
    rows = []
    for s in serialized:
        if s["status"] != "completed" or not s["start_time"]:
            continue
        rows.append({
            "start": datetime.fromisoformat(s["start_time"]),
            "energy_wh": s["energy_wh"], "cost": s["cost"],
            "charging_min": s["charging_duration_min"],
            "km": s["km_since_last"], "external": s["is_external"],
            "power_max_w": s["power_max_w"],
        })
    return _monthly_from_rows(rows, tz)


@router.get("/summary")
def home_summary(db: Session = Depends(get_db), user=Depends(get_current_user)):
    """Chiffres clés de l'accueil : agrégat mensuel de toutes les charges
    terminées visibles par l'utilisateur (un non-admin ne voit que ses
    véhicules). Le client en déduit mois courant, mois précédent et année en
    cours. Calcul léger : lit directement les transactions sans les sérialiser."""
    tz = _get_display_tz(db)
    allowed_ids = _user_vehicle_ids(db, user)
    q = db.query(Transaction).filter(Transaction.start_time.isnot(None))
    if allowed_ids is not None:
        q = q.filter(Transaction.vehicle_id.in_(allowed_ids))
    txns = q.order_by(Transaction.start_time.asc()).all()
    last_odo: dict = {}
    km_by_id: dict = {}
    for t in txns:
        if t.vehicle_id and t.odometer_km is not None:
            prev = last_odo.get(t.vehicle_id)
            if prev is not None and t.odometer_km - prev > 0:
                km_by_id[t.id] = t.odometer_km - prev
            last_odo[t.vehicle_id] = t.odometer_km
    rows = [{
        "start": t.start_time, "energy_wh": t.energy_wh, "cost": t.cost,
        "charging_min": (t.charging_seconds or 0.0) / 60.0,
        "km": km_by_id.get(t.id), "external": bool(t.is_external),
    } for t in txns if t.status == "completed"]
    return {"timezone": str(tz), "monthly": _monthly_from_rows(rows, tz)}


class SessionUpdate(BaseModel):
    vehicle_id: Optional[int] = None
    odometer_km: Optional[float] = None
    battery_percent_start: Optional[float] = None
    battery_percent_end: Optional[float] = None
    # Champs éditables uniquement pour une charge externe saisie à la main.
    energy_kwh: Optional[float] = None
    cost: Optional[float] = None
    location_label: Optional[str] = None
    start_time: Optional[str] = None
    stop_time: Optional[str] = None


class ExternalChargeCreate(BaseModel):
    """Charge réalisée ailleurs (borne tierce), saisie manuellement pour garder
    une continuité de suivi du véhicule (coût total, kWh, km, %).

    energy_kwh est optionnel : l'énergie réelle n'est pas toujours connue au
    moment de la saisie (ex. relevé de compteur perdu suite à un bug côté
    borne). Une charge sans énergie renseignée reste malgré tout utile pour
    tracer l'événement (date, véhicule, kilométrage), à compléter plus tard
    via Modifier si la valeur est retrouvée.
    """
    vehicle_id: int
    energy_kwh: Optional[float] = None
    cost: Optional[float] = None
    location_label: Optional[str] = None
    start_time: Optional[str] = None
    stop_time: Optional[str] = None
    odometer_km: Optional[float] = None
    battery_percent_start: Optional[float] = None
    battery_percent_end: Optional[float] = None


def _parse_iso(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", ""))
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Date invalide : {value}")


@router.post("/external-charges")
async def create_external_charge(
    body: ExternalChargeCreate,
    db: Session = Depends(get_db), user=Depends(get_current_user),
):
    """Enregistre une charge effectuée sur une borne tierce (hors CSMS). Elle
    apparaît dans l'historique et les statistiques du véhicule au même titre
    qu'une charge locale, mais marquée « externe » (énergie et coût figés tels
    que saisis, aucune borne associée)."""
    vehicle = db.query(Vehicle).filter(Vehicle.id == body.vehicle_id).first()
    if not vehicle:
        raise HTTPException(status_code=404, detail="Véhicule inconnu")
    if vehicle.deleted_at is not None:
        raise HTTPException(status_code=400, detail="Véhicule désactivé : réactivez-le avant de lui associer une charge")
    start = _parse_iso(body.start_time) or datetime.utcnow()
    stop = _parse_iso(body.stop_time)
    txn = Transaction(
        charger_id=None, connector_id=None, vehicle_id=vehicle.id,
        start_time=start, stop_time=stop, status="completed",
        is_external=True, location_label=body.location_label,
        energy_wh=(body.energy_kwh * 1000.0) if body.energy_kwh is not None else None,
        cost=body.cost,
        tariff_plan_name=body.location_label or "Externe",
        odometer_km=body.odometer_km,
        battery_percent_start=body.battery_percent_start,
        battery_percent_end=body.battery_percent_end,
    )
    db.add(txn)
    db.commit()
    db.refresh(txn)
    # Peut devenir la « dernière charge » la plus récente du véhicule côté MQTT
    # (odomètre notamment, rarement connu au moment d'une charge OCPP réelle,
    # mais souvent saisi ici pour une charge externe).
    await mqtt_bridge.publish_vehicle_last_charge(vehicle.id)
    return {"id": txn.id}


@router.post("/sessions/{session_id}/recalculate")
def recalculate_session(
    session_id: int,
    db: Session = Depends(get_db), user=Depends(require_admin),
):
    """Recalcule l'énergie et le coût d'une session terminée depuis meter_start/meter_stop.
    Utile pour corriger une session corrompue par un bug de calcul antérieur."""
    s = db.query(Transaction).filter(Transaction.id == session_id).first()
    if not s:
        raise HTTPException(status_code=404, detail="Session inconnue")
    if s.status != "completed":
        raise HTTPException(status_code=400, detail="Seules les sessions terminées peuvent être recalculées")
    if s.is_external:
        raise HTTPException(status_code=400, detail="Les charges externes ne sont pas recalculables")
    if s.meter_start is None or s.meter_stop is None:
        raise HTTPException(status_code=400, detail="meter_start ou meter_stop manquant, recalcul impossible")
    # Forcer le recalcul depuis meter_start/meter_stop uniquement (sans MeterValues)
    s.energy_wh = None
    s.cost = None
    db.flush()
    result = freeze_transaction_cost(db, s)
    db.commit()
    return {
        "status": "ok",
        "energy_wh": result["energy_wh"],
        "cost": result["cost"],
    }


@router.delete("/sessions/{session_id}")
def delete_session(session_id: int, db: Session = Depends(get_db), user=Depends(require_admin)):
    """Supprime une session (utile surtout pour corriger une charge externe
    saisie par erreur). Une session OCPP réelle peut aussi être supprimée, mais
    ses MeterValues associées sont alors détachées (transaction_id remis à NULL)."""
    s = db.query(Transaction).filter(Transaction.id == session_id).first()
    if not s:
        raise HTTPException(status_code=404, detail="Session inconnue")
    db.query(MeterValue).filter(MeterValue.transaction_id == session_id).update(
        {MeterValue.transaction_id: None}
    )
    db.delete(s)
    db.commit()
    return {"status": "ok"}


@router.put("/sessions/{session_id}")
async def update_session(
    session_id: int, body: SessionUpdate,
    db: Session = Depends(get_db), user=Depends(get_current_user),
):
    """Permet de compléter ou corriger une session a posteriori. Les users
    peuvent modifier les sessions des véhicules qui leur sont associés."""
    s = db.query(Transaction).filter(Transaction.id == session_id).first()
    if not s:
        raise HTTPException(status_code=404, detail="Session inconnue")
    # Un user ne peut modifier que les sessions de ses véhicules associés
    allowed_vehicles = _user_vehicle_ids(db, user)
    if allowed_vehicles is not None and s.vehicle_id not in allowed_vehicles:
        raise HTTPException(status_code=403, detail="Session non accessible à votre compte")
    data = body.model_dump(exclude_unset=True)
    if "vehicle_id" in data:
        vehicle_id = data["vehicle_id"]
        if vehicle_id is not None:
            vehicle = db.query(Vehicle).filter(Vehicle.id == vehicle_id).first()
            if not vehicle:
                raise HTTPException(status_code=404, detail="Véhicule inconnu")
        s.vehicle_id = vehicle_id
    if "odometer_km" in data:
        s.odometer_km = data["odometer_km"]
    if "battery_percent_start" in data:
        s.battery_percent_start = data["battery_percent_start"]
    if "battery_percent_end" in data:
        s.battery_percent_end = data["battery_percent_end"]
    # Champs réservés aux charges externes (énergie/coût saisis à la main).
    # Sur une vraie session OCPP, l'énergie et le coût sont issus des
    # MeterValues / du gel de tarif : on ne les laisse pas réécrire.
    if s.is_external:
        if "energy_kwh" in data and data["energy_kwh"] is not None:
            s.energy_wh = data["energy_kwh"] * 1000.0
        if "cost" in data:
            s.cost = data["cost"]
        if "location_label" in data:
            s.location_label = data["location_label"]
            s.tariff_plan_name = data["location_label"] or "Externe"
        if "start_time" in data and data["start_time"]:
            s.start_time = _parse_iso(data["start_time"])
        if "stop_time" in data:
            s.stop_time = _parse_iso(data["stop_time"])
    db.commit()
    # L'odomètre (et parfois vehicle_id) est le plus souvent saisi ICI, après
    # coup, pas au moment de StopTransaction : c'est ce chemin qui doit
    # répercuter la mise à jour côté MQTT (odomètre, km depuis la charge
    # précédente), sans quoi le capteur resterait figé à sa valeur d'origine.
    if s.vehicle_id and ("odometer_km" in data or "vehicle_id" in data or "energy_kwh" in data or "cost" in data):
        await mqtt_bridge.publish_vehicle_last_charge(s.vehicle_id)
    return {"status": "ok"}


@router.get("/chargers/{charger_id}/sessions")
def list_sessions(
    charger_id: str, connector_id: Optional[int] = None,
    db: Session = Depends(get_db), user=Depends(get_current_user),
):
    query = db.query(Transaction).filter(Transaction.charger_id == charger_id)
    if connector_id is not None:
        query = query.filter(Transaction.connector_id == connector_id)
    sessions = query.order_by(Transaction.start_time.desc()).all()
    return _serialize_sessions_with_km(sessions, db)


def _query_history(db: Session, user: dict, vehicle_id, charger_id, status_filter, limit: int):
    query = db.query(Transaction)
    # Filtrage par droits : un user ne voit que les sessions de ses véhicules
    allowed_vehicle_ids = _user_vehicle_ids(db, user)
    if allowed_vehicle_ids is not None:
        query = query.filter(Transaction.vehicle_id.in_(allowed_vehicle_ids))
    if vehicle_id is not None:
        query = query.filter(Transaction.vehicle_id == vehicle_id)
    if charger_id is not None:
        query = query.filter(Transaction.charger_id == charger_id)
    if status_filter is not None:
        query = query.filter(Transaction.status == status_filter)
    return query.order_by(Transaction.start_time.desc()).limit(limit).all()


@router.get("/history")
def list_history(
    vehicle_id: Optional[int] = None, charger_id: Optional[str] = None,
    status_filter: Optional[str] = None, limit: int = 200,
    db: Session = Depends(get_db), user=Depends(get_current_user),
):
    sessions = _query_history(db, user, vehicle_id, charger_id, status_filter, limit)
    return _serialize_sessions_with_km(sessions, db)


@router.get("/history/export")
def export_history(
    vehicle_id: Optional[int] = None, charger_id: Optional[str] = None,
    status_filter: Optional[str] = None, limit: int = 5000,
    db: Session = Depends(get_db), user=Depends(get_current_user),
):
    """Export CSV de l'historique, mêmes filtres et même périmètre de droits
    que /history (un user ne voit que les sessions de ses véhicules)."""
    sessions = _query_history(db, user, vehicle_id, charger_id, status_filter, limit)
    data = _serialize_sessions_with_km(sessions, db)
    tz = _get_display_tz(db)
    for row in data:
        row["start_time"] = _format_dt_for_export(row["start_time"], tz)
        row["stop_time"] = _format_dt_for_export(row["stop_time"], tz)
    return _to_csv_response(data, _export_filename("historique", tz))


@router.get("/chargers/{charger_id}/metervalues")
def list_meter_values(
    charger_id: str, limit: int = 500, connector_id: Optional[int] = None,
    db: Session = Depends(get_db), user=Depends(get_current_user),
):
    query = db.query(MeterValue).filter(MeterValue.charger_id == charger_id)
    if connector_id is not None:
        query = query.filter(MeterValue.connector_id == connector_id)
    values = query.order_by(MeterValue.timestamp.desc()).limit(limit).all()
    return [
        {
            "timestamp": v.timestamp.isoformat(), "measurand": v.measurand,
            "value": v.value, "unit": v.unit, "connector_id": v.connector_id,
        }
        for v in values
    ]


@router.get("/chargers/{charger_id}/sessions/{transaction_id}/power-history")
def session_power_history(
    charger_id: str, transaction_id: int,
    db: Session = Depends(get_db), user=Depends(get_current_user),
):
    """Historique de la puissance délivrée (Power.Active.Import) d'une session,
    avec le taux d'occupation de l'abonnement à chaque point (même formule que
    /occupancy, mais dans le temps plutôt qu'à l'instant T). Sert au graphique
    de progression affiché dans le détail d'un connecteur, pour la session
    active ou la dernière session terminée."""
    txn = db.query(Transaction).filter(
        Transaction.id == transaction_id, Transaction.charger_id == charger_id,
    ).first()
    if not txn:
        raise HTTPException(status_code=404, detail="Session inconnue")
    charger = db.query(Charger).filter(Charger.id == charger_id).first()
    plan = resolve_plan_for_charger(db, charger) if charger else None
    sub_w = (plan.subscribed_power_kva or 0) * 1000.0 if plan else 0.0
    # Même filtrage défensif que compute_session_cost/freeze_transaction_cost :
    # filtrer aussi par charger_id + connector_id (pas seulement
    # transaction_id) et écarter tout relevé hors de la fenêtre temporelle
    # réelle de la session. Sans ça, un MeterValue d'une AUTRE session ayant
    # hérité du même transaction_id (réutilisation d'id SQLite après
    # suppression) fausse complètement le graphique (observé en prod : un axe
    # des temps étiré sur 64458 minutes pour une session de quelques heures).
    from datetime import timedelta as _timedelta
    MARGIN = _timedelta(minutes=10)
    window_start = txn.start_time - MARGIN if txn.start_time else None
    window_end = (txn.stop_time + MARGIN) if txn.stop_time else datetime.utcnow()
    query = db.query(MeterValue).filter(
        MeterValue.transaction_id == transaction_id,
        MeterValue.charger_id == charger_id,
        MeterValue.connector_id == txn.connector_id,
        MeterValue.measurand == "Power.Active.Import",
    )
    if window_start:
        query = query.filter(MeterValue.timestamp >= window_start)
    if window_end:
        query = query.filter(MeterValue.timestamp <= window_end)
    values = query.order_by(MeterValue.timestamp.asc()).all()
    points = [
        {
            "timestamp": v.timestamp.isoformat(),
            "power_w": v.value,
            "occupancy_percent": round(v.value / sub_w * 100, 1) if sub_w > 0 else None,
        }
        for v in values
    ]
    return {
        "plan_name": plan.name if plan else None,
        "subscribed_power_kva": plan.subscribed_power_kva if plan else None,
        "points": points,
    }


# --- Véhicules ---

class VehicleCreate(BaseModel):
    name: str
    id_tag: Optional[str] = None
    battery_capacity_kwh: Optional[float] = None
    # Bornes sur lesquelles ce véhicule est autorisé à charger (voir
    # VehicleCharger) : sert à construire la liste d'autorisation locale
    # poussée sur chaque borne (SendLocalList). None = champ non fourni, ne
    # touche pas aux associations existantes ; [] = retire toutes les bornes.
    charger_ids: Optional[list[str]] = None


@router.get("/vehicles")
def list_vehicles(db: Session = Depends(get_db), user=Depends(get_current_user)):
    """Renvoie aussi les véhicules désactivés (deleted_at rempli), avec le
    champ `active` pour que l'UI les affiche grisés plutôt que de les cacher
    complètement. Seule une suppression DÉFINITIVE (voir plus bas) les fait
    disparaître. Inclut aussi les statistiques agrégées de chaque véhicule
    (même calcul que /vehicles/{id}/stats), pour les colonnes du tableau sans
    devoir faire un appel par véhicule côté UI."""
    vehicles = db.query(Vehicle).order_by(Vehicle.deleted_at.is_not(None), Vehicle.name).all()
    allowed_ids = _user_vehicle_ids(db, user)
    if allowed_ids is not None:
        vehicles = [v for v in vehicles if v.id in allowed_ids]
    result = []
    for v in vehicles:
        agg, _ = _vehicle_aggregate_stats(db, v.id, v.battery_capacity_kwh)
        result.append({
            "id": v.id, "name": v.name, "id_tag": v.id_tag,
            "battery_capacity_kwh": v.battery_capacity_kwh,
            "active": v.deleted_at is None,
            "charger_ids": _vehicle_charger_ids(db, v.id),
            "stats": agg,
        })
    return result


def _vehicle_aggregate_stats(db: Session, vehicle_id: int, battery_capacity_kwh: Optional[float]) -> tuple[dict, list]:
    """Calcule les indicateurs agrégés d'un véhicule (nombre de charges,
    énergie/coût cumulés, distance, conso moyenne, coût moyen au km, distance
    rapportée à la capacité batterie) à partir de son historique complet.
    Retourne (stats, sessions_serialisées) : les sessions sont déjà
    calculées au passage (km depuis charge précédente inclus), autant les
    renvoyer à l'appelant plutôt que de tout refaire (voir vehicle_stats)."""
    sessions = db.query(Transaction).filter(
        Transaction.vehicle_id == vehicle_id
    ).order_by(Transaction.start_time.desc()).all()
    serialized = _serialize_sessions_with_km(sessions, db)
    completed = [s for s in serialized if s["status"] == "completed"]
    total_energy_wh = sum(s["energy_wh"] or 0 for s in completed)
    total_cost = sum(s["cost"] or 0 for s in completed if s["cost"] is not None)
    total_km = sum(s["km_since_last"] or 0 for s in serialized if s["km_since_last"])
    odos = [s["odometer_km"] for s in serialized if s["odometer_km"] is not None]
    avg_consumption = round(total_energy_wh / 1000.0 / total_km * 100, 2) if total_km else None
    avg_cost_per_km = round(total_cost / total_km, 3) if total_km else None
    km_per_kwh_capacity = round(total_km / battery_capacity_kwh, 1) if (total_km and battery_capacity_kwh) else None
    stats = {
        "charge_count": len(completed),
        "external_count": sum(1 for s in completed if s["is_external"]),
        "total_energy_kwh": round(total_energy_wh / 1000.0, 2),
        "total_cost": round(total_cost, 2),
        "total_km": round(total_km, 1) if total_km else 0,
        "avg_kwh_per_100km": avg_consumption,
        "avg_cost_per_km": avg_cost_per_km,
        "km_per_kwh_capacity": km_per_kwh_capacity,
        "last_odometer_km": max(odos) if odos else None,
    }
    return stats, serialized


@router.get("/vehicles/{vehicle_id}/stats")
def vehicle_stats(vehicle_id: int, db: Session = Depends(get_db), user=Depends(get_current_user)):
    """Fiche synthétique d'un véhicule : nombre de charges, énergie et coût
    cumulés, km parcourus, conso moyenne, et historique complet de ses charges
    (locales comme externes)."""
    vehicle = db.query(Vehicle).filter(Vehicle.id == vehicle_id).first()
    if not vehicle:
        raise HTTPException(status_code=404, detail="Véhicule inconnu")
    stats, serialized = _vehicle_aggregate_stats(db, vehicle_id, vehicle.battery_capacity_kwh)

    return {
        "id": vehicle.id, "name": vehicle.name, "id_tag": vehicle.id_tag,
        "battery_capacity_kwh": vehicle.battery_capacity_kwh,
        "active": vehicle.deleted_at is None,
        "charger_ids": _vehicle_charger_ids(db, vehicle.id),
        "stats": stats,
        "monthly": _monthly_from_serialized(serialized, _get_display_tz(db)),
        "sessions": serialized,
    }


def _vehicle_charger_ids(db: Session, vehicle_id: int) -> list:
    return [row[0] for row in db.query(VehicleCharger.charger_id).filter(
        VehicleCharger.vehicle_id == vehicle_id
    ).all()]


async def _sync_vehicle_chargers(db: Session, vehicle: Vehicle, charger_ids):
    """Remplace les bornes associées à ce véhicule par `charger_ids`, puis
    resynchronise la liste d'autorisation locale (SendLocalList) de chaque
    borne affectée, qu'elle vienne de gagner ou de perdre ce véhicule. Ne
    touche à rien si `charger_ids` est None (champ non fourni dans la
    requête). Lève une 404 si une borne citée n'existe pas, avant toute
    modification (pas d'état partiel en cas d'erreur)."""
    if charger_ids is None:
        return
    after = set(charger_ids)
    for cid in after:
        if not db.query(Charger).filter(Charger.id == cid).first():
            raise HTTPException(status_code=404, detail=f"Borne inconnue : {cid}")
    before = set(_vehicle_charger_ids(db, vehicle.id))
    if before == after:
        return
    db.query(VehicleCharger).filter(VehicleCharger.vehicle_id == vehicle.id).delete(synchronize_session=False)
    for cid in after:
        db.add(VehicleCharger(vehicle_id=vehicle.id, charger_id=cid))
    db.commit()
    for cid in before | after:
        await sync_local_auth_list(cid)


def _require_vehicle_permission(user: dict, db: Session):
    """Vérifie que l'user a le droit de gérer les véhicules."""
    if is_admin(user):
        return
    uid = get_user_id(user)
    u = db.query(User).filter(User.id == uid).first() if uid else None
    perms = u.permissions if u else None
    if not (perms and perms.can_manage_vehicles):
        raise HTTPException(status_code=403, detail="Droits insuffisants pour gérer les véhicules")


def _check_vehicle_name_unique(db: Session, name: str, exclude_id: Optional[int] = None):
    """Un libellé dupliqué (même entre un véhicule actif et un désactivé) est
    une source de confusion directe : on risque d'associer une charge au
    mauvais véhicule sans s'en rendre compte. Vérifié sans distinction de
    casse ni espaces superflus, sur TOUS les véhicules (actifs et
    désactivés) puisqu'une suppression logique reste réversible."""
    clean = name.strip()
    if not clean:
        raise HTTPException(status_code=400, detail="Le nom du véhicule ne peut pas être vide")
    q = db.query(Vehicle).filter(func.lower(Vehicle.name) == clean.lower())
    if exclude_id is not None:
        q = q.filter(Vehicle.id != exclude_id)
    existing = q.first()
    if existing:
        etat = "désactivé" if existing.deleted_at is not None else "actif"
        raise HTTPException(
            status_code=400,
            detail=f"Un véhicule nommé « {existing.name} » existe déjà ({etat}). "
                   f"Réactivez-le ou choisissez un autre nom.",
        )


@router.post("/vehicles")
async def create_vehicle(body: VehicleCreate, db: Session = Depends(get_db), user=Depends(get_current_user)):
    _require_vehicle_permission(user, db)
    _check_vehicle_name_unique(db, body.name)
    if body.id_tag:
        existing = db.query(Vehicle).filter(
            Vehicle.id_tag == body.id_tag, Vehicle.deleted_at.is_(None)
        ).first()
        if existing:
            raise HTTPException(status_code=400, detail="Ce idTag est déjà associé à un autre véhicule")
    vehicle = Vehicle(name=body.name.strip(), id_tag=body.id_tag or None, battery_capacity_kwh=body.battery_capacity_kwh)
    db.add(vehicle)
    db.flush()
    # Le créateur (admin ou user) est automatiquement associé à la voiture.
    uid = get_user_id(user)
    if uid:
        db.add(UserVehicle(user_id=uid, vehicle_id=vehicle.id))
    db.commit()
    db.refresh(vehicle)
    await _sync_vehicle_chargers(db, vehicle, body.charger_ids)
    # Véhicule = appareil MQTT à part entière (voir mqtt_bridge.publish_vehicle_discovery).
    await mqtt_bridge.publish_vehicle_discovery(vehicle.id, vehicle.name)
    if vehicle.battery_capacity_kwh is not None:
        await mqtt_bridge.publish_vehicle_state(vehicle.id, battery_capacity_kwh=vehicle.battery_capacity_kwh)
    # Valeurs par défaut immédiates (pas d'attente d'une reconnexion MQTT) :
    # un véhicule tout juste créé n'a évidemment pas de session active. Sans
    # ça, HA affiche « Inconnu » sur ces capteurs jusqu'à la première charge.
    await mqtt_bridge.publish_vehicle_session_idle(vehicle.id)
    await mqtt_bridge.refresh_vehicle_selects()
    return {"id": vehicle.id}


@router.put("/vehicles/{vehicle_id}")
async def update_vehicle(
    vehicle_id: int, body: VehicleCreate,
    db: Session = Depends(get_db), user=Depends(get_current_user),
):
    _require_vehicle_permission(user, db)
    vehicle = db.query(Vehicle).filter(Vehicle.id == vehicle_id).first()
    if not vehicle:
        raise HTTPException(status_code=404, detail="Véhicule inconnu")
    # Un user ne peut modifier que ses propres véhicules
    allowed_ids = _user_vehicle_ids(db, user)
    if allowed_ids is not None and vehicle_id not in allowed_ids:
        raise HTTPException(status_code=403, detail="Véhicule non associé à votre compte")
    _check_vehicle_name_unique(db, body.name, exclude_id=vehicle_id)
    if body.id_tag:
        existing = db.query(Vehicle).filter(
            Vehicle.id_tag == body.id_tag, Vehicle.id != vehicle_id, Vehicle.deleted_at.is_(None)
        ).first()
        if existing:
            raise HTTPException(status_code=400, detail="Ce idTag est déjà associé à un autre véhicule")
    vehicle.name = body.name.strip()
    vehicle.id_tag = body.id_tag or None
    vehicle.battery_capacity_kwh = body.battery_capacity_kwh
    db.commit()
    await _sync_vehicle_chargers(db, vehicle, body.charger_ids)
    # Republie la découverte : le nom affiché de l'appareil MQTT doit suivre
    # un éventuel renommage, et battery_capacity_kwh peut avoir changé.
    await mqtt_bridge.publish_vehicle_discovery(vehicle.id, vehicle.name)
    await mqtt_bridge.publish_vehicle_state(vehicle.id, battery_capacity_kwh=vehicle.battery_capacity_kwh)
    await mqtt_bridge.refresh_vehicle_selects()
    return {"status": "ok"}


@router.delete("/vehicles/{vehicle_id}")
async def delete_vehicle(vehicle_id: int, db: Session = Depends(get_db), user=Depends(get_current_user)):
    """Désactive un véhicule (suppression LOGIQUE, réversible). Reste visible
    (grisé) dans la liste et dans l'historique, mais ne peut plus recevoir de
    nouvelle charge tant qu'il n'est pas réactivé."""
    _require_vehicle_permission(user, db)
    vehicle = db.query(Vehicle).filter(Vehicle.id == vehicle_id).first()
    if not vehicle:
        raise HTTPException(status_code=404, detail="Véhicule inconnu")
    allowed_ids = _user_vehicle_ids(db, user)
    if allowed_ids is not None and vehicle_id not in allowed_ids:
        raise HTTPException(status_code=403, detail="Véhicule non associé à votre compte")
    affected_chargers = _vehicle_charger_ids(db, vehicle_id)
    vehicle.deleted_at = datetime.utcnow()
    vehicle.id_tag = None
    db.commit()
    # Un véhicule désactivé sort de _authorized_id_tags_for_charger : les
    # bornes qui l'avaient dans leur liste locale doivent être resynchronisées
    # pour retirer son idTag.
    for cid in affected_chargers:
        await sync_local_auth_list(cid)
    await mqtt_bridge.refresh_vehicle_selects()
    return {"status": "ok"}


@router.post("/vehicles/{vehicle_id}/reactivate")
async def reactivate_vehicle(vehicle_id: int, db: Session = Depends(get_db), user=Depends(get_current_user)):
    """Annule une désactivation. Le idTag (retiré lors de la désactivation)
    n'est pas restauré automatiquement, à resaisir si besoin."""
    _require_vehicle_permission(user, db)
    vehicle = db.query(Vehicle).filter(Vehicle.id == vehicle_id).first()
    if not vehicle:
        raise HTTPException(status_code=404, detail="Véhicule inconnu")
    allowed_ids = _user_vehicle_ids(db, user)
    if allowed_ids is not None and vehicle_id not in allowed_ids:
        raise HTTPException(status_code=403, detail="Véhicule non associé à votre compte")
    vehicle.deleted_at = None
    db.commit()
    # Symétrique de la désactivation : redonner l'idTag (une fois resaisi) à la
    # liste locale des bornes associées. Sans idTag pour l'instant, ce sera un
    # no-op côté _authorized_id_tags_for_charger jusqu'à sa resaisie.
    for cid in _vehicle_charger_ids(db, vehicle_id):
        await sync_local_auth_list(cid)
    await mqtt_bridge.refresh_vehicle_selects()
    return {"status": "ok"}


@router.delete("/vehicles/{vehicle_id}/permanent")
async def hard_delete_vehicle(vehicle_id: int, db: Session = Depends(get_db), user=Depends(get_current_user)):
    """Suppression DÉFINITIVE et IRRÉVERSIBLE d'un véhicule. Ses sessions
    faites sur une borne locale encore présente dans l'app (charger_id non
    NULL, active ou désactivée peu importe) sont CONSERVÉES : seul le lien
    vers ce véhicule est détaché (vehicle_id mis à NULL), avec son nom au
    moment de la suppression gardé en snapshot
    (vehicle_display_name_snapshot) pour rester lisible dans l'historique de
    cette borne — sinon celle-ci perdrait un pan de son propre historique.
    Les autres sessions (charges externes, ou faites sur une borne déjà
    supprimée définitivement) n'ont plus de raison d'être conservées et sont
    réellement effacées, avec leurs MeterValues. L'UI doit avertir
    explicitement l'utilisateur avant d'appeler cette route."""
    _require_vehicle_permission(user, db)
    vehicle = db.query(Vehicle).filter(Vehicle.id == vehicle_id).first()
    if not vehicle:
        raise HTTPException(status_code=404, detail="Véhicule inconnu")
    allowed_ids = _user_vehicle_ids(db, user)
    if allowed_ids is not None and vehicle_id not in allowed_ids:
        raise HTTPException(status_code=403, detail="Véhicule non associé à votre compte")

    label = vehicle.name
    affected_chargers = _vehicle_charger_ids(db, vehicle_id)
    kept_sessions = db.query(Transaction).filter(
        Transaction.vehicle_id == vehicle_id, Transaction.charger_id.isnot(None)
    ).update(
        {Transaction.vehicle_id: None, Transaction.vehicle_display_name_snapshot: label},
        synchronize_session=False,
    )
    txn_ids = [t.id for t in db.query(Transaction.id).filter(
        Transaction.vehicle_id == vehicle_id, Transaction.charger_id.is_(None)
    ).all()]
    if txn_ids:
        db.query(MeterValue).filter(MeterValue.transaction_id.in_(txn_ids)).delete(synchronize_session=False)
        db.query(Transaction).filter(Transaction.id.in_(txn_ids)).delete(synchronize_session=False)
    db.query(UserVehicle).filter(UserVehicle.vehicle_id == vehicle_id).delete(synchronize_session=False)
    db.query(VehicleCharger).filter(VehicleCharger.vehicle_id == vehicle_id).delete(synchronize_session=False)
    db.delete(vehicle)
    db.commit()
    # Suppression définitive uniquement (contrairement à la désactivation,
    # réversible, qui laisse les entités MQTT en place) : l'appareil disparaît
    # aussi côté HA.
    await mqtt_bridge.unpublish_vehicle_discovery(vehicle_id)
    for cid in affected_chargers:
        await sync_local_auth_list(cid)
    await mqtt_bridge.refresh_vehicle_selects()
    return {"status": "ok", "deleted_sessions": len(txn_ids), "kept_sessions": kept_sessions}


# --- Tarifs ---

class TariffPlanCreate(BaseModel):
    name: str
    is_default: bool = False
    fixed_price: Optional[float] = None
    subscribed_power_kva: Optional[float] = None


class TariffPeriodCreate(BaseModel):
    name: str
    price: float
    days_of_week: str = "0,1,2,3,4,5,6"
    start_time: str
    end_time: str


def _serialize_plan(p: TariffPlan) -> dict:
    return {
        "id": p.id, "name": p.name, "is_default": p.is_default, "fixed_price": p.fixed_price,
        "subscribed_power_kva": p.subscribed_power_kva,
        "periods": [
            {
                "id": period.id, "name": period.name, "price": period.price,
                "days_of_week": period.days_of_week,
                "start_time": period.start_time, "end_time": period.end_time,
            }
            for period in p.periods
        ],
    }


@router.get("/tariffs")
def list_tariffs(db: Session = Depends(get_db), user=Depends(get_current_user)):
    plans = db.query(TariffPlan).order_by(TariffPlan.name).all()
    return [_serialize_plan(p) for p in plans]


@router.post("/tariffs")
def create_tariff(body: TariffPlanCreate, db: Session = Depends(get_db), user=Depends(require_admin)):
    if body.is_default:
        db.query(TariffPlan).update({TariffPlan.is_default: False})
    plan = TariffPlan(
        name=body.name, is_default=body.is_default, fixed_price=body.fixed_price,
        subscribed_power_kva=body.subscribed_power_kva,
    )
    db.add(plan)
    db.commit()
    db.refresh(plan)
    return {"id": plan.id}


@router.put("/tariffs/{plan_id}")
def update_tariff(
    plan_id: int, body: TariffPlanCreate,
    db: Session = Depends(get_db), user=Depends(require_admin),
):
    plan = db.query(TariffPlan).filter(TariffPlan.id == plan_id).first()
    if not plan:
        raise HTTPException(status_code=404, detail="Tarif inconnu")
    if body.is_default:
        db.query(TariffPlan).update({TariffPlan.is_default: False})
    plan.name = body.name
    plan.is_default = body.is_default
    plan.fixed_price = body.fixed_price
    plan.subscribed_power_kva = body.subscribed_power_kva
    db.commit()
    return {"status": "ok"}


@router.post("/tariffs/{plan_id}/set-default")
def set_default_tariff(plan_id: int, db: Session = Depends(get_db), user=Depends(require_admin)):
    """Marque cet abonnement comme celui utilisé par défaut (pour les bornes
    sans tarif explicitement assigné), sans avoir à renvoyer tous ses champs."""
    plan = db.query(TariffPlan).filter(TariffPlan.id == plan_id).first()
    if not plan:
        raise HTTPException(status_code=404, detail="Tarif inconnu")
    db.query(TariffPlan).update({TariffPlan.is_default: False})
    plan.is_default = True
    db.commit()
    return {"status": "ok"}


@router.delete("/tariffs/{plan_id}")
def delete_tariff(plan_id: int, db: Session = Depends(get_db), user=Depends(require_admin)):
    plan = db.query(TariffPlan).filter(TariffPlan.id == plan_id).first()
    if not plan:
        raise HTTPException(status_code=404, detail="Tarif inconnu")
    db.delete(plan)
    db.commit()
    return {"status": "ok"}


@router.post("/tariffs/{plan_id}/periods")
def add_period(
    plan_id: int, body: TariffPeriodCreate,
    db: Session = Depends(get_db), user=Depends(require_admin),
):
    plan = db.query(TariffPlan).filter(TariffPlan.id == plan_id).first()
    if not plan:
        raise HTTPException(status_code=404, detail="Tarif inconnu")
    period = TariffPeriod(
        tariff_plan_id=plan_id, name=body.name, price=body.price,
        days_of_week=body.days_of_week, start_time=body.start_time, end_time=body.end_time,
    )
    db.add(period)
    db.commit()
    db.refresh(period)
    return {"id": period.id}


@router.put("/tariffs/{plan_id}/periods/{period_id}")
def update_period(
    plan_id: int, period_id: int, body: TariffPeriodCreate,
    db: Session = Depends(get_db), user=Depends(require_admin),
):
    period = db.query(TariffPeriod).filter(
        TariffPeriod.id == period_id, TariffPeriod.tariff_plan_id == plan_id
    ).first()
    if not period:
        raise HTTPException(status_code=404, detail="Période inconnue")
    period.name = body.name
    period.price = body.price
    period.days_of_week = body.days_of_week
    period.start_time = body.start_time
    period.end_time = body.end_time
    db.commit()
    return {"status": "ok"}


@router.delete("/tariffs/{plan_id}/periods/{period_id}")
def delete_period(
    plan_id: int, period_id: int,
    db: Session = Depends(get_db), user=Depends(require_admin),
):
    # Les sessions déjà terminées ont leur coût figé indépendamment des
    # périodes (voir freeze_transaction_cost) : supprimer une période ne
    # modifie jamais rétroactivement un coût déjà calculé.
    period = db.query(TariffPeriod).filter(
        TariffPeriod.id == period_id, TariffPeriod.tariff_plan_id == plan_id
    ).first()
    if not period:
        raise HTTPException(status_code=404, detail="Période inconnue")
    db.delete(period)
    db.commit()
    return {"status": "ok"}


class ChargerTariffUpdate(BaseModel):
    tariff_plan_id: Optional[int] = None


@router.put("/chargers/{charger_id}/tariff")
def set_charger_tariff(
    charger_id: str, body: ChargerTariffUpdate,
    db: Session = Depends(get_db), user=Depends(require_admin),
):
    charger = db.query(Charger).filter(Charger.id == charger_id).first()
    if not charger:
        raise HTTPException(status_code=404, detail="Borne inconnue")
    _require_active_charger(charger)
    charger.tariff_plan_id = body.tariff_plan_id
    db.commit()
    return {"status": "ok"}


# --- Fiche borne (statistiques) ---

@router.get("/chargers/{charger_id}/stats")
def charger_stats(charger_id: str, db: Session = Depends(get_db), user=Depends(get_current_user)):
    """Fiche synthétique d'une borne : nombre de charges délivrées, énergie et
    coût cumulés, puissance max observée, et son historique de charges."""
    charger = db.query(Charger).filter(Charger.id == charger_id).first()
    if not charger:
        raise HTTPException(status_code=404, detail="Borne inconnue")
    sessions = db.query(Transaction).filter(
        Transaction.charger_id == charger_id
    ).order_by(Transaction.start_time.desc()).all()
    serialized = _serialize_sessions_with_km(sessions, db)
    completed = [s for s in serialized if s["status"] == "completed"]
    total_energy_wh = sum(s["energy_wh"] or 0 for s in completed)
    total_cost = sum(s["cost"] or 0 for s in completed if s["cost"] is not None)
    powers = [s["power_max_w"] for s in serialized if s["power_max_w"]]
    return {
        "id": charger.id, "vendor": charger.vendor, "model": charger.model,
        "stats": {
            "charge_count": len(completed),
            "total_energy_kwh": round(total_energy_wh / 1000.0, 2),
            "total_cost": round(total_cost, 2),
            "power_max_w": round(max(powers), 1) if powers else None,
        },
        "monthly": _monthly_from_serialized(serialized, _get_display_tz(db)),
        "sessions": serialized,
    }


# --- Taux d'occupation de l'alimentation électrique ---

# Au-delà de cet âge, le dernier relevé de puissance n'est plus considéré
# comme représentatif (borne muette, coupure réseau...).
OCCUPANCY_MAX_SAMPLE_AGE_S = 15 * 60

@router.get("/occupancy")
def power_occupancy(db: Session = Depends(get_db), user=Depends(get_current_user)):
    """Taux d'occupation de l'abonnement électrique à l'instant T : puissance
    délivrée cumulée (somme des Power.Active.Import les plus récents de chaque
    charge en cours) rapportée à la puissance souscrite de l'abonnement.

    La puissance souscrite est en kVA ; on l'assimile à des kW (facteur de
    puissance ≈ 1 sur une recharge VE), c'est une approximation raisonnable
    pour un indicateur de charge.
    """
    # Charges actuellement actives.
    active = db.query(Transaction).filter(Transaction.status == "active").all()

    per_plan: dict[int, dict] = {}

    def _bucket(plan):
        pid = plan.id if plan else 0
        if pid not in per_plan:
            per_plan[pid] = {
                "plan_id": plan.id if plan else None,
                "plan_name": plan.name if plan else "(sans abonnement)",
                "subscribed_power_kva": plan.subscribed_power_kva if plan else None,
                "delivered_power_w": 0.0,
                "active_sessions": 0,
            }
        return per_plan[pid]

    for s in active:
        charger = db.query(Charger).filter(Charger.id == s.charger_id).first() if s.charger_id else None
        plan = resolve_plan_for_charger(db, charger) if charger else None
        # Dernier relevé de puissance de cette session.
        last_power = db.query(MeterValue).filter(
            MeterValue.transaction_id == s.id,
            MeterValue.measurand == "Power.Active.Import",
        ).order_by(MeterValue.timestamp.desc()).first()
        power_w = last_power.value if last_power else 0.0
        # Le dernier relevé ne vaut que tant que la charge est réellement en
        # cours : en SuspendedEV/SuspendedEVSE/Finishing la borne n'envoie plus
        # de MeterValues, donc le dernier relevé (ex. 5,9 kW) resterait compté
        # indéfiniment alors que plus rien n'est délivré (observé le 04/10 :
        # 98,2 % affiché pendant 9 h sur une charge suspendue). On exige donc
        # un connecteur sur "Charging" et un relevé récent.
        if power_w:
            conn_row = db.query(ConnectorStatus).filter(
                ConnectorStatus.charger_id == s.charger_id,
                ConnectorStatus.connector_id == s.connector_id,
            ).first() if s.charger_id else None
            if conn_row is not None and conn_row.status != "Charging":
                power_w = 0.0
            elif last_power.timestamp and (datetime.utcnow() - last_power.timestamp).total_seconds() > OCCUPANCY_MAX_SAMPLE_AGE_S:
                power_w = 0.0
        b = _bucket(plan)
        b["delivered_power_w"] += power_w
        b["active_sessions"] += 1

    result = []
    for b in per_plan.values():
        sub_w = (b["subscribed_power_kva"] or 0) * 1000.0
        ratio = round(b["delivered_power_w"] / sub_w * 100, 1) if sub_w > 0 else None
        result.append({
            **b,
            "delivered_power_w": round(b["delivered_power_w"], 1),
            "occupancy_percent": ratio,
        })
    return result


# --- Conditions de charge (programmation) ---

class ChargeConditionCreate(BaseModel):
    connector_id: Optional[int] = None
    type: ChargeConditionType
    time_value: Optional[str] = None
    enabled: bool = True


def _serialize_condition(c: ChargeCondition) -> dict:
    return {
        "id": c.id, "charger_id": c.charger_id, "connector_id": c.connector_id,
        "type": c.type.value, "time_value": c.time_value, "enabled": bool(c.enabled),
    }


@router.get("/chargers/{charger_id}/conditions")
def list_conditions(charger_id: str, db: Session = Depends(get_db), user=Depends(get_current_user)):
    conds = db.query(ChargeCondition).filter(
        ChargeCondition.charger_id == charger_id
    ).order_by(ChargeCondition.id).all()
    return [_serialize_condition(c) for c in conds]


@router.post("/chargers/{charger_id}/conditions")
def create_condition(
    charger_id: str, body: ChargeConditionCreate,
    db: Session = Depends(get_db), user=Depends(require_admin),
):
    """Ajoute une condition de charge à une borne. Plusieurs conditions se
    combinent en ET (toutes doivent autoriser). Voir scheduler.py pour leur
    évaluation. Ces conditions n'ont de sens qu'en mode local."""
    charger = db.query(Charger).filter(
        Charger.id == charger_id, Charger.deleted_at.is_(None)
    ).first()
    if not charger:
        raise HTTPException(status_code=404, detail="Borne inconnue")
    # La programmation repose sur SmartCharging (limitation à 0 W pour tenir la
    # charge en pause sans clore la transaction). Si la borne a explicitement
    # déclaré ne pas le supporter, on refuse : un repli par RemoteStop/Start
    # serait trop brutal et peu fiable pour un simple report d'horaire.
    if SMART_CHARGING_SUPPORT.get(charger_id) is False:
        raise HTTPException(
            status_code=409,
            detail="Cette borne ne supporte pas SmartCharging : la programmation de charge n'est pas disponible.",
        )
    if body.type in (ChargeConditionType.start_after, ChargeConditionType.ready_by) and not body.time_value:
        raise HTTPException(status_code=400, detail="Une heure est requise pour ce type de condition")
    cond = ChargeCondition(
        charger_id=charger_id, connector_id=body.connector_id,
        type=body.type, time_value=body.time_value, enabled=body.enabled,
    )
    db.add(cond)
    db.commit()
    db.refresh(cond)
    return {"id": cond.id}


@router.put("/chargers/{charger_id}/conditions/{condition_id}")
def update_condition(
    charger_id: str, condition_id: int, body: ChargeConditionCreate,
    db: Session = Depends(get_db), user=Depends(require_admin),
):
    cond = db.query(ChargeCondition).filter(
        ChargeCondition.id == condition_id, ChargeCondition.charger_id == charger_id
    ).first()
    if not cond:
        raise HTTPException(status_code=404, detail="Condition inconnue")
    cond.connector_id = body.connector_id
    cond.type = body.type
    cond.time_value = body.time_value
    cond.enabled = body.enabled
    db.commit()
    return {"status": "ok"}


@router.delete("/chargers/{charger_id}/conditions/{condition_id}")
def delete_condition(
    charger_id: str, condition_id: int,
    db: Session = Depends(get_db), user=Depends(require_admin),
):
    cond = db.query(ChargeCondition).filter(
        ChargeCondition.id == condition_id, ChargeCondition.charger_id == charger_id
    ).first()
    if not cond:
        raise HTTPException(status_code=404, detail="Condition inconnue")
    db.delete(cond)
    db.commit()
    return {"status": "ok"}


# ============================ EXPORT / IMPORT ============================
# Sauvegarde et restauration complètes des données et de la configuration.
# Sérialisation générique par introspection des colonnes SQLAlchemy : pas de
# liste de champs à maintenir, l'export suit automatiquement le schéma.

import datetime as _dt
import enum as _enum

# Ordre d'insertion respectant les clés étrangères (parents avant enfants).
_EXPORT_ORDER = [
    TariffPlan, TariffPeriod, Vehicle, Charger, ChargeCondition,
    Transaction, MeterValue, ConfigurationKey, ConnectorStatus,
]


def _serialize_row(obj) -> dict:
    out = {}
    for col in obj.__table__.columns:
        v = getattr(obj, col.name)
        if isinstance(v, _dt.datetime):
            v = {"__dt__": v.isoformat()}
        elif isinstance(v, _enum.Enum):
            v = v.value  # Enum (y compris héritant de str) -> valeur brute
        out[col.name] = v
    return out


def _deserialize_value(col, raw):
    if isinstance(raw, dict) and "__dt__" in raw:
        return _parse_iso(raw["__dt__"])
    return raw


@router.get("/export")
def export_data(db: Session = Depends(get_db), user=Depends(require_admin)):
    """Exporte l'intégralité des données et de la configuration au format JSON
    (un tableau de lignes par table). Réimportable via POST /import. Le mot de
    passe admin (table users) n'est volontairement pas inclus."""
    from . import main as _main  # pour APP_VERSION, sans import circulaire au chargement
    payload = {"tables": {}}
    for model in _EXPORT_ORDER:
        rows = db.query(model).all()
        payload["tables"][model.__tablename__] = [_serialize_row(r) for r in rows]
    payload["meta"] = {
        "version": getattr(_main, "APP_VERSION", None),
        "exported_at": _dt.datetime.utcnow().isoformat(),
    }
    return payload


class ImportBody(BaseModel):
    mode: str = "merge"  # "replace" (écrase tout) ou "merge" (complète / met à jour)
    tables: dict


@router.post("/import")
def import_data(body: ImportBody, db: Session = Depends(get_db), user=Depends(require_admin)):
    """Réimporte des données exportées. Deux modes :

    - replace : vide d'abord toutes les tables concernées, puis réinsère à
      l'identique (mêmes identifiants). Restauration fidèle d'une sauvegarde.
    - merge   : insère ou met à jour ligne par ligne (par clé primaire) sans
      rien supprimer de ce qui n'est pas dans le fichier.

    La table des utilisateurs n'est jamais touchée (le mot de passe reste
    celui en place). Opération transactionnelle : tout ou rien.
    """
    mode = (body.mode or "merge").lower()
    if mode not in ("replace", "merge"):
        raise HTTPException(status_code=400, detail="Mode invalide (replace|merge)")
    tables = body.tables or {}

    try:
        if mode == "replace":
            # Suppression enfants -> parents (ordre inverse de l'insertion).
            for model in reversed(_EXPORT_ORDER):
                if model.__tablename__ in tables:
                    db.query(model).delete()
            db.flush()

        for model in _EXPORT_ORDER:
            rows = tables.get(model.__tablename__)
            if not rows:
                continue
            cols = {c.name: c for c in model.__table__.columns}
            pk_names = [c.name for c in model.__table__.primary_key.columns]
            for raw in rows:
                data = {k: _deserialize_value(cols[k], v) for k, v in raw.items() if k in cols}
                obj = None
                if mode == "merge" and len(pk_names) == 1:
                    pk = data.get(pk_names[0])
                    if pk is not None:
                        obj = db.get(model, pk)
                if obj is None:
                    db.add(model(**data))
                else:
                    for k, v in data.items():
                        if k not in pk_names:
                            setattr(obj, k, v)
            db.flush()
        db.commit()
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=f"Import échoué : {exc}")

    return {"status": "ok", "mode": mode}


# ============================ DIAGNOSTIC : BASE DE DONNÉES ============================
# Navigateur générique en lecture seule, réservé admin. Réutilise _EXPORT_ORDER
# et _serialize_row (voir export ci-dessus) pour rester automatiquement à jour
# avec le schéma. Volontairement limité aux tables déjà exportées : ne couvre
# pas users/user_permissions/user_vehicles/user_chargers (mot de passe et
# associations gérés depuis Réglages -> Utilisateurs, pas ici).

_TABLE_BY_NAME = {m.__tablename__: m for m in _EXPORT_ORDER}


def _order_column(model):
    """Colonne utilisée pour trier « le plus récent en premier ». created_at
    quand la table en a une, sinon la clé primaire (fonctionne aussi pour
    Charger, dont la clé primaire est un chargePointId textuel non trié)."""
    if hasattr(model, "created_at"):
        return model.created_at.desc()
    pk = list(model.__table__.primary_key.columns)[0]
    return getattr(model, pk.name).desc()


@router.get("/db/tables")
def list_db_tables(db: Session = Depends(get_db), user=Depends(require_admin)):
    """Liste des tables consultables avec leur nombre de lignes."""
    return [
        {"name": model.__tablename__, "row_count": db.query(model).count()}
        for model in _EXPORT_ORDER
    ]


@router.get("/db/tables/{table_name}/rows")
def list_db_table_rows(
    table_name: str, page: int = 1, limit: int = 50,
    db: Session = Depends(get_db), user=Depends(require_admin),
):
    """Lignes paginées d'une table, les plus récentes en premier. Lecture
    seule : cette route ne modifie jamais rien."""
    model = _TABLE_BY_NAME.get(table_name)
    if model is None:
        raise HTTPException(status_code=404, detail="Table inconnue")
    page = max(1, page)
    limit = max(1, min(limit, 200))
    total = db.query(model).count()
    rows = (
        db.query(model)
        .order_by(_order_column(model))
        .offset((page - 1) * limit)
        .limit(limit)
        .all()
    )
    columns = [c.name for c in model.__table__.columns]
    return {
        "table": table_name, "page": page, "limit": limit, "total": total,
        "columns": columns,
        "rows": [_serialize_row(r) for r in rows],
    }


@router.get("/db/tables/{table_name}/export")
def export_db_table(table_name: str, db: Session = Depends(get_db), user=Depends(require_admin)):
    """Export CSV complet d'une table (pas de pagination : toutes les lignes)."""
    model = _TABLE_BY_NAME.get(table_name)
    if model is None:
        raise HTTPException(status_code=404, detail="Table inconnue")
    rows = db.query(model).order_by(_order_column(model)).all()
    data = [_serialize_row(r) for r in rows]
    tz = _get_display_tz(db)
    return _to_csv_response(data, _export_filename(table_name, tz), tz=tz)


# ============================ JOURNAL OCPP (live) ============================
# Flux de diagnostic en mémoire : voir en direct les messages OCPP échangés
# avec les bornes (local et relais, les deux sens). Non persisté. Réservé
# admin (voir aussi le réglage « Mode débug » qui masque/affiche l'onglet
# côté UI, indépendamment de cette autorisation).

from . import ocpp_logs


@router.get("/logs")
def get_logs(
    charger_id: Optional[str] = None, action: Optional[str] = None,
    direction: Optional[str] = None, since_id: int = 0, limit: int = 500,
    user=Depends(require_admin),
):
    return {
        "capture_high_volume": ocpp_logs.is_capturing_high_volume(),
        "entries": ocpp_logs.get_entries(
            charger_id=charger_id, action=action, direction=direction,
            since_id=since_id, limit=limit,
        ),
    }


@router.get("/logs/chargers")
def get_logs_chargers(user=Depends(require_admin)):
    """Bornes ayant produit au moins une entrée (pour alimenter le filtre)."""
    return ocpp_logs.known_chargers()


class LogSettings(BaseModel):
    capture_high_volume: bool


@router.put("/logs/settings")
def set_logs_settings(body: LogSettings, user=Depends(require_admin)):
    """Active/désactive la capture des messages à fort volume (MeterValues)."""
    ocpp_logs.set_capture_high_volume(body.capture_high_volume)
    return {"capture_high_volume": ocpp_logs.is_capturing_high_volume()}


@router.delete("/logs")
def clear_logs(user=Depends(require_admin)):
    ocpp_logs.clear()
    return {"status": "ok"}


@router.get("/logs/export")
def export_logs(
    charger_id: Optional[str] = None, action: Optional[str] = None,
    direction: Optional[str] = None, limit: int = 2000,
    db: Session = Depends(get_db), user=Depends(require_admin),
):
    """Export CSV du journal en mémoire, avec les mêmes filtres que /logs."""
    entries = ocpp_logs.get_entries(
        charger_id=charger_id, action=action, direction=direction,
        since_id=0, limit=limit,
    )
    tz = _get_display_tz(db)
    entries = [{**e, "ts": _format_dt_for_export(e["ts"], tz)} for e in entries]
    return _to_csv_response(entries, _export_filename("ocpp-logs", tz))


# ============================ JOURNAL SERVEUR (live) ============================
# Même principe que le journal OCPP ci-dessus, mais capture les logs Python
# applicatifs (mqtt-bridge, ocpp-server, exceptions non gérées...) plutôt que
# les seuls échanges protocolaires. Voir server_logs.py. Réservé admin, même
# règle de visibilité côté UI (mode débug) que le journal OCPP.

from . import server_logs


@router.get("/server-logs")
def get_server_logs(
    logger: Optional[str] = None, level: Optional[str] = None,
    since_id: int = 0, limit: int = 500,
    user=Depends(require_admin),
):
    return {
        "capture_access_logs": server_logs.is_capturing_access_logs(),
        "entries": server_logs.get_entries(
            logger=logger, level=level, since_id=since_id, limit=limit,
        ),
    }


@router.get("/server-logs/loggers")
def get_server_logs_loggers(user=Depends(require_admin)):
    """Loggers ayant produit au moins une entrée (pour alimenter le filtre)."""
    return server_logs.known_loggers()


class ServerLogSettings(BaseModel):
    capture_access_logs: bool


@router.put("/server-logs/settings")
def set_server_logs_settings(body: ServerLogSettings, user=Depends(require_admin)):
    """Active/désactive la capture des logs d'accès HTTP (très bruyants : une
    ligne par requête, y compris le polling de l'interface elle-même)."""
    server_logs.set_capture_access_logs(body.capture_access_logs)
    return {"capture_access_logs": server_logs.is_capturing_access_logs()}


@router.delete("/server-logs")
def clear_server_logs(user=Depends(require_admin)):
    server_logs.clear()
    return {"status": "ok"}


@router.get("/server-logs/export")
def export_server_logs(
    logger: Optional[str] = None, level: Optional[str] = None, limit: int = 2000,
    db: Session = Depends(get_db), user=Depends(require_admin),
):
    """Export CSV du journal serveur en mémoire, mêmes filtres que /server-logs."""
    entries = server_logs.get_entries(logger=logger, level=level, since_id=0, limit=limit)
    tz = _get_display_tz(db)
    entries = [{**e, "ts": _format_dt_for_export(e["ts"], tz)} for e in entries]
    return _to_csv_response(entries, _export_filename("logs-serveur", tz))


# ============================ DANGER ZONE ============================

@router.delete("/history/all")
def delete_all_history(db: Session = Depends(get_db), user=Depends(require_admin)):
    """Supprime DÉFINITIVEMENT toutes les transactions (y compris externes)
    ET leurs MeterValues associés. Action irréversible, réservée à l'admin.

    Les MeterValues doivent être supprimés en même temps que les transactions :
    sinon ils restent orphelins avec un transaction_id qui pointe dans le vide.
    Comme SQLite réutilise les id auto-increment quand la table transactions
    redevient vide, une future session pourrait hériter du même id et se
    retrouver avec les MeterValues (et donc l'énergie/le coût) d'une toute
    autre charge, potentiellement sur une autre borne et à une autre date.
    """
    mv_count = db.query(MeterValue).delete()
    count = db.query(Transaction).delete()
    db.commit()
    return {"status": "ok", "deleted": count, "meter_values_deleted": mv_count}


# ============================ GESTION DES UTILISATEURS ============================


def _serialize_user(u: User) -> dict:
    perms = u.permissions
    return {
        "id": u.id,
        "username": u.username,
        "role": u.role.value,
        "vehicle_ids": [lnk.vehicle_id for lnk in u.vehicle_links],
        "charger_ids": [lnk.charger_id for lnk in u.charger_links],
        "permissions": {
            "can_manage_chargers": perms.can_manage_chargers if perms else False,
            "can_manage_tariffs": perms.can_manage_tariffs if perms else False,
            "can_manage_vehicles": perms.can_manage_vehicles if perms else False,
            "can_view_logs": perms.can_view_logs if perms else False,
            "can_export_import": perms.can_export_import if perms else False,
        },
    }


class UserCreate(BaseModel):
    username: str
    password: str
    role: str = "user"
    vehicle_ids: list[int] = []
    charger_ids: list[str] = []
    permissions: dict = {}


class UserPermissionUpdate(BaseModel):
    can_manage_chargers: bool = False
    can_manage_tariffs: bool = False
    can_manage_vehicles: bool = False
    can_view_logs: bool = False
    can_export_import: bool = False


class UserAssocUpdate(BaseModel):
    vehicle_ids: list[int] = []
    charger_ids: list[str] = []


class AdminPasswordReset(BaseModel):
    new_password: str


@router.get("/users")
def list_users(db: Session = Depends(get_db), user=Depends(require_admin)):
    users = db.query(User).filter(User.deleted_at.is_(None)).order_by(User.username).all()
    return [_serialize_user(u) for u in users]


@router.post("/users")
def create_user(body: UserCreate, db: Session = Depends(get_db), user=Depends(require_admin)):
    if len(body.password) < 6:
        raise HTTPException(status_code=400, detail="Le mot de passe doit faire au moins 6 caractères")
    existing = db.query(User).filter(User.username == body.username, User.deleted_at.is_(None)).first()
    if existing:
        raise HTTPException(status_code=400, detail="Ce nom d'utilisateur est déjà pris")
    try:
        role = UserRole(body.role)
    except ValueError:
        raise HTTPException(status_code=400, detail="Rôle invalide (admin|user)")
    u = User(username=body.username, password_hash=hash_password(body.password), role=role)
    db.add(u)
    db.flush()
    # Permissions
    pdata = body.permissions or {}
    db.add(UserPermission(
        user_id=u.id,
        can_manage_chargers=bool(pdata.get("can_manage_chargers")),
        can_manage_tariffs=bool(pdata.get("can_manage_tariffs")),
        can_manage_vehicles=bool(pdata.get("can_manage_vehicles")),
        can_view_logs=bool(pdata.get("can_view_logs")),
        can_export_import=bool(pdata.get("can_export_import")),
    ))
    # Associations véhicules
    for vid in body.vehicle_ids:
        db.add(UserVehicle(user_id=u.id, vehicle_id=vid))
    # Associations bornes
    for cid in body.charger_ids:
        db.add(UserCharger(user_id=u.id, charger_id=cid))
    db.commit()
    db.refresh(u)
    return _serialize_user(u)


@router.put("/users/{user_id}/permissions")
def update_user_permissions(
    user_id: int, body: UserPermissionUpdate,
    db: Session = Depends(get_db), user=Depends(require_admin),
):
    u = db.query(User).filter(User.id == user_id, User.deleted_at.is_(None)).first()
    if not u:
        raise HTTPException(status_code=404, detail="Utilisateur introuvable")
    if u.username == "admin":
        raise HTTPException(status_code=400, detail="Le compte admin n'est pas modifiable, il voit tout par définition")
    perms = u.permissions
    if not perms:
        perms = UserPermission(user_id=u.id)
        db.add(perms)
    perms.can_manage_chargers = body.can_manage_chargers
    perms.can_manage_tariffs = body.can_manage_tariffs
    perms.can_manage_vehicles = body.can_manage_vehicles
    perms.can_view_logs = body.can_view_logs
    perms.can_export_import = body.can_export_import
    db.commit()
    return _serialize_user(u)


@router.put("/users/{user_id}/associations")
def update_user_associations(
    user_id: int, body: UserAssocUpdate,
    db: Session = Depends(get_db), user=Depends(require_admin),
):
    u = db.query(User).filter(User.id == user_id, User.deleted_at.is_(None)).first()
    if not u:
        raise HTTPException(status_code=404, detail="Utilisateur introuvable")
    if u.username == "admin":
        raise HTTPException(status_code=400, detail="Le compte admin n'est pas modifiable, il voit tout par définition")
    # Remplace les associations (supprime tout puis réinsère)
    db.query(UserVehicle).filter(UserVehicle.user_id == user_id).delete()
    db.query(UserCharger).filter(UserCharger.user_id == user_id).delete()
    for vid in body.vehicle_ids:
        db.add(UserVehicle(user_id=user_id, vehicle_id=vid))
    for cid in body.charger_ids:
        db.add(UserCharger(user_id=user_id, charger_id=cid))
    db.commit()
    db.refresh(u)
    return _serialize_user(u)


@router.post("/users/{user_id}/reset-password")
def admin_reset_password(
    user_id: int, body: AdminPasswordReset,
    db: Session = Depends(get_db), user=Depends(require_admin),
):
    """L'admin peut réinitialiser le mot de passe de n'importe quel user, sauf
    le sien : ce compte est synchronisé automatiquement depuis la config Home
    Assistant à chaque démarrage (voir db.py::_sync_admin_password), un
    changement fait ici serait donc silencieusement écrasé au redémarrage."""
    u = db.query(User).filter(User.id == user_id, User.deleted_at.is_(None)).first()
    if not u:
        raise HTTPException(status_code=404, detail="Utilisateur introuvable")
    if u.username == "admin":
        raise HTTPException(status_code=400, detail="Le mot de passe du compte admin est géré par la configuration de l'add-on Home Assistant")
    if len(body.new_password) < 6:
        raise HTTPException(status_code=400, detail="Le mot de passe doit faire au moins 6 caractères")
    u.password_hash = hash_password(body.new_password)
    db.commit()
    return {"status": "ok"}


@router.delete("/users/{user_id}")
def delete_user(user_id: int, db: Session = Depends(get_db), user=Depends(require_admin)):
    u = db.query(User).filter(User.id == user_id, User.deleted_at.is_(None)).first()
    if not u:
        raise HTTPException(status_code=404, detail="Utilisateur introuvable")
    if u.role == UserRole.admin and u.username == "admin":
        raise HTTPException(status_code=400, detail="Le compte admin principal ne peut pas être supprimé")
    u.deleted_at = datetime.utcnow()
    db.commit()
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# Notifications par utilisateur (voir notifications.py)
# ---------------------------------------------------------------------------

from . import notifications as _notif
from .models import NotificationSetting, PushSubscription


def _require_uid(user: dict) -> int:
    uid = get_user_id(user)
    if uid is None:
        raise HTTPException(status_code=400, detail="Compte sans identifiant : reconnectez-vous")
    return uid


@router.get("/notifications/settings")
def get_notification_settings(db: Session = Depends(get_db), user=Depends(get_current_user)):
    uid = _require_uid(user)
    st = _notif.get_settings(db, uid)
    _, public_key = _notif.vapid_keys(db)
    devices = db.query(PushSubscription).filter(PushSubscription.user_id == uid).count()
    db.commit()
    admin = user.get("role") == "admin"
    return {
        "categories": [c for c in _notif.CATEGORIES if c in _notif.categories_of(st)],
        "available_categories": [{"key": k, "label": v} for k, v in _notif.CATEGORIES.items()],
        "push_enabled": st.push_enabled is not False,
        "push_devices": devices,
        "vapid_public_key": public_key,
        # Canal Home Assistant réservé aux administrateurs.
        "ha_allowed": admin,
        "ha_available": admin and _notif.supervisor_available(),
        "ha_services": _notif.ha_services_of(st) if admin else [],
    }


class NotificationSettingsBody(BaseModel):
    categories: list[str]
    push_enabled: bool = True
    ha_services: Optional[list[str]] = None
    ha_service: Optional[str] = None  # ancien format (un seul service), accepté


@router.put("/notifications/settings")
def set_notification_settings(body: NotificationSettingsBody, db: Session = Depends(get_db), user=Depends(get_current_user)):
    uid = _require_uid(user)
    unknown = [c for c in body.categories if c not in _notif.CATEGORIES]
    if unknown:
        raise HTTPException(status_code=400, detail=f"Catégorie inconnue : {', '.join(unknown)}")
    raw = body.ha_services if body.ha_services is not None else ([body.ha_service] if body.ha_service else [])
    services = []
    for s in raw:
        s = (s or "").strip().removeprefix("notify.")
        if not s:
            continue
        if not all(ch.isalnum() or ch == "_" for ch in s):
            raise HTTPException(status_code=400, detail=f"Nom de service notify invalide : {s}")
        if s not in services:
            services.append(s)
    st = _notif.get_settings(db, uid)
    st.categories = ",".join(c for c in _notif.CATEGORIES if c in body.categories)
    st.push_enabled = body.push_enabled
    if user.get("role") == "admin":
        st.ha_service = ",".join(services) or None
    elif services:
        raise HTTPException(status_code=403, detail="Notifications Home Assistant réservées aux administrateurs")
    else:
        st.ha_service = None
    db.commit()
    return get_notification_settings(db, user)


class PushSubscriptionBody(BaseModel):
    endpoint: str
    keys: dict
    user_agent: Optional[str] = None


@router.post("/notifications/push/subscribe")
def push_subscribe(body: PushSubscriptionBody, db: Session = Depends(get_db), user=Depends(get_current_user)):
    uid = _require_uid(user)
    p256dh, auth = body.keys.get("p256dh"), body.keys.get("auth")
    if not body.endpoint.startswith("https://") or not p256dh or not auth:
        raise HTTPException(status_code=400, detail="Abonnement push invalide")
    row = db.query(PushSubscription).filter(PushSubscription.endpoint == body.endpoint).first()
    if row is None:
        row = PushSubscription(endpoint=body.endpoint, user_id=uid, p256dh=p256dh, auth=auth)
        db.add(row)
    # Même appareil repris par un autre compte : il change de propriétaire.
    row.user_id, row.p256dh, row.auth = uid, p256dh, auth
    row.user_agent = (body.user_agent or "")[:300] or None
    db.commit()
    return {"ok": True, "push_devices": db.query(PushSubscription).filter(PushSubscription.user_id == uid).count()}


class PushUnsubscribeBody(BaseModel):
    endpoint: str


@router.post("/notifications/push/unsubscribe")
def push_unsubscribe(body: PushUnsubscribeBody, db: Session = Depends(get_db), user=Depends(get_current_user)):
    uid = _require_uid(user)
    db.query(PushSubscription).filter(
        PushSubscription.endpoint == body.endpoint, PushSubscription.user_id == uid,
    ).delete(synchronize_session=False)
    db.commit()
    return {"ok": True, "push_devices": db.query(PushSubscription).filter(PushSubscription.user_id == uid).count()}


@router.get("/notifications/ha-services")
async def ha_notify_services(user=Depends(require_admin)):
    """Services notify de Home Assistant, pour le choix dans les réglages."""
    if not _notif.supervisor_available():
        return {"available": False, "services": [],
                "detail": "API Home Assistant indisponible (serveur lancé hors add-on, ou option homeassistant_api absente)"}
    try:
        services = await asyncio.to_thread(_notif.list_ha_notify_services)
    except Exception as exc:
        return {"available": False, "services": [], "detail": f"Lecture des services impossible : {exc}"}
    return {"available": True, "services": services}


@router.get("/settings/plugged-idle")
def get_plugged_idle_setting(user=Depends(require_admin)):
    """Délai avant l'alerte « véhicule branché sans charge »."""
    return {"minutes": _notif.plugged_idle_minutes(), "default": _notif.PLUGGED_IDLE_DEFAULT_MIN,
            "choices": list(_notif.PLUGGED_IDLE_CHOICES)}


class PluggedIdleBody(BaseModel):
    minutes: int


@router.put("/settings/plugged-idle")
def set_plugged_idle_setting(body: PluggedIdleBody, user=Depends(require_admin)):
    if body.minutes not in _notif.PLUGGED_IDLE_CHOICES:
        raise HTTPException(status_code=400, detail=f"Valeurs possibles : {', '.join(map(str, _notif.PLUGGED_IDLE_CHOICES))} min")
    return {"minutes": _notif.set_plugged_idle_minutes(body.minutes)}


@router.post("/notifications/test")
async def notification_test(user=Depends(get_current_user)):
    """Envoie une notification de test à l'utilisateur connecté, sur tous ses
    canaux, et renvoie le bilan par canal."""
    uid = _require_uid(user)
    return await _notif._dispatch("test", None, None, None, uid, {})
