"""Construit app/data/lieux.json.gz (communes, départements, régions, coordonnées).

Sources :
  - @etalab/decoupage-administratif (npm, INSEE) : noms, codes, population ;
  - geonamescache (PyPI, données GeoNames CC BY 4.0) : coordonnées.

Usage : python3 tools/build_places.py <dossier etalab/data> <cities500.json>
"""
import gzip
import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.text import norm  # noqa: E402

etalab, cities = Path(sys.argv[1]), Path(sys.argv[2])
coords = defaultdict(list)
for c in json.loads(cities.read_text()).values():
    if c["countrycode"] == "FR":
        coords[(norm(c["name"]), c["admin1code"])].append(c)

source = json.loads((etalab / "communes.json").read_text())
region_of = {c["code"]: c["region"] for c in source if c.get("region")}
# Communes nouvelles (La Hague...) : GeoNames connaît souvent les anciennes communes seulement.
former = defaultdict(list)
for c in source:
    if c.get("chefLieu") and c["type"] != "commune-actuelle":
        for g in coords.get((norm(c["nom"]), region_of.get(c["chefLieu"])), []):
            former[c["chefLieu"]].append([g["latitude"], g["longitude"]])

communes, by_cp, by_dep = [], defaultdict(list), defaultdict(list)
for c in source:
    if c["type"] != "commune-actuelle" or not c.get("departement"):
        continue
    found = coords.get((norm(c["nom"]), c["region"]), [])
    pos = None
    if found:
        best = min(found, key=lambda g: abs(g["population"] - c.get("population", 0)))
        pos = [round(best["latitude"], 3), round(best["longitude"], 3)]
        by_dep[c["departement"]].append(pos)
        for cp in c.get("codesPostaux", []):
            by_cp[cp].append(pos)
    elif former.get(c["code"]):
        pos = [round(sum(p[i] for p in former[c["code"]]) / len(former[c["code"]]), 3) for i in (0, 1)]
    communes.append([c["nom"], c["departement"], c.get("population", 0), pos, c.get("codesPostaux", []), c["code"]])


def mean(points):
    return [round(sum(p[i] for p in points) / len(points), 3) for i in (0, 1)] if points else None


approx = 0
for c in communes:
    if c[3] is None:
        c[3] = mean([p for cp in c[4] for p in by_cp.get(cp, [])]) or mean(by_dep.get(c[1], []))
        approx += 1
    c[4] = c[4][:3]
deps = [[d["code"], d["nom"], d["region"], mean(by_dep.get(d["code"], []))]
        for d in json.loads((etalab / "departements.json").read_text())]
regs = [[r["code"], r["nom"]] for r in json.loads((etalab / "regions.json").read_text())]
out = Path(__file__).resolve().parent.parent / "app/data/lieux.json.gz"
raw = json.dumps({"communes": communes, "departements": deps, "regions": regs},
                 ensure_ascii=False, separators=(",", ":")).encode()
out.write_bytes(gzip.compress(raw, 9, mtime=0))
print(len(communes), "communes,", approx, "positions approchées,", out.stat().st_size // 1024, "Ko")
