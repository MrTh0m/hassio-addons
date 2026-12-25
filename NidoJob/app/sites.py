"""Pages emploi d'entreprises : analyse d'une adresse puis lecture régulière."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from urllib.parse import quote_plus, urlsplit

from . import ats, generic, rss
from .net import Client, FetchError, Protected, Stopped
from .text import norm

log = logging.getLogger("nidojob")
MAX_PAGES = 200      # pages lues par collecte pour une liste complète
LONG_LIST = 20       # au-delà, la collecte peut être ciblée par les filtres
SEARCH_PAGES = 20    # pages lues par mot cherché


# Sites qui publient les offres de nombreux employeurs : leur nom n'est pas celui de l'entreprise.
BOARDS = {"candidat.francetravail.fr"}


def is_board(url: str) -> bool:
    return urlsplit(url).hostname in BOARDS


def refuse_challenge(html: str, url: str) -> None:
    if generic.is_challenge(html):
        raise Protected(f"{urlsplit(url).hostname} est protégé contre la lecture automatique, et NidoJob ne contourne pas cette protection. "
                        "Vous pouvez coller la page depuis votre navigateur, ou suivre l'entreprise par un connecteur.")


class Page:
    """Page chargée et offres qu'elle contient."""

    def __init__(self, client: Client, url: str, response=None):
        response = response or client.fetch(url)
        self.url = str(response.request.url)
        kind = response.headers.get("content-type", "")
        if "html" not in kind and "<html" not in response.text[:1000].lower():
            raise FetchError("Cette adresse n'est pas une page web")
        self.html = response.text
        refuse_challenge(self.html, self.url)
        self.soup = generic.soup_of(self.html)
        self.offers, self.shape = generic.offers_in(self.html, self.url, self.soup)
        self.from_data = False
        data = generic.offers_in_json(self.soup, self.url)
        if len(data) > len(self.offers):
            self.offers, self.from_data = data, True
        self.total = generic.total_in(self.soup)


def analyse(client: Client, url: str, say: Callable[[str], None] = lambda _: None) -> dict:
    """Cherche comment lire les offres d'une adresse donnée par l'utilisateur."""
    url = url.strip()
    if not re.match(r"https?://", url):
        url = "https://" + url
    found = ats.detect(url)
    if found:
        return _from_ats(client, url, *found)
    say("Lecture de la page")
    response = client.fetch(url)
    if rss.is_feed(response.text):
        return _from_feed(client, str(response.request.url), response=response)
    first = Page(client, url, response)
    feeds = rss.feeds_in(first.soup, first.url)
    if len(feeds) >= 3 and re.search(r"rss|flux|feed", first.url, re.I):
        return _from_feed(client, feeds[0]["url"], feeds)
    try:
        result = _analyse_page(client, url, first, say, feeds)
    except FetchError:
        feed = next((f for f in feeds if re.search(r"rss|atom|feed|xml", f["url"], re.I)), None)
        if not feed:
            raise
        say("Lecture du flux RSS")
        return _from_feed(client, feed["url"], feeds)
    # La page est lisible : le flux est seulement proposé, car il est souvent limité aux offres récentes.
    return {**result, "feeds": feeds}


def _analyse_page(client: Client, url: str, first: Page, say: Callable[[str], None], feeds: list[dict]) -> dict:
    queue, seen, embedded, blocked = [first], {generic.canonical(url)}, None, None
    for depth in range(2):
        for page in list(queue):
            if page.offers and (len(page.offers) >= 2 or page.total == 1):
                return _from_page(client, page, say)
            embedded = embedded or ats.detect("", page.html)
        if embedded:
            try:
                return _from_ats(client, url, *embedded)
            except FetchError as err:
                blocked, embedded = err, None
        links = [link for page in queue for link in generic.list_links(page.soup, page.url)]
        queue = []
        for link in links[:6]:
            if generic.canonical(link) in seen:
                continue
            seen.add(generic.canonical(link))
            found = ats.detect(link)
            say(f"Lecture de {urlsplit(link).netloc}{urlsplit(link).path}")
            try:
                if found:
                    return _from_ats(client, link, *found)
                page = Page(client, link)
            except FetchError as err:
                blocked = err
                continue
            if page.offers and (len(page.offers) >= 2 or page.total == 1):
                return _from_page(client, page, say)
            feeds += [f for f in rss.feeds_in(page.soup, page.url) if f not in feeds]
            queue.append(page)
        if not queue:
            break
    embedded = next((d for p in queue if (d := ats.detect("", p.html))), None)
    if embedded:
        return _from_ats(client, url, *embedded)
    say("Lecture du plan du site")
    offers = generic.from_sitemaps(client, first.url)
    if offers:
        return {"kind": "sitemap", "method": "Plan du site (sitemap)", "config": {"list_url": first.url}, "offers": offers,
                "total": len(offers), "company": _company(first), "complete": True,
                "warning": "Les titres sont déduits des adresses, puis corrigés quand vous ouvrez l'offre."}
    scripts = len(first.soup.find_all("script", src=True))
    words = len(first.soup.get_text(" ").split())
    if words < 150 and scripts:
        raise FetchError("Cette page se construit en JavaScript et aucune offre n'est lisible sans navigateur. Essayez l'adresse "
                         "de la liste d'offres, ou celle d'une offre ouverte dans l'outil de recrutement.")
    if blocked:
        raise FetchError(f"Aucune offre trouvée. Dernier obstacle : {blocked}")
    raise FetchError("Aucune liste d'offres reconnue sur cette page. Essayez l'adresse exacte de la liste d'offres.")


def from_paste(html: str, url: str) -> dict:
    """Offres d'une page ouverte par l'utilisateur dans son navigateur, puis copiée et collée."""
    url = url.strip() if re.match(r"https?://", url.strip()) else "https://" + url.strip()
    soup = generic.soup_of(html)
    offers, _ = generic.offers_in(html, url, soup)
    if not offers:
        raise FetchError("Aucune offre reconnue dans ce qui a été collé. Copiez toute la page de la liste d'offres (Ctrl+A puis Ctrl+C).")
    host = urlsplit(url).netloc.split(".")
    return {"kind": "import", "method": "Pages collées depuis votre navigateur", "config": {"list_url": url}, "offers": offers,
            "total": len(offers), "company": (host[-2] if len(host) >= 2 else host[0]).replace("-", " ").title(), "complete": False, "warning": None}


def _company(page: Page) -> str | None:
    tag = page.soup.find("meta", property="og:site_name")
    if tag and tag.get("content"):
        return tag["content"].strip()[:60]
    host = urlsplit(page.url).netloc.split(".")
    return (host[-2] if len(host) >= 2 else host[0]).replace("-", " ").title()


def _from_feed(client: Client, url: str, feeds: list[dict] | None = None, response=None) -> dict:
    title, offers = rss.parse(response.content, url) if response is not None else (None, None)
    if offers is None:
        try:
            title, offers = rss.read(client, url)
        except FetchError:
            # Lien vers une page qui énumère les flux, et non vers un flux.
            page = Page(client, url)
            feeds = rss.feeds_in(page.soup, page.url)
            if not feeds:
                raise
            url = feeds[0]["url"]
            title, offers = rss.read(client, url)
    host = urlsplit(url).netloc.split(".")
    return {"kind": "rss", "method": "Flux RSS" + (f" « {title} »" if title else ""), "config": {"list_url": url}, "offers": offers,
            "total": len(offers), "company": (host[-2] if len(host) >= 2 else host[0]).replace("-", " ").title(), "complete": False, "feeds": feeds or [], "feed": url,
            "warning": "Un flux ne contient souvent que les offres récentes. Celles qui en sortent restent dans votre base."}


def _from_ats(client: Client, url: str, key: str, token: str) -> dict:
    company, offers, complete = ats.read(client, key, token)
    if not company:
        name = token.split("|")
        company = (name[1] if key == "lever" and len(name) > 1 else name[0]).replace("-", " ").title()
    return {"kind": f"ats:{key}", "method": f"{ats.NAMES[key]} (flux public)", "config": {"token": token, "list_url": url},
            "offers": offers, "total": len(offers), "company": company, "complete": complete,
            "warning": None if complete else "Liste très longue : la collecte sera ciblée par vos filtres."}


def _from_page(client: Client, page: Page, say) -> dict:
    config = {"list_url": page.url}
    total = page.total if page.total and page.total >= len(page.offers) else None
    has_next = generic.next_page(page.soup, page.url, {generic.canonical(page.url)}) is not None
    pages = -(-(total or 0) // max(1, len(page.offers)))
    warning = None
    if pages > LONG_LIST:
        say("Essai de la recherche du site")
        config["search"] = _working_search(client, page)
        config["pages"] = pages
    if pages > MAX_PAGES:
        if config["search"]:
            warning = f"{total} offres sur {pages} pages : la collecte sera ciblée par vos filtres."
        else:
            warning = f"{total} offres sur {pages} pages : seules les {MAX_PAGES} premières pages seront lues."
    elif pages > LONG_LIST:
        warning = f"{total} offres sur {pages} pages : une collecte complète prendra environ {max(1, round(pages * 1.6 / 60))} min."
        if config["search"]:
            warning += " Vous pourrez aussi la cibler avec vos filtres."
    elif not total and not has_next and len(page.offers) >= 10:
        warning = "Aucune page suivante trouvée : si le site charge la suite en défilant, seules ces offres seront lues."
    if urlsplit(page.url).hostname == "candidat.francetravail.fr":
        warning = " ".join(filter(None, (warning, "Réduisez d'abord la recherche sur le site (lieu, domaine, date de création), puis copiez son adresse : la collecte sera plus courte." if (page.total or 0) > 200 else None)))
    return {"kind": "page", "method": "Données de la page" if page.from_data else "Lecture de la page", "config": config,
            "offers": page.offers, "total": total or len(page.offers), "company": _company(page),
            "complete": not has_next, "warning": warning}


def _working_search(client: Client, page: Page) -> str | None:
    """Vérifie que la recherche du site filtre vraiment, avec un mot pris dans une offre."""
    words = [w for o in page.offers for w in norm(o["title"]).split() if len(w) >= 7]
    if not words:
        return None
    word = max(words, key=len)
    for template in generic.search_urls(page.soup, page.url):
        try:
            result = Page(client, template.replace("{}", quote_plus(word)))
        except FetchError:
            continue
        if result.offers and result.total and page.total and result.total < page.total:
            return template
    return None


def _walk_pages(client: Client, url: str, limit: int, out: dict[str, dict]) -> tuple[bool, int | None]:
    """Suit les pages d'une liste. Renvoie (liste lue en entier, total annoncé)."""
    visited, total = set(), None
    for _ in range(limit):
        visited.add(generic.canonical(url))
        try:
            page = Page(client, url)
        except Stopped:
            raise
        except FetchError as err:
            if not out:
                raise
            # Une page de la suite manque : les offres déjà lues restent utiles.
            log.warning("Lecture arrêtée à la page %d : %s", len(visited), err)
            return False, total
        total = total or page.total
        fresh = [o for o in page.offers if o["id"] not in out]
        for offer in page.offers:
            out.setdefault(offer["id"], offer)
        if not page.offers or (not fresh and len(visited) > 1):
            return True, total
        url = generic.next_page(page.soup, page.url, visited)
        if not url:
            return True, total
    return False, total


def collect(client: Client, site: dict, terms: list[str], targeted: bool = False) -> tuple[list[dict], bool, int]:
    """(offres, liste complète, total annoncé) pour un site enregistré."""
    config, kind = site["config"], site["kind"]
    if kind.startswith("ats:"):
        _, offers, complete = ats.read(client, kind[4:], config["token"], terms)
        return offers, complete, len(offers)
    if kind == "rss":
        _, offers = rss.read(client, config["list_url"])
        return offers, False, len(offers)
    if kind == "sitemap":
        offers = generic.from_sitemaps(client, config["list_url"])
        return offers, True, len(offers)
    out: dict[str, dict] = {}
    if targeted and config.get("search") and not terms:
        raise FetchError("Aucun filtre choisi n'a de titre ou de mot-clé pour cibler ce site")
    first = Page(client, config["list_url"]) if config.get("search") and terms else None
    if first and (targeted or -(-(first.total or 0) // max(1, len(first.offers))) > MAX_PAGES):
        for offer in first.offers:
            out[offer["id"]] = offer
        if not first.offers:
            return [], False, 0
        for term in terms:
            _walk_pages(client, config["search"].replace("{}", quote_plus(term)), SEARCH_PAGES, out)
        return list(out.values()), False, first.total or len(out)
    complete, total = _walk_pages(client, config["list_url"], MAX_PAGES, out)
    # Page qui annonce plus d'offres qu'on n'en lit : la suite est chargée autrement.
    if complete and total and len(out) < total * 0.9:
        complete = False
    return list(out.values()), complete, max(total or 0, len(out))


def enrich(client: Client, offer: dict) -> dict:
    """Lit la page d'une offre et complète ses informations."""
    if offer.get("detail"):
        ats.workday_detail(client, offer)
        return offer
    response = client.fetch(offer["url"])
    refuse_challenge(response.text, offer["url"])
    detail = generic.read_detail(response.text, offer["url"])
    if offer.get("rough") and detail.get("title"):
        offer["title"] = detail["title"]
    for key in ("contract", "posted", "remote"):
        offer[key] = offer.get(key) or detail.get(key)
    if detail.get("location"):
        offer["location"] = _better_place(offer.get("location"), detail["location"])
    if is_board(offer["url"]) and detail.get("company"):
        offer["company"] = detail["company"]
    offer["description"] = detail["description"]
    return offer


def _better_place(current: str | None, found: str) -> str:
    """Garde le lieu le plus précis des deux."""
    from . import geo
    precise = lambda value: sum(2 if s.city else 1 for s in geo.parse(value) if s.dep or s.region)  # noqa: E731
    return found if not current or precise(found) > precise(current) else current
