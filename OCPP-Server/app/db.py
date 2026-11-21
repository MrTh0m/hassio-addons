import logging
import os

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateTable

from .models import Base, User, UserRole, UserPermission, AppSetting, NotificationSetting
from .auth import hash_password, verify_password

logger = logging.getLogger("db")

DATA_DIR = os.environ.get("OCPP_DATA_DIR", "/data")
os.makedirs(DATA_DIR, exist_ok=True)
DB_PATH = os.path.join(DATA_DIR, "ocpp_server.sqlite")

# Réserve de connexions. Incident du 14/11 vers 00:05 : « QueuePool limit of
# size 5 overflow 10 reached, connection timed out, timeout 30.00 ». Les routes
# synchrones de l'API tournent dans des threads (40 au plus) et prennent
# chacune une connexion ; avec la réserve par défaut (15), il suffisait que la
# base ralentisse pour que tout soit pris. Les gestionnaires OCPP, le
# planificateur et le pont MQTT, eux, tournent dans la boucle asyncio : leur
# attente d'une connexion (30 s par appel) gelait alors tout le serveur, d'où
# la borne et MQTT déconnectés. La réserve dépasse maintenant le nombre de
# threads possibles, et l'attente est courte : mieux vaut une erreur rapide
# qu'une boucle gelée.
POOL_SIZE = 10
POOL_MAX_OVERFLOW = 50
POOL_TIMEOUT_S = 5
# Attente max d'un verrou SQLite avant « database is locked » (ms).
SQLITE_BUSY_TIMEOUT_MS = 5000


def make_engine(url: str):
    """Crée le moteur SQLite du serveur (réserve de connexions et réglages
    SQLite, voir _sqlite_pragmas)."""
    eng = create_engine(
        url,
        connect_args={"check_same_thread": False},
        pool_size=POOL_SIZE,
        max_overflow=POOL_MAX_OVERFLOW,
        pool_timeout=POOL_TIMEOUT_S,
    )
    event.listen(eng, "connect", _sqlite_pragmas)
    return eng


def _sqlite_pragmas(dbapi_conn, _record):
    """Réglages appliqués à chaque nouvelle connexion SQLite.

    journal_mode=WAL : un lecteur ne bloque plus l'écrivain et inversement.
    Avec le journal par défaut, une lecture longue (historique, statistiques,
    dump) faisait attendre l'écriture d'un message OCPP dans la boucle du
    serveur. synchronous=NORMAL est le réglage recommandé avec WAL (une
    coupure de courant peut perdre les toutes dernières écritures, jamais
    corrompre la base). Deux fichiers apparaissent à côté de la base
    (-wal et -shm) : c'est normal."""
    cur = dbapi_conn.cursor()
    try:
        cur.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS}")
        try:
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA synchronous=NORMAL")
        except Exception:
            logger.warning("Mode WAL indisponible sur cette base, journal par défaut conservé", exc_info=True)
    finally:
        cur.close()


engine = make_engine(f"sqlite:///{DB_PATH}")
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


def _migrate_schema():
    """Ajoute les colonnes manquantes sur les tables déjà existantes."""
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())

    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if table.name not in existing_tables:
                continue
            existing_columns = {col["name"] for col in inspector.get_columns(table.name)}
            for column in table.columns:
                if column.name in existing_columns:
                    continue
                col_type = column.type.compile(engine.dialect)
                logger.info("Migration : ajout de la colonne %s.%s (%s)", table.name, column.name, col_type)
                conn.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN "{column.name}" {col_type}'))


def _ensure_indexes():
    """Crée les index déclarés dans les modèles et absents de la base
    (create_all ne les ajoute pas à une table qui existe déjà)."""
    for table in Base.metadata.sorted_tables:
        for index in table.indexes:
            try:
                index.create(engine, checkfirst=True)
            except Exception:
                logger.warning("Création de l'index %s impossible", index.name, exc_info=True)


def _migrate_relax_not_null(table_name: str) -> bool:
    """Retire une contrainte NOT NULL héritée d'un ancien schéma SQLite sur une
    colonne que le modèle SQLAlchemy déclare désormais nullable=True (ex.
    transactions.charger_id, devenue nullable avec l'introduction des charges
    externes, mais la table existante gardait l'ancienne contrainte). SQLite
    ne permettant pas ALTER COLUMN, on recrée la table selon le protocole
    officiel : nouvelle table au bon schéma, copie des données, bascule.
    Ne fait rien (retourne False) si le schéma en base est déjà cohérent."""
    conn = engine.connect()
    try:
        pragma = conn.exec_driver_sql(f'PRAGMA table_info("{table_name}")').fetchall()
        if not pragma:
            return False
        model_table = Base.metadata.tables[table_name]
        model_columns = {c.name for c in model_table.columns}
        db_columns_ordered = [row[1] for row in pragma]

        stale_not_null = []
        for row in pragma:
            col_name = row[1]
            db_notnull = bool(row[3])
            if not db_notnull or col_name not in model_columns:
                continue
            model_col = model_table.columns[col_name]
            if model_col.nullable and not model_col.primary_key:
                stale_not_null.append(col_name)

        if not stale_not_null:
            return False

        logger.info(
            "Migration : suppression de la contrainte NOT NULL héritée sur %s (%s)",
            table_name, ", ".join(stale_not_null),
        )

        tmp_name = f"_migrate_tmp_{table_name}"
        conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
        conn.exec_driver_sql(f'DROP TABLE IF EXISTS "{tmp_name}"')

        ddl = str(CreateTable(model_table).compile(engine)).strip()
        ddl = ddl.replace(f'CREATE TABLE "{table_name}"', f'CREATE TABLE "{tmp_name}"', 1)
        if f'CREATE TABLE {table_name} ' in ddl:
            ddl = ddl.replace(f'CREATE TABLE {table_name} ', f'CREATE TABLE "{tmp_name}" ', 1)
        conn.exec_driver_sql(ddl)

        common_cols = [c for c in db_columns_ordered if c in model_columns]
        cols_csv = ", ".join(f'"{c}"' for c in common_cols)
        conn.exec_driver_sql(
            f'INSERT INTO "{tmp_name}" ({cols_csv}) SELECT {cols_csv} FROM "{table_name}"'
        )
        conn.exec_driver_sql(f'DROP TABLE "{table_name}"')
        conn.exec_driver_sql(f'ALTER TABLE "{tmp_name}" RENAME TO "{table_name}"')
        conn.commit()
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        return True
    finally:
        conn.close()


# Catégories de notification apparues après la création des réglages d'un
# utilisateur : activées une fois pour tous (chacun peut ensuite les
# décocher). Clé de suivi en base pour ne le faire qu'une fois.
_NEW_NOTIFICATION_CATEGORIES = {"idle": "notif_category_idle_added"}


def _add_new_notification_categories(db):
    for category, flag in _NEW_NOTIFICATION_CATEGORIES.items():
        if db.query(AppSetting).filter(AppSetting.key == flag).first():
            continue
        for row in db.query(NotificationSetting).all():
            cats = [c for c in (row.categories or "").split(",") if c]
            if category not in cats:
                row.categories = ",".join(cats + [category])
        db.add(AppSetting(key=flag, value="1"))
        db.commit()
        logger.info("Notifications : catégorie « %s » activée pour les utilisateurs existants", category)


def _sync_admin_password(db):
    configured = os.environ.get("OCPP_ADMIN_PASSWORD")
    if not configured or configured == "__keep__":
        return
    admin = db.query(User).filter(User.username == "admin").first()
    if not admin:
        return
    if not verify_password(configured, admin.password_hash):
        admin.password_hash = hash_password(configured)
        db.commit()
        logger.info("Mot de passe du compte admin mis à jour depuis la configuration de l'add-on")


def _ensure_user_permissions(db):
    """Crée les lignes UserPermission manquantes pour les users existants."""
    users = db.query(User).filter(User.deleted_at == None).all()
    for u in users:
        if u.permissions is None:
            perm = UserPermission(user_id=u.id)
            db.add(perm)
    db.commit()


def init_db():
    Base.metadata.create_all(engine)
    _migrate_schema()
    # transactions.charger_id/connector_id sont devenues nullable (charges
    # externes) mais une base créée avant ce changement garde l'ancienne
    # contrainte NOT NULL en dur dans le schéma SQLite : à corriger une fois.
    _migrate_relax_not_null("transactions")
    # Après la recréation éventuelle de la table ci-dessus (qui perd ses index).
    _ensure_indexes()
    db = SessionLocal()
    try:
        if db.query(User).count() == 0:
            default_password = os.environ.get("OCPP_ADMIN_PASSWORD", "admin")
            admin = User(
                username="admin",
                password_hash=hash_password(default_password),
                role=UserRole.admin,
            )
            db.add(admin)
            db.commit()
        else:
            _sync_admin_password(db)
        _ensure_user_permissions(db)
        _add_new_notification_categories(db)
    finally:
        db.close()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
