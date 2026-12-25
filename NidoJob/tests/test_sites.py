import pytest

from app import generic, net, sites
from app.text import contracts_in
from app.net import Client, FetchError, Robots
from tests.fake_sites import STATE


def analyse(web, path):
    with Client() as client:
        return sites.analyse(client, web.url + path)


def test_accueil_puis_liste_paginee_avec_recherche(web, monkeypatch):
    monkeypatch.setattr(sites, "MAX_PAGES", 40)
    found = analyse(web, "/accueil")
    assert found["kind"] == "page" and found["total"] == 300 and len(found["offers"]) == 6
    assert "{}" in found["config"]["search"]  # 50 pages : la recherche du site est utilisée
    first = found["offers"][0]
    assert first["title"] == "Chef de projet informatique F/H" and first["location"] == "Manche, France"
    assert first["contract"] == "CDI" and first["posted"] == "2026-11-01" and "source=" not in first["id"]


def test_collecte_par_la_recherche_du_site(web, monkeypatch):
    monkeypatch.setattr(sites, "MAX_PAGES", 40)
    found = analyse(web, "/grand/SearchJobs")
    with Client() as client:
        offers, complete, total = sites.collect(client, {"kind": found["kind"], "config": found["config"]}, ["chef projet"])
    assert total == 300 and not complete
    assert sum("Chef de projet" in o["title"] for o in offers) == 30


def test_pagination_lue_en_entier(web):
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


def test_site_protege_annonce_clairement(web):
    with pytest.raises(FetchError, match="protégé contre la lecture automatique"):
        analyse(web, "/protege/")
    assert not generic.is_challenge('<html><head><title>Emploi</title><script src="/app.js"></script></head><body><div id="root"></div></body></html>')
    assert generic.is_challenge("<html><head><title>Just a moment...</title></head><body></body></html>")


def test_references_melangees(web):
    found = analyse(web, "/protege/liste")
    assert len(found["offers"]) == 3 and not found["complete"]
    assert [contracts_in(o["title"]) for o in found["offers"]] == [["Stage"], ["CDI"], ["CDI"]]


COLLE = """<html><body><!--StartFragment--><a href="https://www.exemple.fr/fr/presse">Presse</a><a href="https://www.exemple.fr/fr/talents/login">Espace candidat</a><p>2 résultats sur 602</p>
<div class="card-type type-job"><h3><a href="https://www.exemple.fr/fr/talents/offer/2026-54913" title="Voir plus"> STAGE - Pilotage production (Centre d'Essais) - H/F</a></h3><p>Qualité et progrès</p>
<p><span>Type de contrat</span> Stagiaire </p><p><span>Localisation du contrat</span> France, Nantes </p></div>
<div class="card-type type-job"><h3><a href="https://www.exemple.fr/fr/talents/offer/P2027-000140-1" title="Voir plus">CDI - Mécanicien naval monteur-ajusteur - F/H</a></h3><p>Production</p>
<p><span>Type de contrat</span> CDI </p><p><span>Localisation du contrat</span> France, Cherbourg-en-Cotentin </p></div>
<a href="https://www.exemple.fr/fr/nous-rejoindre?page=1">Page suivante</a><!--EndFragment--></body></html>"""


def test_page_collee():
    found = sites.from_paste(COLLE, "www.exemple.fr/fr/nous-rejoindre")
    assert [(o["title"], o["location"], contracts_in(o["contract"])) for o in found["offers"]] == [
        ("STAGE - Pilotage production (Centre d'Essais) - H/F", "France, Nantes", ["Stage"]),
        ("CDI - Mécanicien naval monteur-ajusteur - F/H", "France, Cherbourg-en-Cotentin", ["CDI"])]
    assert found["kind"] == "import" and generic.total_in(generic.soup_of(COLLE)) == 602
    with pytest.raises(FetchError, match="Aucune offre reconnue"):
        sites.from_paste("<p>Bonjour</p>", "https://www.exemple.fr")


def test_arret_demande(web):
    seen = []
    with Client(stopped=lambda: len(seen) >= 3 or bool(seen.append(1))) as client, pytest.raises(net.Stopped):
        sites.collect(client, {"kind": "page", "config": {"list_url": web.url + "/grand/SearchJobs"}}, [])


@pytest.mark.parametrize("panne, lues, complete", [("", 58, True), ("&panne=1", 40, False)])
def test_offres_suivantes(web, panne, lues, complete):
    with Client() as client:
        found = sites.analyse(client, web.url + "/public/offres?lieux=50D" + panne)
        assert found["total"] == 58 and not found["complete"]
        offers, done, total = sites.collect(client, found, [])
    assert (len(offers), done, total) == (lues, complete, 58)


FICHE = """<html><body><a href="/aide">Aide</a><h1>Tech Lead Automatisme H/F</h1>
<div {scope}><p itemprop="title">Tech Lead Automatisme H/F</p><p>50 - Cherbourg-en-Cotentin</p><a href="/postuler">Postuler à l'offre Tech Lead Automatisme H/F</a>
<ul><li>Ajouter cette offre à ma sélection Offre ajoutée à ma sélection</li><li>Envoyer à un ami</li><li>Imprimer</li><li></li></ul><button>Signaler cette offre</button>
<div {desc}><p>Vous encadrez une équipe de quatre automaticiens et vous imprimez votre style aux projets.</p><p>Postuler suppose une habilitation.</p></div>
<p>Type de contrat : CDI</p><p>Salaire : 45 000 euros</p>
<div itemprop="hiringOrganization" itemscope><span itemprop="name">Atelier du Nord</span></div></div>
<h2>D'autres offres peuvent vous intéresser :</h2><ul class="autres">
<li><a href="/offres/recherche/detail/217AAAA">Ingénieur nucléaire F/H</a> (déjà vu) <p>Python exigé</p></li><li><a href="/offres/recherche/detail/217BBBB">Soudeur H/F</a></li></ul></body></html>"""


@pytest.mark.parametrize("micro", [True, False])
def test_fiche_sans_boutons_ni_autres_offres(micro):
    html = FICHE.format(scope='itemscope itemtype="http://schema.org/JobPosting"' if micro else "", desc='itemprop="description"' if micro else "")
    detail = generic.read_detail(html, "https://emploi.exemple.fr/offres/recherche/detail/217WXYZ")
    text = detail["description"]
    assert "quatre automaticiens" in text and "suppose une habilitation" in text and "45 000" in text
    for noise in ("nucléaire", "Python", "Soudeur", "sélection", "ami", "Signaler", "Aide", "D'autres offres", "Tech Lead"):
        assert noise not in text, noise
    assert "\n-\n" not in text and detail["contract"] == "CDI"
    if micro:
        assert text.startswith("Vous encadrez") and detail["company"] == "Atelier du Nord"


def test_liste_france_travail():
    """Cartes telles que le site les publie : employeur, lieu et extrait."""
    card = """<li class="result" data-id-offre="{0}"><a class="media" href="/offres/recherche/detail/{0}" title="{1}"><div class="media-left"><span class="deja-vu sr-only">(déjà vu)</span></div>
<div class="media-body"><h2 class="t4 media-heading">\n{1}\n</h2><p class="subtext">\n{2} - <span>50 - Cherbourg-en-Cotentin</span></p><p class="description">{3}</p>
<p class="contrat visible-xs-inline-block">CDI\n - Non renseigné</p><p class="date">\nPublié il y a 2 jours\n</p></div><div class="media-right"><p class="contrat">CDI<br/>Non renseigné</p></div></a></li>"""
    text = "Au sein du pôle technique, vous prenez en charge la configuration des interfaces du projet, avec Python..."
    html = "<ul>" + "".join(card.format(*row) for row in (("217AAAA", "Ingénieur configuration F/H", "Atelier-Nord\n", text), ("9687238", "Tech Lead H/F", "", text), ("217CCCC", "Technicien réseau H/F", "Boîte & Cie", "Court"))) + "</ul>"
    offers, _ = generic.offers_in(html, "https://candidat.francetravail.fr/offres/recherche?lieux=50D")
    assert [o["title"] for o in offers] == ["Ingénieur configuration F/H", "Tech Lead H/F", "Technicien réseau H/F"]
    assert [o["company"] for o in offers] == ["Atelier-Nord", None, "Boîte & Cie"]
    assert offers[0]["excerpt"] == text and offers[2]["excerpt"] is None
    assert all(o["location"] == "50 - Cherbourg-en-Cotentin" and contracts_in(o["contract"]) == ["CDI"] and o["posted"] for o in offers)


def test_fiche_avec_une_seule_suggestion():
    page = '<h1>Soudeur H/F</h1><p>Vous soudez des tuyaux en atelier.</p><h2>D\'autres offres</h2><ul><li class="result"><a href="/offres/detail/217AAAA"><h3>Officier de sécurité F/H</h3><p>Un tout autre métier.</p></a></li></ul><a href="#">Afficher plus d\'offres</a>'
    text = generic.read_detail(f"<html><body>{page}</body></html>", "https://emploi.exemple.fr/offres/detail/217WXYZ")["description"]
    assert text == "Vous soudez des tuyaux en atelier."
