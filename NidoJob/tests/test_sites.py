import pytest

from app import generic, net, sites
from app.net import Client, FetchError, Robots
from tests.fake_sites import STATE


def analyse(web, path):
    with Client() as client:
        return sites.analyse(client, web.url + path)


def test_accueil_puis_liste_paginee_avec_recherche(web):
    found = analyse(web, "/accueil")
    assert found["kind"] == "page" and found["total"] == 300 and len(found["offers"]) == 6
    assert "{}" in found["config"]["search"]  # 50 pages : la recherche du site est utilisée
    first = found["offers"][0]
    assert first["title"] == "Chef de projet informatique F/H" and first["location"] == "Manche, France"
    assert first["contract"] == "CDI" and first["posted"] == "2026-11-01" and "source=" not in first["id"]


def test_collecte_par_la_recherche_du_site(web):
    found = analyse(web, "/grand/SearchJobs")
    with Client() as client:
        offers, complete, total = sites.collect(client, {"kind": found["kind"], "config": found["config"]}, ["chef projet"])
    assert total == 300 and not complete
    assert sum("Chef de projet" in o["title"] for o in offers) == 30


def test_pagination_lue_en_entier(web, monkeypatch):
    monkeypatch.setattr(sites, "MAX_PAGES", 60)
    with Client() as client:
        offers, complete, total = sites.collect(client, {"kind": "page", "config": {"list_url": web.url + "/grand/SearchJobs"}}, [])
    assert len(offers) == 300 and complete and total == 300


def test_tableau_maison(web):
    found = analyse(web, "/petit/")
    assert [o["title"] for o in found["offers"]][:2] == ["Soudeur (H/F)", "Magasinier cariste (H/F)"]
    assert found["offers"][0]["location"] == "Cherbourg (50)" and found["offers"][0]["contract"] == "CDI"


def test_titre_hors_du_lien(web):
    found = analyse(web, "/boutons/")
    assert [(o["title"], o["location"]) for o in found["offers"]] == [
        ("Vendeur en magasin", "Nantes"), ("Directrice de magasin", "Rennes (35)"), ("Boucher", "Brest")]


def test_donnees_next(web):
    found = analyse(web, "/next/")
    assert [o["title"] for o in found["offers"]] == ["Product Manager", "Backend Engineer", "Designer"]
    assert found["offers"][2]["location"] == "Berlin, Germany"


def test_blog_n_est_pas_une_liste_d_offres(web):
    html = net.httpx.get(web.url + "/blog/", trust_env=False).text
    assert generic.offers_in(html, web.url + "/blog/") == ([], None)


def test_plan_du_site_en_dernier_recours(web):
    found = analyse(web, "/js/")
    assert found["kind"] == "sitemap" and {o["title"] for o in found["offers"]} == {"Offre electricien batiment", "Offre plombier chauffagiste"}
    with Client() as client:
        offer = sites.enrich(client, dict(found["offers"][0]))
    assert offer["title"] == "Électricien bâtiment H/F" and offer["location"] == "Saint-Lô (50)" and offer["contract"] == "CDI"


def test_page_javascript_sans_rien(web, monkeypatch):
    monkeypatch.setattr(generic, "from_sitemaps", lambda *_: [])
    with pytest.raises(FetchError, match="JavaScript"):
        analyse(web, "/js/")


def test_detail_ignore_la_date_future_des_balises(web):
    with Client() as client:
        offer = sites.enrich(client, {"title": "x", "url": web.url + "/grand/JobDetail/x/10000", "location": "Manche, France"})
    assert offer["posted"] is None and offer["location"] == "La Hague, Manche, France" and offer["contract"] == "CDI"


def test_robots_redirection_et_refus(web):
    with Client() as client:
        assert client.fetch(web.url + "/redirige").url.path == "/petit/"
        for path, words in (("/interdit/x", "robots.txt"), ("/petit/?qtvc=1", "robots.txt"), ("/bloque", "403"), ("/absent", "404")):
            with pytest.raises(FetchError, match=words):
                client.fetch(web.url + path)
    rules = Robots("User-agent: Autre\nDisallow: /\n\nUser-agent: *\nDisallow: /a\nAllow: /a/b$\n")
    assert not rules.allows("http://x/a/c") and rules.allows("http://x/a/b") and rules.allows("http://x/")


@pytest.mark.parametrize("url", ["http://127.0.0.1/", "http://192.168.1.1/", "http://[::1]/", "http://169.254.169.254/", "http://localhost:8123/",
                                 "http://172.30.32.2/", "http://[::ffff:10.0.0.1]/", "http://0.0.0.0/", "http://100.64.0.1/"])
def test_reseau_local_refuse(url, monkeypatch):
    monkeypatch.setattr(net, "ALLOW_PRIVATE", False)
    with Client(check_robots=False) as client, pytest.raises(FetchError, match="réseau local|introuvable"):
        client.fetch(url)


def test_autres_protocoles_refuses():
    with Client() as client, pytest.raises(FetchError):
        client.fetch("file:///etc/passwd")


def test_source_vide_conserve_les_offres(web, store):
    from app.engine import Engine
    engine = Engine(store)
    site_id = store.add_site("Petit", web.url, "page", "", {"list_url": web.url + "/petit/"})
    engine.run_site(store.site(site_id))
    assert store.site(site_id)["last_count"] == 5
    STATE["vide"] = True
    try:
        engine.run_site(store.site(site_id))
    finally:
        STATE["vide"] = False
    site = store.site(site_id)
    assert site["status"] == "erreur" and "0 offre" in site["message"] and site["offers"] == 5
    # Une offre retirée est fermée à la deuxième absence seulement.
    STATE["petit"] = 4
    try:
        engine.run_site(store.site(site_id))
        assert store.site(site_id)["offers"] == 5
        engine.run_site(store.site(site_id))
        assert store.site(site_id)["offers"] == 4
    finally:
        STATE["petit"] = 5
