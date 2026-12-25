from datetime import date, timedelta

import pytest

from app import geo
from app.matching import evaluate, has
from app.store import SEARCH_DEFAULT
from app.text import contract_of, norm, parse_date, title_key

CHERBOURG = next(p for p in geo.suggest("cherbourg") if p["type"] == "commune")
MANCHE = {"type": "departement", "code": "50", "label": "Manche (50)"}


def search(**values):
    return {**SEARCH_DEFAULT, **values}


def offer(title="Chef de projet IT F/H", **values):
    return {"title": title, "company": "Acme", "location": "La Hague, Manche", "contracts": ["CDI"], "remote": False, "posted": None,
            "description": None, "terms": [], **values}


@pytest.mark.parametrize("term,title,expected", [
    ("chef projet", "Chef de projet IT", True), ("projet chef", "Chef de projet IT", True), ('"chef de projet"', "Chef de projet IT", True),
    ('"chef projet"', "Chef de projet IT", False), ("développeur", "Developpeurs Python", True), ("dévelop*", "Développeuse", True),
    ("IT", "Titulaire", False), ("data", "Database admin", False), ("c++", "Ingénieur C++", True), ("c++", "Ingénieur C", False),
    ("c#", "Développeur C# .NET", True), ("chargé", "Chargé(e) de mission", True), ("", "Dev", False)])
def test_mots(term, title, expected):
    assert has(term, norm(title).split()) is expected


def test_titre_et_exclusion():
    assert evaluate(search(titles=["chef projet", "acheteur"]), offer()) == []
    assert evaluate(search(titles=["acheteur"]), offer()) is None
    assert evaluate(search(exclude=["IT"]), offer()) is None
    assert evaluate(search(exclude=["acme"]), offer()) is None


def test_mots_cles():
    s = search(keywords=["python"])
    assert evaluate(s, offer(description="Du Python")) == []
    assert evaluate(s, offer(description="Du Java")) is None
    assert evaluate(s, offer()) == ["mots-clés"]
    assert evaluate(s, offer(terms=["python"])) == []


def test_contrat():
    assert evaluate(search(contracts=["CDI"]), offer()) == []
    assert evaluate(search(contracts=["Stage"]), offer()) is None
    assert evaluate(search(contracts=["Stage"]), offer(contracts=[])) == ["contrat"]


@pytest.mark.parametrize("place,location,expected", [
    (MANCHE, "Manche, France", []), (MANCHE, "Cherbourg-en-Cotentin - 50", []), (MANCHE, "Paris", None), (MANCHE, "Normandie", ["lieu"]),
    (MANCHE, "Plusieurs sites", ["lieu"]), (MANCHE, None, ["lieu"]), (MANCHE, "Berlin, Germany", None), (MANCHE, "Paris / Saint-Lô", []),
    (CHERBOURG, "La Hague, Manche", []), (CHERBOURG, "Manche, France", ["lieu"]), (CHERBOURG, "Avranches (50)", None), (CHERBOURG, "Gard, France", None),
    ({"type": "region", "code": "11", "label": "IDF"}, "Montigny-le-Bretonneux (78)", []), ({"type": "region", "code": "11", "label": "IDF"}, "La Défense", []),
    ({"type": "pays", "code": "FR", "label": "France"}, "Lyon", []), ({"type": "pays", "code": "FR", "label": "France"}, "London", None)])
def test_lieu(place, location, expected):
    assert evaluate(search(places=[place]), offer(location=location)) == expected


def test_teletravail_accepte_partout():
    s = search(places=[MANCHE], remote=True)
    assert evaluate(s, offer(location="Lyon", remote=True)) == [] and evaluate(s, offer(location="Lyon")) is None
    assert geo.is_remote("Full remote") and geo.is_remote("Télétravail 100%") and not geo.is_remote("Télétravail partiel") and not geo.is_remote("Hybrid remote")


def test_age():
    old = (date.today() - timedelta(days=40)).isoformat()
    assert evaluate(search(max_age=30), offer(posted=old)) is None and evaluate(search(max_age=30), offer()) == []


def test_textes():
    assert parse_date("Publiée 10-déc.-2026") == "2026-12-10" and parse_date("Lundi, juin 1, 2026") == "2026-06-01"
    assert parse_date("n'importe quoi") is None and parse_date("31/02/2026") is None
    assert contract_of(None, "Alternance - Assistant RH") == ["Alternance"] and contract_of("Contrat à durée déterminée") == ["CDD"]
    assert contract_of("Contrat à durée indéterminée") == ["CDI"] and contract_of(None, "Dev", "CDI ou CDD") == []
    assert title_key("Chef de projet (H/F)") == title_key("Chef de projet F/H")


def test_grandes_villes_bien_placees():
    for name, dep, lat, lon in (("Paris", "75", 48.86, 2.35), ("Marseille", "13", 43.3, 5.37), ("Cherbourg-en-Cotentin", "50", 49.63, -1.62), ("La Hague", "50", 49.63, -1.85),
                                ("Saint-Denis", "93", 48.94, 2.36), ("Lille", "59", 50.63, 3.06), ("Ajaccio", "2A", 41.93, 8.74)):
        spot = geo.parse(name)[0]
        assert spot.dep == dep and geo.distance(spot.lat, spot.lon, lat, lon) < 12, name


def test_entreprise():
    s = search(companies=["naval exemple"])
    assert evaluate(s, offer(company="Naval Exemple SA")) == [] and evaluate(s, offer(company="Autre")) is None
    assert evaluate(s, offer(company=None)) == ["entreprise"]


def test_requetes_avec_entreprise():
    from app.networks import queries
    assert queries(search(companies=["Acme"])) == [("Acme", None)]
    assert queries(search(companies=["Acme"], titles=["soudeur"], places=[MANCHE])) == [("soudeur Acme", MANCHE)]
    assert queries(search(titles=["soudeur"])) == [("soudeur", None)] and queries(search()) == []
