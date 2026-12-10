import enum
from datetime import datetime

from sqlalchemy import (
    Column, String, Integer, Float, Boolean, DateTime, ForeignKey, Enum, UniqueConstraint, Text, Index
)
from sqlalchemy.orm import declarative_base, relationship

Base = declarative_base()


class ChargerMode(str, enum.Enum):
    local = "local"
    relay = "relay"


class AuthMode(str, enum.Enum):
    free = "free"
    authorized = "authorized"


class UserRole(str, enum.Enum):
    admin = "admin"
    user = "user"


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String, unique=True, nullable=False)
    password_hash = Column(String, nullable=False)
    role = Column(Enum(UserRole), default=UserRole.user, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    deleted_at = Column(DateTime, nullable=True)

    vehicle_links = relationship("UserVehicle", back_populates="user", cascade="all, delete-orphan")
    charger_links = relationship("UserCharger", back_populates="user", cascade="all, delete-orphan")
    permissions = relationship("UserPermission", back_populates="user", uselist=False, cascade="all, delete-orphan")


class UserVehicle(Base):
    """Association user <-> véhicule (N:N)."""
    __tablename__ = "user_vehicles"
    __table_args__ = (UniqueConstraint("user_id", "vehicle_id", name="uq_user_vehicle"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    vehicle_id = Column(Integer, ForeignKey("vehicles.id"), nullable=False)

    user = relationship("User", back_populates="vehicle_links")
    vehicle = relationship("Vehicle", back_populates="user_links")


class UserCharger(Base):
    """Association user <-> borne (N:N)."""
    __tablename__ = "user_chargers"
    __table_args__ = (UniqueConstraint("user_id", "charger_id", name="uq_user_charger"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    charger_id = Column(String, ForeignKey("chargers.id"), nullable=False)

    user = relationship("User", back_populates="charger_links")
    charger = relationship("Charger", back_populates="user_links")


class UserPermission(Base):
    """Droits granulaires d'un user (admin = tous les droits implicitement)."""
    __tablename__ = "user_permissions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), unique=True, nullable=False)
    # Réglages borne (mode, tarif, programmation, auth_mode)
    can_manage_chargers = Column(Boolean, default=False)
    # Abonnements électriques
    can_manage_tariffs = Column(Boolean, default=False)
    # Gérer les voitures (créer, modifier ses voitures)
    can_manage_vehicles = Column(Boolean, default=False)
    # Voir les logs OCPP
    can_view_logs = Column(Boolean, default=False)
    # Exporter / importer les données
    can_export_import = Column(Boolean, default=False)

    user = relationship("User", back_populates="permissions")


class Charger(Base):
    __tablename__ = "chargers"

    id = Column(String, primary_key=True)
    vendor = Column(String, nullable=True)
    model = Column(String, nullable=True)
    serial = Column(String, nullable=True)
    ocpp_version = Column(String, nullable=True)
    mode = Column(Enum(ChargerMode), default=ChargerMode.local, nullable=False)
    auth_mode = Column(Enum(AuthMode), default=AuthMode.free, nullable=True)
    relay_url = Column(String, nullable=True)
    display_name = Column(String, nullable=True)
    status = Column(String, default="Unknown")
    # true/false/null : support SmartCharging détecté, non supporté, ou inconnu
    smart_charging = Column(Boolean, nullable=True)
    tariff_plan_id = Column(Integer, ForeignKey("tariff_plans.id"), nullable=True)
    last_seen = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    deleted_at = Column(DateTime, nullable=True)

    # --- Pilotage automatique de la luminosité (clé OCPP LightIntensity,
    # non standard mais observée chez plusieurs constructeurs dont Schneider).
    # N'a d'effet que si la borne possède réellement cette clé ; sinon ces
    # champs restent inertes. "fixed" (défaut) = comportement historique,
    # réglage manuel uniquement, aucune automatisation. "auto" = la valeur est
    # poussée automatiquement selon l'occupation du connecteur, avec une
    # réduction nocturne optionnelle appliquée par-dessus dans les deux modes.
    light_mode = Column(String, default="fixed", nullable=True)  # "fixed" | "auto"
    light_fixed_value = Column(Integer, nullable=True)  # dernière valeur fixe utilisée (%)
    light_auto_charge_value = Column(Integer, nullable=True)  # % quand connecteur occupé
    light_auto_free_value = Column(Integer, nullable=True)  # % quand connecteur libre
    light_night_enabled = Column(Boolean, default=False, nullable=True)
    light_night_reduction = Column(Integer, nullable=True)  # points à soustraire (pas un facteur)
    light_night_start = Column(String, nullable=True)  # "HH:MM"
    light_night_end = Column(String, nullable=True)  # "HH:MM", peut être < start (traverse minuit)
    # None = jamais testé, True/False = observé lors d'un ChangeConfiguration
    # LightIntensity=0 réel (manuel ou automatique). Sert de plancher à la
    # réduction nocturne : 0 si connu accepté, sinon 1 (valeur la plus basse
    # qu'on sait acceptée par défaut) tant que ce n'est pas confirmé.
    light_zero_supported = Column(Boolean, nullable=True)

    # Numéro de version de la liste d'autorisation locale (SendLocalList,
    # OCPP 1.6) poussée sur cette borne. Doit strictement augmenter à chaque
    # mise à jour complète (Full) selon la spéc ; persisté ici pour survivre
    # à un redémarrage du serveur. None/0 signifie qu'aucune liste n'a encore
    # été poussée (voir csms_local.sync_local_auth_list).
    local_list_version = Column(Integer, default=0, nullable=True)

    transactions = relationship("Transaction", back_populates="charger")
    meter_values = relationship("MeterValue", back_populates="charger")
    config_keys = relationship("ConfigurationKey", back_populates="charger")
    connector_statuses = relationship("ConnectorStatus", back_populates="charger")
    tariff_plan = relationship("TariffPlan", back_populates="chargers")
    charge_conditions = relationship(
        "ChargeCondition", back_populates="charger", cascade="all, delete-orphan",
    )
    user_links = relationship("UserCharger", back_populates="charger", cascade="all, delete-orphan")
    vehicle_links = relationship("VehicleCharger", back_populates="charger", cascade="all, delete-orphan")


class Transaction(Base):
    __tablename__ = "transactions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    charger_id = Column(String, ForeignKey("chargers.id"), nullable=True)
    connector_id = Column(Integer, nullable=True)
    id_tag = Column(String, nullable=True)
    vehicle_id = Column(Integer, ForeignKey("vehicles.id"), nullable=True)
    meter_start = Column(Float, nullable=True)
    meter_stop = Column(Float, nullable=True)
    start_time = Column(DateTime, default=datetime.utcnow)
    stop_time = Column(DateTime, nullable=True)
    status = Column(String, default="active")  # active | completed

    # Temps de charge EFFECTIF (statut connecteur = "Charging"), à distinguer
    # de start_time/stop_time qui donnent la durée totale de la session y
    # compris les périodes de suspension (SuspendedEV/SuspendedEVSE, ex.
    # délestage TIC). charging_seconds cumule les périodes déjà terminées ;
    # charging_since marque le début de la période de charge en cours (None si
    # le connecteur n'est pas actuellement en "Charging"). Mis à jour dans
    # on_status_notification/on_stop_transaction (csms_local.py).
    charging_seconds = Column(Float, default=0.0, nullable=True)
    charging_since = Column(DateTime, nullable=True)

    # Marque une session démarrée avec un idTag que le serveur n'a pas jugé
    # autorisé (voir csms_local._tag_is_authorized), typiquement une charge
    # locale déclenchée par la borne elle-même (idTag par défaut) que le
    # serveur a refusée (StartTransaction.conf -> Blocked) mais dont la borne
    # a quand même entamé la charge. La transaction est quand même créée et
    # suivie normalement (voir incident du 26/09) : elle ne doit jamais rester
    # invisible, seul ce champ distingue qu'elle n'était pas autorisée.
    unauthorized = Column(Boolean, default=False, nullable=True)

    # Renseigné quand la transaction a été clôturée par le SERVEUR faute de
    # StopTransaction (file de la borne bloquée, voir queue_watch.py) :
    # "reconciled" (connecteur revenu à Available/Preparing) ou "finishing"
    # (resté sur Finishing sans arrêt reçu). Les données de fin (énergie,
    # coût) peuvent alors être incomplètes. Remis à NULL dès que le vrai
    # StopTransaction de la borne arrive (par exemple rejoué après un reset).
    close_reason = Column(String, nullable=True)

    # Moment où le véhicule a cessé de consommer alors que la session reste
    # ouverte (batterie pleine, limite atteinte) : voir
    # notifications.evaluate_charge_progress. None tant que la charge continue.
    charge_completed_at = Column(DateTime, nullable=True)

    # Nombre de tentatives de démarrage regroupées dans cette charge. Vaut 1
    # en temps normal. Quand la borne coupe une transaction quelques secondes
    # après son démarrage (reason EVDisconnected, voir
    # csms_local.ABORTED_START_MAX_S) et que la charge est relancée, la
    # tentative avortée est fusionnée dans la suivante au lieu de rester une
    # session à 0 Wh dans l'historique : ce compteur en garde la trace.
    start_attempts = Column(Integer, default=1, nullable=True)

    is_external = Column(Boolean, default=False)
    location_label = Column(String, nullable=True)

    cost = Column(Float, nullable=True)
    energy_wh = Column(Float, nullable=True)
    tariff_plan_name = Column(String, nullable=True)

    odometer_km = Column(Float, nullable=True)
    battery_percent_start = Column(Float, nullable=True)
    battery_percent_end = Column(Float, nullable=True)

    # Indique que la charge est intentionnellement suspendue en attente d'une
    # condition de programmation (start_after, off_peak…). La transaction est
    # ouverte (câble verrouillé) mais aucun kWh ne transite encore.
    deferred_until = Column(String, nullable=True)  # "HH:MM" ou description libre

    # Nom d'affichage de la borne au moment d'une suppression DÉFINITIVE (voir
    # hard_delete_charger dans api.py). La session n'est jamais supprimée avec
    # la borne : charger_id est mis à NULL (la ligne Charger disparaît
    # réellement) mais ce snapshot permet de continuer à afficher le nom de la
    # borne dans l'historique, distingué d'une charge externe par is_external
    # qui reste False ici.
    charger_display_name_snapshot = Column(String, nullable=True)

    # Nom d'affichage du véhicule au moment d'une suppression DÉFINITIVE (voir
    # hard_delete_vehicle dans api.py). Une session faite sur une borne locale
    # encore présente dans l'app n'est jamais supprimée avec le véhicule (elle
    # sert aussi à l'historique de cette borne) : vehicle_id est mis à NULL
    # mais ce snapshot permet de continuer à afficher le nom du véhicule.
    vehicle_display_name_snapshot = Column(String, nullable=True)

    charger = relationship("Charger", back_populates="transactions")
    vehicle = relationship("Vehicle", back_populates="transactions")


class MeterValue(Base):
    __tablename__ = "meter_values"
    # Sans index, chaque MeterValues reçu (toutes les 30 s en charge) et
    # chaque calcul de coût ou de statistiques parcourait toute la table
    # (145 000 lignes en novembre 2026), dans la boucle du serveur. Créés sur
    # une base existante par db._ensure_indexes().
    __table_args__ = (
        Index("ix_meter_values_txn", "transaction_id"),
        Index("ix_meter_values_charger_conn_ts", "charger_id", "connector_id", "timestamp"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    charger_id = Column(String, ForeignKey("chargers.id"), nullable=False)
    transaction_id = Column(Integer, ForeignKey("transactions.id"), nullable=True)
    connector_id = Column(Integer, nullable=True)
    timestamp = Column(DateTime, default=datetime.utcnow)
    measurand = Column(String, nullable=False)
    value = Column(Float, nullable=False)
    unit = Column(String, nullable=True)

    charger = relationship("Charger", back_populates="meter_values")


class ConfigurationKey(Base):
    __tablename__ = "configuration_keys"

    id = Column(Integer, primary_key=True, autoincrement=True)
    charger_id = Column(String, ForeignKey("chargers.id"), nullable=False)
    key = Column(String, nullable=False)
    value = Column(String, nullable=True)
    readonly = Column(Boolean, default=False)

    charger = relationship("Charger", back_populates="config_keys")


class ConnectorStatus(Base):
    __tablename__ = "connector_statuses"
    __table_args__ = (
        UniqueConstraint("charger_id", "connector_id", name="uq_charger_connector"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    charger_id = Column(String, ForeignKey("chargers.id"), nullable=False)
    connector_id = Column(Integer, nullable=False)
    status = Column(String, nullable=False)
    error_code = Column(String, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow)

    charger = relationship("Charger", back_populates="connector_statuses")


class Vehicle(Base):
    __tablename__ = "vehicles"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String, nullable=False)
    id_tag = Column(String, nullable=True, unique=True)
    battery_capacity_kwh = Column(Float, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    deleted_at = Column(DateTime, nullable=True)

    transactions = relationship("Transaction", back_populates="vehicle")
    user_links = relationship("UserVehicle", back_populates="vehicle", cascade="all, delete-orphan")
    charger_links = relationship("VehicleCharger", back_populates="vehicle", cascade="all, delete-orphan")


class VehicleCharger(Base):
    """Association véhicule <-> borne (N:N) : détermine quelles voitures sont
    autorisées à charger sur quelle borne. Sert à construire la liste
    d'autorisation locale (SendLocalList) poussée sur la borne, pour qu'elle
    puisse elle-même refuser un idTag inconnu au lieu de démarrer une charge
    que le serveur n'a pas validée (voir csms_local.sync_local_auth_list et
    l'incident du 26/09 : idTag par défaut de la borne, non reconnu, ignoré
    par le firmware malgré un Blocked du serveur)."""
    __tablename__ = "vehicle_chargers"
    __table_args__ = (UniqueConstraint("vehicle_id", "charger_id", name="uq_vehicle_charger"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    vehicle_id = Column(Integer, ForeignKey("vehicles.id"), nullable=False)
    charger_id = Column(String, ForeignKey("chargers.id"), nullable=False)

    vehicle = relationship("Vehicle", back_populates="charger_links")
    charger = relationship("Charger", back_populates="vehicle_links")


class TariffPlan(Base):
    __tablename__ = "tariff_plans"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String, nullable=False)
    is_default = Column(Boolean, default=False)
    fixed_price = Column(Float, nullable=True)
    subscribed_power_kva = Column(Float, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    periods = relationship(
        "TariffPeriod", back_populates="plan",
        cascade="all, delete-orphan", order_by="TariffPeriod.id",
    )
    chargers = relationship("Charger", back_populates="tariff_plan")


class TariffPeriod(Base):
    __tablename__ = "tariff_periods"

    id = Column(Integer, primary_key=True, autoincrement=True)
    tariff_plan_id = Column(Integer, ForeignKey("tariff_plans.id"), nullable=False)
    name = Column(String, nullable=False)
    price = Column(Float, nullable=False)
    days_of_week = Column(String, nullable=False, default="0,1,2,3,4,5,6")
    start_time = Column(String, nullable=False)
    end_time = Column(String, nullable=False)

    plan = relationship("TariffPlan", back_populates="periods")


class ChargeConditionType(str, enum.Enum):
    off_peak = "off_peak"
    start_after = "start_after"
    ready_by = "ready_by"


class NotificationSetting(Base):
    """Réglages de notification d'un utilisateur (voir notifications.py)."""
    __tablename__ = "notification_settings"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), unique=True, nullable=False)
    # Catégories reçues, séparées par des virgules : charge, interrupted,
    # charger, unauthorized (voir notifications.CATEGORIES).
    categories = Column(String, nullable=True)
    # Notifications push sur les appareils abonnés (PushSubscription).
    push_enabled = Column(Boolean, default=True, nullable=True)
    # Services notify de Home Assistant (ex. "mobile_app_pixel"), séparés par
    # des virgules (plusieurs depuis 0.19.46), vide = aucun.
    ha_service = Column(String, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class PushSubscription(Base):
    """Abonnement push Web d'un appareil (navigateur ou PWA installée)."""
    __tablename__ = "push_subscriptions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    endpoint = Column(String, unique=True, nullable=False)
    p256dh = Column(String, nullable=False)
    auth = Column(String, nullable=False)
    user_agent = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    last_success_at = Column(DateTime, nullable=True)


class ChargeCondition(Base):
    __tablename__ = "charge_conditions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    charger_id = Column(String, ForeignKey("chargers.id"), nullable=False)
    connector_id = Column(Integer, nullable=True)
    type = Column(Enum(ChargeConditionType), nullable=False)
    time_value = Column(String, nullable=True)
    enabled = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    charger = relationship("Charger", back_populates="charge_conditions")


class AppSetting(Base):
    """Reglages globaux de l'application sous forme cle/valeur (ex. mode
    debug). Une seule ligne par cle, valeur toujours stockee en texte."""
    __tablename__ = "app_settings"

    key = Column(String, primary_key=True)
    value = Column(String, nullable=True)
