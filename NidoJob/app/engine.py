"""Passages : lecture des sources, classement, notifications."""

from __future__ import annotations

import json
import logging
import os
import queue
import random
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

import httpx

from . import geo, networks, sites
from .matching import has
from .net import Client, FetchError, Protected, Stopped
from .store import Store, now
from .text import norm

log = logging.getLogger("nidojob")
DETAILS_PER_RUN = 60
# auto = 0 : aucune collecte sans action de l'utilisateur.
SETTINGS = {"auto": 0, "notify_mode": "ha", "notify_service": "", "notify_url": ""}


class Engine:
    def __init__(self, store: Store):
        self.store = store
        self.queue: queue.Queue = queue.Queue()
        self.queued: set[str] = set()
        self.lock = threading.Lock()
        self.state = {"running": False, "step": "", "last_run": store.get("last_run"), "next_run": None}
        self.analyses: dict[str, dict] = {}
        self.stop = threading.Event()
        self.cancelled = threading.Event()

    def start(self) -> None:
        threading.Thread(target=self._work, daemon=True, name="passages").start()
        threading.Thread(target=self._clock, daemon=True, name="horloge").start()

    def settings(self) -> dict:
        return {**SETTINGS, **self.store.get("settings", {})}

    # --- File d'attente -----------------------------------------------------
    def ask(self, what: str = "all", filters: list[int] | None = None, targeted: list[int] | None = None) -> bool:
        """Demande une collecte. `filters` : filtres à utiliser (tous si absent). `targeted` : sites à ne lire que selon ces filtres."""
        with self.lock:
            if what in self.queued:
                return False
            self.queued.add(what)
        self.queue.put((what, filters, targeted or []))
        return True

    def cancel(self) -> None:
        with self.lock:
            while not self.queue.empty():
                self.queue.get_nowait()
            self.queued.clear()
        self.cancelled.set()

    def _clock(self) -> None:
        """Collecte automatique, seulement si l'utilisateur l'a activée dans les réglages."""
        jitter = random.uniform(0, 600)
        while not self.stop.wait(20):
            hours = float(self.settings()["auto"] or 0)
            if not hours:
                self.state["next_run"] = None
                continue
            last = self.store.get("last_run")
            due = datetime.fromisoformat(last) + timedelta(hours=hours, seconds=jitter) if last else datetime.now(timezone.utc)
            self.state["next_run"] = due.isoformat(timespec="seconds")
            if datetime.now(timezone.utc) >= due and not self.state["running"] and self._something():
                jitter = random.uniform(0, 600)
                self.ask("auto")

    def _something(self) -> bool:
        return any(s["enabled"] for s in self.store.sites()) or (any(self.enabled_networks()) and any(s["enabled"] for s in self.store.searches()))

    def _work(self) -> None:
        while not self.stop.is_set():
            what, filters, targeted = self.queue.get()
            with self.lock:
                self.queued.discard(what)
            self.cancelled.clear()
            self.state["running"] = True
            try:
                self.run(what, filters, targeted)
            except Exception:  # noqa: BLE001 : un passage raté ne doit pas arrêter la veille
                log.exception("Passage interrompu")
            finally:
                self.state.update(running=False, step="", last_run=self.store.get("last_run"))

    # --- Collecte -----------------------------------------------------------
    def run(self, what: str = "all", filters: list[int] | None = None, targeted: list[int] | None = None) -> None:
        """« auto », « all » ou une liste de sources : « site:1,net:indeed »."""
        searches = [f for f in self.store.searches() if (f["enabled"] if filters is None else f["id"] in filters)]
        everything = what in ("all", "auto")
        chosen = set(what.split(","))
        for site in self.store.sites():
            # Les pages collées à la main ne se relisent pas toutes seules.
            if site["kind"] != "import" and (site["enabled"] if everything else f"site:{site['id']}" in chosen) and not self.cancelled.is_set():
                self.run_site(site, searches, site["id"] in (targeted or []))
        for name in self.enabled_networks():
            if (everything or f"net:{name}" in chosen) and not self.cancelled.is_set():
                self.run_network(name, searches, force=what != "auto")
        self.store.purge({f"net:{k}": v["last_run"] for k, v in self.network_config().items() if v["last_run"]})
        self.store.set("last_run", now())
        if not self.cancelled.is_set():
            self.store.mark_collected([f["id"] for f in searches])
        if what == "auto":
            self.notify()
        else:
            self.store.mark_notified()  # l'utilisateur est devant l'écran

    def add_offers(self, site_id: int, offers: list[dict]) -> int:
        """Ajoute à la base locale des offres déjà lues (aperçu d'analyse ou page collée)."""
        site = self.store.site(site_id)
        source = f"site:{site_id}"
        ids = self.store.save_offers(source, site["name"], offers)
        self.store.rematch(ids, quiet=True)
        if site["kind"] == "import":
            count = len(self.store.offers("source=? AND closed=0", (source,)))
            self.store.update_site(site_id, status="ok", message=None, last_run=now(), last_count=count, total=count)
        return len(ids)

    def read_offer(self, offer: dict) -> None:
        """Lit la page d'une seule annonce, à la demande."""
        with Client() as client:
            self.store.save_detail(offer["id"], sites.enrich(client, {**offer, **offer["raw"]}))
        self.store.rematch([offer["id"]], quiet=True)

    def paste(self, html: str, url: str) -> str:
        key = uuid.uuid4().hex
        self.analyses[key] = {"done": True, "step": "", "url": url, "at": time.time(), "result": sites.from_paste(html, url)}
        return key

    def _terms(self, source: str, searches: list[dict]) -> list[str]:
        """Mots envoyés à la recherche d'un site trop long à lire en entier."""
        out = []
        for search in searches:
            if self.store.wants(search, source):
                out += [t.replace('"', "").replace("*", "") for t in (search["titles"] or search["keywords"])]
        return list({norm(t): t for t in out}.values())[:10]

    def run_site(self, site: dict, searches: list[dict] | None = None, targeted: bool = False) -> None:
        source, label = f"site:{site['id']}", site["name"]
        searches = self.store.searches() if searches is None else searches
        self.state["step"] = label
        try:
            with Client(stopped=self.cancelled.is_set) as client:
                offers, complete, total = sites.collect(client, site, self._terms(source, searches), targeted)
                before = site["last_count"] or 0
                if not offers and before:
                    raise FetchError(f"0 offre lue, contre {before} à la collecte précédente : la page a peut-être changé. "
                                     "Les offres connues sont conservées.")
                ids = self.store.save_offers(source, label, offers)
                if complete and len(offers) >= before * 0.3:
                    self.store.close_missing(source, ids)
                self._details(client, source, label, searches)
                ids = [o["id"] for o in self.store.offers("source=?", (source,))]
                self.store.rematch(ids, quiet=not site["last_run"])
            note = None if offers else "Aucune offre publiée pour le moment"
            self.store.update_site(site["id"], status="ok", message=note, last_run=now(), last_count=len(offers), total=total)
            log.info("%s : %d offres lues, %d requêtes", label, len(offers), client.requests)
        except Stopped:
            log.info("%s : collecte arrêtée", label)
            self.store.update_site(site["id"], message="Collecte arrêtée avant la fin : les offres connues sont conservées")
        except FetchError as err:
            log.warning("%s : %s", label, err)
            self.store.update_site(site["id"], status="erreur", message=str(err), last_run=now())
        except Exception as err:  # noqa: BLE001 : une page inattendue ne bloque pas les autres sites
            log.exception("%s", label)
            self.store.update_site(site["id"], status="erreur", message=f"Lecture impossible ({type(err).__name__})", last_run=now())

    def _details(self, client: Client, source: str, label: str, searches: list[dict]) -> None:
        """Lit la page des offres qui intéressent une recherche et dont il manque des informations."""
        searches = [s for s in searches if self.store.wants(s, source)]
        done = 0
        for offer in self.store.offers("source=? AND closed=0 AND detailed=0 AND status!='ecartee' ORDER BY id DESC", (source,)):
            if done >= DETAILS_PER_RUN:
                break
            if not any(self._worth(s, offer) for s in searches):
                continue
            if offer["description"] and not offer["raw"].get("detail"):
                continue
            done += 1
            self.state["step"] = f"{label} : lecture des offres retenues ({done})"
            raw = offer["raw"]
            try:
                self.store.save_detail(offer["id"], sites.enrich(client, {**offer, **raw}))
            except Stopped:
                break
            except FetchError as err:
                log.info("%s : %s", offer["url"], err)
                if "introuvable" in str(err):
                    self.store.save_detail(offer["id"], None)

    @staticmethod
    def _worth(search: dict, offer: dict) -> bool:
        words = norm(offer["title"]).split()
        if search["titles"] and not any(has(t, words) for t in search["titles"]):
            return False
        if any(has(t, words) for t in search["exclude"]):
            return False
        company = norm(offer.get("company")).split()
        if search["companies"] and company and not any(has(c, company) for c in search["companies"]):
            return False
        if search["places"] and offer["location"]:
            spots = geo.parse(offer["location"])
            return any(geo.place_match(p, spots) != geo.NO for p in search["places"])
        return True

    # --- Sites d'emploi -----------------------------------------------------
    def network_config(self) -> dict:
        saved = self.store.get("networks", {})
        return {key: {"enabled": False, "status": "attente", "message": None, "last_run": None, "last_count": None, **saved.get(key, {})}
                for key in networks.NETWORKS}

    def enabled_networks(self) -> list[str]:
        return [k for k, v in self.network_config().items() if v["enabled"]]

    def update_network(self, key: str, **values) -> None:
        with self.lock:
            saved = self.store.get("networks", {})
            saved[key] = {**saved.get(key, {}), **values}
            self.store.set("networks", saved)

    def run_network(self, key: str, searches: list[dict], force: bool = False) -> None:
        info, config = networks.NETWORKS[key], self.network_config()[key]
        if not force and config["last_run"]:
            # Un minimum entre deux passages, même si l'intervalle général est plus court.
            if datetime.now(timezone.utc) - datetime.fromisoformat(config["last_run"]) < timedelta(hours=info["hours"] - 0.5):
                return
        searches = [s for s in searches if self.store.wants(s, f"net:{key}")]
        asked: dict[tuple, tuple] = {}
        skipped = []
        for search in searches:
            found = networks.queries(search)
            if not found:
                skipped.append(search["name"])
            for term, place in found:
                asked.setdefault((norm(term), json.dumps(place, sort_keys=True)), (term, place))
        if not searches or not asked:
            self.update_network(key, status="attente", message="Aucun filtre avec un titre, un mot-clé ou une entreprise à lui envoyer")
            return
        count, errors, ids = 0, [], []
        with Client() as client:
            for index, (term, place) in enumerate(asked.values()):
                if self.cancelled.is_set():
                    errors.append("Collecte arrêtée avant la fin")
                    break
                self.state["step"] = f"{info['name']} : {term} ({index + 1}/{len(asked)})"
                if index and info["engine"] == "jobspy":
                    time.sleep(random.uniform(4, 9) * (3 if key == "linkedin" else 1))
                try:
                    offers = networks.run(client, key, term, place, self.store.get(f"secret:{key}", {}))
                    count += len(offers)
                    ids += self.store.save_offers(f"net:{key}", None, offers, term)
                except FetchError as err:
                    errors.append(str(err))
                    if "refusé" in str(err) or "trop de requêtes" in str(err) or "identifiant" in str(err):
                        break
                except Exception as err:  # noqa: BLE001
                    log.exception("%s", info["name"])
                    errors.append(f"Réponse inattendue ({type(err).__name__})")
        self.store.rematch(list(set(ids)), quiet=not config["last_run"])
        message = errors[0] if errors else (f"Filtre sans titre, mot-clé ni entreprise ignoré : {', '.join(skipped)}" if skipped else None)
        self.update_network(key, status="erreur" if errors and not count else "partiel" if errors else "ok", message=message,
                            last_run=now(), last_count=count)
        log.info("%s : %d offres lues, %d requêtes", info["name"], count, len(asked))

    # --- Analyse d'une adresse ----------------------------------------------
    def analyse(self, url: str) -> str:
        key = uuid.uuid4().hex
        job = self.analyses[key] = {"done": False, "step": "Connexion", "url": url, "at": time.time()}
        for old in [k for k, v in self.analyses.items() if time.time() - v["at"] > 3600]:
            self.analyses.pop(old, None)

        def work():
            try:
                with Client() as client:
                    job["result"] = sites.analyse(client, url, lambda step: job.update(step=step))
            except FetchError as err:
                job["error"] = str(err)
                job["protected"] = isinstance(err, Protected)
            except Exception as err:  # noqa: BLE001
                log.exception("Analyse de %s", url)
                job["error"] = f"Analyse impossible ({type(err).__name__})"
            job["done"] = True
        threading.Thread(target=work, daemon=True).start()
        return key

    # --- Notifications ------------------------------------------------------
    def notify(self) -> None:
        pending = self.store.pending_notifications()
        if pending:
            names = {s["id"]: s["name"] for s in self.store.searches()}
            for search_id, offers in pending.items():
                count = len(offers)
                title = f"{count} nouvelle{'s' if count > 1 else ''} offre{'s' if count > 1 else ''} : {names.get(search_id, '')}"
                lines = [" · ".join(x for x in (o["title"], o["company"], o["location"]) if x) for o in offers[:8]]
                if count > 8:
                    lines.append(f"et {count - 8} autres")
                try:
                    self.send(title, "\n".join(lines), offers[0]["url"] if count == 1 else None)
                except FetchError as err:
                    log.warning("Notification : %s", err)
                    self.store.set("notify_error", str(err))
                    return
        self.store.mark_notified()
        self.store.set("notify_error", None)

    def send(self, title: str, message: str, link: str | None = None) -> None:
        settings = self.settings()
        mode = settings["notify_mode"]
        try:
            if mode == "ha":
                token = os.environ.get("SUPERVISOR_TOKEN")
                if not token:
                    return
                service = settings["notify_service"]
                path = f"notify/{service}" if service else "persistent_notification/create"
                body = {"title": title, "message": message}
                if service and link:
                    body["data"] = {"url": link, "clickAction": link}
                response = httpx.post(f"http://supervisor/core/api/services/{path}", json=body, timeout=15, trust_env=False,
                                      headers={"Authorization": f"Bearer {token}"})
            elif mode == "ntfy" and settings["notify_url"]:
                from email.header import Header
                headers = {"Title": Header(title, "utf-8", maxlinelen=10000).encode()}
                if link:
                    headers["Click"] = link
                response = httpx.post(settings["notify_url"], content=message.encode(), headers=headers, timeout=15, trust_env=False)
            elif mode == "webhook" and settings["notify_url"]:
                response = httpx.post(settings["notify_url"], json={"title": title, "message": message, "url": link}, timeout=15, trust_env=False)
            else:
                return
        except httpx.HTTPError as err:
            raise FetchError(f"envoi impossible ({type(err).__name__})") from err
        if response.status_code >= 400:
            raise FetchError(f"envoi refusé (code {response.status_code})")

    def ha_services(self) -> list[str]:
        token = os.environ.get("SUPERVISOR_TOKEN")
        if not token:
            return []
        try:
            data = httpx.get("http://supervisor/core/api/services", timeout=10, trust_env=False,
                             headers={"Authorization": f"Bearer {token}"}).json()
            services = next((d["services"] for d in data if d["domain"] == "notify"), {})
            return sorted(s for s in services if s not in ("send_message", "persistent_notification"))
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            return []
