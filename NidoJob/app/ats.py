"""Outils de recrutement (ATS) lus par leur flux public.

Chaque lecteur reçoit un client HTTP et l'identifiant du compte, et renvoie
(nom de l'entreprise ou None, liste d'offres brutes). Une offre brute est un
dictionnaire : id, url, title, location, contract, posted, description, remote.

SmartRecruiters n'est pas pris en charge : son API est interdite aux robots
par son robots.txt.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from html import unescape
from urllib.parse import urlsplit

from .net import Client, FetchError
from .text import html_to_text, parse_date

_T = r"([A-Za-z0-9][\w.%-]*)"
# (clé, nom affiché, expressions qui donnent l'identifiant du compte)
PATTERNS = [
    ("greenhouse", "Greenhouse", [
        rf"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_board(?:/js)?\?for=)?(?!embed\b){_T}",
        rf"boards-api\.greenhouse\.io/v1/boards/{_T}"]),
    ("lever", "Lever", [rf"jobs\.((?:eu\.)?)lever\.co/{_T}", rf"api\.((?:eu\.)?)lever\.co/v0/postings/{_T}"]),
    ("ashby", "Ashby", [rf"jobs\.ashbyhq\.com/{_T}", rf"api\.ashbyhq\.com/posting-api/job-board/{_T}"]),
    ("workable", "Workable", [rf"apply\.workable\.com/(?:api/v\d/widget/accounts/)?(?!api\b|j/){_T}"]),
    ("recruitee", "Recruitee", [r"//(?!www\.|api\.|docs\.|support\.|careers-analytics\.)([\w-]+)\.recruitee\.com"]),
    ("personio", "Personio", [r"//([\w-]+)\.jobs\.personio\.(de|com)"]),
    ("teamtailor", "Teamtailor", [r"//(?!www\.|api\.|support\.|app\.|scripts\.|images\.|cdn\.)([\w-]+(?:\.(?:na|fr|eu))?)\.teamtailor\.com"]),
    ("workday", "Workday", [r"//([\w-]+)\.(wd\d+)\.myworkdayjobs(?:-impl)?\.com/(?:wday/cxs/[\w-]+/)?(?:[a-z]{2}-[A-Z]{2}/)?([\w-]+)"]),
]
NAMES = {key: name for key, name, _ in PATTERNS}
_COMPILED = [(key, [re.compile(p) for p in patterns]) for key, _, patterns in PATTERNS]


def detect(url: str, html: str | None = None) -> tuple[str, str] | None:
    """(ATS, compte) reconnu dans l'adresse, sinon dans le code de la page."""
    for text in (url, unescape(html or "").replace("\\/", "/")):
        for key, patterns in _COMPILED:
            for pattern in patterns:
                match = pattern.search(text)
                if match:
                    token = "|".join(g or "" for g in match.groups())
                    if token.lower() not in ("embed", "api", "static", "assets", "www"):
                        return key, token
    return None


def read(client: Client, key: str, token: str, terms: list[str] | None = None) -> tuple[str | None, list[dict], bool]:
    """(entreprise, offres, liste complète)."""
    if not re.fullmatch(r"[\w.%|-]{1,200}", token):
        raise FetchError("Identifiant de compte invalide")
    result = READERS[key](client, token, terms or [])
    return result if len(result) == 3 else (*result, True)


def _greenhouse(client, token, _terms):
    data = client.json(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true", robots=False)
    return None, [{
        "id": j["id"], "url": j["absolute_url"], "title": j["title"], "location": (j.get("location") or {}).get("name"),
        "posted": parse_date(j.get("first_published") or j.get("updated_at")),
        "description": html_to_text(j.get("content")),
    } for j in data["jobs"]]


def _lever(client, token, _terms):
    eu, name = token.split("|") if "|" in token else ("", token)
    data = client.json(f"https://api.{eu}lever.co/v0/postings/{name}?mode=json", robots=False)
    out = []
    for j in data:
        cat = j.get("categories") or {}
        places = cat.get("allLocations") or [cat.get("location")]
        lists = "\n".join(f"{x.get('text', '')}\n{html_to_text(x.get('content'))}" for x in j.get("lists") or [])
        out.append({"id": j["id"], "url": j["hostedUrl"], "title": j["text"],
                    "location": " / ".join(p for p in places if p), "contract": cat.get("commitment"),
                    "remote": j.get("workplaceType") == "remote", "posted": parse_date(j.get("createdAt")),
                    "description": f"{j.get('descriptionPlain') or html_to_text(j.get('description'))}\n{lists}".strip()})
    return None, out


def _ashby(client, token, _terms):
    data = client.json(f"https://api.ashbyhq.com/posting-api/job-board/{token}", robots=False)
    out = []
    for j in data["jobs"]:
        if j.get("isListed") is False:
            continue
        places = [j.get("location")] + [s.get("location") for s in j.get("secondaryLocations") or []]
        kind = {"Intern": "Stage", "Contract": "Freelance", "Temporary": "CDD"}.get(j.get("employmentType"))
        out.append({"id": j["id"], "url": j.get("jobUrl"), "title": j["title"],
                    "location": " / ".join(p for p in places if p), "contract": kind,
                    "remote": j.get("workplaceType") == "Remote" or (bool(j.get("isRemote")) and not j.get("workplaceType")),
                    "posted": parse_date(j.get("publishedAt")),
                    "description": j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml"))})
    return None, out


def _workable(client, token, _terms):
    data = client.json(f"https://apply.workable.com/api/v1/widget/accounts/{token}?details=true", robots=False)
    out = {}
    for j in data["jobs"]:
        place = ", ".join(p for p in (j.get("city"), j.get("state"), j.get("country")) if p)
        if j["shortcode"] in out:  # une ligne par lieu
            out[j["shortcode"]]["location"] += f" / {place}"
            continue
        out[j["shortcode"]] = {
            "id": j["shortcode"], "url": j.get("url") or j.get("shortlink"), "title": j["title"], "location": place,
            "contract": j.get("employment_type"), "remote": bool(j.get("telecommuting")),
            "posted": parse_date(j.get("published_on") or j.get("created_at")),
            "description": html_to_text(j.get("description"))}
    return data.get("name"), list(out.values())


def _recruitee(client, token, _terms):
    data = client.json(f"https://{token}.recruitee.com/api/offers/", robots=False)
    name, out = None, []
    for j in data["offers"]:
        name = name or j.get("company_name")
        place = j.get("location") or ", ".join(p for p in (j.get("city"), j.get("country")) if p)
        out.append({"id": j["id"], "url": j["careers_url"], "title": j["title"], "location": place,
                    "contract": (j.get("employment_type_code") or "").replace("_", " "),
                    "remote": bool(j.get("remote")) and not j.get("hybrid"),
                    "posted": parse_date(j.get("published_at") or j.get("created_at")),
                    "description": html_to_text(f"{j.get('description') or ''}<br>{j.get('requirements') or ''}")})
    return name, out


def _personio(client, token, _terms):
    name, tld = token.split("|") if "|" in token else (token, "de")
    base = f"https://{name}.jobs.personio.{tld}"
    text = client.fetch(f"{base}/xml?language=fr", robots=False).text
    if "<!DOCTYPE" in text[:500].upper() or "<!ENTITY" in text.upper():
        raise FetchError("Flux Personio inattendu")
    try:
        root = ET.fromstring(text.encode())
    except ET.ParseError as err:
        raise FetchError("Flux Personio illisible") from err
    out = []
    for p in root.iter("position"):
        get = lambda tag: (p.findtext(tag) or "").strip()  # noqa: E731, B023
        places = [get("office")] + [o.text or "" for o in p.findall("additionalOffices/office")]
        body = "<br>".join(f"{d.findtext('name') or ''}<br>{d.findtext('value') or ''}"
                           for d in p.iter("jobDescription"))
        kind = {"intern": "Stage", "trainee": "Alternance", "freelance": "Freelance", "temporary": "CDD",
                "permanent": "CDI"}.get(get("employmentType"))
        out.append({"id": get("id"), "url": f"{base}/job/{get('id')}", "title": get("name"),
                    "location": " / ".join(x for x in places if x), "contract": kind,
                    "posted": parse_date(get("createdAt")), "description": html_to_text(body)})
    return root.findtext(".//subcompany"), out


def _teamtailor(client, token, _terms):
    url, name, out = f"https://{token}.teamtailor.com/jobs.json", None, []
    host = urlsplit(url).netloc
    for _ in range(30):
        data = client.json(url, robots=False)
        name = name or data.get("title")
        for j in data.get("items", []):
            post = j.get("_jobposting") or {}
            out.append({"id": j["id"], "url": j["url"], "title": j["title"], "location": jsonld_location(post),
                        "remote": post.get("jobLocationType") == "TELECOMMUTE",
                        "posted": parse_date(j.get("date_published")), "description": html_to_text(j.get("content_html"))})
        url = data.get("next_url")
        if not url or urlsplit(url).netloc != host:
            break
    return name, out


WORKDAY_MAX = 400


def _workday(client, token, terms):
    """Lit toute la liste si elle est courte, sinon interroge la recherche du site."""
    tenant, pod, site = token.split("|")
    base = f"https://{tenant}.{pod}.myworkdayjobs.com"
    api = f"{base}/wday/cxs/{tenant}/{site}"
    out: dict[str, dict] = {}

    def pages(text: str, limit: int) -> int:
        total = 0
        for offset in range(0, limit, 20):
            data = client.json(f"{api}/jobs", "POST",
                               json={"limit": 20, "offset": offset, "searchText": text, "appliedFacets": {}})
            if offset == 0:
                total = data.get("total") or 0  # n'est juste que sur la première page
            rows = data.get("jobPostings") or []
            for j in rows:
                path = j.get("externalPath")
                if path and j.get("title"):
                    out[path] = {"id": path.rsplit("_", 1)[-1], "url": f"{base}/{site}{path}", "title": j["title"],
                                 "location": j.get("locationsText"), "posted": parse_date(j.get("postedOn")),
                                 "detail": f"{api}{path}"}
            if len(rows) < 20 or offset + 20 >= total:
                break
        return total

    total = pages("", 20)
    if total <= WORKDAY_MAX or not terms:
        pages("", WORKDAY_MAX)
        return None, list(out.values()), total <= WORKDAY_MAX
    for term in terms:
        pages(term, 100)
    return None, list(out.values()), False


def jsonld_location(post: dict) -> str | None:
    places = post.get("jobLocation") or []
    out = []
    for place in places if isinstance(places, list) else [places]:
        address = (place or {}).get("address") if isinstance(place, dict) else place
        if isinstance(address, dict):
            country = address.get("addressCountry")
            country = country.get("name") if isinstance(country, dict) else country
            parts = [address.get("addressLocality"), address.get("postalCode"), country]
            address = ", ".join(str(p) for p in parts if p)
        if address:
            out.append(str(address))
    return " / ".join(dict.fromkeys(out)) or None


READERS = {"greenhouse": _greenhouse, "lever": _lever, "ashby": _ashby, "workable": _workable, "recruitee": _recruitee,
           "personio": _personio, "teamtailor": _teamtailor, "workday": _workday}


def workday_detail(client: Client, offer: dict) -> None:
    info = (client.json(offer["detail"]) or {}).get("jobPostingInfo") or {}
    offer["description"] = html_to_text(info.get("jobDescription"))
    places = [info.get("location"), *(info.get("additionalLocations") or [])]
    country = (info.get("country") or {}).get("descriptor")
    if any(places):
        offer["location"] = " / ".join(f"{p}, {country}" if country and country not in p else p for p in places if p)
    offer["posted"] = parse_date(info.get("startDate")) or offer.get("posted")
