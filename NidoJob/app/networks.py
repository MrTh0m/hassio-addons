"""Sites d'emploi : Indeed, HelloWork et LinkedIn, par JobSpy."""

from __future__ import annotations

import json
import os
import subprocess
import sys

from .net import FetchError
from .text import parse_date

NETWORKS = {
    "indeed": {"name": "Indeed", "engine": "jobspy", "hours": 6,
               "note": "Lecture non officielle : peut s'interrompre si le site change."},
    "hellowork": {"name": "HelloWork", "engine": "jobspy", "hours": 6,
                  "note": "Lecture non officielle : peut s'interrompre si le site change."},
    "linkedin": {"name": "LinkedIn", "engine": "jobspy", "hours": 12,
                 "note": "LinkedIn interdit la lecture automatique dans ses conditions d'utilisation et peut bloquer votre adresse IP. "
                         "L'outil n'utilise aucun compte. À activer en connaissance de cause."},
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


def run(key: str, term: str, place: dict | None) -> list[dict]:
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
