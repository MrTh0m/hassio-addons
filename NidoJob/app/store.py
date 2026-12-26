"""Base SQLite : sites, recherches, offres, correspondances, réglages."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone

from . import generic, geo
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
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, offer_id INTEGER NOT NULL REFERENCES offers(id) ON DELETE CASCADE, day TEXT NOT NULL,
  status TEXT, text TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS offers_source ON offers(source);
CREATE INDEX IF NOT EXISTS matches_offer ON matches(offer_id);
"""
# Étapes d'une offre suivie : elle est conservée même retirée du site ou hors de tout filtre.
TRACKED = ("suivie", "postulee", "entretien", "proposition", "refusee", "sans_suite")
STATUSES = ("nouvelle", "vue", "ecartee", *TRACKED)
SEARCH_DEFAULT = {"titles": [], "companies": [], "keywords": [], "exclude": [], "places": [], "contracts": [], "remote": False, "max_age": 0,
                  "sites": None, "networks": None}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: str):
        self.path = path
        self.local = threading.local()
        self.write_lock = threading.RLock()
        self.version = 0
        self._matched: tuple[int, list[dict], list[dict]] | None = None
        with self.write() as db:
            db.executescript(SCHEMA)
            if "collected" not in {r[1] for r in db.execute("PRAGMA table_info(searches)")}:
                db.execute("ALTER TABLE searches ADD COLUMN collected TEXT")
            if "due" not in {r[1] for r in db.execute("PRAGMA table_info(offers)")}:
                db.execute("ALTER TABLE offers ADD COLUMN due TEXT")
            if "excerpt" not in {r[1] for r in db.execute("PRAGMA table_info(offers)")}:
                db.execute("ALTER TABLE offers ADD COLUMN excerpt TEXT")
            # Connecteur retiré en 0.3.3 : sa clé ne doit pas rester sur l'installation.
            db.execute("DELETE FROM settings WHERE key='secret:francetravail'")
            if db.execute("PRAGMA user_version").fetchone()[0] < 2:
                # La page d'une offre France Travail ne contient pas son texte : ce qui en a été lu n'était que des boutons et d'autres offres.
                db.execute("UPDATE offers SET description=NULL, detailed=0, company=NULL WHERE url LIKE 'https://candidat.francetravail.fr/%'")
                db.execute("PRAGMA user_version=2")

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
            self.version += 1

    # --- Réglages -----------------------------------------------------------
    def get(self, key: str, default=None):
        row = self.db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, key: str, value) -> None:
        with self.write() as db:
            db.execute("INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, json.dumps(value)))

    # --- Sites --------------------------------------------------------------
    def sites(self) -> list[dict]:
        rows = self.db.execute("SELECT s.*, (SELECT COUNT(*) FROM offers o WHERE o.source='site:'||s.id AND o.closed=0) AS offers, "
                               "(SELECT COUNT(DISTINCT o.id) FROM offers o JOIN matches m ON m.offer_id=o.id AND m.doubts NOT LIKE '%mots-clés%' WHERE o.source='site:'||s.id AND o.closed=0) AS kept "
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
        rows = self.db.execute("""SELECT s.*, COALESCE(SUM(m.doubts NOT LIKE '%mots-clés%' AND o.id IS NOT NULL),0) AS total,
            COALESCE(SUM(o.status='nouvelle' AND m.doubts NOT LIKE '%mots-clés%'),0) AS fresh, COALESCE(SUM(m.doubts LIKE '%mots-clés%' AND o.id IS NOT NULL),0) AS blind FROM searches s
            LEFT JOIN matches m ON m.search_id=s.id LEFT JOIN offers o ON o.id=m.offer_id AND o.closed=0 AND o.status!='ecartee'
            GROUP BY s.id ORDER BY s.name COLLATE NOCASE""").fetchall()
        return [{**SEARCH_DEFAULT, **json.loads(r["data"]), "id": r["id"], "name": r["name"], "enabled": bool(r["enabled"]),
                 "notify": bool(r["notify"]), "collected": r["collected"], "total": r["total"], "fresh": r["fresh"], "blind": r["blind"]} for r in rows]

    def save_search(self, search_id: int | None, name: str, data: dict, enabled: bool, notify: bool) -> int:
        with self.write() as db:
            if search_id:
                old = next(s for s in self.searches() if s["id"] == search_id)
                if any(old[k] != data.get(k, SEARCH_DEFAULT[k]) for k in ("titles", "companies", "keywords", "places")):
                    # Ce qui est demandé aux sites a changé : la base locale peut être incomplète.
                    db.execute("UPDATE searches SET collected=NULL WHERE id=?", (search_id,))
                db.execute("UPDATE searches SET name=?,data=?,enabled=?,notify=? WHERE id=?",
                           (name, json.dumps(data), enabled, notify, search_id))
            else:
                search_id = db.execute("INSERT INTO searches (name,data,enabled,notify,created) VALUES (?,?,?,?,?)",
                                       (name, json.dumps(data), enabled, notify, now())).lastrowid
        # Les offres déjà collectées sont classées tout de suite, sans notification.
        self.rematch(search_ids=[search_id], quiet=True)
        return search_id

    def mark_collected(self, search_ids: list[int]) -> None:
        with self.write() as db:
            db.executemany("UPDATE searches SET collected=? WHERE id=?", [(now(), i) for i in search_ids])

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
                    "url": o["url"], "title": o["title"], "company": o.get("company") or company or (old["company"] if old else None), "location": o.get("location"),
                    "contracts": json.dumps(contracts, ensure_ascii=False), "remote": remote, "posted": sane_date(o.get("posted")),
                    "description": description, "excerpt": o.get("excerpt") or (old["excerpt"] if old else None), "terms": json.dumps(sorted(terms), ensure_ascii=False), "last_seen": stamp,
                    "closed": 0, "missing": 0, "raw": json.dumps({k: o[k] for k in ("detail", "rough", "contract", "direct") if o.get(k)})}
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
            db.execute("UPDATE offers SET title=?,company=COALESCE(?,company),location=?,contracts=?,remote=?,posted=?,description=?,detailed=1 WHERE id=?",
                       (o["title"], o.get("company"), o.get("location"), json.dumps(contracts, ensure_ascii=False),
                        bool(o.get("remote")) or geo.is_remote(o.get("location"), o["title"]), sane_date(o.get("posted")),
                        o.get("description"), offer_id))

    def close_missing(self, source: str, seen: list[int]) -> None:
        """Ferme les offres absentes de deux lectures complètes de suite."""
        with self.write() as db:
            missing = [r[0] for r in db.execute("SELECT id FROM offers WHERE source=? AND closed=0", (source,)) if r[0] not in set(seen)]
            db.executemany("UPDATE offers SET closed=(missing>=1), missing=missing+1 WHERE id=?", [(i,) for i in missing])

    def purge(self, collected: dict[str, str]) -> None:
        """Ménage après une collecte. `collected` : dernière collecte de chaque site d'emploi."""
        ago = lambda stamp, days: (datetime.fromisoformat(stamp) - timedelta(days=days)).isoformat(timespec="seconds")  # noqa: E731
        with self.write() as db:
            # Un site d'emploi n'est jamais lu en entier : une offre qui n'y a pas été revue
            # depuis 21 jours, à la date de sa dernière collecte, est considérée comme retirée.
            for source, stamp in collected.items():
                db.execute("UPDATE offers SET closed=1 WHERE source=? AND last_seen<?", (source, ago(stamp, 21)))
            db.execute("DELETE FROM offers WHERE closed=1 AND last_seen<? AND status IN ('nouvelle','vue')", (ago(now(), 60),))

    def set_status(self, ids: list[int], status: str) -> dict | None:
        """Change le statut. Une nouvelle étape de suivi est notée au journal, et renvoyée."""
        assert status in STATUSES
        marks = ",".join("?" * len(ids))
        with self.write() as db:
            db.executemany("UPDATE offers SET status=? WHERE id=?", [(status, i) for i in ids])
            if status not in TRACKED:
                return None
            last = db.execute(f"SELECT status FROM events WHERE offer_id IN ({marks}) AND status IS NOT NULL ORDER BY id DESC LIMIT 1", ids).fetchone()
            if last and last["status"] == status:
                return None
            known = db.execute(f"SELECT id FROM offers WHERE id IN ({marks}) ORDER BY id", ids).fetchone()
        return self.add_event(known["id"], date.today().isoformat(), "", status) if known else None

    def newest(self) -> int:
        return self.db.execute("SELECT COALESCE(MAX(id), 0) FROM offers").fetchone()[0]

    def since(self, offer_id: int) -> tuple[int, int, int]:
        """Offres ajoutées après celle-ci : (toutes, retenues par un filtre, mises de côté car leur texte n'est pas lu)."""
        return (self.db.execute("SELECT COUNT(*) FROM offers WHERE id>?", (offer_id,)).fetchone()[0],
                self.db.execute("SELECT COUNT(DISTINCT offer_id) FROM matches WHERE offer_id>? AND doubts NOT LIKE '%mots-clés%'", (offer_id,)).fetchone()[0],
                self.db.execute("SELECT COUNT(*) FROM (SELECT offer_id FROM matches WHERE offer_id>? GROUP BY offer_id HAVING MIN(doubts LIKE '%mots-clés%')=1)", (offer_id,)).fetchone()[0])

    # --- Suivi --------------------------------------------------------------
    def add_event(self, offer_id: int, day: str, text: str, status: str | None = None) -> dict:
        with self.write() as db:
            new = db.execute("INSERT INTO events (offer_id, day, status, text) VALUES (?,?,?,?)", (offer_id, day, status, text)).lastrowid
        return {"id": new, "day": day, "status": status, "text": text}

    def delete_event(self, event_id: int) -> None:
        with self.write() as db:
            db.execute("DELETE FROM events WHERE id=?", (event_id,))

    def set_due(self, ids: list[int], day: str | None) -> None:
        with self.write() as db:
            db.executemany("UPDATE offers SET due=? WHERE id=?", [(day, i) for i in ids])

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

    def matched(self, everything: bool = False) -> list[dict]:
        """Offres retenues ou suivies (ou toute la base), une ligne par annonce, avec tous les endroits où elle est publiée.

        Le regroupement porte sur toute la base locale : une annonce retenue grâce à un site
        indique aussi les autres sites, même si leur version est moins complète.
        """
        with self.write_lock:
            if self._matched and self._matched[0] == self.version:
                return self._matched[1 + everything]
            version = self.version
        doubts: dict[int, dict] = {}
        for row in self.db.execute("SELECT search_id, offer_id, doubts FROM matches"):
            doubts.setdefault(row["offer_id"], {})[row["search_id"]] = json.loads(row["doubts"])
        events: dict[int, list[dict]] = {}
        for row in self.db.execute("SELECT * FROM events"):
            events.setdefault(row["offer_id"], []).append({k: row[k] for k in ("id", "day", "status", "text")})
        offers = []
        for row in self.db.execute("SELECT * FROM offers"):
            offer = self.offer(row)
            offer["direct"] = offer["raw"].get("direct")
            offer["searches"] = doubts.get(offer["id"], {})
            offer["events"] = events.get(offer["id"], [])
            for key in ("raw", "terms"):
                offer.pop(key)
            offers.append(offer)
        groups = group_duplicates(offers)
        self._matched = (version, [o for o in groups if o["searches"] or o["status"] in TRACKED], groups)
        return self._matched[1 + everything]

    def pending_notifications(self) -> dict[int, list[dict]]:
        known = {i for o in self.matched() if o["status"] != "nouvelle" for i in (o["id"], *(a["id"] for a in o["also"]))}
        out: dict[int, list[dict]] = {}
        for row in self.db.execute("""SELECT m.search_id, o.* FROM matches m JOIN offers o ON o.id=m.offer_id JOIN searches s ON s.id=m.search_id
                WHERE m.notified=0 AND m.doubts NOT LIKE '%mots-clés%' AND s.notify=1 AND o.closed=0 AND o.status='nouvelle' ORDER BY o.posted DESC"""):
            if row["id"] not in known:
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


def _words(offer: dict) -> frozenset[str]:
    """Mots du titre qui identifient le poste : sans contrat, H/F, ville ni mots de liaison."""
    skip = {"de", "du", "des", "la", "le", "les", "en", "et", "un", "une", "d", "l", "a", "au", "aux", "pour", "sur", "e", "h", "f", "s"}
    for spot in geo.parse(offer["location"]):
        if spot.city:
            skip |= set(norm(spot.label).split())
    key = title_key(offer["title"]).split()
    return frozenset(w for w in key if w not in skip) or frozenset(key)


def _same_offer(a: dict, b: dict) -> bool:
    if a["words"] != b["words"]:
        common = len(a["words"] & b["words"])
        # Titres longs légèrement différents d'un site à l'autre.
        if common < 3 or common / len(a["words"] | b["words"]) < 0.75:
            return False
    if a["contracts"] and b["contracts"] and not set(a["contracts"]) & set(b["contracts"]):
        return False
    return _same_company(a["company"], b["company"]) and _same_place(a["location"], b["location"])


def group_duplicates(offers: list[dict]) -> list[dict]:
    """Regroupe une même offre vue sur plusieurs sources. Deux offres d'une même source restent distinctes."""
    offers.sort(key=lambda o: (not o["source"].startswith("site:"), o["id"]))
    by_word: dict[str, list[dict]] = {}
    by_url: dict[str, dict] = {}
    out = []
    for offer in offers:
        offer["also"], offer["words"] = [], _words(offer)
        direct = generic.canonical(offer["direct"]) if offer.get("direct") else None
        near = {id(t): t for w in offer["words"] for t in by_word.get(w, []) if t["source"] != offer["source"]}
        # Le lien d'origine donné par Indeed désigne l'annonce exacte ; sinon titre, entreprise et lieu.
        twins = ([by_url[direct]] if direct in by_url else []) + sorted(
            (t for t in near.values() if _same_offer(t, offer)), key=lambda t: (t["words"] != offer["words"], t["id"]))
        twin = next((t for t in twins if offer["source"] not in {t["source"], *(a["source"] for a in t["also"])}), None)
        if twin is None:
            out.append(offer)
            by_url[generic.canonical(offer["url"])] = offer
            for word in offer["words"]:
                by_word.setdefault(word, []).append(offer)
            continue
        twin["also"].append({k: offer[k] for k in ("id", "source", "url", "posted", "first_seen", "closed", "direct")})
        for search, doubts in offer["searches"].items():
            if search not in twin["searches"] or len(doubts) < len(twin["searches"][search]):
                twin["searches"][search] = doubts
        # Déjà vue, suivie ou masquée ailleurs : une nouvelle parution ne la fait pas réapparaître.
        if twin["status"] == "nouvelle":
            twin["status"] = offer["status"]
        if offer.get("events"):
            twin["events"] = twin["events"] + offer["events"]
        twin["due"] = twin.get("due") or offer.get("due")
        for key in ("posted", "description"):
            twin[key] = twin[key] or offer[key]
        # Retirée d'un site mais encore visible sur un autre : l'offre reste ouverte.
        twin["open"] = twin.get("open") or not offer["closed"]
    for offer in out:
        offer["places"] = _presence(offer)
        offer["closed"] = int(offer["closed"] and not offer.pop("open", False))
        for key in ("words", "direct", "open", "ext_id"):
            offer.pop(key, None)
    return out


def _presence(offer: dict) -> list[dict]:
    """Tous les endroits où l'annonce est publiée, une ligne par site."""
    rows = [{k: o.get(k) for k in ("source", "url", "posted", "first_seen", "closed")} for o in (offer, *offer["also"])]
    known = {generic.canonical(r["url"]) for r in rows}
    if not any(r["source"].startswith("site:") for r in rows):
        for o in (offer, *offer["also"]):
            if str(o.get("direct") or "").startswith(("http://", "https://")) and generic.canonical(o["direct"]) not in known:
                rows.append({"source": "origine", "url": o["direct"], "posted": None, "first_seen": None, "closed": 0})
                break
    return rows
