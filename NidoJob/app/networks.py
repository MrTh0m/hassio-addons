"""Sites d'emploi : Indeed, HelloWork et LinkedIn par JobSpy, France Travail par son API."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time

from .net import Client, FetchError
from .text import html_to_text, parse_date

NETWORKS = {
    "indeed": {"name": "Indeed", "engine": "jobspy", "hours": 6,
               "note": "Lecture non officielle : peut s'interrompre si le site change."},
    "hellowork": {"name": "HelloWork", "engine": "jobspy", "hours": 6,
                  "note": "Lecture non officielle : peut s'interrompre si le site change."},
    "linkedin": {"name": "LinkedIn", "engine": "jobspy", "hours": 12,
                 "note": "LinkedIn interdit la lecture automatique dans ses conditions d'utilisation et peut bloquer votre adresse IP. "
                         "L'outil n'utilise aucun compte. À activer en connaissance de cause."},
    "francetravail": {"name": "France Travail", "engine": "api", "hours": 6,
                      "note": "API officielle. Demande un identifiant et une clé obtenus sur francetravail.io, à votre nom."},
}
MAX_TERMS, MAX_PLACES, RESULTS = 4, 3, 40


def queries(search: dict) -> list[tuple[str, dict | None]]:
    """Requêtes (mots, lieu) d'une recherche. Le tri fin se fait ensuite, en local."""
    clean = lambda values: [v.replace('"', "").replace("*", "") for v in values]  # noqa: E731
    terms, companies = clean(search["titles"] or search["keywords"]), clean(search.get("companies") or [])
    if companies:
        terms = [f"{term} {company}" for term in terms for company in companies] or companies
    terms = terms[:MAX_TERMS]
    places = [p for p in search["places"]][:MAX_PLACES] or [None]
    return [(term, place) for term in terms for place in places]


def run(client: Client, key: str, term: str, place: dict | None, credentials: dict | None = None) -> list[dict]:
    if key == "francetravail":
        return _france_travail(client, term, place, credentials or {})
    return _jobspy(key, term, place)


def _jobspy(key: str, term: str, place: dict | None) -> list[dict]:
    """JobSpy tourne dans un processus à part : mémoire rendue après chaque appel, durée limitée."""
    kind = (place or {}).get("type")
    location = {"commune": lambda: place["nom"], "departement": lambda: place["label"].split(" (")[0],
                "region": lambda: place["label"].split(" (")[0]}.get(kind, lambda: "France")()
    if key == "linkedin" and location != "France":
        location += ", France"
    if key == "hellowork" and location == "France":
        location = None
    miles = {"commune": round(float((place or {}).get("rayon") or 0) / 1.609), "departement": 30, "region": 50}.get(kind)
    request = {"site_name": key, "search_term": term, "location": location, "distance": miles, "country_indeed": "france",
               "results_wanted": RESULTS, "hours_old": 24 * 14, "verbose": 0}
    try:
        done = subprocess.run([sys.executable, "-m", "app.jobspy_worker"], input=json.dumps(request), capture_output=True,
                              text=True, timeout=240, cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    except subprocess.TimeoutExpired as err:
        raise FetchError(f"{NETWORKS[key]['name']} n'a pas répondu à temps") from err
    try:
        result = json.loads(done.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError) as err:
        raise FetchError(f"JobSpy s'est arrêté ({done.stderr.strip()[-200:] or 'sans message'})") from err
    if result.get("error"):
        text = result["error"]
        if "429" in text:
            text = "trop de requêtes, réessai au prochain passage"
        elif "403" in text:
            text = "accès refusé par le site"
        if not result["rows"]:
            raise FetchError(f"{NETWORKS[key]['name']} : {text[:200]}")
    out = []
    for row in result["rows"]:
        kind = {"internship": "Stage", "temporary": "CDD", "contract": None}.get(row.get("job_type") or "")
        if key == "indeed":
            kind = None  # Indeed mélange stage et alternance : on lit le titre et la description
        out.append({"id": row["id"] or row["job_url"], "url": row["job_url"], "title": row["title"], "company": row.get("company"),
                    "location": row.get("location"), "contract": kind, "remote": bool(row.get("is_remote")) and key != "indeed",
                    "posted": parse_date(row.get("date_posted")), "direct": row.get("job_url_direct"), "description": row.get("description")})
    return out


_token: dict[str, tuple[str, float]] = {}


def _france_travail(client: Client, term: str, place: dict | None, credentials: dict) -> list[dict]:
    user, secret = credentials.get("client_id"), credentials.get("client_secret")
    if not user or not secret:
        raise FetchError("France Travail : identifiant et clé à renseigner dans Connecteurs")
    token, until = _token.get(user, ("", 0))
    if until < time.time():
        data = client.json("https://entreprise.francetravail.fr/connexion/oauth2/access_token?realm=%2Fpartenaire", "POST",
                           robots=False, data={"grant_type": "client_credentials", "client_id": user, "client_secret": secret,
                                               "scope": "api_offresdemploiv2 o2dsoffre"})
        token = data["access_token"]
        _token[user] = (token, time.time() + int(data.get("expires_in", 1200)) - 60)
    params = {"motsCles": term, "publieeDepuis": "14", "sort": "1", "range": "0-149"}
    kind = (place or {}).get("type")
    if kind == "commune" and place.get("insee") and place["insee"] not in ("75056", "69123", "13055"):
        params |= {"commune": place["insee"], "distance": str(int(place.get("rayon") or 0))}
    elif kind in ("commune", "departement"):
        params["departement"] = place["code"]
    elif kind == "region":
        params["region"] = place["code"]
    data = client.json("https://api.francetravail.io/partenaire/offresdemploi/v2/offres/search", robots=False, params=params,
                       headers={"Authorization": f"Bearer {token}"}) or {}
    out = []
    for j in data.get("resultats", []):
        nature = "Alternance" if j.get("alternance") else {"MIS": "Intérim", "LIB": "Freelance"}.get(j.get("typeContrat"))
        out.append({"id": j["id"], "url": f"https://candidat.francetravail.fr/offres/recherche/detail/{j['id']}",
                    "title": j["intitule"], "company": (j.get("entreprise") or {}).get("nom"),
                    "location": (j.get("lieuTravail") or {}).get("libelle"),
                    "contract": nature or j.get("typeContrat") or j.get("typeContratLibelle"),
                    "posted": parse_date(j.get("dateCreation")), "description": html_to_text(j.get("description"))})
    return out
