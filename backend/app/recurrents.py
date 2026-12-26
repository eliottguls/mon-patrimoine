"""Paiements récurrents : abonnements, virements programmés, calendrier et prévision de fin de mois."""
from __future__ import annotations

import calendar
import re
import unicodedata

import pandas as pd

PREFIX = re.compile(r"^((prlv|prelevement|sepa|cb|carte|vir|virement|inst|paiement|achat|f|du|le|la)\s+)+")
SAVING = re.compile(r"\b(pea|livret|ldds|lep|pel|assurance vie|per)\b")
OWN_BANK = re.compile(r"\b(boursorama|boursobank|bourso|revolut|n26|lydia|sumeria|trade republic|fortuneo|hello bank|"
                      r"credit mutuel|cmb|pea|livret|ldds|lep|pel)\b")


def fold(s: str) -> str:
    """Minuscules sans accents, pour comparer du texte tapé à la main."""
    return "".join(c for c in unicodedata.normalize("NFKD", str(s).lower()) if not unicodedata.combining(c))


def words(s: str) -> list[str]:
    return re.findall(r"[a-zà-ÿ]+", str(s).lower())


# services dont le libellé change à chaque prélèvement (ville, pays, référence)
SERVICES = {"spotify": "Spotify", "netflix": "Netflix", "deezer": "Deezer", "disney plus": "Disney+", "disneyplus": "Disney+",
            "amazon prime": "Amazon Prime", "prime video": "Prime Video", "canal+": "Canal+", "youtube premium": "YouTube Premium",
            "google one": "Google One", "icloud": "iCloud", "apple com bill": "Apple", "strava": "Strava", "zwift": "Zwift",
            "openai": "OpenAI", "claude ai": "Claude", "anthropic": "Claude", "free mobile": "Free Mobile", "sosh": "Sosh",
            "bouygues telecom": "Bouygues Telecom", "sfr": "SFR", "red by sfr": "RED by SFR", "basic fit": "Basic-Fit",
            "playstation": "PlayStation", "xbox": "Xbox", "nintendo": "Nintendo", "audible": "Audible", "dropbox": "Dropbox",
            "microsoft": "Microsoft", "adobe": "Adobe", "navigo": "Navigo"}
SMALL = {"de", "du", "des", "la", "le", "les", "et", "a", "au", "en", "sur"}


def key(label: str) -> str:
    """Libellé sans date, référence ni code variable (« Spotify P4A1B196 » et « Spotify P77C0 » se rejoignent)."""
    toks = [t for t in re.split(r"[\s*#:_.'’/]+", str(label).lower()) if t and not re.search(r"\d", t)]
    k = PREFIX.sub("", " ".join(toks) + " ").strip(" -")
    if re.search(r"\bsalaires?\b", k):        # l'employeur change l'ordre des mots d'un mois à l'autre
        k = " ".join(sorted(set(k.split())))
    return next((s for s in SERVICES if re.match(re.escape(s) + r"(\s|$)", k)), k)


# un même libellé pour plusieurs abonnements : on les sépare par montant
STORES = {"apple com bill"}
# achats ponctuels le plus souvent, pas des abonnements
SHOPS = {"playstation", "xbox", "nintendo"}


def keys(df: pd.DataFrame) -> pd.Series:
    """Clé de chaque opération ; pour un magasin d'applis, la clé porte aussi le montant."""
    k = df["libelle"].map(key)
    return k.where(~k.isin(STORES), k + " " + df["montant"].abs().map("{:.2f}".format))


def seen_once(df: pd.DataFrame, today: pd.Timestamp, known: set[str], ignored: set[str] = frozenset()) -> list[dict]:
    """Services d'abonnement payés une seule fois depuis 13 mois : annuel, ou arrêté. On le signale sans le compter."""
    d = df[(df["montant"] < 0) & (df["date"] >= today - pd.DateOffset(months=13))]
    out = []
    for k, g in d.groupby(keys(d)) if len(d) else ():
        base = next((s for s in SERVICES if k.startswith(s)), None)
        if not base or base in SHOPS or k in known or k in ignored or g["date"].nunique() != 1:
            continue
        x = g.iloc[-1]
        out.append({"cle": k, "nom": nice(x["libelle"]), "montant": round(float(abs(x["montant"])), 2), "date": x["date"],
                    "id_compte": x.get("id_compte"), "categorie": x.get("categorie"), "si_annuel": x["date"] + pd.DateOffset(years=1)})
    return sorted(out, key=lambda r: r["date"], reverse=True)


def as_yearly(x: dict, today: pd.Timestamp) -> dict:
    """Service payé une fois et déclaré annuel par l'utilisateur, au format de `detect`."""
    m = x["montant"]
    return {"cle": x["cle"], "id_compte": x["id_compte"], "nom": x["nom"], "categorie": x["categorie"], "frequence": "annuel", "type": "abonnement",
            "sens": "sortie", "montant": m, "par_mois": round(m / 12, 2), "par_an": m, "jour": int(x["date"].day), "dernier": x["date"],
            "prochain": max(x["si_annuel"], today), "retard": x["si_annuel"] < today, "pas": 12, "cycle": None, "hausse": None,
            "depuis": x["date"], "nb": 1, "total": m, "passes": [{"date": x["date"], "montant": m}], "declare": True}


def nice(label: str) -> str:
    """Nom lisible d'une opération."""
    k = key(label)
    if k in SERVICES:
        return SERVICES[k]
    if re.search(r"\bsalaires?\b", k):
        return "Salaire"
    if re.match(r"caf\b", k):
        return "CAF"
    if re.match(r"(\S+ \S+) de \1\b", k):
        return "Virement entre tes comptes"
    m = re.match(r"(?:vers|wero) (.+?)(?: de .*)?$", k)
    pre = ("Virement vers " if k.startswith("vers ") else "Wero, ") if m else ""
    ws = (m.group(1) if m else k).split()
    txt = " ".join(w if i and w in SMALL else w[:1].upper() + w[1:] for i, w in enumerate(ws))[:44].strip()
    return pre + txt if txt else str(label)[:44]


def own_transfer(label: str, owner: set[str]) -> str | None:
    """« Épargne » ou « Virement interne » si le virement va vers soi-même, sinon None."""
    low = " ".join(str(label).lower().split())
    # Revolut : rechargement par sa propre carte, ou compte déplacé d'une entité à l'autre (une sortie et une entrée)
    if re.match(r"(apple pay |google pay )?top-?up by \*", low) or low.startswith("balance migration to another"):
        return "Virement interne"
    m = re.match(r"de (.+?) payment from ", low) or re.search(r"\b(?:payment|top-?up) from (.+)", low)
    if m and owner and owner <= set(words(m.group(1))[:len(owner)]):
        return "Virement interne"
    if not low.startswith(("vir", "vers ")) or not owner:
        return None
    m = re.search(r"\bvers (.+?) de\b", low)
    if m:
        dest = m.group(1)
        own = owner <= set(words(dest)) or bool(OWN_BANK.search(dest))
    else:
        head = re.sub(r"^vir\w*\s+((sepa|inst|instantane|de|m|mr|mme)\s+)*", "", low)
        # « Virement depuis BoursoBank PRÉNOM NOM » : la banque n'y nomme que le titulaire
        m = re.match(r"(?:virement )?depuis \S+ (.+)", head)
        own = owner <= set(words(m.group(1) if m else head)[:len(owner)])
    return ("Épargne" if SAVING.search(low) else "Virement interne") if own else None


def pair_transfers(rows: list[dict], known: set[str], days: int = 4) -> None:
    """Virement vu des deux côtés (même montant, deux comptes, quelques jours d'écart) : interne au départ comme à l'arrivée.

    Il faut qu'un des deux côtés soit déjà reconnu, ou nomme une de ses banques (« CARTE REVOLUT 1234 »). Une ligne
    classée par une règle (« auto » faux) ne change que si son libellé dit que le virement va vers soi-même (« own »).
    Un achat du même montant n'est jamais pris pour l'autre côté d'un virement."""
    def libre(r):
        return (r["auto"] or r.get("own")) and not r.get("fixe")

    def achat(r):
        low = r["libelle"].lower()
        return low.startswith(("carte ", "ret dab", "prlv", "prelevement")) and not OWN_BANK.search(low)

    def mine(r):
        return r.get("own") or str(r["categorie"]).lower() in known or bool(OWN_BANK.search(r["libelle"].lower()))
    out: dict[float, list[dict]] = {}
    for r in rows:
        if r["montant"] < 0:
            out.setdefault(round(-r["montant"], 2), []).append(r)
    for a in sorted((r for r in rows if r["montant"] > 0), key=lambda r: r["date"]):
        cands = [d for d in out.get(round(a["montant"], 2), []) if d["id_compte"] != a["id_compte"] and libre(d) and not achat(d)
                 and abs((d["date"] - a["date"]).days) <= days and (mine(d) or mine(a))]
        if not cands:
            continue
        d = min(cands, key=lambda d: abs((d["date"] - a["date"]).days))
        out[round(a["montant"], 2)] = [x for x in out[round(a["montant"], 2)] if x is not d]
        for r in (a, d):
            if libre(r) and str(r["categorie"]).lower() not in known:
                r["categorie"] = "Virement interne"


def _month_add(d: pd.Timestamp, n: int, day: int) -> pd.Timestamp:
    y, m = divmod(d.year * 12 + d.month - 1 + n, 12)
    return pd.Timestamp(y, m + 1, min(day, calendar.monthrange(y, m + 1)[1]))


def detect(df: pd.DataFrame, today: pd.Timestamp, ignored: set[str] = frozenset()) -> list[dict]:
    """Paiements réguliers de tous les comptes. Un même service payé depuis deux comptes donne deux lignes ;
    s'il a changé de compte en route, les deux morceaux n'en font qu'une."""
    if not len(df) or "id_compte" not in df or df["id_compte"].nunique() < 2:
        return _detect(df, today, ignored)
    d = df.assign(cle=keys(df), sens=df["montant"] > 0)
    out = []
    for _, g in d.groupby(["cle", "sens"]):
        g = g.drop(columns=["cle", "sens"])
        parts = [p for _, p in g.groupby("id_compte")]
        out += [r for p in parts for r in _detect(p, today, ignored)] or (_detect(g, today, ignored) if len(parts) > 1 else [])
    return sorted(out, key=lambda r: (r["type"] != "abonnement", -r["par_mois"]))


def _detect(df: pd.DataFrame, today: pd.Timestamp, ignored: set[str] = frozenset()) -> list[dict]:
    """Séries mensuelles (3 fois ou plus) ou annuelles (2 fois ou plus). df : date, libelle, montant, categorie, nature."""
    out = []
    if not len(df):
        return out
    d = df.assign(cle=keys(df), sens=df["montant"] > 0)
    for (k, sens), g in d.groupby(["cle", "sens"]):
        if not k or k in ignored or len(g) < 2:
            continue
        g = g.sort_values("date").drop_duplicates("date")
        gaps, amt = g["date"].diff().dt.days.dropna(), g["montant"].abs()
        if not len(gaps):
            continue
        med, last = float(gaps.median()), g.iloc[-1]
        recent = amt.tail(4)
        if len(g) >= 3 and 26 <= med <= 35 and (gaps.between(18, 47).mean() >= 0.7):
            step, freq, grace = 1, "mensuel", 20
        elif 350 <= med <= 380:
            step, freq, grace = 12, "annuel", 30
        else:
            continue
        tol = 0.35 if sens else 0.25          # un salaire varie plus qu'un abonnement
        if recent.std(ddof=0) > tol * recent.mean():
            continue
        days = g["date"].dt.day.tail(6)
        # date qui glisse d'un mois à l'autre : on repart du dernier paiement
        day = int(days.median()) if days.std(ddof=0) <= 4 or days.max() - days.min() > 24 else int(last["date"].day)
        nxt = _month_add(last["date"], step, day)
        while (nxt - last["date"]).days < 15:
            nxt = _month_add(nxt, 1, day)
        cycle = 28 if step == 1 and (gaps == 28).mean() >= 0.6 else None      # toutes les 4 semaines (salles de sport)
        if cycle:
            nxt = last["date"] + pd.Timedelta(days=cycle)
            day = int(nxt.day)
        if (today - nxt).days > grace:         # plus prélevé : arrêté
            continue
        late = nxt < today
        if (today - nxt).days > 5:             # échéance manquée : on vise la suivante plutôt qu'aujourd'hui
            nxt = nxt + pd.Timedelta(days=cycle) if cycle else _month_add(nxt, step, day)
        an = 13 if cycle else 12 / step       # prélèvements par an
        amount = float(abs(last["montant"]))
        before = float(amt.iloc[:-1].median())
        nature = last["nature"]
        out.append({"cle": k, "id_compte": last.get("id_compte"), "nom": nice(last["libelle"]), "categorie": last["categorie"], "frequence": freq,
                    "type": "revenu" if nature == "revenu" else "virement" if nature in ("epargne", "interne") else "abonnement",
                    "sens": "entree" if sens else "sortie", "montant": round(amount, 2),
                    "par_mois": round(amount * an / 12, 2), "par_an": round(amount * an, 2), "jour": day,
                    "dernier": last["date"], "prochain": max(nxt, today), "retard": bool(late), "pas": step, "cycle": cycle,
                    "hausse": round(amount - before, 2) if nature == "depense" and amount - before > max(0.3, 0.02 * before) else None,
                    "depuis": g["date"].iloc[0], "nb": int(len(g)), "total": round(float(amt.sum()), 2),
                    "passes": [{"date": x, "montant": round(float(abs(m)), 2)} for x, m in zip(g["date"], g["montant"])]})
    return sorted(out, key=lambda r: (r["type"] != "abonnement", -r["par_mois"]))


def month_events(subs: list[dict], month: str, today: pd.Timestamp) -> list[dict]:
    """Paiements du mois : passés (réels) et à venir (estimés)."""
    start = pd.Timestamp(month + "-01")
    end = start + pd.offsets.MonthEnd(0)
    ev = []
    for s in subs:
        base = {k: s[k] for k in ("cle", "nom", "type", "sens", "categorie")}
        ev += [{**base, "date": p["date"], "montant": p["montant"], "prevu": False} for p in s["passes"] if start <= p["date"] <= end]
        d, i = s["prochain"], 0
        while d <= end and i < 60:
            if d >= start:
                ev.append({**base, "date": d, "montant": s["montant"], "prevu": True})
            i += 1
            d = s["prochain"] + pd.Timedelta(days=i * s["cycle"]) if s.get("cycle") else _month_add(s["prochain"], i * s["pas"], s["jour"])
    return sorted(ev, key=lambda e: (e["date"], -e["montant"]))
