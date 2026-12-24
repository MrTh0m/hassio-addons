"""Pages emploi d'entreprises : analyse d'une adresse puis lecture régulière."""

from __future__ import annotations

import re
from collections.abc import Callable
from urllib.parse import quote_plus, urlsplit

from . import ats, generic
from .net import Client, FetchError
from .text import norm

MAX_PAGES = 40       # pages lues par passage pour une liste complète
SEARCH_PAGES = 20    # pages lues par mot cherché


class Page:
    """Page chargée et offres qu'elle contient."""

    def __init__(self, client: Client, url: str):
        response = client.fetch(url)
        self.url = str(response.request.url)
        kind = response.headers.get("content-type", "")
        if "html" not in kind and "<html" not in response.text[:1000].lower():
            raise FetchError("Cette adresse n'est pas une page web")
        self.html = response.text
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
    first = Page(client, url)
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
                "warning": "Les titres sont déduits des adresses, puis corrigés à la lecture de chaque offre retenue."}
    scripts = len(first.soup.find_all("script", src=True))
    words = len(first.soup.get_text(" ").split())
    if words < 150 and scripts:
        raise FetchError("Cette page se construit en JavaScript et aucune offre n'est lisible sans navigateur. Essayez l'adresse "
                         "de la liste d'offres, ou celle d'une offre ouverte dans l'outil de recrutement.")
    if blocked:
        raise FetchError(f"Aucune offre trouvée. Dernier obstacle : {blocked}")
    raise FetchError("Aucune liste d'offres reconnue sur cette page. Essayez l'adresse exacte de la liste d'offres.")


def _company(page: Page) -> str | None:
    tag = page.soup.find("meta", property="og:site_name")
    if tag and tag.get("content"):
        return tag["content"].strip()[:60]
    host = urlsplit(page.url).netloc.split(".")
    return (host[-2] if len(host) >= 2 else host[0]).replace("-", " ").title()


def _from_ats(client: Client, url: str, key: str, token: str) -> dict:
    company, offers, complete = ats.read(client, key, token)
    if not company:
        name = token.split("|")
        company = (name[1] if key == "lever" and len(name) > 1 else name[0]).replace("-", " ").title()
    return {"kind": f"ats:{key}", "method": f"{ats.NAMES[key]} (flux public)", "config": {"token": token, "list_url": url},
            "offers": offers, "total": len(offers), "company": company, "complete": complete,
            "warning": None if complete else "Liste très longue : les titres de vos recherches seront envoyés à la recherche du site."}


def _from_page(client: Client, page: Page, say) -> dict:
    config = {"list_url": page.url}
    total = page.total if page.total and page.total >= len(page.offers) else None
    has_next = generic.next_page(page.soup, page.url, {generic.canonical(page.url)}) is not None
    pages = -(-(total or 0) // max(1, len(page.offers)))
    warning = None
    if pages > MAX_PAGES:
        say("Essai de la recherche du site")
        template = _working_search(client, page)
        if template:
            config["search"] = template
            warning = f"{total} offres sur {pages} pages : les titres de vos recherches seront envoyés à la recherche du site."
        else:
            warning = f"{total} offres sur {pages} pages : seules les {MAX_PAGES} premières pages seront lues à chaque passage."
    elif not total and not has_next and len(page.offers) >= 10:
        warning = "Aucune page suivante trouvée : si le site charge la suite en défilant, seules ces offres seront lues."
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
        page = Page(client, url)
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


def collect(client: Client, site: dict, terms: list[str]) -> tuple[list[dict], bool, int]:
    """(offres, liste complète, total annoncé) pour un site enregistré."""
    config, kind = site["config"], site["kind"]
    if kind.startswith("ats:"):
        _, offers, complete = ats.read(client, kind[4:], config["token"], terms)
        return offers, complete, len(offers)
    if kind == "sitemap":
        offers = generic.from_sitemaps(client, config["list_url"])
        return offers, True, len(offers)
    out: dict[str, dict] = {}
    if config.get("search") and terms:
        first = Page(client, config["list_url"])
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
    detail = generic.read_detail(response.text, offer["url"])
    if offer.get("rough") and detail.get("title"):
        offer["title"] = detail["title"]
    for key in ("contract", "posted", "remote"):
        offer[key] = offer.get(key) or detail.get(key)
    if detail.get("location"):
        offer["location"] = _better_place(offer.get("location"), detail["location"])
    offer["description"] = detail["description"]
    return offer


def _better_place(current: str | None, found: str) -> str:
    """Garde le lieu le plus précis des deux."""
    from . import geo
    precise = lambda value: sum(2 if s.city else 1 for s in geo.parse(value) if s.dep or s.region)  # noqa: E731
    return found if not current or precise(found) > precise(current) else current
