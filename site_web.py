#!/usr/bin/env python3
"""Construit le site statique publié sur GitHub Pages (dossier site/).

  - site/index.html : app.html avec la marque « Vigie des initiés »
    (le nom « Sentinelle » appartient à une application commerciale existante) ;
  - site/data/donnees.js, site/data/cours.js, site/data/photos/ : copiés depuis data/.
La liste d'actifs personnelle n'est jamais dans le site : elle est importée sur l'appareil (code perso).
"""
import shutil
from pathlib import Path

ICI = Path(__file__).resolve().parent
SITE = ICI / "site"
page = (ICI / "app.html").read_text(encoding="utf-8")
page = page.replace("<title>Sentinelle perso</title>", "<title>Vigie des initiés</title>")
page = page.replace("${marque}SENTINELLE</div>", "${marque}VIGIE</div>")
assert "<title>Vigie des initiés</title>" in page and "VIGIE</div>" in page, "marque non remplacée"

if SITE.exists():
    shutil.rmtree(SITE)
(SITE / "data").mkdir(parents=True)
(SITE / "index.html").write_text(page, encoding="utf-8")
(SITE / ".nojekyll").write_text("")
for f in ("donnees.js", "cours.js"):
    shutil.copy2(ICI / "data" / f, SITE / "data" / f)
if (ICI / "data" / "photos").exists():
    shutil.copytree(ICI / "data" / "photos", SITE / "data" / "photos")
print(f"site/ prêt : index.html ({len(page) // 1024} Ko) + données")
