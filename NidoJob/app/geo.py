"""Lieux : reconnaissance des lieux écrits librement et comparaison avec une zone.

Aucun service externe : communes, départements et régions sont embarqués
(app/data/lieux.json.gz, construit par tools/build_places.py).
"""

from __future__ import annotations

import gzip
import json
import math
import re
from dataclasses import dataclass, asdict
from functools import lru_cache
from pathlib import Path

from .text import norm, squash

YES, NO, UNKNOWN = "oui", "non", "inconnu"

COUNTRIES = {
    "france": "FR", "fr": "FR", "belgique": "BE", "belgium": "BE", "be": "BE", "suisse": "CH", "switzerland": "CH",
    "luxembourg": "LU", "allemagne": "DE", "germany": "DE", "deutschland": "DE", "espagne": "ES", "spain": "ES",
    "italie": "IT", "italy": "IT", "portugal": "PT", "pays bas": "NL", "netherlands": "NL", "royaume uni": "GB",
    "united kingdom": "GB", "uk": "GB", "england": "GB", "ireland": "IE", "irlande": "IE", "etats unis": "US",
    "united states": "US", "usa": "US", "us": "US", "canada": "CA", "maroc": "MA", "morocco": "MA",
    "tunisie": "TN", "inde": "IN", "india": "IN", "chine": "CN", "china": "CN", "japon": "JP", "japan": "JP",
    "pologne": "PL", "poland": "PL", "roumanie": "RO", "romania": "RO", "singapour": "SG", "singapore": "SG",
    "kazakhstan": "KZ", "niger": "NE", "australie": "AU", "australia": "AU", "bresil": "BR", "brazil": "BR",
    "suede": "SE", "sweden": "SE", "danemark": "DK", "denmark": "DK", "norvege": "NO", "norway": "NO",
    "autriche": "AT", "austria": "AT", "mexique": "MX", "mexico": "MX", "coree du sud": "KR", "south korea": "KR",
}
FOREIGN_CITIES = {
    "london": "GB", "londres": "GB", "berlin": "DE", "munich": "DE", "madrid": "ES", "barcelona": "ES",
    "barcelone": "ES", "bruxelles": "BE", "brussels": "BE", "geneve": "CH", "geneva": "CH", "zurich": "CH",
    "amsterdam": "NL", "dublin": "IE", "lisbon": "PT", "lisbonne": "PT", "milan": "IT", "new york": "US",
    "san francisco": "US", "montreal": "CA", "toronto": "CA", "singapore": "SG", "tokyo": "JP", "casablanca": "MA",
}
REGION_ALIASES = {
    "idf": "11", "region parisienne": "11", "ile de france region": "11", "paca": "93", "sud": "93",
    "provence alpes cote d azur": "93", "ara": "84", "auvergne rhone alpes": "84", "rhone alpes": "84",
    "hdf": "32", "nord pas de calais": "32", "brittany": "53", "normandy": "28", "basse normandie": "28",
    "haute normandie": "28", "midi pyrenees": "76", "languedoc roussillon": "76", "aquitaine": "75",
    "alsace": "44", "lorraine": "44", "champagne ardenne": "44", "bourgogne": "27", "franche comte": "27",
    "centre": "24", "corsica": "94",
}
# « La Hague » est une commune, mais ces mots seuls ne désignent jamais un lieu dans une offre.
STOPWORDS = {"france", "remote", "teletravail", "hybride", "hybrid", "siege", "agence", "plusieurs lieux",
             "multiple locations", "lieu", "ville", "cedex", "region", "departement", "sur site", "on site"}
_REMOTE = re.compile(r"\b(full remote|fully remote|100 (?:pour cent )?(?:teletravail|remote)|teletravail (?:complet|total|a 100|100)|remote|a distance|work from home)\b")
_HYBRID = re.compile(r"\b(hybride?|partiel|occasionnel|jours? (?:de )?teletravail|jours? par semaine)\b")


@dataclass
class Spot:
    """Un lieu reconnu. `dep` et `region` sont des codes INSEE."""
    label: str
    dep: str | None = None
    region: str | None = None
    country: str | None = None
    lat: float | None = None
    lon: float | None = None
    city: bool = False


@lru_cache(maxsize=1)
def _data():
    raw = json.loads(gzip.decompress((Path(__file__).parent / "data/lieux.json.gz").read_bytes()))
    deps = {code: {"nom": name, "region": region, "pos": pos} for code, name, region, pos in raw["departements"]}
    regions = dict(raw["regions"])
    names: dict[str, list] = {}
    postal: dict[str, list] = {}
    for commune in raw["communes"]:
        names.setdefault(norm(commune[0]), []).append(commune)
        for code in commune[4]:
            postal.setdefault(code, []).append(commune)
    for group in (*names.values(), *postal.values()):
        # Homonymes : la métropole passe avant l'outre-mer (Saint-Denis, Saint-Pierre...).
        group.sort(key=lambda c: -c[2] * (0.3 if c[1].startswith("97") else 1))
    dep_names = {norm(d["nom"]): code for code, d in deps.items()}
    region_names = {norm(name): code for code, name in regions.items()} | REGION_ALIASES
    return names, postal, deps, dep_names, regions, region_names


def _commune(entry) -> Spot:
    _, _, deps, *_ = _data()
    lat, lon = entry[3] or (None, None)
    return Spot(entry[0], entry[1], deps[entry[1]]["region"], "FR", lat, lon, True)


def _dep(code: str) -> Spot:
    _, _, deps, *_ = _data()
    lat, lon = deps[code]["pos"] or (None, None)
    return Spot(deps[code]["nom"], code, deps[code]["region"], "FR", lat, lon)


def _spelled(name: str) -> list[str]:
    """Variantes d'écriture d'un nom de commune."""
    out = [name, re.sub(r"\bst\b", "saint", name), re.sub(r"\bste\b", "sainte", name)]
    out.append(re.sub(r" (cedex|\d+e|\d+er|\d+eme|\d+)( .*)?$", "", name))
    return list(dict.fromkeys(out))


LANDMARKS = {"la defense": "Puteaux", "paris la defense": "Puteaux", "sophia antipolis": "Valbonne",
             "roissy": "Roissy-en-France", "saclay": "Saclay", "plateau de saclay": "Saclay"}


def _parse_one(raw: str) -> list[Spot]:
    names, postal, deps, dep_names, regions, region_names = _data()
    code = None
    match = re.search(r"\b(\d{5})\b", raw)
    if match and match[1] in postal:
        code = postal[match[1]][0][1]
    else:
        match = re.search(r"(?:\(|\b[-–,]\s*|^)(2[AB]|97[1-6]|\d{2})(?:\)|\s*$|\s*[-–,])", raw)
        if match and match[1] in deps:
            code = match[1]
    pieces = [norm(p) for p in re.split(r"[,;()|•·]|\s[-–]\s|\s-|-\s", raw)]
    pieces = [re.sub(r"\b\d{5}\b", "", p).strip() for p in pieces]
    pieces = [p for p in pieces if p and not p.isdigit()]
    country = next((COUNTRIES[p] for p in pieces if p in COUNTRIES and len(p) > 2), None)
    if country is None and len(pieces) > 1:
        country = COUNTRIES.get(pieces[-1])
    if country is None:
        country = next((FOREIGN_CITIES[p] for p in pieces if p in FOREIGN_CITIES), None)
    if country and country != "FR":
        return [Spot(squash(raw), country=country)]
    dep = code or next((dep_names[p] for p in pieces if p in dep_names), None)
    region = next((region_names[p] for p in pieces if p in region_names), None)
    if dep and region and deps[dep]["region"] != region:
        region = deps[dep]["region"]
    found = []
    for piece in pieces:
        if piece in STOPWORDS or piece in COUNTRIES:
            continue
        if piece in dep_names and piece != "paris" and dep_names[piece] == dep:
            continue
        if piece in region_names and region == region_names[piece]:
            continue
        for name in _spelled(norm(LANDMARKS.get(piece, piece))):
            group = names.get(name, [])
            if dep:
                group = [c for c in group if c[1] == dep]
            elif region:
                group = [c for c in group if deps[c[1]]["region"] == region]
            if group:
                found.append(_commune(group[0]))
                break
    if found:
        return found[:1]
    if dep:
        return [_dep(dep)]
    if region:
        return [Spot(regions[region], None, region, "FR")]
    return [Spot("France", country="FR")] if country == "FR" else []


@lru_cache(maxsize=20000)
def parse(raw: str | None) -> tuple[Spot, ...]:
    """Lieux reconnus dans un texte libre ; vide si rien n'est reconnu."""
    raw = squash(raw)
    if not raw:
        return ()
    spots: list[Spot] = []
    for part in re.split(r"\s*(?:/|;|\||\bou\b|\bor\b|\bet\b(?!-)|\n)\s*", raw[:400]):
        spots += _parse_one(part)
    if not spots:
        spots = _parse_one(raw)
    precise = [s for s in spots if s.dep or s.region or (s.country and s.country != "FR")]
    unique = {(s.label, s.dep, s.country): s for s in (precise or spots)}
    return tuple(unique.values())


def is_remote(*values: str | None) -> bool:
    text = " ".join(norm((v or "").replace("%", " pour cent ")) for v in values if v)
    return bool(_REMOTE.search(text)) and not _HYBRID.search(text)


def distance(a_lat, a_lon, b_lat, b_lon) -> float:
    p = math.pi / 180
    h = (math.sin((b_lat - a_lat) * p / 2) ** 2
         + math.cos(a_lat * p) * math.cos(b_lat * p) * math.sin((b_lon - a_lon) * p / 2) ** 2)
    return 12742 * math.asin(math.sqrt(h))


def suggest(query: str, limit: int = 10) -> list[dict]:
    """Propositions de lieux pour l'éditeur de recherche."""
    names, postal, deps, dep_names, regions, region_names = _data()
    query = norm(query)
    if len(query) < 2:
        return []
    out = []
    if "france".startswith(query):
        out.append({"type": "pays", "code": "FR", "label": "France entière"})
    for code, name in regions.items():
        if norm(name).startswith(query) or region_names.get(query) == code:
            out.append({"type": "region", "code": code, "label": f"{name} (région)"})
    for code, dep in deps.items():
        if norm(dep["nom"]).startswith(query) or code.lower() == query:
            out.append({"type": "departement", "code": code, "label": f"{dep['nom']} ({code})"})
    if query.isdigit():
        cities = [c for cp, group in postal.items() if cp.startswith(query) for c in group] if len(query) >= 3 else []
    else:
        cities = [c for name, group in names.items() if name.startswith(query) for c in group]
    exact = lambda c: norm(c[0]) != query  # noqa: E731
    seen = set()
    for city in sorted(cities, key=lambda c: (exact(c), -c[2])):
        key = (city[0], city[1])
        if key in seen or not city[3]:
            continue
        seen.add(key)
        out.append({"type": "commune", "code": city[1], "label": f"{city[0]} ({city[1]})", "nom": city[0], "insee": city[5],
                    "lat": city[3][0], "lon": city[3][1], "rayon": 30})
        if len(out) >= limit:
            break
    return out[:limit]


def place_match(place: dict, spots: tuple[Spot, ...] | list[Spot]) -> str:
    """Un lieu de recherche contre les lieux d'une offre : oui, non ou inconnu."""
    _, _, deps, *_ = _data()
    if not spots:
        return UNKNOWN
    verdicts = []
    for spot in spots:
        if spot.country and spot.country != "FR":
            verdicts.append(NO)
        elif place["type"] == "pays":
            verdicts.append(YES)
        elif not spot.region and not spot.dep:
            verdicts.append(UNKNOWN)
        elif place["type"] == "region":
            verdicts.append(YES if spot.region == place["code"] else NO)
        elif place["type"] == "departement":
            if spot.dep:
                verdicts.append(YES if spot.dep == place["code"] else NO)
            else:
                verdicts.append(UNKNOWN if deps[place["code"]]["region"] == spot.region else NO)
        else:
            radius = float(place.get("rayon") or 0)
            if spot.city and spot.lat is not None:
                # 3 km de marge : positions arrondies au centre des communes.
                near = distance(place["lat"], place["lon"], spot.lat, spot.lon) <= radius + 3
                verdicts.append(YES if near else NO)
            elif spot.dep:
                if spot.dep == place["code"]:
                    verdicts.append(UNKNOWN)
                else:
                    centre = deps[spot.dep]["pos"]
                    far = not centre or distance(place["lat"], place["lon"], *centre) > radius + 60
                    verdicts.append(NO if far else UNKNOWN)
            else:
                same = deps[place["code"]]["region"] == spot.region
                verdicts.append(UNKNOWN if same or radius >= 50 else NO)
    return YES if YES in verdicts else UNKNOWN if UNKNOWN in verdicts else NO


def spots_to_json(spots) -> list[dict]:
    return [asdict(s) for s in spots]
