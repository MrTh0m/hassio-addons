"""Structure relevée sur un vrai site Avature (contenu et domaine remplacés)."""

from app import generic

BASE = "https://jobs.exemple.fr/fr_FR/jobs"


def card(slug, number, title, posted):
    link = f"{BASE}/JobDetail/{slug}/{number}?source=External%2BCareers%2BMarketplace"
    shared = link.replace(":", "%3A").replace("/", "%2F").replace("?", "%3F")
    return f"""<article class="article article--result 1"> <div class="article__header"> <div class="article__header__text"> <h3 class="article__header__text__title title">
<a class="link link--legacy" href="{link}"> {title} </a> </h3> <div class="article__header__text__subtitle"> <span class="list-item-ref">Réf. n°{number}</span>
<span class="separator">&nbsp;•&nbsp;</span> <span class="list-item-location">Manche, France</span> <span class="separator">&nbsp;•&nbsp;</span> <span class="list-item-posted">Publiée {posted}</span>
<span class="separator">&nbsp;•&nbsp;</span> <span class="list-item-jobTypeOfEmployment">CDI</span> </div> </div> </div>
<div class="article__footer"> <a class="button button--primary" href="{BASE}/ApplicationMethods?jobId={number}&amp;source=External%2BCareers%2BMarketplace" aria-label="Postuler pour "> Postuler </a>
<a class="button button--share" aria-label="Partager l'offre de {title} sur les réseaux sociaux" role="button"> Partager </a> <ul class="list list--share">
<li><a aria-label="Partager {title} avec un ami par e-mail" href="mailto:?subject=x">Email</a></li>
<li><a aria-label="Partager {title} sur Facebook" href="https://www.facebook.com/sharer/sharer.php?u={shared}&amp;display=popup">Facebook</a></li>
<li><a aria-label="Partager {title} sur WhatsApp" href="https://wa.me?text={shared}">WhatsApp</a></li>
<li><a aria-label="Partager {title} sur LinkedIn" href="https://www.linkedin.com/sharing/share-offsite/?url={shared}">LinkedIn</a></li></ul> </div> </article>"""


PAGES = "".join(f'<li><a href="{BASE}/SearchJobs/?jobRecordsPerPage=6&amp;jobOffset={6 * n}" aria-label="Aller au numéro de page {n + 1}"> {n + 1} </a></li>' for n in range(1, 6))
HTML = f"""<body><header><nav aria-label="Menu principal"><ul><li><a href="{BASE}/SearchJobs"><span> Nos offres d'emploi </span></a></li><li><a href="https://www.exemple.fr/fr">Qui sommes-nous ?</a></li>
<li><a href="{BASE}/Login">Connexion</a></li><li><a href="https://jobs.exemple.fr/en_US/jobs/SearchJobs">English</a></li></ul></nav></header><main>
<form action="{BASE}/SearchJobs" method="post" role="search"><input type="hidden" name="jobSort"><input type="text" name="search"><select name="2894[]" multiple></select></form>
<div class="list-controls__text__legend"> 1-6 de 754 résultats </div><ul><li role="option" aria-label="Trier les offres par Pays"><span> Pays </span></li></ul>
{card("Responsable-Des-Autorisations-de-Travail-RDAT", 17525, "Responsable Des Autorisations de Travail (RDAT) F/H", "10-déc.-2026")}
{card("Contr-leur-de-projets", 17730, "Contrôleur de projets F/H", "24-déc.-2026")}
<nav aria-label="Pagination"><ul><li> 1 </li>{PAGES}<li><a href="{BASE}/SearchJobs/?jobRecordsPerPage=6&amp;jobOffset=6" aria-label="Aller au numéro de page Suiv. &gt;&gt;"> Suiv. &gt;&gt; </a></li></ul></nav></main>
<footer><a href="https://www.exemple.fr/jobs/fr/mentions-legales">Conditions générales</a><a href="https://www.exemple.fr/fr/actus">Restez informé(e)</a></footer></body>"""


def test_liste():
    soup = generic.soup_of(HTML)
    offers, _ = generic.offers_in(HTML, f"{BASE}/SearchJobs", soup)
    assert [{k: v for k, v in o.items() if k not in ("excerpt", "company")} for o in offers] == [
        {"id": f"{BASE}/JobDetail/Responsable-Des-Autorisations-de-Travail-RDAT/17525", "url": f"{BASE}/JobDetail/Responsable-Des-Autorisations-de-Travail-RDAT/17525",
         "title": "Responsable Des Autorisations de Travail (RDAT) F/H", "location": "Manche, France", "contract": "CDI", "posted": "2026-12-10"},
        {"id": f"{BASE}/JobDetail/Contr-leur-de-projets/17730", "url": f"{BASE}/JobDetail/Contr-leur-de-projets/17730",
         "title": "Contrôleur de projets F/H", "location": "Manche, France", "contract": "CDI", "posted": "2026-12-24"}]
    assert generic.total_in(soup) == 754 and generic.search_urls(soup, BASE) == [f"{BASE}/SearchJobs?search={{}}"]
    assert generic.next_page(soup, f"{BASE}/SearchJobs", set()) == f"{BASE}/SearchJobs/?jobRecordsPerPage=6&jobOffset=6"


def test_accueil_mene_a_la_liste():
    html = f"""<body><nav><a href="{BASE}/SearchJobs">Nos offres d'emploi</a><a href="https://www.exemple.fr/jobs/fr">Plus qu'un job !</a><a href="{BASE}/Login">Connexion</a></nav>
      <a href="{BASE}/RecommendationMethods">Commencez ici</a><a href="{BASE}/SearchJobs">Voir toutes les offres à pourvoir</a><a href="{BASE}/TalentCommunity?source=CRM">Rejoignez notre communauté de talents</a></body>"""
    assert generic.offers_in(html, BASE) == ([], None)
    assert generic.list_links(generic.soup_of(html), BASE)[0] == f"{BASE}/SearchJobs"
