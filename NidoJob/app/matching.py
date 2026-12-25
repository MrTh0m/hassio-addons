"""Filtres d'une recherche appliqués à une offre."""

from __future__ import annotations

from datetime import date, timedelta
from functools import lru_cache

from . import geo
from .text import norm


@lru_cache(maxsize=2000)
def _compile(term: str) -> tuple[bool, tuple[str, ...]]:
    exact = term.strip().startswith('"') and term.strip().endswith('"') and len(term.strip()) > 2
    return exact, tuple(w for w in (norm(t) + ("*" if t.rstrip('"').endswith("*") else "") for t in term.split()) if w.strip("*"))


def _same(word: str, wanted: str) -> bool:
    if wanted.endswith("*"):
        return word.startswith(wanted[:-1])
    return word == wanted or (len(wanted) > 2 and word in (wanted + "s", wanted + "x")) or (len(word) > 2 and wanted in (word + "s", word + "x"))


def has(term: str, words: list[str]) -> bool:
    """« chef projet » : tous les mots, dans n'importe quel ordre. "chef de projet" : expression exacte. dévelop* : début de mot."""
    exact, wanted = _compile(term)
    wanted = [p for w in wanted for p in (w.split(" ") if " " in w else [w])]
    if not wanted:
        return False
    if exact:
        size = len(wanted)
        return any(all(_same(words[i + k], wanted[k]) for k in range(size)) for i in range(len(words) - size + 1))
    return all(any(_same(word, w) for word in words) for w in wanted)


def evaluate(search: dict, offer: dict) -> list[str] | None:
    """None si l'offre est écartée, sinon la liste des points à vérifier (entreprise, lieu, contrat, mots-clés)."""
    doubts: list[str] = []
    title = norm(offer["title"]).split()
    if search["titles"] and not any(has(t, title) for t in search["titles"]):
        return None
    if search["companies"]:
        company = norm(offer.get("company")).split()
        if not company:
            doubts.append("entreprise")
        elif not any(has(c, company) for c in search["companies"]):
            return None
    around = title + norm(offer.get("company")).split()
    if any(has(t, around) for t in search["exclude"]):
        return None
    if search.get("max_age") and offer.get("posted"):
        if offer["posted"] < (date.today() - timedelta(days=int(search["max_age"]))).isoformat():
            return None
    if search["places"] and not (search.get("remote") and offer.get("remote")):
        spots = geo.parse(offer.get("location"))
        verdicts = {geo.place_match(place, spots) for place in search["places"]}
        if geo.YES not in verdicts:
            if geo.UNKNOWN not in verdicts:
                return None
            doubts.append("lieu")
    if search["contracts"]:
        if not offer.get("contracts"):
            doubts.append("contrat")
        elif not set(search["contracts"]) & set(offer["contracts"]):
            return None
    if search["keywords"]:
        body = title + norm(offer.get("description") or offer.get("excerpt")).split()
        if not any(has(t, body) for t in search["keywords"]):
            if offer.get("description"):
                return None
            if not set(search["keywords"]) & set(offer.get("terms") or []):
                doubts.append("mots-clés")
    return doubts
