"""Flux RSS et Atom d'offres d'emploi publiés par les sites eux-mêmes."""

from __future__ import annotations

import re
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree

from bs4 import BeautifulSoup

from . import generic, geo
from .net import Client, FetchError
from .text import contracts_in, norm, parse_date, squash

MAX_ITEMS = 3000
FULL_TEXT = 800      # en dessous, le flux ne donne qu'un extrait : l'annonce sera lue à l'ouverture
_JOBS = re.compile(r"\b(offres?|emplois?|jobs?|postes?|recrutements?|carrieres?|careers?|vacanc\w*|stages?|alternances?)\b")


def is_feed(text: str) -> bool:
    start = re.sub(r"(?s)<\?.*?\?>|<!--.*?-->|<!DOCTYPE[^\[>]*(\[.*?\])?\s*>", "", text[:4000]).lstrip("\ufeff \r\n\t")
    return bool(re.match(r"<(rss|feed|rdf:RDF)\b", start))


def _name(tag) -> str:
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def _company(description: str) -> str | None:
    match = re.search(r"(?im)^\s*(?:entreprise|employeur|soci[ée]t[ée]|recruteur)\s*:\s*(\S.{0,78})$", description)
    return match[1].strip() if match else None


def _item(node, base: str) -> dict | None:
    values: dict[str, str] = {}
    categories, link = [], None
    for child in node:
        name, text = _name(child.tag), squash("".join(child.itertext())) if _name(child.tag) not in ("description", "summary", "content", "encoded") else "".join(child.itertext())
        if name == "category":
            categories.append(text or child.get("label") or child.get("term") or "")
        elif name == "link":
            if child.get("rel", "alternate") == "alternate":
                link = link or text or child.get("href")
        elif text and len(text) > len(values.get(name, "")):
            values[name] = text
    link = link or (values.get("guid") if re.match(r"https?://", values.get("guid", "")) else None)
    url = urljoin(base, link) if link else ""
    title = BeautifulSoup(values.get("title", ""), "html.parser").get_text(" ", strip=True)
    if not title or urlsplit(url).scheme not in ("http", "https"):
        return None
    detail = generic.read_detail("<html><body>" + (values.get("encoded") or values.get("content") or values.get("description") or values.get("summary") or "") + "</body></html>", url)
    contract = detail["contract"] or next((c for c in [*categories, title] if contracts_in(c)), None)
    # « Offre d'emploi CDD : Ingénieur (Caen - Normandie) Ref:X » et « 2026-123 - Ingénieur » : on garde le poste.
    title = re.sub(r"(?i)^offre d.emploi\b[^:]{0,80}:\s*", "", title)
    title = re.sub(r"(?i)\s*\br[ée]f(?:[ée]rence)?\s*[:.]\s*\S+\s*$", "", title)
    title = re.sub(r"^\d{4}-\d{2,}\s*-\s*", "", title)
    location = detail["location"]
    place = re.search(r"\s*\(([^()]{2,80})\)\s*$", title)
    if place and any(s.dep or s.region or (s.country and s.country != "FR") for s in geo.parse(place[1])):
        location = location or place[1]
        title = title[:place.start()]
    description = detail["description"]
    return {"id": values.get("guid") or values.get("id") or generic.canonical(url), "url": url, "title": title.strip()[:300], "company": _company(description),
            "location": location, "contract": contract, "remote": detail["remote"],
            "posted": parse_date(values.get("pubdate") or values.get("published") or values.get("date") or values.get("updated")),
            "excerpt": description[:600] or None, "description": description if len(description) >= FULL_TEXT else None}


def parse(content: bytes, base: str) -> tuple[str | None, list[dict]]:
    """(titre du flux, offres)."""
    # Pas de DTD : un flux n'en a pas besoin, et ses entités pourraient saturer la mémoire.
    if re.search(rb"<!(DOCTYPE|ENTITY)", content.replace(b"\0", b""), re.I):
        raise FetchError("Ce flux contient une déclaration DTD : il est refusé")
    try:
        root = ElementTree.fromstring(content)
    except (ElementTree.ParseError, ValueError, LookupError) as err:
        raise FetchError("Ce flux RSS est mal formé et ne peut pas être lu") from err
    title, out = None, {}
    for node in root.iter():
        name = _name(node.tag)
        if name in ("item", "entry"):
            offer = _item(node, base)
            if offer:
                out.setdefault(offer["id"], offer)
            if len(out) >= MAX_ITEMS:
                break
        elif name == "title" and title is None:
            title = squash(node.text)[:120] or None
    return title, list(out.values())


def read(client: Client, url: str) -> tuple[str | None, list[dict]]:
    response = client.fetch(url)
    if not is_feed(response.text):
        raise FetchError("Cette adresse ne donne plus de flux RSS")
    return parse(response.content, str(response.request.url))


def feeds_in(soup: BeautifulSoup, url: str) -> list[dict]:
    """Flux d'offres annoncés par une page : adresse et libellé."""
    found: dict[str, str] = {}
    here = norm(urlsplit(url).path)
    for link in soup.find_all(["link", "a"], href=True):
        target = urljoin(url, link["href"].strip())
        if urlsplit(target).scheme not in ("http", "https") or target.split("#")[0] == url.split("#")[0]:
            continue
        text = squash(link.get("title") if link.name == "link" else link.get_text(" ") or link.get("title"))
        declared = link.name == "link" and "alternate" in (link.get("rel") or []) and re.search(r"(rss|atom)\+xml", link.get("type") or "")
        if not declared and (link.name == "link" or not re.search(r"(?i)rss|atom\b|/feed\b", target)):
            continue
        parts = urlsplit(target)
        if not _JOBS.search(norm(f"{text} {parts.path} {parts.netloc}".replace("_", " "))) and not _JOBS.search(here):
            continue
        if re.search(r"(?i)comment|commentaire|actualit|\bnews\b|/blog", f"{text} {parts.path}"):
            continue
        label = re.sub(r"(?i)^.*\bflux rss\b(?: pour)?\s*:?\s*", "", text)
        half = len(label) // 2
        if len(label) % 2 and label[:half] == label[half + 1:]:
            label = label[:half]
        found.setdefault(target, label[:90] or "Toutes les offres")
    return [{"url": u, "label": t} for u, t in list(found.items())[:300]]
