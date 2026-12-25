"""Sites emploi inventés, servis en local, sur le modèle des structures courantes."""

from __future__ import annotations

import html
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote_plus, urlsplit

METIERS = ["Chef de projet informatique", "Technicien de maintenance", "Ingénieur data", "Acheteur", "Développeur Python",
           "Comptable", "Chargée de communication", "Automaticien", "Assistant de direction", "Responsable logistique"]
LIEUX = [("Manche", "La Hague"), ("Gard", "Bagnols-sur-Cèze"), ("Île-de-France", "Châtillon"), ("Drôme", "Pierrelatte")]
GRANDS = [{"id": 10000 + i, "title": f"{METIERS[i % 10]} F/H", "dep": LIEUX[i % 4][0], "ville": LIEUX[i % 4][1],
           "contrat": ["CDI", "CDI", "Stage", "CDD", "Alternance"][i % 5], "jour": i % 28 + 1} for i in range(300)]
STATE = {"vide": False, "petit": 5}


def page(body: str, head: str = "") -> str:
    menu = "".join(f'<li><a href="/{p}">{t}</a></li>' for p, t in (("qui-sommes-nous", "Qui sommes-nous"), ("actualites/12345-rentree", "Actualités"),
                                                                    ("actualites/12346-bilan", "Bilan annuel"), ("contact", "Contact")))
    return f"<!doctype html><html><head>{head}</head><body><nav><ul>{menu}</ul></nav><main>{body}</main><footer><a href='/mentions-legales'>Mentions légales</a></footer></body></html>"


def grand(path: str, query: dict) -> str:
    """6 offres par page, recherche trop large, lieu réduit au département dans la liste."""
    offset = int(query.get("jobOffset", ["0"])[0])
    term = query.get("search", [""])[0] or unquote_plus(path.removeprefix("/grand/SearchJobs").strip("/"))
    rows = GRANDS
    if term:
        words = term.lower().split()
        rows = [o for o in GRANDS if all(w in o["title"].lower() for w in words) or (o["id"] % 17 == 0)]
    here = "/grand/SearchJobs" + (f"/{term}" if term else "")
    cards = "".join(f"""<article class="article--result"><h3><a href="/grand/JobDetail/{o['title'].replace(' ', '-').replace('/', '-')}/{o['id']}?source=Site">{o['title']}</a></h3>
      <span class="list-item-ref">Réf. n°{o['id']}</span><span>•</span><span class="list-item-location">{o['dep']}, France</span><span>•</span>
      <span class="list-item-posted">Publiée {o['jour']:02d}-nov.-2026</span><span>•</span><span class="t">{o['contrat']}</span>
      <a href="/grand/ApplicationMethods?jobId={o['id']}">Postuler</a></article>""" for o in rows[offset:offset + 6])
    pages = "".join(f'<a href="{here}?jobOffset={6 * n}">{n + 1}</a>' for n in range(1, 6) if 6 * n < len(rows))
    following = f'<a href="{here}?jobOffset={offset + 6}" aria-label="Aller à la page suivante">Suiv. &gt;&gt;</a>' if offset + 6 < len(rows) else ""
    return page(f'<form method="post" action="/grand/SearchJobs"><input type="hidden" name="jobSort"><input type="text" name="search"></form>'
                f"<p>{offset + 1}-{min(offset + 6, len(rows))} de {len(rows)} résultats</p>{cards}{pages}{following}")


def grand_detail(offer_id: int) -> str:
    o = GRANDS[offer_id - 10000]
    field = lambda k, v: f"<dl><dt>{k}</dt><dd>{v}</dd></dl>"  # noqa: E731
    head = '<script type="application/ld+json">' + json.dumps({"@type": "JobPosting", "title": o["title"], "datePosted": "2099-01-01"}) + "</script>"
    return page(f"<h1>{o['title']}</h1>" + field("Ref #", offer_id) + field("Pays", "France") + field("Region", o["dep"]) + field("Ville", o["ville"])
                + field("Type de Contrat", o["contrat"]) + "<h2>Description</h2><p>" + ("Vous développez en Python et SQL. " if o["id"] % 2 else "Vous gérez le planning. ") * 12 + "</p>", head)


PETIT = ["Soudeur (H/F)", "Magasinier cariste (H/F)", "Conducteur de travaux (H/F)", "Dessinateur projeteur (H/F)", "Aide comptable (H/F)"]


def petit() -> str:
    """Tableau « maison », sans classe utile ni pagination."""
    rows = "".join(f'<tr><td><a href="/petit/offre.php?id={100 + i}">{t}</a></td><td>{["Cherbourg (50)", "Caen (14)"][i % 2]}</td><td>CDI</td></tr>'
                   for i, t in enumerate(PETIT[:STATE["petit"]]))
    return page(f"<h1>Rejoignez-nous</h1><table>{rows if not STATE['vide'] else ''}</table>")


def boutons() -> str:
    """Titre dans la fiche, lien « Voir l'offre » séparé."""
    return page("".join(f'<div class="row"><div><h2 class="job-title">{t}</h2><p class="job-location">{v}</p><p>{c}</p></div><a class="btn" href="/boutons/jobs/{s}">Voir l\'offre</a></div>'
                        for t, v, c, s in (("Vendeur en magasin", "Nantes", "CDD", "vendeur"), ("Directrice de magasin", "Rennes (35)", "CDI", "directrice"), ("Boucher", "Brest", "CDI", "boucher"))))


def application() -> str:
    """Liste absente du HTML, présente dans les données Next.js."""
    data = {"props": {"pageProps": {"menu": [{"name": "Accueil", "url": "/"}, {"name": "Produits", "url": "/produits"}],
                                    "jobs": [{"title": t, "url": f"/next/jobs/{i}", "location": {"name": v}, "contractType": "CDI", "publishedAt": "2026-12-0%d" % (i + 1)}
                                             for i, (t, v) in enumerate((("Product Manager", "Paris, France"), ("Backend Engineer", "Lyon, France"), ("Designer", "Berlin, Germany")))]}}}
    return page("<div id='__next'></div>", f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script>')


def feed(origin: str, dep: str | None) -> str:
    """Les deux formes courantes : libellés dans la description, ou tout dans le titre."""
    items = [("2026-101 - Soudeur F/H", 100, "&lt;b&gt;Type de contrat :&lt;/b&gt; Contrat à durée déterminée&lt;br/&gt;&lt;b&gt;Lieu :&lt;/b&gt; Cherbourg-en-Cotentin (50)&lt;br/&gt;Un extrait.", "Production", "50"),
             ("Offre d'emploi IT en contrat CDI : Magasinier (Caen - Normandie) Ref:AB-12", 101, "", "IT en contrat CDI", "14")]
    rows = "".join(f"<item><title>{t}</title><link>{origin}/petit/offre.php?id={i}</link><guid>{origin}/o/{i}</guid><description>{d}</description><category>{c}</category><pubDate>Thu, 24 Dec 2026 11:23:51 Z</pubDate></item>"
                   for t, i, d, c, where in items if dep in (None, where))
    return f'<?xml version="1.0" encoding="utf-8"?><rss version="2.0"><channel><title>Offres de la boîte</title><link>{origin}</link>{rows}</channel></rss>'


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        url = urlsplit(self.path)
        path, query = url.path, parse_qs(url.query)
        origin = f"http://{self.headers['Host']}"
        kind, status, body = "text/html; charset=utf-8", 200, None
        if path == "/robots.txt":
            kind, body = "text/plain", f"User-agent: *\nDisallow: /interdit\nDisallow: /*?qtvc=\nSitemap: {origin}/plan.xml\n"
        elif path == "/plan.xml":
            kind = "application/xml"
            body = "<urlset>" + "".join(f"<url><loc>{origin}{u}</loc></url>" for u in (
                "/a-propos", "/emploi/offre-electricien-batiment-8812", "/emploi/offre-plombier-chauffagiste-8813", "/actualites/salon-2026-991")) + "</urlset>"
        elif path == "/accueil":
            body = page('<h1>Travailler chez nous</h1><a href="/grand/SearchJobs">Voir toutes les offres à pourvoir</a><a href="/talents">Rejoignez notre communauté de talents</a>')
        elif path.startswith("/grand/SearchJobs"):
            body = grand(path, query)
        elif path.startswith("/grand/JobDetail/"):
            body = grand_detail(int(path.rsplit("/", 1)[1]))
        elif path == "/petit/":
            body = petit()
        elif path == "/petit/offre.php":
            body = page(f"<h1>{PETIT[int(query['id'][0]) - 100]}</h1><p>Lieu : Cherbourg-en-Cotentin (50)</p><p>Poste en atelier.</p>")
        elif path == "/boutons/":
            body = boutons()
        elif path == "/next/":
            body = application()
        elif path.startswith("/emploi/"):
            body = page("<h1>Électricien bâtiment H/F</h1><p>Lieu de travail : Saint-Lô (50)</p><p>Type de contrat : CDI</p><p>Pose de tableaux.</p>")
        elif path == "/js/":
            body = '<html><head><script src="/app.js"></script></head><body><div id="root"></div></body></html>'
        elif path == "/protege/":
            body = "<!doctype html><html><head><title></title></head><body><script>(function(){var p=['" + "K9QFOL3KQg" * 4000 + "']})()</script></body></html>"
        elif path == "/protege/liste":
            body = page("".join(f'<h3><a href="/fr/talents/offer/{i}">{t}</a></h3>' for i, t in (("2026-54913", "STAGE - Pilotage production - H/F"), ("P2018-002479-2", "CDI - Responsable performance"),
                        ("P2027-000140-1", "CDI - Mécanicien naval - F/H"))) + '<a href="?page=1">Page 2</a><a href="?page=1">Page suivante</a>')
        elif path == "/blog/":
            body = page("".join(f'<article><h3><a href="/blog/{i}-notre-bel-article-numero-{i}">{html.escape(t)}</a></h3></article>' for i, t in ((101, "La vie au bureau"), (102, "Notre bilan carbone"), (103, "Un nouveau siège"))))
        elif path == "/flux/offres.rss":
            kind, body = "application/rss+xml; charset=utf-8", feed(origin, query.get("dep", [None])[0])
        elif path == "/flux/tous-les-flux-rss.aspx":
            body = page("<h1>Flux RSS</h1>" + "".join(f'<li><a href="/flux/offres.rss{q}">Afficher les offres en flux RSS pour : {t} {t}</a></li>' for q, t in (("", "Tout"), ("?dep=50", "Manche (50)"), ("?dep=99", "Vide"))))
        elif path == "/flux/bombe.rss":
            kind, body = "application/rss+xml", '<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "aaaa">]><rss><channel><title>&a;</title></channel></rss>'
        elif path == "/flux/atom.xml":
            kind, body = "application/atom+xml", '<feed xmlns="http://www.w3.org/2005/Atom"><title>Offres</title><entry><id>a1</id><title>Comptable</title><link rel="self" href="/x"/><link href="/petit/offre.php?id=104"/><updated>2026-12-10T08:00:00Z</updated></entry><entry><title>Piège</title><link href="javascript:alert(1)"/></entry></feed>'
        elif path == "/flux/js":
            body = '<html><head><link rel="alternate" type="application/rss+xml" title="Offres d\'emploi" href="/flux/offres.rss"><link rel="alternate" type="application/rss+xml" title="Actualités" href="/news.rss"><script src="/app.js"></script></head><body></body></html>'
        elif path.startswith("/public/offres"):
            start = int(path.rsplit("/", 1)[1].split("-")[0]) if "suite" in path else 0
            if start == 40 and query.get("panne"):
                status, body = 503, "panne"
            else:
                more = f'<a href="/public/offres.suite/{start + 20}-{start + 39}?lieux=50D{"&panne=1" if query.get("panne") else ""}">Afficher les 20 offres suivantes</a>' if start < 40 else ""
                body = page("<h1>58 offres - Manche (50)</h1>" + "".join(f'<li><h2><a href="/public/detail/21{i:02d}WX">Poste numéro {i} (H/F)</a></h2><p>50 - Cherbourg</p></li>' for i in range(start, min(58, start + 20))) + more)
        elif path == "/redirige":
            self.send_response(302)
            self.send_header("Location", "/petit/")
            self.end_headers()
            return
        elif path == "/bloque":
            status, body = 403, "non"
        if body is None:
            status, body = 404, "absent"
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def serve(port: int = 0) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    server.url = f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


if __name__ == "__main__":
    print(serve(9100).url, flush=True)
    threading.Event().wait()
