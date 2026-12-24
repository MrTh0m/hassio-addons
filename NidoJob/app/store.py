"""Base SQLite : sites, recherches, offres, correspondances, réglages."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from . import geo
from .matching import evaluate
from .text import contract_of, norm, sane_date, title_key

SCHEMA = """
CREATE TABLE IF NOT EXISTS sites (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, url TEXT NOT NULL, kind TEXT NOT NULL, method TEXT, config TEXT NOT NULL,
  enabled INTEGER NOT NULL DEFAULT 1, status TEXT NOT NULL DEFAULT 'attente', message TEXT, last_run TEXT, last_count INTEGER,
  total INTEGER, created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS searches (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, data TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
  notify INTEGER NOT NULL DEFAULT 1, created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS offers (
  id INTEGER PRIMARY KEY, source TEXT NOT NULL, ext_id TEXT NOT NULL, url TEXT NOT NULL, title TEXT NOT NULL, company TEXT,
  location TEXT, contracts TEXT NOT NULL DEFAULT '[]', remote INTEGER NOT NULL DEFAULT 0, posted TEXT, description TEXT,
  terms TEXT NOT NULL DEFAULT '[]', raw TEXT NOT NULL DEFAULT '{}', detailed INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'nouvelle', closed INTEGER NOT NULL DEFAULT 0, missing INTEGER NOT NULL DEFAULT 0,
  first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, UNIQUE (source, ext_id));
CREATE TABLE IF NOT EXISTS matches (
  search_id INTEGER NOT NULL REFERENCES searches(id) ON DELETE CASCADE, offer_id INTEGER NOT NULL REFERENCES offers(id) ON DELETE CASCADE,
  doubts TEXT NOT NULL DEFAULT '[]', notified INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (search_id, offer_id));
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS offers_source ON offers(source);
CREATE INDEX IF NOT EXISTS matches_offer ON matches(offer_id);
"""
STATUSES = ("nouvelle", "vue", "suivie", "postulee", "ecartee")
SEARCH_DEFAULT = {"titles": [], "keywords": [], "exclude": [], "places": [], "contracts": [], "remote": False, "max_age": 0,
                  "sites": None, "networks": None}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: str):
        self.path = path
        self.local = threading.local()
        self.write_lock = threading.RLock()
        with self.write() as db:
            db.executescript(SCHEMA)

    @property
    def db(self) -> sqlite3.Connection:
        if not hasattr(self.local, "db"):
            self.local.db = sqlite3.connect(self.path, timeout=30)
            self.local.db.row_factory = sqlite3.Row
            self.local.db.execute("PRAGMA journal_mode=WAL")
            self.local.db.execute("PRAGMA foreign_keys=ON")
        return self.local.db

    @contextmanager
    def write(self):
        with self.write_lock:
            with self.db as db:
                yield db

    # --- Réglages -----------------------------------------------------------
    def get(self, key: str, default=None):
        row = self.db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, key: str, value) -> None:
        with self.write() as db:
            db.execute("INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, json.dumps(value)))

    # --- Sites --------------------------------------------------------------
    def sites(self) -> list[dict]:
        rows = self.db.execute("SELECT s.*, (SELECT COUNT(*) FROM offers o WHERE o.source='site:'||s.id AND o.closed=0) AS offers "
                               "FROM sites s ORDER BY s.name COLLATE NOCASE").fetchall()
        return [{**dict(r), "config": json.loads(r["config"])} for r in rows]

    def site(self, site_id: int) -> dict | None:
        return next((s for s in self.sites() if s["id"] == site_id), None)

    def add_site(self, name: str, url: str, kind: str, method: str, config: dict) -> int:
        with self.write() as db:
            return db.execute("INSERT INTO sites (name,url,kind,method,config,created) VALUES (?,?,?,?,?,?)",
                              (name, url, kind, method, json.dumps(config), now())).lastrowid

    def update_site(self, site_id: int, **values) -> None:
        allowed = {"name", "enabled", "status", "message", "last_run", "last_count", "total", "config", "kind", "method", "url"}
        assert set(values) <= allowed
        if "config" in values:
            values["config"] = json.dumps(values["config"])
        with self.write() as db:
            db.execute(f"UPDATE sites SET {','.join(k + '=?' for k in values)} WHERE id=?", (*values.values(), site_id))

    def delete_site(self, site_id: int) -> None:
        with self.write() as db:
            db.execute("DELETE FROM offers WHERE source=?", (f"site:{site_id}",))
            db.execute("DELETE FROM sites WHERE id=?", (site_id,))

    # --- Recherches ---------------------------------------------------------
    def searches(self) -> list[dict]:
        rows = self.db.execute("""SELECT s.*, COUNT(o.id) AS total, COALESCE(SUM(o.status='nouvelle'),0) AS fresh FROM searches s
            LEFT JOIN matches m ON m.search_id=s.id LEFT JOIN offers o ON o.id=m.offer_id AND o.closed=0 AND o.status!='ecartee'
            GROUP BY s.id ORDER BY s.name COLLATE NOCASE""").fetchall()
        return [{**SEARCH_DEFAULT, **json.loads(r["data"]), "id": r["id"], "name": r["name"], "enabled": bool(r["enabled"]),
                 "notify": bool(r["notify"]), "total": r["total"], "fresh": r["fresh"]} for r in rows]

    def save_search(self, search_id: int | None, name: str, data: dict, enabled: bool, notify: bool) -> int:
        with self.write() as db:
            if search_id:
                db.execute("UPDATE searches SET name=?,data=?,enabled=?,notify=? WHERE id=?",
                           (name, json.dumps(data), enabled, notify, search_id))
            else:
                search_id = db.execute("INSERT INTO searches (name,data,enabled,notify,created) VALUES (?,?,?,?,?)",
                                       (name, json.dumps(data), enabled, notify, now())).lastrowid
        # Les offres déjà collectées sont classées tout de suite, sans notification.
        self.rematch(search_ids=[search_id], quiet=True)
        return search_id

    def delete_search(self, search_id: int) -> None:
        with self.write() as db:
            db.execute("DELETE FROM searches WHERE id=?", (search_id,))

    # --- Offres -------------------------------------------------------------
    @staticmethod
    def offer(row) -> dict:
        offer = dict(row)
        for key in ("contracts", "terms", "raw"):
            offer[key] = json.loads(offer[key])
        offer["remote"] = bool(offer["remote"])
        return offer

    def offers(self, where: str = "1", args: tuple = ()) -> list[dict]:
        return [self.offer(r) for r in self.db.execute(f"SELECT * FROM offers WHERE {where}", args)]

    def save_offers(self, source: str, company: str | None, offers: list[dict], term: str | None = None) -> list[int]:
        """Ajoute ou met à jour des offres. Le statut choisi par l'utilisateur n'est jamais modifié."""
        stamp, ids = now(), []
        with self.write() as db:
            for o in offers:
                if not o.get("title") or not str(o.get("url") or "").startswith(("http://", "https://")):
                    continue
                ext = str(o["id"])
                old = db.execute("SELECT * FROM offers WHERE source=? AND ext_id=?", (source, ext)).fetchone()
                terms = set(json.loads(old["terms"])) if old else set()
                if term:
                    terms.add(term)
                description = o.get("description") or (old["description"] if old else None)
                contracts = contract_of(o.get("contract"), o["title"], description)
                remote = bool(o.get("remote")) or geo.is_remote(o.get("location"), o["title"])
                values = {
                    "url": o["url"], "title": o["title"], "company": o.get("company") or company, "location": o.get("location"),
                    "contracts": json.dumps(contracts, ensure_ascii=False), "remote": remote, "posted": sane_date(o.get("posted")),
                    "description": description, "terms": json.dumps(sorted(terms), ensure_ascii=False), "last_seen": stamp,
                    "closed": 0, "missing": 0, "raw": json.dumps({k: o[k] for k in ("detail", "rough", "contract") if o.get(k)})}
                if old and old["detailed"]:
                    # La page de l'offre a déjà été lue : ses informations sont plus complètes que la liste.
                    for key in ("title", "location", "contracts", "remote", "posted", "raw"):
                        values.pop(key)
                if old:
                    db.execute(f"UPDATE offers SET {','.join(k + '=?' for k in values)} WHERE id=?", (*values.values(), old["id"]))
                    ids.append(old["id"])
                else:
                    values |= {"source": source, "ext_id": ext, "first_seen": stamp}
                    ids.append(db.execute(f"INSERT INTO offers ({','.join(values)}) VALUES ({','.join('?' * len(values))})",
                                          tuple(values.values())).lastrowid)
        return ids

    def save_detail(self, offer_id: int, o: dict | None) -> None:
        with self.write() as db:
            if o is None:
                db.execute("UPDATE offers SET detailed=1 WHERE id=?", (offer_id,))
                return
            contracts = contract_of(o.get("contract"), o["title"], o.get("description"))
            db.execute("UPDATE offers SET title=?,location=?,contracts=?,remote=?,posted=?,description=?,detailed=1 WHERE id=?",
                       (o["title"], o.get("location"), json.dumps(contracts, ensure_ascii=False),
                        bool(o.get("remote")) or geo.is_remote(o.get("location"), o["title"]), sane_date(o.get("posted")),
                        o.get("description"), offer_id))

    def close_missing(self, source: str, seen: list[int]) -> None:
        """Ferme les offres absentes de deux lectures complètes de suite."""
        with self.write() as db:
            missing = [r[0] for r in db.execute("SELECT id FROM offers WHERE source=? AND closed=0", (source,)) if r[0] not in set(seen)]
            db.executemany("UPDATE offers SET closed=(missing>=1), missing=missing+1 WHERE id=?", [(i,) for i in missing])

    def purge(self) -> None:
        """Offres sans suite de l'utilisateur : oubliées après 60 jours sans être revues."""
        limit = (datetime.now(timezone.utc) - timedelta(days=60)).isoformat(timespec="seconds")
        with self.write() as db:
            db.execute("DELETE FROM offers WHERE last_seen<? AND status IN ('nouvelle','vue')", (limit,))
            # Sites d'emploi : jamais lus en entier, une offre non revue depuis 21 jours est considérée fermée.
            db.execute("UPDATE offers SET closed=1 WHERE source LIKE 'net:%' AND last_seen<?",
                       ((datetime.now(timezone.utc) - timedelta(days=21)).isoformat(timespec="seconds"),))

    def set_status(self, ids: list[int], status: str) -> None:
        assert status in STATUSES
        with self.write() as db:
            db.executemany("UPDATE offers SET status=? WHERE id=?", [(status, i) for i in ids])

    # --- Correspondances ----------------------------------------------------
    @staticmethod
    def wants(search: dict, source: str) -> bool:
        """La recherche porte-t-elle sur cette source ?"""
        kind, _, key = source.partition(":")
        chosen = search["sites"] if kind == "site" else search["networks"]
        return chosen is None or (int(key) if kind == "site" else key) in chosen

    def rematch(self, offer_ids: list[int] | None = None, search_ids: list[int] | None = None, quiet: bool = False) -> int:
        """Recalcule les correspondances ; renvoie le nombre de nouvelles."""
        searches = [s for s in self.searches() if s["enabled"] and (search_ids is None or s["id"] in search_ids)]
        offers = self.offers() if offer_ids is None else []
        if offer_ids is not None:
            for start in range(0, len(offer_ids), 500):
                part = offer_ids[start:start + 500]
                offers += self.offers(f"id IN ({','.join('?' * len(part))})", tuple(part))
        added = 0
        with self.write() as db:
            for search in searches:
                known = {r[0] for r in db.execute("SELECT offer_id FROM matches WHERE search_id=?", (search["id"],))}
                for offer in offers:
                    doubts = evaluate(search, offer) if self.wants(search, offer["source"]) else None
                    if doubts is None:
                        if offer["id"] in known:
                            db.execute("DELETE FROM matches WHERE search_id=? AND offer_id=?", (search["id"], offer["id"]))
                    elif offer["id"] in known:
                        db.execute("UPDATE matches SET doubts=? WHERE search_id=? AND offer_id=?",
                                   (json.dumps(doubts, ensure_ascii=False), search["id"], offer["id"]))
                    else:
                        added += 1
                        db.execute("INSERT INTO matches VALUES (?,?,?,?)",
                                   (search["id"], offer["id"], json.dumps(doubts, ensure_ascii=False), int(quiet)))
            if search_ids:
                off = [s["id"] for s in self.searches() if not s["enabled"] and s["id"] in search_ids]
                db.executemany("DELETE FROM matches WHERE search_id=?", [(i,) for i in off])
        return added

    def matched(self) -> list[dict]:
        """Offres retenues, une ligne par offre, doublons entre sources regroupés."""
        found: dict[int, dict] = {}
        for row in self.db.execute("SELECT o.*, m.search_id, m.doubts FROM offers o JOIN matches m ON m.offer_id=o.id"):
            offer = found.get(row["id"])
            if not offer:
                offer = self.offer(row)
                offer["searches"] = {}
                for key in ("search_id", "doubts", "raw", "terms", "ext_id"):
                    offer.pop(key)
                found[row["id"]] = offer
            offer["searches"][row["search_id"]] = json.loads(row["doubts"])
        return group_duplicates(list(found.values()))

    def pending_notifications(self) -> dict[int, list[dict]]:
        out: dict[int, list[dict]] = {}
        for row in self.db.execute("""SELECT m.search_id, o.* FROM matches m JOIN offers o ON o.id=m.offer_id JOIN searches s ON s.id=m.search_id
                WHERE m.notified=0 AND s.notify=1 AND o.closed=0 AND o.status='nouvelle' ORDER BY o.posted DESC"""):
            out.setdefault(row["search_id"], []).append(dict(row))
        return out

    def mark_notified(self) -> None:
        with self.write() as db:
            db.execute("UPDATE matches SET notified=1 WHERE notified=0")


def _same_company(a: str | None, b: str | None) -> bool:
    a, b = norm(a), norm(b)
    return bool(a and b) and (a == b or f" {a} " in f" {b} " or f" {b} " in f" {a} ")


def _same_place(a: str | None, b: str | None) -> bool:
    first, second = geo.parse(a), geo.parse(b)
    if not first or not second:
        return True
    return any((x.dep and x.dep == y.dep) or ((not x.dep or not y.dep) and x.region == y.region) for x in first for y in second)


def group_duplicates(offers: list[dict]) -> list[dict]:
    """Regroupe une même offre vue sur plusieurs sources. Deux offres d'une même source restent distinctes."""
    offers.sort(key=lambda o: (not o["source"].startswith("site:"), o["id"]))
    by_title: dict[str, list[dict]] = {}
    out = []
    for offer in offers:
        offer["also"] = []
        twins = by_title.setdefault(title_key(offer["title"]), [])
        for twin in twins:
            sources = {twin["source"], *(a["source"] for a in twin["also"])}
            if offer["source"] not in sources and _same_company(twin["company"], offer["company"]) and _same_place(twin["location"], offer["location"]):
                twin["also"].append({"id": offer["id"], "source": offer["source"], "url": offer["url"]})
                for search, doubts in offer["searches"].items():
                    if search not in twin["searches"] or len(doubts) < len(twin["searches"][search]):
                        twin["searches"][search] = doubts
                twin["posted"] = twin["posted"] or offer["posted"]
                twin["description"] = twin["description"] or offer["description"]
                break
        else:
            twins.append(offer)
            out.append(offer)
    return out
