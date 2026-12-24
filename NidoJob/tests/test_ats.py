import pytest

from app import ats
from app.net import FetchError


class Fake:
    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def json(self, url, method="GET", **kwargs):
        self.calls.append((url, kwargs.get("json")))
        answer = self.answers(url, kwargs.get("json")) if callable(self.answers) else self.answers
        return answer

    def fetch(self, _url, **_):
        return type("R", (), {"text": self.answers})


@pytest.mark.parametrize("url,expected", [
    ("https://boards.greenhouse.io/acme/jobs/123", ("greenhouse", "acme")),
    ("https://job-boards.eu.greenhouse.io/acme", ("greenhouse", "acme")),
    ("https://boards.greenhouse.io/embed/job_board?for=acme", ("greenhouse", "acme")),
    ("https://jobs.lever.co/acme/uuid", ("lever", "|acme")),
    ("https://jobs.eu.lever.co/acme", ("lever", "eu.|acme")),
    ("https://jobs.ashbyhq.com/acme", ("ashby", "acme")),
    ("https://apply.workable.com/acme/", ("workable", "acme")),
    ("https://acme.recruitee.com/o/poste", ("recruitee", "acme")),
    ("https://acme.jobs.personio.de/", ("personio", "acme|de")),
    ("https://acme.teamtailor.com/jobs", ("teamtailor", "acme")),
    ("https://acme.wd3.myworkdayjobs.com/fr-FR/Carrieres", ("workday", "acme|wd3|Carrieres")),
    ("https://www.teamtailor.com/", None), ("https://www.recruitee.com/", None), ("https://exemple.fr/jobs", None)])
def test_detection_par_adresse(url, expected):
    assert ats.detect(url) == expected


def test_detection_dans_la_page():
    html = '<script src="https://boards.greenhouse.io/embed/job_board/js?for=acme"></script>'
    assert ats.detect("https://acme.fr/jobs", html) == ("greenhouse", "acme")
    assert ats.detect("https://acme.fr/jobs", '{"u":"https:\\/\\/jobs.lever.co\\/acme"}') == ("lever", "|acme")


def test_greenhouse():
    _, offers, _ = ats.read(Fake({"jobs": [{"id": 1, "absolute_url": "https://x/1", "title": "Dev", "location": {"name": "Paris"},
                                            "first_published": "2026-12-01T08:00:00-04:00", "content": "&lt;p&gt;Du &lt;b&gt;Python&lt;/b&gt;&lt;/p&gt;"}]}), "greenhouse", "acme")
    assert offers[0]["description"] == "Du Python" and offers[0]["posted"] == "2026-12-01"


def test_lever():
    fake = Fake([{"id": "a", "hostedUrl": "https://x/a", "text": "Dev", "categories": {"location": "Paris", "allLocations": ["Paris", "Lyon"], "commitment": "CDI"},
                  "workplaceType": "remote", "createdAt": 1764547200000, "descriptionPlain": "Bonjour", "lists": [{"text": "Profil", "content": "<li>SQL</li>"}]}])
    _, offers, _ = ats.read(fake, "lever", "eu.|acme")
    assert fake.calls[0][0].startswith("https://api.eu.lever.co/v0/postings/acme") and offers[0]["location"] == "Paris / Lyon"
    assert offers[0]["remote"] and "SQL" in offers[0]["description"]


def test_ashby_workable_recruitee_teamtailor():
    _, offers, _ = ats.read(Fake({"jobs": [{"id": "1", "jobUrl": "https://x", "title": "Dev", "location": "Paris", "secondaryLocations": [{"location": "Lille"}],
                                            "employmentType": "Intern", "isRemote": False, "publishedAt": "2026-12-01T00:00:00Z", "descriptionPlain": "d"},
                                           {"id": "2", "isListed": False, "title": "Caché"}]}), "ashby", "acme")
    assert len(offers) == 1 and offers[0]["contract"] == "Stage"
    row = {"shortcode": "A", "url": "https://x", "title": "Dev", "city": "Paris", "country": "France", "published_on": "2026-12-01"}
    name, offers, _ = ats.read(Fake({"name": "Acme", "jobs": [row, {**row, "city": "Lyon"}]}), "workable", "acme")
    assert name == "Acme" and len(offers) == 1 and offers[0]["location"] == "Paris, France / Lyon, France"
    _, offers, _ = ats.read(Fake({"offers": [{"id": 1, "careers_url": "https://x", "title": "Dev", "city": "Lyon", "country": "France",
                                              "employment_type_code": "fulltime_fixed_term", "published_at": "2026-05-29 14:07:42 UTC"}]}), "recruitee", "acme")
    assert offers[0]["contract"] == "fulltime fixed term" and offers[0]["posted"] == "2026-05-29"
    name, offers, _ = ats.read(Fake({"title": "Acme", "items": [{"id": "1", "url": "https://x", "title": "Dev", "date_published": "2026-12-15T16:44:07+01:00",
        "content_html": "<p>x</p>", "_jobposting": {"jobLocation": [{"address": {"addressLocality": "Paris", "postalCode": "75004", "addressCountry": "FR"}}]}}]}), "teamtailor", "acme")
    assert name == "Acme" and offers[0]["location"] == "Paris, 75004, FR"


def test_personio():
    xml = """<workzag-jobs><position><id>7</id><office>Paris</office><additionalOffices><office>Lyon</office></additionalOffices><name>Dev</name>
      <jobDescriptions><jobDescription><name>Missions</name><value><![CDATA[<p>Coder</p>]]></value></jobDescription></jobDescriptions>
      <employmentType>permanent</employmentType><createdAt>2026-12-01T10:00:00+00:00</createdAt></position></workzag-jobs>"""
    _, offers, _ = ats.read(Fake(xml), "personio", "acme|de")
    assert offers[0] | {"description": ""} == {"id": "7", "url": "https://acme.jobs.personio.de/job/7", "title": "Dev", "location": "Paris / Lyon",
                                             "contract": "CDI", "posted": "2026-12-01", "description": ""}
    with pytest.raises(FetchError):
        ats.read(Fake('<!DOCTYPE x [<!ENTITY a "b">]><x/>'), "personio", "acme|de")


def workday(total):
    def answer(_url, body):
        start = body["offset"]
        rows = [{"title": f"Poste {i}", "externalPath": f"/job/Paris/Poste_R{i}", "locationsText": "Paris", "postedOn": "Posted Yesterday"}
                for i in range(start, min(start + 20, total))]
        return {"total": total if start == 0 else 0, "jobPostings": rows}
    return Fake(answer)


def test_workday_total_seulement_sur_la_premiere_page():
    _, offers, complete = ats.read(workday(45), "workday", "acme|wd3|Site")
    assert len(offers) == 45 and complete


def test_workday_longue_liste_par_recherche():
    fake = workday(2000)
    _, offers, complete = ats.read(fake, "workday", "acme|wd3|Site", ["data"])
    assert not complete and len(offers) == 100 and {c[1]["searchText"] for c in fake.calls} == {"", "data"}


def test_identifiant_invalide():
    with pytest.raises(FetchError):
        ats.read(Fake({}), "greenhouse", "../../x")
