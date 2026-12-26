"""Budget prévu et réel, par lieu de vie (ex. Nantes aujourd'hui, Lyon après le déménagement).

Tout est dans data/budget.json (jamais versionné) :
- postes : catégorie, poste, montant mensuel prévu, sens (depense | revenu | invest), référence par lieu (moyenne déjà connue) ;
- lieux : dans l'ordre ; le premier court depuis le début, les suivants à partir de leur date (vide = pas encore) ;
- regles : mot-clé du libellé -> poste. Elles passent avant celles du classeur ;
- exceptions : un seul paiement -> poste. Elles passent avant toutes les règles ;
- suivi (dans un poste) : projet suivi depuis le début, avec un budget total et ce qui a été payé hors des comptes.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from functools import lru_cache
from pathlib import Path

import pandas as pd

MONTH = 365.25 / 12
INTERNE = "Virement interne"
INVEST = "Investissement"          # achats et ventes suivis ensemble (achat-revente) : ni dépense ni revenu


def load(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def save(path: Path, cfg: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")


@lru_cache(maxsize=2048)
def _motif(mot: str) -> re.Pattern:
    return re.compile(r"(?<![^\W\d_])" + re.escape(mot))


def contient(mot: str, libelle: str) -> bool:
    """Le mot-clé commence un mot du libellé : « station » reconnaît « STATION U », pas « Playstation »."""
    return bool(mot) and bool(_motif(mot).search(" ".join(str(libelle).lower().split()) + " "))


def cle(date, libelle, montant) -> tuple:
    return (str(date)[:10], str(libelle), round(float(montant), 2))


def exceptions(cfg: dict | None) -> dict:
    return {cle(x["date"], x["libelle"], x["montant"]): (x["categorie"], x["poste"]) for x in (cfg or {}).get("exceptions", [])}


def classer(cfg: dict, mot: str, categorie: str, poste: str, mouvement: dict | None, seul: bool) -> None:
    """Classe un paiement seul, ou tous ceux qui contiennent le mot-clé. Le paiement touché prend toujours le poste choisi."""
    k = cle(**mouvement) if mouvement else None
    if k:
        cfg["exceptions"] = [x for x in cfg.get("exceptions", []) if cle(x["date"], x["libelle"], x["montant"]) != k]
    vise = {"categorie": categorie, "poste": poste}
    if not seul:
        cfg["regles"] = [r for r in cfg["regles"] if r["mot"] != mot] + [{"mot": mot, **vise}]
        if not k:
            return
        # une ancienne règle plus longue sur ce même paiement l'emporterait : le dernier choix la remplace
        cfg["regles"] = [r for r in cfg["regles"] if r["mot"] == mot or len(r["mot"]) <= len(mot) or not contient(r["mot"], k[1])]
        hit = next((r for r in rule_rows(cfg) if contient(r["mot_cle"], k[1])), None)
        if hit and (hit["categorie"], hit["sous_categorie"]) == (categorie, poste):
            return
    if k:
        cfg["exceptions"].append({"date": k[0], "libelle": k[1], "montant": k[2], **vise})


def classer_lot(cfg: dict, choix: list[dict]) -> list[dict]:
    """Classe plusieurs paiements un par un, sans créer de règle. Sans catégorie, le paiement perd son classement à part.
    Renvoie l'état d'avant, sous la même forme : le renvoyer annule."""
    exc = {cle(x["date"], x["libelle"], x["montant"]): x for x in cfg.get("exceptions", [])}
    avant = {}
    for c in choix:
        k = cle(c["date"], c["libelle"], c["montant"])
        old = exc.pop(k, None)
        base = {"date": k[0], "libelle": k[1], "montant": k[2]}
        avant.setdefault(k, {**base, "categorie": old["categorie"] if old else None, "poste": old["poste"] if old else None})
        if c.get("categorie"):
            exc[k] = {**base, "categorie": c["categorie"], "poste": c["poste"]}
    cfg["exceptions"] = list(exc.values())
    return list(avant.values())


def _suivi(x) -> dict | None:
    return {"budget": float(x["budget"]) if x.get("budget") else None, "hors_comptes": float(x.get("hors_comptes") or 0)} if x else None


def validate(raw: dict) -> dict:
    """Garde seulement les champs attendus ; lève ValueError si le fichier n'est pas un budget."""
    if not isinstance(raw, dict) or not raw.get("postes") or not raw.get("lieux"):
        raise ValueError("Ce fichier n'est pas un budget Braquet (postes ou lieux manquants).")
    try:
        postes = [{"categorie": str(p["categorie"]), "poste": str(p["poste"]), "prevu": float(p.get("prevu") or 0),
                   "sens": p["sens"] if p.get("sens") in ("revenu", "invest") else "depense",
                   "reference": {str(k): float(v) for k, v in (p.get("reference") or {}).items()},
                   **({"suivi": _suivi(p["suivi"])} if p.get("suivi") else {})} for p in raw["postes"]]
        lieux = [{"nom": str(x["nom"]), "debut": dt.date.fromisoformat(x["debut"]).isoformat() if x.get("debut") else None}
                 for x in raw["lieux"]]
        regles = [{k: str(r[k]) for k in ("mot", "categorie", "poste")} for r in raw.get("regles", [])]
        exc = [{**{k: str(x[k]) for k in ("date", "libelle", "categorie", "poste")}, "montant": float(x["montant"])}
               for x in raw.get("exceptions", [])]
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError(f"Budget illisible : {exc}") from exc
    return {"postes": postes, "lieux": lieux, "regles": regles, "exceptions": exc}


# classements évidents, utilisés seulement si le budget contient ce poste et qu'aucune règle de l'utilisateur ne dit autre chose
EVIDENTS = {"Courses": "supermarche|ctre lecle|e leclerc|monoprix|casino shop|cocci|netto|spar ",
            "Vélo": "canyon bicycles|klikego|ekoi|wiggle|bike discount|bike24|velo ",
            "Repas midi (travail)": "restaurant entre|resto entre|restaurant d entre|crous|sodexo|elior",
            "Transports": "effia|indigo park|parking|flixbus|ouigo|tisseo|ratp",
            "Essence": "carburants|totalenergies|station service|station u|stat leclerc",
            "Santé": "opticien|laboratoire|kine|cpam",
            "Loisirs quotidien (ciné, bars...)": "kart|circuit|bowling|pathe|ugc |weezevent|billetterie|brasserie|creperie|pizzeria|quick "}


def rule_rows(cfg: dict | None) -> list[dict]:
    mine = (cfg or {}).get("regles", [])
    have = {r["mot"] for r in mine}
    cat = {p["poste"]: p["categorie"] for p in (cfg or {}).get("postes", [])}
    auto = [{"mot": m, "categorie": cat[p], "poste": p} for p, ms in EVIDENTS.items() if p in cat for m in ms.split("|") if m not in have]
    # les mots-clés les plus longs d'abord : « carrefour carburant » avant « carrefour »
    rs = sorted(mine + auto, key=lambda r: -len(r["mot"]))
    return [{"mot_cle": r["mot"], "categorie": r["categorie"], "sous_categorie": r["poste"]} for r in rs]


def periods(cfg: dict, first: dt.date | None, today: dt.date) -> list[dict]:
    """Période couverte par les relevés pour chaque lieu."""
    act = [x for i, x in enumerate(cfg["lieux"]) if i == 0 or x["debut"]]
    out = []
    for i, x in enumerate(cfg["lieux"]):
        r = {"nom": x["nom"], "debut": x["debut"], "du": None, "au": None, "mois": 0.0}
        if x in act and first:
            k = act.index(x)
            start = max(first, dt.date.fromisoformat(x["debut"])) if x["debut"] and i else first
            end = dt.date.fromisoformat(act[k + 1]["debut"]) - dt.timedelta(days=1) if k + 1 < len(act) else today
            end = min(end, today)
            if start <= end:
                r |= {"du": start, "au": end, "mois": ((end - start).days + 1) / MONTH}
        out.append(r)
    return out


def compute(df: pd.DataFrame, cfg: dict, mois: str | None, today: dt.date | None = None) -> dict:
    today = today or dt.date.today()
    first = df["date"].min().date() if len(df) else None
    per = periods(cfg, first, today)
    # chiffres déjà connus (ancien tableau) gardés tant que les relevés couvrent moins d'un mois
    known_ref = {n for p in cfg["postes"] for n in p["reference"]}
    use = {x["nom"]: bool(x["mois"]) and (x["mois"] >= 1 or x["nom"] not in known_ref) for x in per}
    mois = mois or (df["mois"].max() if len(df) else today.strftime("%Y-%m"))
    dates = df["date"].dt.date if len(df) else pd.Series(dtype=object)
    in_month = df["mois"] == mois if len(df) else None
    key = {(p["categorie"], p["poste"]) for p in cfg["postes"]}

    def total(mask, sign):
        return round(sign * float(df.loc[mask, "montant"].sum()), 2) + 0.0   # + 0.0 : pas de « -0 »

    def values(sel, sign, ref):
        """sel : lignes concernées ; renvoie le mois affiché et la moyenne mensuelle par lieu."""
        month = total(sel & in_month, sign) if len(df) else 0.0
        reel = {}
        for x in per:
            if use[x["nom"]]:  # moins d'un mois de recul : le total à ce jour, sans extrapoler
                v = total(sel & (dates >= x["du"]) & (dates <= x["au"]), sign)
                reel[x["nom"]] = round(v / max(1.0, x["mois"]), 2)
            else:
                reel[x["nom"]] = (ref or {}).get(x["nom"])
        return month, reel

    lignes = []
    for p in cfg["postes"]:
        sign = -1 if p["sens"] == "depense" else 1        # investissement : ventes moins achats
        sel = (df["categorie"] == p["categorie"]) & (df["sous_categorie"] == p["poste"]) if len(df) else None
        m, reel = values(sel, sign, p["reference"])
        lignes.append({**{k: p[k] for k in ("categorie", "poste", "prevu", "sens")}, "mois": m, "reel": reel})
    if len(df):
        known = pd.Series([(c, s) in key for c, s in zip(df["categorie"], df["sous_categorie"])], index=df.index)
        rest = ~known & (df["categorie"].str.lower() != INTERNE.lower())
        for sens, sign, sel in (("depense", -1, rest & (df["montant"] < 0)), ("revenu", 1, rest & (df["montant"] > 0))):
            if sel.any():
                m, reel = values(sel, sign, None)
                lignes.append({"categorie": "À classer", "poste": "À classer", "prevu": None, "sens": sens, "mois": m, "reel": reel})

    noms = [x["nom"] for x in per]

    def add(rows):
        return {"prevu": round(sum(r["prevu"] or 0 for r in rows), 2), "mois": round(sum(r["mois"] for r in rows), 2),
                "reel": {n: (round(sum(v), 2) if (v := [r["reel"][n] for r in rows if r["reel"].get(n) is not None]) else None)
                         for n in noms}}

    dep, rev = (add([r for r in lignes if r["sens"] == s]) for s in ("depense", "revenu"))
    solde = {"prevu": round(rev["prevu"] - dep["prevu"], 2), "mois": round(rev["mois"] - dep["mois"], 2),
             "reel": {n: (round((rev["reel"][n] or 0) - dep["reel"][n], 2) if dep["reel"][n] is not None else None) for n in noms}}
    groupes = []
    for c in dict.fromkeys((r["sens"], r["categorie"]) for r in lignes):
        rows = [r for r in lignes if (r["sens"], r["categorie"]) == c]
        groupes.append({"sens": c[0], "categorie": c[1], **add(rows), "postes": rows})
    return {"existe": True, "mois_affiche": mois, "groupes": groupes, "depenses": dep, "revenus": rev, "solde": solde,
            "lieux": [{**x, "mois": round(x["mois"], 1), "source": "relevés" if use[x["nom"]] else
                       ("tableau" if x["nom"] in known_ref else None)} for x in per]}
