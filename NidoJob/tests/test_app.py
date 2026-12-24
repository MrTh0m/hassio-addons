import time

import pytest
from fastapi.testclient import TestClient

from app import main, networks
from app.net import FetchError
from app.store import group_duplicates

HEAD = {"X-NidoJob": "1"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DATA", tmp_path)
    with TestClient(main.app, headers=HEAD) as c:
        assert c.post("/api/login", json={"password": "motdepasse-test"}).status_code == 200
        yield c


def drain():
    while not main.engine.queue.empty():
        what = main.engine.queue.get()
        main.engine.queued.discard(what)
        main.engine.run(what)


def add_site(client, url, name):
    key = client.post("/api/analyses", json={"url": url}).json()["id"]
    for _ in range(200):
        job = client.get(f"/api/analyses/{key}").json()
        if job["done"]:
            break
        time.sleep(0.05)
    assert not job["error"], job
    return client.post("/api/sites", json={"analysis": key, "name": name}).json()["id"], job["result"]


def test_acces():
    with TestClient(main.app) as c:
        assert c.get("/api/state").status_code == 401
        assert c.post("/api/login", json={"password": "motdepasse-test"}).status_code == 403  # sans l'en-tête de l'application
        assert c.post("/api/login", json={"password": "non"}, headers=HEAD).status_code == 401
        assert c.get("/").status_code == 200 and "default-src 'none'" in c.get("/").headers["content-security-policy"]
    main._failures.clear()


def test_addon_n_accepte_que_ingress(monkeypatch):
    monkeypatch.setattr(main, "ADDON", True)
    with TestClient(main.app, client=("172.30.32.2", 1)) as c:
        assert c.get("/api/state").status_code == 200
    with TestClient(main.app, client=("192.168.1.50", 1)) as c:
        assert c.get("/api/state").status_code == 403 and c.get("/").status_code == 403


def test_parcours_complet(client, web):
    body = {"name": "IT Manche", "titles": ["chef projet"], "keywords": ["python", "planning"], "places": [{"type": "departement", "code": "50", "label": "Manche (50)"}],
            "contracts": ["CDI"], "exclude": ["senior"]}
    search = client.post("/api/searches", json=body).json()["id"]
    site, result = add_site(client, web.url + "/accueil", "Grand Groupe")
    assert result["total"] == 300 and result["read"] == 6
    drain()
    state = client.get("/api/state").json()
    assert state["sites"][0]["status"] == "ok" and state["sites"][0]["total"] == 300 and "config" not in state["sites"][0]
    offers = client.get("/api/offers").json()
    # Un chef de projet sur dix offres, dans la Manche une fois sur quatre, en CDI.
    assert offers and all(o["title"].startswith("Chef de projet") and o["contracts"] == ["CDI"] and "La Hague" in o["location"] for o in offers)
    assert all(o["searches"] == {str(search): []} for o in offers)
    assert "planning" in client.get(f"/api/offers/{offers[0]['id']}").json()["description"]
    # Le statut choisi survit au passage suivant.
    client.post("/api/offers/status", json={"ids": [offers[0]["id"]], "status": "suivie"})
    client.post(f"/api/run/site:{site}")
    drain()
    assert next(o for o in client.get("/api/offers").json() if o["id"] == offers[0]["id"])["status"] == "suivie"
    # Modifier la recherche reclasse tout de suite.
    assert client.put(f"/api/searches/{search}", json={**body, "places": [{"type": "departement", "code": "13", "label": "Bouches-du-Rhône (13)"}]}).status_code == 200
    assert client.get("/api/offers").json() == []
    preview = client.post("/api/searches/preview", json=body).json()
    assert preview["count"] == len(offers) and preview["total"] > preview["count"]
    assert client.delete(f"/api/sites/{site}").status_code == 200 and client.get("/api/state").json()["sites"] == []


def test_notifications(client, web, monkeypatch):
    sent = []
    monkeypatch.setattr(main.engine, "send", lambda title, message, link=None: sent.append((title, message)))
    client.post("/api/searches", json={"name": "Atelier", "titles": ["soudeur", "magasinier"]})
    from tests.fake_sites import STATE
    STATE["petit"] = 1
    try:
        from app import sites
        monkeypatch.setattr(sites, "analyse", lambda *_: {"kind": "page", "method": "", "config": {"list_url": web.url + "/petit/"}, "offers": [], "total": 0,
                                                         "company": "", "warning": None, "complete": True})
        add_site(client, web.url + "/petit/", "Petit")
        drain()
        assert sent == []  # première lecture : pas d'avalanche
        STATE["petit"] = 5
        main.engine.run("all")
        assert len(sent) == 1 and "1 nouvelle offre : Atelier" == sent[0][0] and "Magasinier" in sent[0][1]
        main.engine.run("all")
        assert len(sent) == 1
    finally:
        STATE["petit"] = 5


def test_connecteurs(client, monkeypatch):
    assert not any(n["enabled"] for n in client.get("/api/state").json()["networks"])  # tout est désactivé au départ
    assert client.put("/api/networks/francetravail", json={"enabled": True}).status_code == 400
    client.put("/api/networks/francetravail", json={"client_id": "moi", "client_secret": "tres-secret"})
    assert "tres-secret" not in client.get("/api/state").text
    calls = []

    def fake(_client, key, term, place, _credentials):
        calls.append((key, term, place and place["code"]))
        if term == "panne":
            raise FetchError("Indeed : accès refusé par le site")
        return [{"id": "1", "url": "https://exemple.fr/1", "title": "Développeur Python", "company": "Acme", "location": "Saint-Lô (50)", "description": "CDI"}]
    monkeypatch.setattr(networks, "run", fake)
    monkeypatch.setattr("app.engine.time.sleep", lambda _: None)
    place = {"type": "departement", "code": "50", "label": "Manche (50)"}
    client.post("/api/searches", json={"name": "Dev", "titles": ["développeur"], "places": [place]})
    client.post("/api/searches", json={"name": "Tout", "places": [place], "sites": []})
    client.put("/api/networks/indeed", json={"enabled": True})
    drain()
    assert calls == [("indeed", "développeur", "50")]
    net = next(n for n in client.get("/api/state").json()["networks"] if n["key"] == "indeed")
    assert net["status"] == "ok" and net["last_count"] == 1 and "Tout" in net["message"]
    assert [o["title"] for o in client.get("/api/offers").json()] == ["Développeur Python"]
    main.engine.run("all")
    assert len(calls) == 1  # délai minimum entre deux passages
    client.post("/api/searches", json={"name": "Panne", "titles": ["panne"]})
    main.engine.run("net:indeed")
    assert next(n for n in client.get("/api/state").json()["networks"] if n["key"] == "indeed")["status"] == "partiel"


def test_france_travail():
    class Api:
        def json(self, url, method="GET", **kw):
            if "access_token" in url:
                return {"access_token": "t", "expires_in": 1499}
            assert kw["params"]["commune"] == "50129" and kw["params"]["distance"] == "30" and kw["headers"]["Authorization"] == "Bearer t"
            return {"resultats": [{"id": "9", "intitule": "Soudeur", "lieuTravail": {"libelle": "50 - CHERBOURG EN COTENTIN"}, "typeContrat": "MIS",
                                   "dateCreation": "2026-12-20T10:00:00.000Z", "description": "Atelier"}]}
    from app import geo
    place = next(p for p in geo.suggest("cherbourg") if p["type"] == "commune")
    offer = networks.run(Api(), "francetravail", "soudeur", place, {"client_id": "a", "client_secret": "b"})[0]
    assert offer["contract"] == "Intérim" and offer["url"].endswith("/detail/9") and offer["posted"] == "2026-12-20"


def test_doublons():
    def row(i, source, title="Dev (H/F)", company="Orange", location="Lannion (22)"):
        return {"id": i, "source": source, "title": title, "company": company, "location": location, "url": "u", "posted": None, "description": None, "searches": {1: []}}
    out = group_duplicates([row(3, "net:indeed", "Dev F/H", "Orange SA"), row(1, "site:1"), row(2, "site:1"), row(4, "net:indeed", company="Free"),
                            row(5, "net:hellowork", location="Paris")])
    assert sorted((o["id"], len(o["also"])) for o in out) == [(1, 1), (2, 0), (4, 0), (5, 0)]


def test_valeurs_refusees(client):
    for body in ({"name": ""}, {"name": "x", "contracts": ["Autre"]}, {"name": "x", "places": [{"type": "region", "code": "999", "label": "?"}]}):
        assert client.post("/api/searches", json=body).status_code == 422
    assert client.put("/api/settings", json={"notify_mode": "ntfy", "notify_url": "file:///x"}).status_code == 422
    assert client.post("/api/run/nimporte").status_code == 404
