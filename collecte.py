#!/usr/bin/env python3
"""Sentinelle perso : collecte des déclarations publiques officielles.

Sources (toutes gratuites et publiques) :
  - Congrès US (Chambre) : rapports de transactions STOCK Act, disclosures-clerk.house.gov
  - SEC Form 4 : opérations des dirigeants d'entreprises US (EDGAR)
  - SEC 13F : portefeuilles trimestriels des grands fonds (EDGAR)
  - AMF : déclarations des dirigeants de sociétés françaises (BDIF)

Écrit data/donnees.js (lu par app.html) et data/donnees.json.
Usage : .venv/bin/python collecte.py [--rapide]
"""
import io
import json
import re
import subprocess
import sys
import time
import unicodedata
import urllib.request
import zipfile
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

try:
    import pypdf
except ImportError:  # pragma: no cover
    sys.exit("pypdf manquant : lancer  .venv/bin/pip install pypdf")

ICI = Path(__file__).resolve().parent
DATA = ICI / "data"
CACHE = DATA / "cache"
CONFIG = json.loads((ICI / "config.json").read_text(encoding="utf-8"))
if (ICI / "config_perso.json").exists():  # partie personnelle, absente du dépôt GitHub
    CONFIG.update({k: v for k, v in json.loads((ICI / "config_perso.json").read_text(encoding="utf-8")).items() if not k.startswith("_")})
UA_SEC = CONFIG["user_agent_sec"]
UA_WEB = "Mozilla/5.0 (Macintosh) SentinellePerso/1.0"
AUJ = date.today()
LIMITE = AUJ - timedelta(days=CONFIG.get("jours_historique", 120))
RAPIDE = "--rapide" in sys.argv
_dernier_sec = [0.0]


def log(*a):
    print(*a, flush=True)


def get(url, sec=False, essais=3):
    if sec:  # SEC : max 10 requêtes/s
        attente = 0.12 - (time.time() - _dernier_sec[0])
        if attente > 0:
            time.sleep(attente)
        _dernier_sec[0] = time.time()
    req = urllib.request.Request(url, headers={"User-Agent": UA_SEC if sec else UA_WEB,
                                               "Accept-Encoding": "identity"})
    for i in range(essais):
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001
            if i == essais - 1:
                raise
            time.sleep(1.5 * (i + 1))
    return b""


def cache_lire(cat, cle):
    f = CACHE / cat / f"{cle}.json"
    if f.exists():
        try:
            return json.loads(f.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return None
    return None


def cache_ecrire(cat, cle, val):
    d = CACHE / cat
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{cle}.json").write_text(json.dumps(val, ensure_ascii=False), encoding="utf-8")


def texte_pdf(octets):
    r = pypdf.PdfReader(io.BytesIO(octets))
    return "\n".join((p.extract_text() or "") for p in r.pages)


def nombre(s):
    try:
        return float(re.sub(r"[\s\u00a0\u202f,]", "", str(s)))
    except (TypeError, ValueError):
        return None


def local(tag):
    return tag.rsplit("}", 1)[-1]


# ---------------------------------------------------------------- Congrès US
TYPES_PTR = {"P": "achat", "S": "vente", "S (partial)": "vente partielle", "E": "échange"}
RE_TX = re.compile(
    r"\[(?P<kind>[A-Z]{2})\]\s*(?P<type>S \(partial\)|P|S|E)\s+(?P<d1>\d{2}/\d{2}/\d{4})\s+"
    r"(?P<d2>\d{2}/\d{2}/\d{4})\s+(?P<amt>(?:Spouse/DC\s+)?Over\s+\$[\d,]+(?:\.\d+)?|\$[\d,]+(?:\.\d+)?(?:\s*-\s*(?:\$[\d,]+(?:\.\d+)?)?)?)")
RE_ENTETE = re.compile(r"Filing ID #\d+|ID\s+Owner\s+Asset\s+Transaction\s+Type\s+Date\s+Notification\s+Date\s+Amount\s+Cap\.\s+Gains\s+>\s+\$200\?")
# ligne d'opération dont la fin du nom d'actif « Stock (XXX) [ST] » est renvoyée à la page suivante
RE_COUPE = re.compile(r"(?P<deb>[^\n\[\]]*?)\s(?P<op>(?:S \(partial\)|P|S|E)\s+\d{2}/\d{2}/\d{4}\s+\d{2}/\d{2}/\d{4}\s+[^\n]+)\n\s*(?P<suite>[^\n]*\[[A-Z]{2}\])[ \t]*\n")
GENRES = {"ST": "action", "OP": "option", "CT": "crypto", "EF": "ETF", "MF": "fonds", "GS": "obligation d'État",
          "CS": "obligation", "OT": "autre", "PS": "action non cotée", "OI": "autre", "AB": "titre adossé"}


def montant_ptr(s):
    """(min, max) : fourchette, « Over $x » -> (x, None), montant exact « $710.52 » -> (x, x)."""
    v = [nombre(x) for x in re.findall(r"\$([\d,]+(?:\.\d+)?)", s)]
    v = [x for x in v if x]
    if not v:
        return None, None
    if len(v) > 1:
        return v[0], v[1]
    if "Over" in s or "-" in s:
        return v[0], None
    return v[0], v[0]


def analyser_ptr(txt):
    nom = re.search(r"Name:\s*(?:Hon\.\s*)?(.+)", txt)
    etat = re.search(r"State/District:\s*([A-Z]{2}\d*)", txt)
    corps = txt
    m0 = re.search(r"\$200\?", txt)
    if m0:
        corps = txt[m0.end():]
    corps = RE_ENTETE.sub("\n", corps)  # en-têtes et numéros de page répétés
    corps = re.sub(r"\n\s*\n", "\n", corps)
    corps = RE_COUPE.sub(lambda m: f"{m.group('deb')} {m.group('suite')} {m.group('op')}\n", corps)
    txs, debut = [], 0
    for m in RE_TX.finditer(corps):
        bloc = corps[debut:m.start()]
        debut = m.end()
        if "$200?" in bloc:  # en-tête du tableau répété en haut de chaque page
            bloc = bloc.rsplit("$200?", 1)[1]
        lignes = [l.strip() for l in bloc.split("\n") if l.strip()]
        garde = [l for l in lignes if ":" not in l and not l.startswith("*") and "Filing ID" not in l]
        actif = " ".join(garde[-3:]).strip()
        proprio = ""
        mo = re.match(r"^(SP|JT|DC)\s+(.*)", actif)
        if mo:
            proprio, actif = {"SP": "conjoint", "JT": "joint", "DC": "enfant"}[mo.group(1)], mo.group(2)
        tk = re.search(r"\(([A-Z][A-Z0-9.\-]{0,6})\)\s*$", actif)
        ticker = tk.group(1) if tk else ""
        nom_actif = re.sub(r"\s*\([A-Z][A-Z0-9.\-]{0,6}\)\s*$", "", actif).strip(" -")
        mn, mx = montant_ptr(m.group("amt"))
        d1 = datetime.strptime(m.group("d1"), "%m/%d/%Y").date().isoformat()
        txs.append({"ticker": ticker, "actif": nom_actif[:120], "genre": GENRES.get(m.group("kind"), m.group("kind")),
                    "sens": TYPES_PTR[m.group("type")], "date_op": d1, "montant_min": mn, "montant_max": mx,
                    "proprietaire": proprio})
    return {"v": 3, "nom": nom.group(1).strip() if nom else "", "etat": etat.group(1) if etat else "", "transactions": txs}


def collecter_congres():
    log("== Congrès US (STOCK Act, Chambre des représentants)")
    depots = []
    annees = list(range(AUJ.year, LIMITE.year - 1, -1))
    for an in annees:
        try:
            z = zipfile.ZipFile(io.BytesIO(get(f"https://disclosures-clerk.house.gov/public_disc/financial-pdfs/{an}FD.zip")))
            xml = z.read(f"{an}FD.xml").decode("utf-8-sig")
        except Exception as e:  # noqa: BLE001
            log("  index", an, "indisponible :", e)
            continue
        for mb in ET.fromstring(xml).iter("Member"):
            if (mb.findtext("FilingType") or "") != "P":
                continue
            d = datetime.strptime(mb.findtext("FilingDate"), "%m/%d/%Y").date()
            if d < LIMITE:
                continue
            depots.append({"doc": mb.findtext("DocID"), "an": an, "date_depot": d.isoformat(),
                           "nom": f"{mb.findtext('First')} {mb.findtext('Last')}".strip(),
                           "etat": mb.findtext("StateDst") or ""})
    depots.sort(key=lambda x: x["date_depot"], reverse=True)
    depots = depots[: CONFIG.get("max_declarations_congres", 200) if not RAPIDE else 40]
    sortie, nouveaux = [], 0
    for i, dp in enumerate(depots):
        url = f"https://disclosures-clerk.house.gov/public_disc/ptr-pdfs/{dp['an']}/{dp['doc']}.pdf"
        res = cache_lire("congres", dp["doc"])
        if res is None or res.get("v") != 3:
            try:
                res = analyser_ptr(texte_pdf(get(url)))
            except Exception as e:  # noqa: BLE001
                res = {"erreur": str(e)[:80], "transactions": []}
            cache_ecrire("congres", dp["doc"], res)
            nouveaux += 1
            time.sleep(0.1)
        if (i + 1) % 25 == 0:
            log(f"  {i + 1}/{len(depots)} déclarations lues")
        base = {"source": "congres", "personne": dp["nom"], "etat": dp["etat"], "date_publication": dp["date_depot"],
                "url": url}
        if not res.get("transactions"):
            sortie.append({**base, "id": f"ptr-{dp['doc']}", "ticker": "", "actif": "Déclaration manuscrite ou scannée : voir le PDF",
                           "sens": "?", "illisible": True})
        for j, t in enumerate(res["transactions"]):
            sortie.append({**base, **t, "id": f"ptr-{dp['doc']}-{j}"})
    log(f"  {len(depots)} déclarations ({nouveaux} nouvelles), {len(sortie)} lignes")
    return sortie


# ---------------------------------------------------------------- SEC Form 4
CODES_F4 = {"P": "achat", "S": "vente", "A": "attribution", "M": "exercice d'options", "F": "retenue fiscale",
            "G": "donation", "D": "cession à l'émetteur", "C": "conversion", "X": "exercice d'options", "J": "autre"}
_tickers = {}


def table_tickers():
    if not _tickers:
        f = CACHE / "company_tickers.json"
        if not f.exists() or time.time() - f.stat().st_mtime > 7 * 86400:
            CACHE.mkdir(parents=True, exist_ok=True)
            f.write_bytes(get("https://www.sec.gov/files/company_tickers.json", sec=True))
        for v in json.loads(f.read_text()).values():
            _tickers[v["ticker"].upper()] = (v["cik_str"], v["title"])
    return _tickers


def analyser_form4(xml):
    root = ET.fromstring(xml)
    g = lambda el, p: (el.findtext(p) or "").strip() if el is not None else ""  # noqa: E731
    iss = root.find("issuer")
    own = root.find("reportingOwner")
    rel = own.find("reportingOwnerRelationship") if own is not None else None
    roles = []
    if rel is not None:
        if g(rel, "isDirector") in ("1", "true"):
            roles.append("administrateur")
        if g(rel, "isOfficer") in ("1", "true"):
            roles.append(g(rel, "officerTitle") or "dirigeant")
        if g(rel, "isTenPercentOwner") in ("1", "true"):
            roles.append("actionnaire > 10 %")
        if g(rel, "isOther") in ("1", "true"):
            roles.append(g(rel, "otherText") or "autre")
    plan = g(root, "aff10b5One") in ("1", "true")
    txs = []
    for t in root.iter("nonDerivativeTransaction"):
        code = g(t, "transactionCoding/transactionCode")
        q = nombre(g(t, "transactionAmounts/transactionShares/value"))
        px = nombre(g(t, "transactionAmounts/transactionPricePerShare/value"))
        txs.append({"code": code, "sens": CODES_F4.get(code, code), "date_op": g(t, "transactionDate/value"),
                    "quantite": q, "prix": px, "valeur": round(q * px, 2) if q and px else None,
                    "detenu_apres": nombre(g(t, "postTransactionAmounts/sharesOwnedFollowingTransaction/value"))})
    ticker = re.split(r"[,\s/;]+", g(iss, "issuerTradingSymbol").upper())[0]  # « LEN, LEN.B » -> LEN
    return {"v": 2, "ticker": ticker, "societe": g(iss, "issuerName"),
            "personne": g(own, "reportingOwnerId/rptOwnerName"), "role": ", ".join(roles), "plan_10b5_1": plan,
            "transactions": txs}


def date_iso(txt):
    """Date AAAA-MM-JJ sans fuseau horaire, ou « » si elle est illisible."""
    try:
        return date.fromisoformat((txt or "")[:10]).isoformat()
    except ValueError:
        return ""


def form4_depot(cik, acc, doc_xml):
    cle = acc.replace("-", "")
    res = cache_lire("form4", cle)
    if res is None or res.get("v") != 2:
        url = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{cle}/{doc_xml}"
        res = analyser_form4(get(url, sec=True))
        cache_ecrire("form4", cle, res)
    for t in res["transactions"]:  # certains dépôts ajoutent un fuseau : « 2026-12-01-05:00 » -> 2026-12-01
        t["date_op"] = date_iso(t["date_op"])
    return res


def lignes_form4(res, acc, cik, date_dep, origine):
    cle = acc.replace("-", "")
    url = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{cle}/{acc}-index.htm"
    out = []
    for j, t in enumerate(res["transactions"]):
        if t["code"] not in ("P", "S"):
            continue
        out.append({"source": "form4", "id": f"f4-{cle}-{j}", "origine": origine, "ticker": res["ticker"],
                    "actif": res["societe"], "personne": res["personne"], "role": res["role"],
                    "plan_10b5_1": res["plan_10b5_1"], "date_publication": date_dep, "url": url, **t})
    return out


_dates_f4 = {}


def date_depot_f4(cik, acc):
    """Date de dépôt officielle d'un Form 4 (page d'index EDGAR), mise en cache."""
    f = CACHE / "form4_dates.json"
    if not _dates_f4 and f.exists():
        _dates_f4.update(json.loads(f.read_text()))
    if acc not in _dates_f4:
        cle = acc.replace("-", "")
        page = get(f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{cle}/{acc}-index.htm", sec=True).decode("utf-8", "replace")
        m = re.search(r"Filing Date</div>\s*<div class=\"info\">(\d{4}-\d{2}-\d{2})", page)
        _dates_f4[acc] = m.group(1) if m else ""
        CACHE.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(_dates_f4))
    return _dates_f4[acc]


def collecter_form4():
    log("== SEC Form 4 (initiés des sociétés US)")
    sortie, tk = [], table_tickers()
    for t in CONFIG.get("tickers_suivis", []):
        if t.upper() not in tk:
            log("  ticker inconnu :", t)
            continue
        cik = str(tk[t.upper()][0]).zfill(10)
        try:
            r = json.loads(get(f"https://data.sec.gov/submissions/CIK{cik}.json", sec=True))["filings"]["recent"]
        except Exception as e:  # noqa: BLE001
            log("  ", t, e)
            continue
        n = 0
        for i, f in enumerate(r["form"]):
            if f != "4" or r["filingDate"][i] < LIMITE.isoformat():
                continue
            if n >= (CONFIG.get("max_form4_par_ticker", 25) if not RAPIDE else 6):
                break
            n += 1
            doc = r["primaryDocument"][i].split("/")[-1]
            try:
                res = form4_depot(cik, r["accessionNumber"][i], doc)
                sortie += lignes_form4(res, r["accessionNumber"][i], cik, r["filingDate"][i], "liste")
            except Exception as e:  # noqa: BLE001
                log("   Form 4 illisible", r["accessionNumber"][i], e)
        log(f"  {t} : {n} dépôts lus")
    # Flux du marché : derniers Form 4 déposés, toutes sociétés
    log("  flux du marché (derniers dépôts)…")
    try:
        atom = get("https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=4&owner=include&count=100&output=atom",
                   sec=True).decode("utf-8", "replace")
        liens = re.findall(r"<link[^>]+href=\"(https://www\.sec\.gov/Archives/edgar/data/(\d+)/(\d+)/([\d-]+)-index\.htm)\"", atom)
        vus, maxi = set(), (CONFIG.get("max_form4_marche", 80) if not RAPIDE else 20)
        for _, cik, cle, acc in liens:
            if acc in vus or len(vus) >= maxi:
                continue
            vus.add(acc)
            try:
                res = cache_lire("form4", cle)
                if res is None or res.get("v") != 2:
                    idx = json.loads(get(f"https://www.sec.gov/Archives/edgar/data/{cik}/{cle}/index.json", sec=True))
                    xmls = [x["name"] for x in idx["directory"]["item"] if x["name"].endswith(".xml")]
                    if not xmls:
                        continue
                    res = form4_depot(cik, acc, xmls[0])
                d_dep = date_depot_f4(cik, acc) or AUJ.isoformat()
                sortie += [{**x, "date_verifiee": True} for x in lignes_form4(res, acc, cik, d_dep, "marché")]
            except Exception:  # noqa: BLE001
                continue
        log(f"  {len(vus)} dépôts du marché lus")
    except Exception as e:  # noqa: BLE001
        log("  flux indisponible :", e)
    ancien = DATA / "donnees.json"
    if ancien.exists():  # le flux ne montre que les derniers dépôts : garder ceux des collectes précédentes
        try:
            for x in json.loads(ancien.read_text())["form4"]:
                if x.get("origine") != "marché":
                    continue
                if not x.get("date_verifiee"):  # anciennes lignes datées du jour de collecte : remettre la vraie date
                    m = re.search(r"/data/(\d+)/\d+/([\d-]+)-index\.htm", x.get("url", ""))
                    d = date_depot_f4(m.group(1), m.group(2)) if m else ""
                    if not d:
                        continue
                    x = {**x, "date_publication": d, "date_verifiee": True}
                if x.get("date_publication", "") >= LIMITE.isoformat():
                    sortie.append({**x, "date_op": date_iso(x.get("date_op"))})
        except Exception:  # noqa: BLE001
            pass
    uniq = {}
    for x in sortie:
        uniq.setdefault(x["id"], x)
    log(f"  {len(uniq)} achats/ventes d'initiés")
    return list(uniq.values())


# ---------------------------------------------------------------- SEC 13F
def lire_13f(cik, acc):
    cle = acc.replace("-", "")
    res = cache_lire("13f", cle)
    if res is not None:
        return res
    base = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{cle}/"
    idx = json.loads(get(base + "index.json", sec=True))
    xmls = [x["name"] for x in idx["directory"]["item"] if x["name"].endswith(".xml") and x["name"] != "primary_doc.xml"]
    lignes = {}
    for nomf in xmls:
        root = ET.fromstring(get(base + nomf, sec=True))
        for it in root.iter():
            if local(it.tag) != "infoTable":
                continue
            d = {local(c.tag): c for c in it}
            sh = d.get("shrsOrPrnAmt")
            qte = 0.0
            if sh is not None:
                for c in sh:
                    if local(c.tag) == "sshPrnamt":
                        qte = nombre(c.text) or 0
            pc = (d["putCall"].text or "").strip() if "putCall" in d else ""
            k = (d["cusip"].text.strip() if "cusip" in d else "?") + pc
            l = lignes.setdefault(k, {"nom": (d["nameOfIssuer"].text or "").strip().title(),
                                      "classe": (d["titleOfClass"].text or "").strip() if "titleOfClass" in d else "",
                                      "cusip": k[:9], "option": pc, "valeur": 0.0, "quantite": 0.0})
            l["valeur"] += nombre(d["value"].text) or 0
            l["quantite"] += qte
    res = {"lignes": list(lignes.values())}
    cache_ecrire("13f", cle, res)
    return res


def cusip_vers_ticker(cusips):
    """CUSIP -> symbole boursier américain via l'API publique OpenFIGI (sans clé : 10 par requête, 25 requêtes/min)."""
    f = CACHE / "cusip.json"
    table = json.loads(f.read_text()) if f.exists() else {}
    manque = [c for c in sorted(set(cusips)) if c and c not in table]
    for i in range(0, len(manque), 10):
        lot = manque[i:i + 10]
        try:
            req = urllib.request.Request("https://api.openfigi.com/v3/mapping", method="POST",
                                         data=json.dumps([{"idType": "ID_CUSIP", "idValue": c, "exchCode": "US"} for c in lot]).encode(),
                                         headers={"Content-Type": "application/json", "User-Agent": UA_WEB})
            with urllib.request.urlopen(req, timeout=40) as r:
                rep_ = json.loads(r.read())
            for c, e in zip(lot, rep_):
                d = (e.get("data") or [{}])[0]
                table[c] = d.get("ticker", "") if d.get("marketSector") == "Equity" else ""
        except Exception as e:  # noqa: BLE001
            log("  OpenFIGI :", e)
            time.sleep(10)
            continue
        f.write_text(json.dumps(table))
        time.sleep(2.6)
    return table


def collecter_13f():
    log("== SEC 13F (portefeuilles des grands fonds)")
    fonds = []
    for cik, nom in CONFIG.get("fonds_13f", {}).items():
        try:
            r = json.loads(get(f"https://data.sec.gov/submissions/CIK{cik}.json", sec=True))["filings"]["recent"]
            dep = [(r["filingDate"][i], r["accessionNumber"][i], r["reportDate"][i]) for i, f in enumerate(r["form"])
                   if f == "13F-HR"][:2]
            nt = [(r["filingDate"][i], r["reportDate"][i]) for i, f in enumerate(r["form"]) if f == "13F-NT"][:1]
            if not dep:
                continue
            cur = lire_13f(cik, dep[0][1])
            prev = lire_13f(cik, dep[1][1]) if len(dep) > 1 else {"lignes": []}
        except Exception as e:  # noqa: BLE001
            log("  ", nom, "erreur :", e)
            continue
        for dep_l in (cur, prev):  # certains fonds déclarent encore en milliers de dollars
            prix = sorted(l["valeur"] / l["quantite"] for l in dep_l["lignes"] if l["quantite"] and not l["option"])
            if prix and prix[len(prix) // 2] < 1:
                dep_l["lignes"] = [{**l, "valeur": l["valeur"] * 1000} for l in dep_l["lignes"]]
        total = sum(l["valeur"] for l in cur["lignes"]) or 1
        avant = {l["cusip"] + l["option"]: l for l in prev["lignes"]}
        maint = {l["cusip"] + l["option"]: l for l in cur["lignes"]}
        pos = []
        for k, l in maint.items():
            p = avant.get(k)
            if p is None:
                mvt, var = "nouvelle", None
            elif p["quantite"] and l["quantite"] > p["quantite"] * 1.02:
                mvt, var = "renforcée", l["quantite"] / p["quantite"] - 1
            elif p["quantite"] and l["quantite"] < p["quantite"] * 0.98:
                mvt, var = "allégée", l["quantite"] / p["quantite"] - 1
            else:
                mvt, var = "stable", 0
            pos.append({**l, "poids": l["valeur"] / total, "mouvement": mvt, "variation": var})
        sorties = [{**p, "poids": 0, "mouvement": "soldée", "variation": -1, "valeur_avant": p["valeur"]}
                   for k, p in avant.items() if k not in maint]
        pos.sort(key=lambda x: x["valeur"], reverse=True)
        sorties.sort(key=lambda x: x["valeur_avant"], reverse=True)
        fonds.append({"id": f"13f-{dep[0][1]}", "cik": cik, "nom": nom, "date_depot": dep[0][0], "trimestre": dep[0][2],
                      "total": total, "nb_lignes": len(pos), "positions": pos[:80], "soldees": sorties[:25],
                      "trimestre_precedent": dep[1][2] if len(dep) > 1 else "",
                      "note_nt": nt[0] if nt and nt[0][0] > dep[0][0] else None,
                      "url": f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={cik}&type=13F-HR"})
        log(f"  {nom} : {len(pos)} lignes, {total / 1e9:,.1f} Md$ (trimestre au {dep[0][2]})")
    fonds.sort(key=lambda f: f["total"], reverse=True)
    table = cusip_vers_ticker([p["cusip"] for f in fonds for p in f["positions"] + f["soldees"]])
    for f in fonds:
        for p in f["positions"] + f["soldees"]:
            p["ticker"] = table.get(p["cusip"], "")
    log(f"  {sum(1 for v in table.values() if v)} symboles retrouvés par CUSIP")
    return fonds


# ---------------------------------------------------------------- AMF
MOIS = {m: i + 1 for i, m in enumerate(["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août",
                                        "septembre", "octobre", "novembre", "décembre"])}


def date_fr(s):
    m = re.search(r"(\d{1,2})\s+([a-zéû]+)\s+(\d{4})", s or "", re.I)
    if m and m.group(2).lower() in MOIS:
        return date(int(m.group(3)), MOIS[m.group(2).lower()], int(m.group(1))).isoformat()
    return ""


def analyser_amf(txt):
    fr = re.split(r"\nINFORMATION\s*\nIndividual notification", txt)[0]
    isin = re.search(r"\b([A-Z]{2}[A-Z0-9]{9}\d)\s*-\s*DD", fr[:400])
    pers = re.search(r"PERSONNE ETROITEMENT LIEE\s*:\s*\n(.+)", fr)
    soc = re.search(r"COORDONNEES DE L.EMETTEUR\s*\nNOM\s*:\s*(.+)", fr)
    personne, fonction = "", ""
    if pers:
        p = pers.group(1).strip()
        personne, _, fonction = p.partition(",")
    txs = []
    for bloc in re.split(r"DETAIL DE LA TRANSACTION", fr)[1:]:
        champ = lambda nom: (re.search(nom + r"\s*:\s*(.*)", bloc) or [None, ""])[1].strip()  # noqa: E731
        agr = bloc.split("INFORMATIONS AGREGEES")[-1]
        # les milliers sont séparés par des espaces dans les PDF de l'AMF (« 2 000.0000 », « 1 019.0000 Euro »)
        px = re.search(r"PRIX\s*:\s*(\d[\d \u00a0\u202f]*(?:[.,]\d+)?)\s*([A-Za-zÀ-ÿ]+)?", agr)
        vol = re.search(r"VOLUME\s*:\s*(\d[\d \u00a0\u202f]*(?:[.,]\d+)?)", agr)
        prix = nombre(px.group(1)) if px else None
        volume = nombre(vol.group(1)) if vol else None
        nature = champ("NATURE DE LA TRANSACTION")
        n = nature.lower()
        options = re.search(r"PERFORMANCES?\s*:\s*(OUI|NON)", bloc)
        lie_options = bool(options and options.group(1) == "OUI")
        sens = ("attribution" if any(w in n for w in ("gratuite", "performance", "livraison")) or lie_options else
                "achat" if any(w in n for w in ("acquisition", "achat", "souscription")) else
                "vente" if any(w in n for w in ("cession", "vente")) else nature.lower() or "?")
        txs.append({"date_op": date_fr(champ("DATE DE LA TRANSACTION")), "lieu": champ("LIEU DE LA TRANSACTION"),
                    "nature": nature, "sens": sens, "instrument": champ("DESCRIPTION DE L.INSTRUMENT FINANCIER"),
                    "prix": prix, "devise": (px.group(2) if px and px.group(2) else "Euro"), "quantite": volume,
                    "valeur": round(prix * volume, 2) if prix and volume else None,
                    "lie_options": lie_options})
    personne = re.sub(r"\s+", " ", personne)
    return {"v": 4, "isin": isin.group(1) if isin else "", "personne": personne.strip(), "fonction": fonction.strip().capitalize(),
            "societe": soc.group(1).strip() if soc else "", "transactions": txs}


# Pays de l'Espace économique européen : sièges dont les actions sont en principe éligibles au PEA
PAYS_PEA = {"FR", "DE", "NL", "BE", "LU", "IT", "ES", "PT", "IE", "AT", "FI", "SE", "DK", "GR", "PL", "CZ", "HU", "SK",
            "SI", "HR", "RO", "BG", "EE", "LV", "LT", "CY", "MT", "NO", "IS", "LI"}


def sens_amf(t):
    """Sens d'une opération AMF à partir de la nature déclarée (indépendant du cache)."""
    n = (t.get("nature") or "").lower()
    vente = any(w in n for w in ("cession", "vente"))
    if t.get("lie_options"):  # opération liée à un plan d'options ou d'actions gratuites
        return "vente" if vente else "attribution"
    if any(w in n for w in ("gratuite", "performance", "livraison", "stock-option", "stock option", "option")):
        return "attribution"
    if "souscri" in n:
        return "souscription"  # augmentation de capital ou plan d'épargne salariale, pas un achat en bourse
    if any(w in n for w in ("acquisition", "achat")):
        return "attribution" if not t.get("prix") else "achat"
    if vente:
        return "vente"
    return n or "?"


def collecter_amf():
    log("== AMF (déclarations des dirigeants français)")
    maxi = CONFIG.get("max_declarations_amf", 200) if not RAPIDE else 40
    suivies = [s.upper() for s in CONFIG.get("societes_fr_suivies", [])] + \
        [f.upper() for m in CONFIG.get("mes_actifs", []) for f in m.get("fr", [])]
    items, page = [], 0
    # parcourt la liste (légère) jusqu'au début de la fenêtre : toutes les déclarations récentes,
    # plus celles de l'année pour les sociétés suivies
    while page < (3 if RAPIDE else 120):
        url = f"https://bdif.amf-france.org/back/api/v1/informations?typesInformation=DD&from={page * 100}&size=100"
        try:
            res = json.loads(get(url))["result"]
        except Exception as e:  # noqa: BLE001
            log("  API AMF indisponible :", e)
            break
        if not res:
            break
        items += res
        page += 1
        if res[-1].get("datePublication", "")[:10] < LIMITE.isoformat():
            break
    garde = items[:maxi] + [it for it in items[maxi:] if it.get("datePublication", "")[:10] >= LIMITE.isoformat()
                            and any(s in (x.get("raisonSociale") or "").upper() for x in it.get("societes", []) for s in suivies)]
    log(f"  {len(items)} déclarations listées, {len(garde)} retenues (récentes + sociétés suivies sur la période)")
    items = garde
    sortie, nouveaux = [], 0
    for i, it in enumerate(items):
        num = it["numero"]
        docs = [d for d in it.get("documents", []) if d.get("accessible")]
        if not docs:
            continue
        url = "https://bdif.amf-france.org/back/api/v1/documents/" + docs[0]["path"]
        res = cache_lire("amf", num)
        if res is None or res.get("v") != 4:
            try:
                res = analyser_amf(texte_pdf(get(url)))
            except Exception as e:  # noqa: BLE001
                res = {"erreur": str(e)[:80], "transactions": []}
            cache_ecrire("amf", num, res)
            nouveaux += 1
            time.sleep(0.1)
        if (i + 1) % 50 == 0:
            log(f"  {i + 1}/{len(items)} déclarations lues")
        societe = res.get("societe") or (it.get("societes") or [{}])[0].get("raisonSociale", "")
        for j, t in enumerate(res.get("transactions", [])):
            t = {**t, "sens": sens_amf(t)}
            if t.get("lie_options"):
                t["issue_plan"] = True
            sortie.append({"source": "amf", "id": f"amf-{num}-{j}", "personne": res.get("personne", ""),
                           "role": res.get("fonction", ""), "actif": societe, "ticker": "", "isin": res.get("isin", ""),
                           "eligible_pea": (res.get("isin", "")[:2] in PAYS_PEA),
                           "date_publication": it["datePublication"][:10], "url": url, **t})
    # doublons : même opération publiée deux fois (deux numéros AMF), garder la plus récente
    vus, uniq = set(), []
    for x in sortie:
        k = (x.get("isin"), re.sub(r"[^a-z]", "", (x.get("personne") or "").lower()), x.get("date_op"), x.get("prix"),
             x.get("quantite"), (x.get("nature") or "").lower())
        if k in vus:
            continue
        vus.add(k)
        uniq.append(x)
    log(f"  {len(items)} déclarations ({nouveaux} nouvelles), {len(uniq)} opérations ({len(sortie) - len(uniq)} doublons retirés)")
    sortie = uniq
    return sortie


# ---------------------------------------------------------------- Cours et performances (Yahoo Finance)
def symbole_yahoo(tk):
    return tk.upper().replace(".", "-").replace("/", "-")


def isin_vers_symbole(isins):
    f = CACHE / "isin.json"
    table = json.loads(f.read_text()) if f.exists() else {}
    for isin in isins:
        if isin in table:
            continue
        try:
            q = json.loads(get(f"https://query2.finance.yahoo.com/v1/finance/search?q={isin}&quotesCount=5&newsCount=0"))["quotes"]
            q = [x for x in q if x.get("symbol")]
            pa = [x for x in q if x["symbol"].endswith(".PA")]
            table[isin] = (pa or q or [{"symbol": ""}])[0]["symbol"]
        except Exception:  # noqa: BLE001
            table[isin] = ""
        time.sleep(0.15)
    f.write_text(json.dumps(table))
    return table


def cours(sym):
    """Clôtures journalières sur 2 ans, mises en cache pour la journée."""
    cle = re.sub(r"[^A-Za-z0-9.\-^]", "_", sym)
    c = cache_lire("cours", cle)
    if c and c.get("jour") == AUJ.isoformat():
        return c
    try:
        j = json.loads(get(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range=2y&interval=1d"))
        r = j["chart"]["result"][0]
        cl = r["indicators"]["quote"][0]["close"]
        pts = [(datetime.fromtimestamp(ts + r["meta"].get("gmtoffset", 0), timezone.utc).date().isoformat(), round(v, 4))
               for ts, v in zip(r["timestamp"], cl) if v is not None]
        c = {"jour": AUJ.isoformat(), "devise": r["meta"].get("currency", ""), "d": [p[0] for p in pts],
             "c": [p[1] for p in pts]}
    except Exception:  # noqa: BLE001
        c = {"jour": AUJ.isoformat(), "devise": "", "d": [], "c": []}
    cache_ecrire("cours", cle, c)
    time.sleep(0.12)
    return c


def prix_au(c, jour):
    """Première clôture à partir de ce jour (le jour où l'on aurait pu agir)."""
    import bisect
    i = bisect.bisect_left(c["d"], jour)
    return (c["c"][i], c["d"][i]) if i < len(c["d"]) else (None, None)


INDICES_REF = {"us": "^GSPC", "amf": "^FCHI"}  # S&P 500 pour les élus et initiés US, CAC 40 pour les dirigeants français


def ajouter_performances(res):
    log("== Cours (Yahoo Finance) et performances depuis la publication")
    isins = {x["isin"] for x in res["amf"] if x.get("isin")}
    table = isin_vers_symbole(sorted(isins))
    for x in res["amf"]:
        x["symbole"] = table.get(x.get("isin", ""), "")
    for x in res["congres"] + res["form4"]:
        x["symbole"] = symbole_yahoo(x["ticker"]) if x.get("ticker") and x.get("genre", "action") in ("action", "ETF", "option") else ""
    for f in res["fonds"]:
        for p in f["positions"] + f["soldees"]:
            p["symbole"] = symbole_yahoo(p["ticker"]) if p.get("ticker") and not p.get("option") else ""
    syms = sorted({x["symbole"] for x in res["congres"] + res["form4"] + res["amf"] if x.get("symbole")} |
                  {p["symbole"] for f in res["fonds"] for p in f["positions"] if p.get("symbole")} | set(INDICES_REF.values()))
    series, n = {}, 0
    for i, s in enumerate(syms):
        c = cours(s)
        if len(c["c"]) >= 20:  # moins de 20 clôtures = titre retiré de la cote ou absent de Yahoo
            series[s] = c
        if (i + 1) % 100 == 0:
            log(f"  {i + 1}/{len(syms)} titres")
    for x in res["congres"] + res["form4"] + res["amf"]:
        c = series.get(x.get("symbole"))
        if not c:
            continue
        p_pub, d_pub = prix_au(c, x["date_publication"])
        if d_pub and (date.fromisoformat(d_pub) - date.fromisoformat(x["date_publication"])).days > 7:
            p_pub, d_pub = None, None  # pas de cours autour de la publication : ne rien inventer
        d_op = date_iso(x.get("date_op"))  # une date mal écrite ne doit pas bloquer tous les cours
        douteuse = bool(d_op) and (d_op > x["date_publication"] or d_op < (date.fromisoformat(x["date_publication"]) - timedelta(days=3 * 365)).isoformat())
        if douteuse:
            x["date_a_verifier"] = True
        p_op, d_op_px = prix_au(c, d_op) if d_op and not douteuse else (None, None)
        if d_op_px and (date.fromisoformat(d_op_px) - date.fromisoformat(d_op)).days > 7:
            p_op = None
        if x["source"] == "amf" and x.get("sens") in ("achat", "vente") and re.match(r"(action|share|ordinary)", (x.get("instrument") or "").lower()) \
                and x.get("prix") and p_op and (x.get("devise") or "Euro") == "Euro" and c["devise"] == "EUR" \
                and abs(x["prix"] / p_op - 1) > 0.5:
            x["prix_a_verifier"] = True
        dernier = c["c"][-1]
        x.update({"prix_publication": p_pub, "date_prix_publication": d_pub, "prix_operation": p_op,
                  "dernier_cours": dernier, "devise_cours": c["devise"],
                  "perf_publication": round(dernier / p_pub - 1, 4) if p_pub else None,
                  "perf_operation": round(dernier / p_op - 1, 4) if p_op else None})
        # même période pour l'indice de référence : le titre a-t-il fait mieux que le marché ?
        ref = INDICES_REF["amf" if x["source"] == "amf" else "us"]
        ci = series.get(ref)
        if ci and d_pub and p_pub:
            p_i, d_i = prix_au(ci, d_pub)
            if p_i and (date.fromisoformat(d_i) - date.fromisoformat(d_pub)).days <= 7:
                x["perf_indice"] = round(ci["c"][-1] / p_i - 1, 4)
                x["ecart_indice"] = round(x["perf_publication"] - x["perf_indice"], 4)
        n += 1
    for f in res["fonds"]:
        for p in f["positions"]:
            c = series.get(p.get("symbole"))
            if c:
                p_dep, d_dep = prix_au(c, f["date_depot"])
                if p_dep and (date.fromisoformat(d_dep) - date.fromisoformat(f["date_depot"])).days <= 7:
                    p["perf_depot"] = round(c["c"][-1] / p_dep - 1, 4)
    debut = (AUJ - timedelta(days=400)).isoformat()
    compact = {}
    for s, c in series.items():
        k = next((i for i, d in enumerate(c["d"]) if d >= debut), 0)
        compact[s] = {"v": c["devise"], "d": c["d"][k:], "c": c["c"][k:]}
    (DATA / "cours.js").write_text("window.COURS = " + json.dumps(compact, separators=(",", ":")) + ";\n")
    log(f"  {len(series)}/{len(syms)} titres avec cours, {n} opérations chiffrées")


# ---------------------------------------------------------------- Portraits
def telecharger_photo(url, nom_fichier):
    f = DATA / "photos" / nom_fichier
    if f.exists() and f.stat().st_size > 1000:
        return f"data/photos/{nom_fichier}"
    try:
        o = get(url)
        if len(o) < 1000 or not (o[:3] == b"\xff\xd8\xff" or o[:4] == b"\x89PNG"):
            return ""
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(o)
        time.sleep(0.1)
        return f"data/photos/{nom_fichier}"
    except Exception:  # noqa: BLE001
        return ""


def collecter_photos(res):
    """Portraits officiels du Congrès (domaine public) et photos Wikipédia des gérants de fonds."""
    log("== Portraits")
    photos = {}
    f = CACHE / "legislators-current.json"
    if not f.exists() or time.time() - f.stat().st_mtime > 7 * 86400:
        f.write_bytes(get("https://unitedstates.github.io/congress-legislators/legislators-current.json"))
    siege = {}
    for l in json.loads(f.read_text()):
        t_ = l["terms"][-1]
        if t_.get("type") == "rep":
            siege[f"{t_['state']}{int(t_.get('district', 0) or 0):02d}"] = (l["id"]["bioguide"], l["name"].get("last", ""))
    for nom, etat in {(x["personne"], x.get("etat", "")) for x in res["congres"]}:
        m = re.match(r"([A-Z]{2})(\d+)", etat or "")
        if not m:
            continue
        bio, nom_famille = siege.get(f"{m.group(1)}{int(m.group(2)):02d}", (None, ""))
        sans_acc = lambda s: unicodedata.normalize("NFD", s).encode("ascii", "ignore").decode().lower()  # noqa: E731
        if bio and sans_acc(nom_famille.split()[-1]) in sans_acc(nom):
            ch = telecharger_photo(f"https://unitedstates.github.io/images/congress/225x275/{bio}.jpg", f"{bio}.jpg")
            if ch:
                photos[nom.lower()] = ch
    for nom, titre in CONFIG.get("photos_wikipedia", {}).items():
        try:
            j = json.loads(get(f"https://en.wikipedia.org/api/rest_v1/page/summary/{titre}"))
            src = (j.get("thumbnail") or {}).get("source", "")
            ch = telecharger_photo(src, re.sub(r"[^a-z0-9]+", "_", nom.lower()) + ".jpg") if src else ""
            if ch:
                photos[nom.lower()] = ch
        except Exception:  # noqa: BLE001
            pass
    log(f"  {len(photos)} portraits")
    return photos


# ---------------------------------------------------------------- Nouveautés et alertes
def suivi(x):
    tick = {t.upper() for t in CONFIG.get("tickers_suivis", [])}
    socs = [s.upper() for s in CONFIG.get("societes_fr_suivies", [])]
    pers = [p.lower() for p in CONFIG.get("personnes_suivies", [])]
    if x.get("ticker") and x["ticker"].upper() in tick and x["source"] != "form4":
        return True
    if x["source"] == "amf" and any(s in (x.get("actif") or "").upper() for s in socs):
        return True
    return any(p in (x.get("personne") or "").lower() for p in pers)


def notifier(titre, texte):
    if not CONFIG.get("notifications_macos", True) or sys.platform != "darwin":
        return
    t = texte.replace('"', "'")[:200]
    subprocess.run(["osascript", "-e", f'display notification "{t}" with title "Sentinelle" subtitle "{titre}"'],
                   check=False, capture_output=True)


def main():
    t0 = time.time()
    log(f"\n######## Collecte du {datetime.now():%d/%m/%Y %H:%M}")
    DATA.mkdir(exist_ok=True)
    erreurs = {}
    res = {}
    for cle, fn in (("congres", collecter_congres), ("form4", collecter_form4), ("fonds", collecter_13f),
                    ("amf", collecter_amf)):
        try:
            res[cle] = fn()
        except Exception as e:  # noqa: BLE001
            log("  ÉCHEC", cle, e)
            erreurs[cle] = str(e)
            ancien = DATA / "donnees.json"
            res[cle] = json.loads(ancien.read_text())[cle] if ancien.exists() else []
    try:
        ajouter_performances(res)
    except Exception as e:  # noqa: BLE001
        log("  ÉCHEC cours", e)
        erreurs["cours"] = str(e)
    try:
        res["photos"] = collecter_photos(res)
    except Exception as e:  # noqa: BLE001
        log("  ÉCHEC portraits", e)
        res["photos"] = {}
    f_vus = DATA / "vus.json"
    premier = not f_vus.exists()
    vus = set(json.loads(f_vus.read_text())) if not premier else set()
    tous = res["congres"] + res["form4"] + res["amf"] + [{"id": f["id"], "source": "13f"} for f in res["fonds"]]
    nouveaux = [x for x in tous if x["id"] not in vus]
    ids_nouveaux = [] if premier else [x["id"] for x in nouveaux]
    f_vus.write_text(json.dumps(sorted(vus | {x["id"] for x in tous})))
    sortie = {"maj": datetime.now().isoformat(timespec="minutes"), "config": {k: CONFIG[k] for k in (
        "tickers_suivis", "societes_fr_suivies", "personnes_suivies", "seuil_achat_marquant_usd")} | {"mes_actifs": CONFIG.get("mes_actifs", []), "regles": CONFIG.get("regles")},
        "nouveaux": ids_nouveaux, "erreurs": erreurs, **res}
    txt = json.dumps(sortie, ensure_ascii=False)
    (DATA / "donnees.json").write_text(txt, encoding="utf-8")
    (DATA / "donnees.js").write_text("window.SENTINELLE = " + txt + ";\n", encoding="utf-8")
    if not premier:
        alertes = [x for x in nouveaux if x["source"] != "13f" and suivi(x)]
        seuil = CONFIG.get("seuil_achat_marquant_usd", 100000)
        gros = [x for x in nouveaux if x["source"] == "form4" and x.get("sens") == "achat" and (x.get("valeur") or 0) >= seuil]
        for x in (alertes + [g for g in gros if g not in alertes])[:5]:
            notifier(x.get("personne", ""), f"{x.get('sens', '')} {x.get('ticker') or x.get('actif', '')}")
        reste = len(nouveaux) - min(5, len(alertes) + len(gros))
        if nouveaux and reste > 0:
            notifier("Nouvelles déclarations", f"{len(nouveaux)} nouvelles publications depuis la dernière collecte")
    log(f"Terminé en {time.time() - t0:.0f} s. {len(ids_nouveaux)} nouveautés. Fichier : data/donnees.js")


if __name__ == "__main__":
    main()
