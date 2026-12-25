"""Texte : normalisation, contrats, dates, nettoyage du HTML."""

from __future__ import annotations

import html
import re
import unicodedata
from datetime import date, datetime, timedelta, timezone

CONTRACTS = ["CDI", "CDD", "Intérim", "Alternance", "Stage", "Freelance"]

_CONTRACT_RE = [
    ("Alternance", r"alternan\w*|apprenti\w*|contrats? pro|professionnalisation|apprenticeship|working student"),
    ("Stage", r"stages?|stagiaires?|internship|intern|trainee|praktikum"),
    ("Intérim", r"interim\w*|mission temporaire"),
    ("Freelance", r"freelance|independant|contractor|portage"),
    ("CDD", r"cdd|duree determinee|fixed term|temporary|saisonnier|vacation|vacataire"),
    ("CDI", r"cdi|cdic|duree indeterminee|permanent"),
]
_CONTRACT_RE = [(n, re.compile(rf"\b(?:{p})\b")) for n, p in _CONTRACT_RE]

MONTHS = {
    "janv": 1, "jan": 1, "fevr": 2, "fev": 2, "feb": 2, "mars": 3, "mar": 3, "avr": 4, "apr": 4, "mai": 5,
    "may": 5, "juin": 6, "jun": 6, "juil": 7, "jul": 7, "aou": 8, "aug": 8, "sep": 9, "oct": 10,
    "nov": 11, "dec": 12,
}


def norm(value: str | None) -> str:
    """Minuscules, sans accents ni ponctuation, espaces simples."""
    value = unicodedata.normalize("NFKD", (value or "").replace("œ", "oe").replace("Œ", "oe").replace("æ", "ae"))
    value = "".join(c for c in value if not unicodedata.combining(c)).lower()
    # C++ et C# restent distincts de C.
    value = re.sub(r"(?<=\b[a-z])\+\+", "plusplus", value)
    value = re.sub(r"(?<=\b[a-z])#", "sharp", value)
    return re.sub(r"[^a-z0-9]+", " ", value).strip()


def squash(value: str | None) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def html_to_text(value: str | None) -> str:
    """HTML vers texte brut avec retours à la ligne. Accepte le HTML échappé (Greenhouse)."""
    if not value:
        return ""
    if "&lt;" in value and "<" not in value:
        value = html.unescape(value)
    value = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", value)
    value = re.sub(r"(?i)<li[^>]*>", "\n- ", value)
    value = re.sub(r"(?i)<(br|/p|/div|/h[1-6]|/ul|/ol|/tr|/dd|/dt|/section)[^>]*>", "\n", value)
    value = html.unescape(re.sub(r"<[^>]+>", " ", value)).replace("\xa0", " ")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in value.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def contracts_in(*values: str | None) -> list[str]:
    """Types de contrat cités dans des textes courts (étiquette, titre)."""
    text = " ".join(norm(v) for v in values if v)
    # « contrat à durée indéterminée » contient « déterminée » précédé de « in » : \b suffit.
    return [name for name, pattern in _CONTRACT_RE if pattern.search(text)]


def contract_of(label: str | None, title: str | None = None, description: str | None = None) -> list[str]:
    """Contrats d'une offre : étiquette, sinon titre, sinon description si elle n'en cite qu'un."""
    for value in (label, title):
        found = contracts_in(value)
        if found:
            return found
    found = contracts_in(description)
    return found if len(found) == 1 else []


def parse_date(value) -> str | None:
    """Date ISO (AAAA-MM-JJ) depuis les formats rencontrés sur les sites."""
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        seconds = value / 1000 if value > 1e11 else value
        return datetime.fromtimestamp(seconds, timezone.utc).date().isoformat()
    text = str(value).strip()
    today = date.today()
    try:
        match = re.search(r"\b(\d{4})-(\d{2})-(\d{2})", text)
        if match:
            return date(*map(int, match.groups())).isoformat()
        match = re.search(r"\b(\d{1,2})[/.](\d{1,2})[/.](\d{4})\b", text)
        if match:
            day, month, year = map(int, match.groups())
            return date(year, month, day).isoformat()
        plain = norm(text)
        match = re.search(r"\b(\d{1,2})(?:er|st|nd|rd|th)? ([a-z]{3,9}) (\d{4})\b", plain)
        parts = (match[1], match[2], match[3]) if match else None
        if not parts:
            match = re.search(r"\b([a-z]{3,9}) (\d{1,2}) (\d{4})\b", plain)
            parts = (match[2], match[1], match[3]) if match else None
        if parts:
            month = next((n for key, n in MONTHS.items() if parts[1].startswith(key)), None)
            if month:
                return date(int(parts[2]), month, int(parts[0])).isoformat()
        if re.search(r"\b(aujourd hui|today|just posted)\b|\b(heures?|hours?|minutes?) ?(ago)?\b", plain):
            return today.isoformat()
        if re.search(r"\b(hier|yesterday)\b", plain):
            return (today - timedelta(days=1)).isoformat()
        match = re.search(r"\b(\d+) (jour|day|semaine|week|mois|month)", plain)
        if match and "30 days" not in plain:
            factor = {"jour": 1, "day": 1, "semaine": 7, "week": 7, "mois": 30, "month": 30}[match[2]]
            return (today - timedelta(days=int(match[1]) * factor)).isoformat()
    except ValueError:
        return None
    return None


def sane_date(value: str | None) -> str | None:
    """Écarte les dates de publication situées dans le futur (balises erronées)."""
    return value if value and value <= (date.today() + timedelta(days=1)).isoformat() else None


def clean_title(title: str) -> str:
    return squash(html.unescape(title or "")).strip(" -|•·")


def title_key(title: str) -> str:
    """Titre comparable entre deux sites : sans (H/F), F/H, « m/w/d »..."""
    key = re.sub(r"(?i)^\s*\W*(cdi|cdd|stage|stagiaire|alternance|alternant\(?e?\)?|apprentissage|int[ée]rim|freelance)\s*[-–:|]\s*", " ", title)
    key = norm(re.sub(r"(?i)\(?\b(h\s*/\s*f(\s*/\s*[xn])?|f\s*/\s*h(\s*/\s*[xn])?|m\s*/\s*[fw](\s*/\s*[dx])?)\b\)?", " ", key))
    return key
