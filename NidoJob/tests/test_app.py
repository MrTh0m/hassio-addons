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
        what, filters, targeted = main.engine.queue.get()
        main.engine.queued.discard(what)
        main.engine.run(what, filters, targeted)


def collect(client, *sources):
    client.post("/api/collect", json={"sources": list(sources) or None})
    drain()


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
    # Rien n'est collecté sans demande : seules les offres de l'aperçu sont dans la photo.
    assert main.engine.queue.empty() and client.get("/api/state").json()["stored"] == 6
    collect(client, f"site:{site}")
    state = client.get("/api/state").json()
    assert state["sites"][0]["status"] == "ok" and state["sites"][0]["total"] == 300 and "config" not in state["sites"][0]
    offers = client.get("/api/offers").json()
    # Un chef de projet sur dix offres, dans la Manche une fois sur quatre, en CDI.
    assert offers and all(o["title"].startswith("Chef de projet") and o["contracts"] == ["CDI"] and o["location"] == "Manche, France" for o in offers)
    # Aucune fiche n'a été ouverte : le critère sur la description reste à vérifier.
    assert all(o["searches"] == {str(search): ["mots-clés"]} for o in offers)
    detail = client.get(f"/api/offers/{offers[0]['id']}").json()
    assert detail["description"] is None and detail["readable"]
    # Ouvrir l'annonce la lit une fois, et la garde.
    read = client.post(f"/api/offers/{offers[0]['id']}/read").json()
    assert "planning" in read["description"] and not read["left"]
    collect(client, f"site:{site}")
    kept = client.get(f"/api/offers/{offers[0]['id']}").json()
    assert "planning" in kept["description"] and not kept["readable"]
    first = next(o for o in client.get("/api/offers").json() if o["id"] == offers[0]["id"])
    assert first["searches"] == {str(search): []} and "La Hague" in first["location"]
    # Le statut choisi survit au passage suivant.
    client.post("/api/offers/status", json={"ids": [offers[0]["id"]], "status": "suivie"})
    collect(client)
    assert next(o for o in client.get("/api/offers").json() if o["id"] == offers[0]["id"])["status"] == "suivie"
    # Modifier la recherche reclasse tout de suite.
    assert client.put(f"/api/searches/{search}", json={**body, "places": [{"type": "departement", "code": "13", "label": "Bouches-du-Rhône (13)"}]}).status_code == 200
    # Seule l'offre suivie reste, hors filtre.
    assert [(o["id"], o["searches"]) for o in client.get("/api/offers").json()] == [(offers[0]["id"], {})]
    preview = client.post("/api/searches/preview", json=body).json()
    # Une seule fiche lue : les autres sont mises de côté, leurs mots-clés étant inconnus.
    assert (preview["count"], preview["blind"]) == (1, len(offers) - 1) and preview["total"] > preview["count"]
    assert client.delete(f"/api/sites/{site}").status_code == 200 and client.get("/api/state").json()["sites"] == []


def test_notifications_seulement_en_automatique(client, web, monkeypatch):
    from tests.fake_sites import STATE
    sent = []
    monkeypatch.setattr(main.engine, "send", lambda title, message, link=None: sent.append((title, message)))
    client.post("/api/searches", json={"name": "Atelier", "titles": ["soudeur", "magasinier", "dessinateur"]})
    STATE["petit"] = 2
    try:
        site, _ = add_site(client, web.url + "/petit/", "Petit")
        collect(client)
        assert client.get("/api/state").json()["sites"][0]["last_count"] == 2 and site
        STATE["petit"] = 3
        collect(client)
        assert sent == []
        STATE["petit"] = 5
        main.engine.run("auto")
        assert len(sent) == 1 and sent[0][0] == "1 nouvelle offre : Atelier" and "Dessinateur" in sent[0][1]
        main.engine.run("auto")
        assert len(sent) == 1
    finally:
        STATE["petit"] = 5


def test_aucune_collecte_automatique_par_defaut(client):
    # Un ancien réglage « every » ne relance rien.
    main.store.set("settings", {"every": 6, "notify_mode": "off"})
    assert client.get("/api/state").json()["settings"]["auto"] == 0


def test_collecte_ciblee_par_les_filtres_choisis(client, web):
    chef = client.post("/api/searches", json={"name": "Chef", "titles": ["chef projet"]}).json()["id"]
    achat = client.post("/api/searches", json={"name": "Achat", "titles": ["acheteur"]}).json()["id"]
    site, _ = add_site(client, web.url + "/grand/SearchJobs", "Grand")
    assert client.get("/api/state").json()["sites"][0]["can_target"]
    client.post("/api/collect", json={"sources": [f"site:{site}"], "filters": [chef], "targeted": [site]})
    drain()
    found = {s["id"]: s for s in client.get("/api/state").json()["searches"]}
    assert found[chef]["total"] == 30 and found[achat]["total"] < 30 and found[chef]["collected"] and not found[achat]["collected"]
    stored = client.get("/api/state").json()["stored"]
    assert stored < 60  # pas toute la liste
    # Modifier un filtre ne relance rien, mais signale qu'il reste à collecter.
    client.put(f"/api/searches/{chef}", json={"name": "Chef", "titles": ["chef projet"], "contracts": ["CDI"]})
    assert next(s for s in client.get("/api/state").json()["searches"] if s["id"] == chef)["collected"]
    client.put(f"/api/searches/{chef}", json={"name": "Chef", "titles": ["comptable"]})
    assert main.engine.queue.empty() and client.get("/api/state").json()["stored"] == stored
    assert not next(s for s in client.get("/api/state").json()["searches"] if s["id"] == chef)["collected"]
    # Sans ciblage, toute la liste est lue.
    collect(client, f"site:{site}")
    assert client.get("/api/state").json()["stored"] == 300


def test_mise_a_jour_d_une_base_existante(tmp_path):
    import sqlite3
    from app.store import Store
    path = str(tmp_path / "ancien.db")
    db = sqlite3.connect(path)
    db.executescript("""CREATE TABLE searches (id INTEGER PRIMARY KEY, name TEXT NOT NULL, data TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
      notify INTEGER NOT NULL DEFAULT 1, created TEXT NOT NULL); INSERT INTO searches VALUES (1,'Ancien','{"titles": ["soudeur"]}',1,1,'2026-12-24');""")
    db.close()
    old = Store(path).searches()[0]
    assert old["titles"] == ["soudeur"] and old["companies"] == [] and old["collected"] is None


def test_annonce_ouverte_qui_ne_remplit_pas_les_criteres(client, web):
    client.post("/api/searches", json={"name": "Mots", "titles": ["soudeur"], "keywords": ["introuvable"]})
    add_site(client, web.url + "/petit/", "Petit")
    offer = client.get("/api/offers").json()[0]
    read = client.post(f"/api/offers/{offer['id']}/read").json()
    assert read["left"] and "atelier" in read["description"] and client.get("/api/offers").json() == []


def test_arret(client, web):
    add_site(client, web.url + "/petit/", "Petit")
    client.post("/api/collect", json={"sources": None})
    assert client.post("/api/collect/stop").status_code == 200
    assert main.engine.queue.empty() and main.engine.cancelled.is_set()
    main.engine.cancelled.clear()


def test_page_collee_puis_suivante(client):
    from tests.test_sites import COLLE
    url = "https://www.exemple.fr/fr/nous-rejoindre"
    client.post("/api/searches", json={"name": "Naval", "titles": ["mécanicien"]})
    key = client.post("/api/analyses/paste", json={"url": url, "html": COLLE}).json()["id"]
    site = client.post("/api/sites", json={"analysis": key, "name": "Exemple"}).json()["id"]
    assert [o["title"] for o in client.get("/api/offers").json()] == ["CDI - Mécanicien naval monteur-ajusteur - F/H"]
    again = COLLE.replace("2026-54913", "2026-60000").replace("Pilotage production", "Achats")
    assert client.post(f"/api/sites/{site}/paste", json={"url": url, "html": again}).json() == {"read": 2, "added": 1}
    collect(client)  # une page collée n'est jamais relue sur le site
    state = client.get("/api/state").json()["sites"][0]
    assert state["status"] == "ok" and state["offers"] == 3
    assert client.post("/api/analyses/paste", json={"url": url, "html": "<p>rien</p>"}).status_code == 400


def test_lecture_d_une_annonce_a_la_demande(client, web):
    client.post("/api/searches", json={"name": "Tout", "exclude": ["zzz"]})
    add_site(client, web.url + "/petit/", "Petit")
    offer = client.get("/api/offers").json()[0]
    assert client.get(f"/api/offers/{offer['id']}").json()["readable"]
    assert "atelier" in client.post(f"/api/offers/{offer['id']}/read").json()["description"]


def test_connecteurs(client, monkeypatch):
    assert not any(n["enabled"] for n in client.get("/api/state").json()["networks"])  # tout est désactivé au départ
    assert client.put("/api/networks/francetravail", json={"enabled": True}).status_code == 404
    calls = []

    def fake(key, term, place):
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
    assert calls == []  # activer un connecteur ne lance rien
    collect(client, "net:indeed")
    assert calls == [("indeed", "développeur", "50")]
    net = next(n for n in client.get("/api/state").json()["networks"] if n["key"] == "indeed")
    assert net["status"] == "ok" and net["last_count"] == 1 and "Tout" in net["message"]
    assert [o["title"] for o in client.get("/api/offers").json()] == ["Développeur Python"]
    main.engine.run("auto")
    assert len(calls) == 1  # délai minimum entre deux passages
    client.post("/api/searches", json={"name": "Panne", "titles": ["panne"]})
    main.engine.run("net:indeed")
    assert next(n for n in client.get("/api/state").json()["networks"] if n["key"] == "indeed")["status"] == "partiel"


def row(i, source, title="Dev Java (H/F)", company="Orange", location="Lannion (22)", **more):
    return {"id": i, "source": source, "title": title, "company": company, "location": location, "url": f"https://x.fr/{i}", "posted": None, "description": None,
            "first_seen": "2026-12-25", "closed": 0, "status": "nouvelle", "contracts": [], "direct": None, "searches": {1: []}, **more}


def places(out, i):
    return [p["source"] for p in next(o for o in out if o["id"] == i)["places"]]


def test_presence_d_une_meme_annonce():
    out = group_duplicates([row(3, "net:indeed", "CDI - Dev Java - F/H", "Orange SA"), row(1, "site:1"), row(2, "site:1"), row(4, "net:indeed", company="Free"),
                            row(5, "net:hellowork", location="Paris"), row(6, "net:hellowork", "Dev Java Lannion H/F")])
    assert sorted(o["id"] for o in out) == [1, 2, 4, 5]
    assert places(out, 1) == ["site:1", "net:indeed", "net:hellowork"] and places(out, 2) == ["site:1"]


def test_presence_titres_proches_et_lien_d_origine():
    long_title = "Ingénieur systèmes embarqués drones navals"
    out = group_duplicates([row(1, "site:1", long_title), row(2, "net:indeed", "Ingénieur systèmes embarqués pour drones navals (H/F)"),
                            row(3, "net:hellowork", "Ingénieur systèmes radio navals")])
    assert places(out, 1) == ["site:1", "net:indeed"] and places(out, 3) == ["net:hellowork"]
    # Titre différent, mais Indeed donne l'adresse de l'annonce d'origine.
    out = group_duplicates([row(1, "site:1", "Soudeur"), row(2, "net:indeed", "Opérateur soudage", direct="https://x.fr/1?utm_source=indeed")])
    assert places(out, 1) == ["site:1", "net:indeed"]
    out = group_duplicates([row(2, "net:indeed", direct="https://autre.fr/poste/9")])
    assert places(out, 2) == ["net:indeed", "origine"]
    # Contrats différents : deux annonces.
    out = group_duplicates([row(1, "site:1", contracts=["CDI"]), row(2, "net:indeed", contracts=["Stage"])])
    assert len(out) == 2


def test_valeurs_refusees(client):
    for body in ({"name": ""}, {"name": "x", "contracts": ["Autre"]}, {"name": "x", "places": [{"type": "region", "code": "999", "label": "?"}]}):
        assert client.post("/api/searches", json=body).status_code == 422
    assert client.put("/api/settings", json={"notify_mode": "ntfy", "notify_url": "file:///x"}).status_code == 422
    assert client.post("/api/collect", json={"sources": ["nimporte"]}).status_code == 422


def test_offre_masquee_retrouvee_ailleurs():
    # Masquée sur un site d'emploi, puis collectée sur le site de l'entreprise : elle reste masquée.
    out = group_duplicates([row(1, "net:indeed", status="ecartee"), row(2, "site:1")])
    assert len(out) == 1 and out[0]["source"] == "site:1" and out[0]["status"] == "ecartee"


def test_offre_masquee_le_reste_apres_une_collecte(client, web):
    client.post("/api/searches", json={"name": "Soudeur", "titles": ["soudeur"]})
    site, _ = add_site(client, web.url + "/petit/", "Petit")
    offer = client.get("/api/offers").json()[0]
    client.post("/api/offers/status", json={"ids": [offer["id"]], "status": "ecartee"})
    collect(client, f"site:{site}")
    assert next(o for o in client.get("/api/offers").json() if o["id"] == offer["id"])["status"] == "ecartee"


def test_suivi(client, web):
    search = client.post("/api/searches", json={"name": "Soudeur", "titles": ["soudeur"]}).json()["id"]
    add_site(client, web.url + "/petit/", "Petit")
    offer = client.get("/api/offers").json()[0]
    assert offer["events"] == [] and offer["due"] is None
    status = lambda value: client.post("/api/offers/status", json={"ids": [offer["id"]], "status": value}).json()["event"]  # noqa: E731
    assert status("vue") is None and status("postulee")["status"] == "postulee"
    assert status("postulee") is None  # Pas de doublon au journal.
    note = client.post("/api/events", json={"offer_id": offer["id"], "day": "2026-12-20", "text": "Réponse reçue"}).json()
    client.post("/api/offers/due", json={"ids": [offer["id"]], "due": "2027-01-04"})
    # Suivie : conservée avec son journal, même sans filtre correspondant.
    client.delete(f"/api/searches/{search}")
    kept = client.get("/api/offers").json()
    assert len(kept) == 1 and kept[0]["searches"] == {} and kept[0]["due"] == "2027-01-04"
    assert [e["text"] or e["status"] for e in kept[0]["events"]] == ["postulee", "Réponse reçue"]
    client.delete(f"/api/events/{note['id']}")
    assert len(client.get("/api/offers").json()[0]["events"]) == 1
    assert client.post("/api/events", json={"offer_id": 9999, "day": "2026-12-20", "text": "x"}).status_code == 404
    assert client.post("/api/events", json={"offer_id": offer["id"], "day": "hier", "text": "x"}).status_code == 422
    assert client.post("/api/events", json={"offer_id": offer["id"], "day": "2026-12-20", "text": "  "}).status_code == 422


def test_recherche_dans_la_liste(client, web):
    client.post("/api/searches", json={"name": "Tout", "titles": ["soudeur", "cariste", "comptable"]})
    add_site(client, web.url + "/petit/", "Petit")
    ids = {o["title"].split()[0]: o["id"] for o in client.get("/api/offers").json()}
    find = lambda text: client.post("/api/offers/find", json={"terms": text.split(", ")}).json()  # noqa: E731
    names = lambda text: {k for k, v in ids.items() if v in find(text)["found"]}  # noqa: E731
    assert names("soudeurs") == {"Soudeur"} and names("CARISTE magasinier") == {"Magasinier"}
    assert names("soud") == set() and names("soud*") == {"Soudeur"}
    assert names("soudeur, cariste") == {"Soudeur", "Magasinier"} and names('"cariste magasinier"') == set()
    # La description compte dès qu'elle est lue ; avant, l'offre est signalée comme non lue.
    assert names("atelier") == set() and ids["Soudeur"] in find("atelier")["unread"]
    client.post(f"/api/offers/{ids['Soudeur']}/read")
    assert names("atelier") == {"Soudeur"} and ids["Soudeur"] not in find("introuvable")["unread"]


def test_flux_rss(client, web):
    client.post("/api/searches", json={"name": "Atelier", "titles": ["soudeur", "magasinier"]})
    site, result = add_site(client, web.url + "/flux/offres.rss", "Boîte")
    assert result["method"] == "Flux RSS « Offres de la boîte »" and result["total"] == 2
    offers = {o["title"]: o for o in client.get("/api/offers").json()}
    assert set(offers) == {"Soudeur F/H", "Magasinier"}
    one, two = offers["Soudeur F/H"], offers["Magasinier"]
    assert (one["location"], one["contracts"], one["posted"]) == ("Cherbourg-en-Cotentin (50)", ["CDD"], "2026-12-24")
    assert (two["location"], two["contracts"]) == ("Caen - Normandie", ["CDI"])
    # Le flux ne donne qu'un extrait : l'annonce est lue à l'ouverture.
    assert client.get(f"/api/offers/{one['id']}").json()["readable"]
    assert "atelier" in client.post(f"/api/offers/{one['id']}/read").json()["description"]
    collect(client, f"site:{site}")
    assert client.get("/api/state").json()["sites"][0]["status"] == "ok"
    assert "atelier" in client.get(f"/api/offers/{one['id']}").json()["description"]


def test_flux_rss_qui_se_vide(client, web):
    """Une offre sortie du flux reste en base, sans être dite retirée du site."""
    client.post("/api/searches", json={"name": "Atelier", "titles": ["soudeur"]})
    site, _ = add_site(client, web.url + "/flux/offres.rss", "Boîte")
    collect(client, f"site:{site}")
    main.store.update_site(site, config={"list_url": web.url + "/flux/offres.rss?dep=99"})
    for _ in range(3):
        collect(client, f"site:{site}")
    assert client.get("/api/state").json()["sites"][0]["status"] == "ok"
    offers = client.get("/api/offers").json()
    assert len(offers) == 1 and not offers[0]["closed"]


def test_flux_rss_trouves_sur_une_page(client, web, monkeypatch):
    _, result = add_site(client, web.url + "/flux/tous-les-flux-rss.aspx", "Boîte")
    assert [f["label"] for f in result["feeds"]] == ["Tout", "Manche (50)", "Vide"] and result["total"] == 2
    _, result = add_site(client, result["feeds"][1]["url"], "Boîte 50")
    assert result["total"] == 1
    from app import sites
    from app.net import Client, FetchError
    with Client() as http:
        # Le flux d'offres est proposé en plus du plan du site, pas celui des actualités. Sans plan du site, il sert de secours.
        found = sites.analyse(http, web.url + "/flux/js")
        assert found["kind"] == "sitemap" and len(found["feeds"]) == 1
        monkeypatch.setattr(sites.generic, "from_sitemaps", lambda *_: [])
        found = sites.analyse(http, web.url + "/flux/js")
        assert found["kind"] == "rss" and [f["label"] for f in found["feeds"]] == ["Offres d'emploi"]
        atom = sites.analyse(http, web.url + "/flux/atom.xml")["offers"]
        assert [(o["title"], o["posted"]) for o in atom] == [("Comptable", "2026-12-10")] and atom[0]["url"].endswith("/petit/offre.php?id=104")
        with pytest.raises(FetchError, match="DTD"):
            sites.analyse(http, web.url + "/flux/bombe.rss")


def test_toute_la_base(client, web):
    client.post("/api/searches", json={"name": "Un seul", "titles": ["soudeur"]})
    add_site(client, web.url + "/petit/", "Petit")
    assert len(client.get("/api/offers").json()) == 1
    everything = client.get("/api/offers?everything=1").json()
    assert len(everything) == 5 and sum(bool(o["searches"]) for o in everything) == 1
    site = client.get("/api/state").json()["sites"][0]
    assert (site["offers"], site["kept"]) == (5, 1)
    find = lambda **more: client.post("/api/offers/find", json={"terms": ["cariste"], **more}).json()["found"]  # noqa: E731
    assert find() == [] and len(find(everything=True)) == 1


def test_cle_du_connecteur_retire_effacee(tmp_path):
    from app.store import Store
    path = str(tmp_path / "ancienne.db")
    Store(path).set("secret:francetravail", {"client_id": "moi", "client_secret": "tres-secret"})
    assert Store(path).get("secret:francetravail") is None


def test_site_a_plusieurs_employeurs(client, web, monkeypatch):
    """Le nom du site n'est pas celui de l'employeur ; il est lu dans la fiche, puis gardé."""
    from app import sites
    monkeypatch.setattr(sites.generic, "BOARDS", {"127.0.0.1"})
    client.post("/api/searches", json={"name": "Atelier", "titles": ["soudeur"]})
    site, _ = add_site(client, web.url + "/petit/", "Portail")
    offer = client.get("/api/offers").json()[0]
    assert offer["company"] is None
    # Le texte n'est pas dans la page : elle n'est jamais demandée.
    detail = client.get(f"/api/offers/{offer['id']}").json()
    assert detail["script"] and not detail["readable"] and not detail["again"]
    assert client.post(f"/api/offers/{offer['id']}/read?again=1").json()["description"] is None


def test_relire_une_annonce(client, web, monkeypatch):
    from app import sites
    client.post("/api/searches", json={"name": "Atelier", "titles": ["soudeur"]})
    add_site(client, web.url + "/petit/", "Petit")
    offer = client.get("/api/offers").json()[0]
    assert not client.get(f"/api/offers/{offer['id']}").json()["again"]
    assert client.post(f"/api/offers/{offer['id']}/read").json()["again"]
    read = sites.generic.read_detail
    monkeypatch.setattr(sites.generic, "read_detail", lambda *a: {**read(*a), "description": "Texte relu"})
    assert client.post(f"/api/offers/{offer['id']}/read").json()["description"] != "Texte relu"
    assert client.post(f"/api/offers/{offer['id']}/read?again=1").json()["description"] == "Texte relu"


def test_extrait_dans_les_mots_cles(client):
    from app.matching import evaluate
    search = {**main.SEARCH_DEFAULT, "keywords": ["python"]}
    offer = {"title": "Ingénieur", "company": None, "excerpt": "Vous codez en Python...", "description": None}
    assert evaluate(search, offer) == []
    assert evaluate(search, {**offer, "excerpt": "Vous codez..."}) == ["mots-clés"]  # la suite est inconnue
    assert evaluate(search, {**offer, "description": "Vous codez en Java"}) is None


def test_anciennes_fiches_france_travail_a_relire(tmp_path):
    from app.store import Store
    path = str(tmp_path / "ancienne.db")
    old = Store(path)
    old.save_offers("site:1", "Portail", [{"id": i, "url": u, "title": "Soudeur", "description": "Aide"} for i, u in enumerate(("https://candidat.francetravail.fr/offres/recherche/detail/1", "https://x.fr/1"))])
    with old.write() as db:
        db.execute("PRAGMA user_version=0")
    assert [(o["description"], o["company"]) for o in Store(path).offers()] == [(None, None), ("Aide", "Portail")]


def test_texte_non_lu_mis_de_cote(client, web):
    """Sans le texte, un mot-clé ne prouve rien : ces offres ne comptent pas comme trouvées."""
    client.post("/api/searches", json={"name": "Atelier", "titles": ["soudeur"], "keywords": ["atelier"]})
    add_site(client, web.url + "/petit/", "Petit")
    state = client.get("/api/state").json()
    assert (state["searches"][0]["total"], state["searches"][0]["fresh"], state["searches"][0]["blind"], state["sites"][0]["kept"]) == (0, 0, 1, 0)
    with main.store.write() as db:
        db.execute("UPDATE matches SET notified=0")
        db.execute("UPDATE searches SET notify=1")
    assert main.store.pending_notifications() == {}
    offer = client.get("/api/offers").json()[0]
    client.post(f"/api/offers/{offer['id']}/read")
    state = client.get("/api/state").json()
    assert (state["searches"][0]["total"], state["searches"][0]["blind"], state["sites"][0]["kept"]) == (1, 0, 1)


def test_progression_et_bilan(client, web):
    client.post("/api/searches", json={"name": "Atelier", "titles": ["soudeur"]})
    one, _ = add_site(client, web.url + "/petit/", "Petit")
    two, _ = add_site(client, web.url + "/public/offres?lieux=50D", "Public")
    seen, real = [], main.engine.store.save_offers

    def spy(source, *args):
        seen.append({**main.engine.progress, "revision": main.engine.revision})
        return real(source, *args)
    main.engine.store.save_offers = spy
    before = main.engine.revision
    try:
        collect(client)
    finally:
        main.engine.store.save_offers = real
    assert [(p["source"], p["index"], p["of"], p["read"], p["saving"], p["waiting"]) for p in seen] == [
        (f"site:{one}", 0, 2, 5, True, [f"site:{two}"]), (f"site:{two}", 1, 2, 58, True, [])]
    # Une source terminée est consultable avant la suivante.
    assert [p["revision"] - before for p in seen] == [0, 1] and seen[1]["total"] == 58
    state = client.get("/api/state").json()
    assert state["revision"] == before + 2 and not state["running"] and not state["stopping"]
    report = state["report"]
    assert (report["read"], report["sources"], report["problems"], report["stopped"]) == (63, 2, [], False) and report["new"] >= 38


def test_bilan_cite_les_sources_en_erreur(client, web):
    site, _ = add_site(client, web.url + "/petit/", "Petit")
    main.store.update_site(site, config={"list_url": web.url + "/nulle-part"})
    collect(client, f"site:{site}")
    assert client.get("/api/state").json()["report"]["problems"] == ["Petit"]
