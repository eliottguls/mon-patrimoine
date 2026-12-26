"""API locale de l'app patrimoine. Lancement : uvicorn app.main:app --port 8765"""
from __future__ import annotations

import datetime as dt
import json
import math
import mimetypes
import re
import secrets
import threading
from pathlib import Path

import pandas as pd
from typing import Literal

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import db, prices
from .engine import Engine, PERIODS
from . import acces, banque, budget_prevu, poches, propositions, releves, soldes
from . import positions as portefeuille
from .importer import read_workbook

ROOT = db.ROOT
mimetypes.add_type("application/manifest+json", ".webmanifest")
TEMPLATE = ROOT / "templates" / "Braquet - import.xlsx"
DIST = ROOT / "frontend" / "dist"

def _clean(o):
    """Remplace NaN et infinis par null, convertit les types numpy/pandas."""
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, float):
        return None if math.isnan(o) or math.isinf(o) else o
    if hasattr(o, "item") and not isinstance(o, (str, bytes)):
        try:
            return _clean(o.item())
        except (ValueError, AttributeError):
            pass
    if isinstance(o, (dt.date, dt.datetime)):
        return o.isoformat()
    return o


class CleanJSON(JSONResponse):
    def render(self, content) -> bytes:
        return json.dumps(_clean(content), ensure_ascii=False, separators=(",", ":")).encode("utf-8")


app = FastAPI(title="Braquet", docs_url="/api/docs", openapi_url="/api/openapi.json",
              default_response_class=CleanJSON)
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
                   allow_methods=["*"], allow_headers=["*"])

@app.middleware("http")
async def no_store(request, call_next):
    """Les données financières ne sont jamais gardées en cache ; les fichiers versionnés de l'interface, si."""
    r = await call_next(request)
    r.headers["Cache-Control"] = "public, max-age=31536000, immutable" if request.url.path.startswith("/assets/") else \
        "no-store" if request.url.path.startswith("/api/") else "no-cache"
    return r


_cache: dict = {"key": None, "engine": None}
_lock = threading.Lock()


def _budget_file() -> Path:
    return db.DATA_DIR / "budget.json"


def engine() -> Engine:
    f = _budget_file()
    key = (db.data_version(), f.stat().st_mtime_ns if f.exists() else 0)
    with _lock:
        if _cache["key"] != key or _cache["engine"] is None:
            tables = db.load_tables()
            cfg = budget_prevu.load(f)
            extra = budget_prevu.rule_rows(cfg)
            if extra:      # les règles choisies dans l'app passent avant celles du classeur
                tables["regles"] = pd.DataFrame(extra + tables["regles"].to_dict("records"))
            e = Engine(tables, db.load_prices())
            conf = db.read_settings()
            sessions = (conf.get("banque") or {}).get("sessions", [])
            e.owner = banque.owner(sessions)
            e.banques_vides = [x["banque"] for x in sessions if x.get("statut") == "active" and not x.get("comptes")]
            e.exceptions = budget_prevu.exceptions(cfg)
            e.suivis = [{"categorie": p["categorie"], "poste": p["poste"], **p["suivi"]} for p in (cfg or {}).get("postes", []) if p.get("suivi")]
            e.noms = conf.get("noms", {})
            e.cible = conf.get("cible", {})
            e.projets = [{**x, "date": e.prochaine(x)} for x in conf.get("projets", [])]
            e.strategie = conf.get("strategie", {})
            e.situation = conf.get("situation", {})
            e.plan = conf.get("plan", {})
            e.abos_ignores = frozenset(conf.get("abonnements_ignores", []))
            e.annuels = frozenset(conf.get("abonnements_annuels", []))
            _cache["engine"] = e
            _cache["key"] = key
        return _cache["engine"]


def _period(p: str | None) -> str:
    p = (p or "TOUT").upper()
    if p not in PERIODS:
        raise HTTPException(400, f"Période inconnue : {p}")
    return p


def releves_dir() -> Path:
    """Dossier « Relevés » à côté du classeur retenu, sinon data/releves."""
    p = db.read_settings().get("excel_path")
    return Path(p).parent / "Relevés" if p else db.DATA_DIR / "releves"


def app_dir() -> Path:
    """Fichiers créés par l'app (banques, positions) : toujours dans data/, même si le classeur change de place."""
    return db.DATA_DIR / "releves"


def _saved_workbook() -> Path:
    return db.DATA_DIR / "dernier_import.xlsx"


def _reimport(auto_prices: bool = False) -> dict:
    """Relit le dernier classeur connu, ou travaille sans classeur."""
    p = db.read_settings().get("excel_path")
    src = Path(p) if p and Path(p).exists() else _saved_workbook()
    if src.exists():
        return _do_import(src.read_bytes(), src.name, auto_prices)
    last = db.last_ok_import()
    if (p or last and last["fichier"] != SANS_CLASSEUR) and engine().has_data:
        raise HTTPException(400, "Fichiers enregistrés, mais ton classeur est introuvable : réimporte-le une fois depuis l'écran Import.")
    return _do_import(None, SANS_CLASSEUR, auto_prices)


SANS_CLASSEUR = "Ma banque (sans classeur)"


def _do_import(content: bytes | None, filename: str, auto_prices: bool = True) -> dict:
    tables, report, sha = read_workbook(content, filename, [releves_dir(), app_dir()])
    rep = report.as_dict()
    import_id = db.save_import(tables, filename, sha, rep)
    rep["import_id"] = import_id
    if rep["ok"] and auto_prices:
        try:
            ind = Engine(tables).hyp_str("indice_reference", "CW8.PA")
            rep["cours"] = prices.refresh(tables, ind)
        except Exception as exc:  # pas de réseau : l'import reste valide
            rep["cours"] = {"ok": [], "erreurs": [{"ticker": "*", "message": str(exc)[:200]}]}
    return rep


@app.get("/api/status")
def status():
    e = engine()
    return {"donnees": e.has_data, "dernier_import": db.last_ok_import(),
            "cours_mis_a_jour": db.get_meta("prices_refreshed"),
            "comptes": len(e.accounts), "fichier_excel": db.read_settings().get("excel_path"),
            "debut": e.start.date().isoformat(), "aujourdhui": e.today.date().isoformat()}


@app.post("/api/import")
async def import_file(file: UploadFile = File(...)):
    content = await file.read()
    res = _do_import(content, file.filename or "import.xlsx")
    if res["ok"]:
        _saved_workbook().write_bytes(content)
    return res


class PathBody(BaseModel):
    path: str


@app.post("/api/import/path")
def import_path(body: PathBody):
    p = Path(body.path.strip().strip('"'))
    if not p.exists() or p.suffix.lower() not in (".xlsx", ".xlsm"):
        raise HTTPException(400, "Fichier introuvable ou pas au format .xlsx.")
    s = db.read_settings()
    s["excel_path"] = str(p)
    db.write_settings(s)
    return _do_import(p.read_bytes(), p.name)


@app.post("/api/import/reload")
def import_reload():
    p = db.read_settings().get("excel_path")
    if not p or not Path(p).exists():
        raise HTTPException(400, "Aucun fichier Excel enregistré : importe-le d'abord par son chemin.")
    return _do_import(Path(p).read_bytes(), Path(p).name)


@app.get("/api/releves")
def releves_list():
    folder = releves_dir()
    files = [{k: v for k, v in f.items() if k != "_res"} for f in releves.scan([folder, app_dir()])]
    return {"dossier": str(folder), "existe": folder.is_dir(), "fichiers": files,
            "comptes": sorted(engine().accounts)}


@app.post("/api/releves")
async def releves_add(compte: str = Form(...), file: UploadFile = File(...)):
    e = engine()
    if compte not in e.accounts:
        raise HTTPException(400, "Compte inconnu : choisis un id_compte de l'onglet Comptes.")
    name = Path(file.filename or "releve.csv").name
    if not name.lower().endswith(".csv"):
        raise HTTPException(400, "Seuls les fichiers .csv sont acceptés.")
    content = await file.read()
    if len(content) > releves.MAX_BYTES:
        raise HTTPException(400, "Fichier trop gros (plus de 5 Mo).")
    res = releves.parse_csv(content)
    if not res["genre"]:
        raise HTTPException(400, "Relevé illisible : " + "; ".join(res["avertissements"][:2]))
    safe = "".join(ch for ch in name if ch.isalnum() or ch in " ._-()") or "releve.csv"
    target = releves_dir() / compte
    target.mkdir(parents=True, exist_ok=True)
    (target / safe).write_bytes(content)
    out = {"fichier": safe, "genre": res["genre"], "lignes": len(res["lignes"]), "avertissements": res["avertissements"][:5]}
    out["import"] = _reimport()
    return out


@app.get("/api/acces")
def acces_status():
    """État de Tailscale et adresse à ouvrir sur le téléphone."""
    return acces.status()


# ------------------------------------------------------------------ connexion bancaire (Enable Banking)
def _bank_cfg() -> dict:
    return db.read_settings().get("banque") or {}


def _bank_save(cfg: dict) -> None:
    s = db.read_settings()
    s["banque"] = cfg
    db.write_settings(s)


def _bank_client(cfg: dict) -> banque.Client:
    if not cfg.get("app_id"):
        raise HTTPException(400, "Renseigne d'abord l'identifiant de ton appli Enable Banking.")
    k = banque.key_path(db.DATA_DIR, cfg.get("app_id"))
    if not k:
        raise HTTPException(400, f"Clé privée introuvable : copie le fichier .pem dans {db.DATA_DIR}.")
    return banque.Client(cfg["app_id"], k)


def _bank_call(fn):
    try:
        return fn()
    except banque.BanqueError as exc:
        raise HTTPException(502, str(exc)) from exc


@app.get("/api/banque")
def bank_status():
    cfg = _bank_cfg()
    k = banque.key_path(db.DATA_DIR, cfg.get("app_id"))
    now = dt.datetime.now(dt.timezone.utc)
    sessions = []
    for x in cfg.get("sessions", []):
        vu = x.get("valide_jusqu_au")
        try:
            days = (dt.datetime.fromisoformat(vu.replace("Z", "+00:00")) - now).days if vu else None
        except ValueError:
            days = None
        sessions.append({**x, "jours_restants": days})
    return {"app_id": cfg.get("app_id"), "cle_trouvee": bool(k), "dossier_cle": str(db.DATA_DIR),
            "redirect_url": cfg.get("redirect_url") or banque.DEFAULT_REDIRECT,
            "sessions": sessions, "comptes_braquet": sorted(engine().accounts)}


class BankConfig(BaseModel):
    app_id: str
    redirect_url: str | None = None


@app.post("/api/banque/config")
def bank_config(body: BankConfig):
    app_id = body.app_id.strip()
    if not re.fullmatch(r"[0-9a-fA-F-]{36}", app_id):
        raise HTTPException(400, "Identifiant attendu au format 12345678-abcd-…")
    cfg = _bank_cfg()
    cfg["app_id"] = app_id.lower()
    if body.redirect_url:
        if not body.redirect_url.startswith("https://"):
            raise HTTPException(400, "L'adresse de retour doit commencer par https://")
        cfg["redirect_url"] = body.redirect_url.strip()
    _bank_save(cfg)
    return bank_status()


@app.get("/api/banque/banques")
def bank_list(pays: str = "FR"):
    cfg = _bank_cfg()
    return _bank_call(lambda: banque.list_banks(_bank_client(cfg), pays.upper()[:2]))


class BankStart(BaseModel):
    banque: str
    pays: str = "FR"
    retour: str


@app.post("/api/banque/connexion")
def bank_start(body: BankStart):
    cfg = _bank_cfg()
    url = _bank_call(lambda: banque.start_auth(_bank_client(cfg), cfg, body.banque, body.pays.upper()[:2], body.retour))
    _bank_save(cfg)
    return {"url": url}


class BankReturn(BaseModel):
    code: str
    state: str


@app.post("/api/banque/session")
def bank_finish(body: BankReturn):
    cfg = _bank_cfg()
    sess = _bank_call(lambda: banque.finish_auth(_bank_client(cfg), cfg, body.code, body.state))
    _bank_save(cfg)
    return sess


class BankMap(BaseModel):
    uid: str
    id_compte: str | None = None


@app.post("/api/banque/comptes")
def bank_map(body: BankMap):
    cfg = _bank_cfg()
    if body.id_compte and body.id_compte not in engine().accounts:
        raise HTTPException(400, "Compte inconnu : choisis un id_compte de l'onglet Comptes.")
    for sess in cfg.get("sessions", []):
        for acc in sess.get("comptes", []):
            if acc["uid"] == body.uid:
                new = body.id_compte or None
                banque.move_files(app_dir(), body.uid, acc.get("id_compte"), new)
                acc["id_compte"], acc["ignore"] = new, new is None
    _bank_save(cfg)
    _reimport()
    return bank_status()


def _bank_sync() -> dict:
    cfg = _bank_cfg()
    client = _bank_client(cfg)
    banque.refresh_empty(client, cfg)
    res = {"crees": banque.ensure_accounts(cfg, app_dir(), set(engine().accounts))}
    _bank_save(cfg)
    res |= _bank_call(lambda: banque.sync(client, cfg, app_dir()))
    cfg["dernier_synchro"] = dt.datetime.now().isoformat(timespec="seconds")
    _bank_save(cfg)
    res["import"] = _reimport(True)
    return res


@app.get("/api/banque/diagnostic")
def bank_diagnostic():
    """Ce qu'Enable Banking dit de l'appli et des liaisons sans compte (lecture seule, rien n'est enregistré)."""
    cfg = _bank_cfg()
    client = _bank_client(cfg)
    vides = [s for s in cfg.get("sessions", []) if not s.get("comptes")]
    return {"application": _bank_call(lambda: client.request("GET", "/application")),
            "liaisons": [{"banque": s["banque"], "reponse": _bank_call(lambda: client.request("GET", f"/sessions/{s['session_id']}"))} for s in vides]}


@app.post("/api/banque/synchro")
def bank_sync():
    return _bank_sync()


TITRES = ("PEA", "CTO", "Assurance-vie", "PER", "PERCOL", "PEE")


def _new_account(typ: str, etab: str, **extra) -> str:
    """Identifiant du compte (créé s'il n'existe pas encore)."""
    etab = etab.strip()[:40]
    cid = releves.slug(f"{typ} {etab}")
    if cid not in engine().accounts:
        releves.write_account(app_dir() / cid, {"nom": f"{typ} {etab}".strip(), "type": typ, "etablissement": etab or None, **extra})
    return cid


class PositionsBody(BaseModel):
    texte: str
    type: str = "PEA"
    etablissement: str = ""
    id_compte: str | None = None


@app.post("/api/positions")
def positions_add(body: PositionsBody):
    if body.type not in TITRES:
        raise HTTPException(400, "Type de compte non prévu pour des titres.")
    if len(body.texte) > releves.MAX_BYTES:
        raise HTTPException(400, "Tableau trop gros.")
    if body.id_compte and body.id_compte not in engine().accounts:
        raise HTTPException(400, "Compte inconnu.")
    rows, warns = portefeuille.parse(body.texte)
    if not rows:
        raise HTTPException(400, " ".join(warns[:3]))
    known = {i: x.get("ticker") for i, x in engine().supports.items()}
    for r in rows:
        r["ticker"] = known.get(r["isin"]) or portefeuille.find_ticker(r["isin"], r["cours"])
    cid = body.id_compte or _new_account(body.type, body.etablissement)
    portefeuille.save(app_dir() / cid, dt.date.today(), rows)
    return {"id_compte": cid, "lignes": len(rows), "valeur": round(sum(r["quantite"] * r["cours"] for r in rows), 2),
            "sans_cours": [r["nom"] for r in rows if not r["ticker"]], "avertissements": warns, "import": _reimport(True)}


class SoldeBody(BaseModel):
    type: str
    etablissement: str = ""
    solde: float


@app.post("/api/solde")
def solde_add(body: SoldeBody):
    """Compte invisible par la banque (livret, épargne salariale) : solde du jour saisi à la main."""
    if body.type not in ("Livret A", "LDDS", "Livret", "PERCOL", "PEE", "PER", "Assurance-vie"):
        raise HTTPException(400, "Type de compte non prévu.")
    cid = _new_account(body.type, body.etablissement, solde_constant=1)
    banque.merge_csv(app_dir() / cid / "saisie-soldes.csv",
                     [{"date": dt.date.today().isoformat(), "solde": f"{body.solde:.2f}"}], "date", ["date", "solde"])
    return {"id_compte": cid, "import": _reimport()}


@app.get("/api/soldes")
def soldes_list():
    return {"comptes": soldes.lister(app_dir())}


class SaisieBody(BaseModel):
    date: dt.date
    solde: float = Field(ge=-1e9, le=1e9, allow_inf_nan=False)
    ancienne: dt.date | None = None


def _dossier_saisie(cid: str) -> Path:
    if cid not in {c["id_compte"] for c in soldes.lister(app_dir())}:       # jamais un chemin venu de la page
        raise HTTPException(404, "Aucun solde saisi à la main pour ce compte.")
    return app_dir() / cid


def _relire_ou_restaurer(dossier: Path, copie: Path) -> None:
    try:
        ok = _reimport()["ok"]
    except HTTPException:
        soldes.restaurer(dossier, copie)
        raise
    if not ok:
        soldes.restaurer(dossier, copie)
        raise HTTPException(400, "Tes données n'ont pas pu être relues : rien n'a été changé.")


@app.post("/api/soldes/{cid}")
def solde_edit(cid: str, body: SaisieBody):
    d = _dossier_saisie(cid)
    if body.date > dt.date.today():
        raise HTTPException(400, "Choisis une date passée, ou aujourd'hui.")
    try:
        copie = soldes.enregistrer(d, db.DATA_DIR / "corbeille", body.date.isoformat(), body.solde, body.ancienne and body.ancienne.isoformat())
    except KeyError:
        raise HTTPException(404, "Ce solde n'existe plus : recharge la page.") from None
    except ValueError:
        raise HTTPException(409, "Il y a déjà un solde à cette date : corrige-le plutôt.") from None
    _relire_ou_restaurer(d, copie)
    return {"ok": True}


@app.delete("/api/soldes/{cid}/{date}")
def solde_delete(cid: str, date: dt.date):
    d = _dossier_saisie(cid)
    try:
        copie, compte = soldes.supprimer(d, db.DATA_DIR / "corbeille", date.isoformat())
    except KeyError:
        raise HTTPException(404, "Ce solde n'existe plus : recharge la page.") from None
    _relire_ou_restaurer(d, copie)
    return {"ok": True, "compte_supprime": compte}


@app.delete("/api/banque/sessions/{session_id}")
def bank_forget(session_id: str):
    cfg = _bank_cfg()
    if cfg.get("app_id") and banque.key_path(db.DATA_DIR, cfg.get("app_id")):
        try:  # révoque aussi l'accès chez Enable Banking
            _bank_client(cfg).request("DELETE", f"/sessions/{session_id}")
        except banque.BanqueError:
            pass
    cfg["sessions"] = [x for x in cfg.get("sessions", []) if x.get("session_id") != session_id]
    _bank_save(cfg)
    return bank_status()


@app.on_event("startup")
def _auto_bank_sync():
    """Au lancement, synchronise en arrière-plan si la dernière synchro date de plus de 6 heures."""
    cfg = _bank_cfg()
    last = cfg.get("dernier_synchro")
    if not cfg.get("sessions") or (last and dt.datetime.fromisoformat(last) > dt.datetime.now() - dt.timedelta(hours=6)):
        return

    def run():
        try:
            _bank_sync()
        except Exception:  # pas de réseau, clé absente… : l'app reste utilisable
            pass
    threading.Thread(target=run, daemon=True).start()


@app.get("/api/imports")
def imports():
    return db.imports_history()


@app.post("/api/prices/refresh")
def refresh_prices():
    tables = db.load_tables()
    return prices.refresh(tables, Engine(tables).hyp_str("indice_reference", "CW8.PA"))


@app.get("/api/summary")
def summary(view: str = "net", period: str = "TOUT"):
    if view not in ("brut", "net", "financier"):
        raise HTTPException(400, "Vue inconnue.")
    return engine().summary(view, _period(period))


@app.get("/api/accounts")
def accounts(period: str = "TOUT"):
    return engine().accounts_list(_period(period))


@app.get("/api/accounts/{account_id}")
def account(account_id: str, period: str = "TOUT"):
    d = engine().account_detail(account_id, _period(period))
    if d is None:
        raise HTTPException(404, "Compte inconnu.")
    return d


@app.get("/api/positions")
def positions(period: str = "TOUT"):
    return engine().positions(_period(period))


@app.get("/api/securities/{isin}")
def security(isin: str, period: str = "1A"):
    r = engine().security(isin, _period(period))
    if r is None:
        raise HTTPException(404, "Titre inconnu.")
    return r


@app.get("/api/goals")
def goals():
    return engine().goals()


@app.get("/api/analysis")
def analysis(period: str = "TOUT"):
    return engine().analysis(_period(period))


@app.get("/api/fees")
def fees():
    return engine().fees()


@app.get("/api/diversification")
def diversification():
    return engine().diversification()


@app.get("/api/budget")
def budget(mois: str | None = None):
    return engine().budget(mois)


@app.get("/api/abonnements")
def subscriptions(mois: str | None = None):
    if mois and not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", mois):
        raise HTTPException(400, "Mois attendu au format AAAA-MM.")
    conf = db.read_settings()
    return {**engine().subscription_calendar(mois), "ignores": conf.get("abonnements_ignores", [])}


class IgnoreBody(BaseModel):
    cle: str
    ignorer: bool = True


@app.post("/api/abonnements/ignorer")
def subscription_ignore(body: IgnoreBody):
    conf = db.read_settings()
    cur = [k for k in conf.get("abonnements_ignores", []) if k != body.cle]
    conf["abonnements_ignores"] = cur + ([body.cle] if body.ignorer else [])
    db.write_settings(conf)
    with _lock:
        _cache["key"] = None
    return {"ok": True}


class AnnuelBody(BaseModel):
    cle: str
    annuel: bool = True


@app.post("/api/abonnements/annuel")
def subscription_yearly(body: AnnuelBody):
    """Un service payé une seule fois est annuel : il compte alors parmi les abonnements, ramené au mois."""
    conf = db.read_settings()
    cur = [k for k in conf.get("abonnements_annuels", []) if k != body.cle]
    conf["abonnements_annuels"] = cur + ([body.cle] if body.annuel else [])
    db.write_settings(conf)
    with _lock:
        _cache["key"] = None
    return {"ok": True}


class NomBody(BaseModel):
    cle: str
    nom: str = ""


@app.post("/api/abonnements/nom")
def subscription_name(body: NomBody):
    """Renomme une opération récurrente ; un nom vide rétablit le nom automatique."""
    conf = db.read_settings()
    noms = {k: v for k, v in conf.get("noms", {}).items() if k != body.cle}
    if body.nom.strip():
        noms[body.cle] = " ".join(body.nom.split())[:44]
    conf["noms"] = noms
    db.write_settings(conf)
    with _lock:
        _cache["key"] = None
    return {"ok": True}


@app.get("/api/conseils")
def insights():
    return engine().insights()


@app.get("/api/economies")
def savings_leads():
    return engine().savings_leads()


@app.get("/api/performance-mensuelle")
def monthly_performance():
    return engine().monthly_performance()


@app.get("/api/budget/prevu")
def budget_planned(mois: str | None = None):
    cfg = budget_prevu.load(_budget_file())
    if not cfg:
        return {"existe": False}
    return budget_prevu.compute(engine()._budget_frame(), cfg, mois)


def _budget_edit() -> dict:
    cfg = budget_prevu.load(_budget_file())
    if not cfg:
        raise HTTPException(400, "Aucun budget prévu : charge d'abord ton fichier budget.json.")
    return cfg


@app.post("/api/budget/prevu")
async def budget_load(file: UploadFile = File(...)):
    try:
        cfg = budget_prevu.validate(json.loads((await file.read()).decode("utf-8-sig")))
    except (ValueError, UnicodeDecodeError) as exc:
        raise HTTPException(400, str(exc)) from exc
    old = budget_prevu.load(_budget_file())
    if old:      # garde les règles et les dates déjà choisies dans l'app
        cfg["regles"] = list({r["mot"]: r for r in cfg["regles"] + old["regles"]}.values())
        cfg["exceptions"] = cfg["exceptions"] or old.get("exceptions", [])
        connus = {(p["categorie"], p["poste"]) for p in cfg["postes"]}
        cfg["postes"] += [p for p in old["postes"] if p.get("suivi") and (p["categorie"], p["poste"]) not in connus]
        dates = {x["nom"]: x["debut"] for x in old["lieux"]}
        for x in cfg["lieux"]:
            x["debut"] = x["debut"] or dates.get(x["nom"])
    budget_prevu.save(_budget_file(), cfg)
    return {"ok": True}


class LieuBody(BaseModel):
    nom: str
    debut: dt.date | None = None


@app.post("/api/budget/lieu")
def budget_place(body: LieuBody):
    cfg = _budget_edit()
    for x in cfg["lieux"][1:]:
        if x["nom"] == body.nom:
            x["debut"] = body.debut.isoformat() if body.debut else None
    dates = [x["debut"] for x in cfg["lieux"][1:] if x["debut"]]
    if dates != sorted(dates):
        raise HTTPException(400, "Les dates des lieux doivent se suivre.")
    budget_prevu.save(_budget_file(), cfg)
    return {"ok": True}


class PosteBody(BaseModel):
    categorie: str
    poste: str
    prevu: float


@app.post("/api/budget/poste")
def budget_amount(body: PosteBody):
    cfg = _budget_edit()
    for p in cfg["postes"]:
        if (p["categorie"], p["poste"]) == (body.categorie, body.poste):
            p["prevu"] = max(0.0, body.prevu)
    budget_prevu.save(_budget_file(), cfg)
    return {"ok": True}


class SuiviBody(BaseModel):
    budget: float | None = Field(None, ge=0)
    hors_comptes: float = Field(0, ge=0)


class NouveauPosteBody(BaseModel):
    categorie: str
    poste: str
    suivi: SuiviBody | None = None


@app.post("/api/budget/poste/nouveau")
def budget_new_line(body: NouveauPosteBody):
    """Ajoute un poste de dépense, ou change le suivi d'un poste qui existe déjà."""
    cfg = _budget_edit()
    cat, poste = " ".join(body.categorie.split())[:40], " ".join(body.poste.split())[:60]
    if not cat or not poste or cat.lower() in ("à classer", "à catégoriser", budget_prevu.INTERNE.lower()):
        raise HTTPException(400, "Donne un nom à la catégorie et au poste.")
    p = next((p for p in cfg["postes"] if (p["categorie"], p["poste"]) == (cat, poste)), None)
    if p is None:
        p = {"categorie": cat, "poste": poste, "prevu": 0.0, "sens": "invest" if cat == budget_prevu.INVEST else "depense", "reference": {}}
        # à la suite de sa catégorie, sinon après la dernière dépense
        rang = [i for i, x in enumerate(cfg["postes"]) if x["categorie"] == cat] or [i for i, x in enumerate(cfg["postes"]) if x["sens"] != "revenu"]
        cfg["postes"].insert(rang[-1] + 1 if rang else 0, p)
    elif not body.suivi:
        raise HTTPException(400, "Ce poste existe déjà.")
    if body.suivi:
        p["suivi"] = {"budget": body.suivi.budget or None, "hors_comptes": body.suivi.hors_comptes}
    budget_prevu.save(_budget_file(), cfg)
    return {"ok": True}


class MouvementBody(BaseModel):
    date: dt.date
    libelle: str
    montant: float


class RegleBody(BaseModel):
    mot: str = ""
    categorie: str
    poste: str
    mouvement: MouvementBody | None = None
    seul: bool = False          # classer ce paiement seulement, sans règle


def _poste_connu(cfg: dict, categorie: str, poste: str | None) -> None:
    if categorie != budget_prevu.INTERNE and not any(
            (p["categorie"], p["poste"]) == (categorie, poste) for p in cfg["postes"]):
        raise HTTPException(400, "Poste inconnu.")


@app.get("/api/mouvements")
def movements(q: str = "", compte: str = "", categorie: str = "", periode: str = "", limite: int = Query(100, ge=1, le=5000)):
    return engine().movements(q, compte, categorie, periode, limite)


class ChoixBody(MouvementBody):
    categorie: str | None = None       # vide : le paiement reprend son classement automatique
    poste: str | None = None


class LotBody(BaseModel):
    choix: list[ChoixBody] = Field(min_length=1, max_length=5000)


@app.post("/api/budget/lot")
def budget_batch(body: LotBody):
    """Classe plusieurs paiements d'un coup ; `avant` renvoyé tel quel dans `choix` annule."""
    cfg = _budget_edit()
    for c in body.choix:
        if c.categorie:
            _poste_connu(cfg, c.categorie, c.poste)
    avant = budget_prevu.classer_lot(cfg, [c.model_dump() for c in body.choix])
    budget_prevu.save(_budget_file(), cfg)
    return {"ok": True, "avant": avant}


@app.post("/api/budget/regle")
def budget_rule(body: RegleBody):
    cfg = _budget_edit()
    mot = " ".join(body.mot.lower().split())
    mv = body.mouvement.model_dump() if body.mouvement else None
    if body.seul and not mv:
        raise HTTPException(400, "Paiement à classer manquant.")
    if not body.seul and len(mot) < 3:
        raise HTTPException(400, "Mot-clé trop court : garde au moins 3 lettres.")
    _poste_connu(cfg, body.categorie, body.poste)
    if mv and not body.seul and not budget_prevu.contient(mot, mv["libelle"]):
        raise HTTPException(400, f"« {mot} » n'est pas dans le libellé de ce paiement : {mv['libelle']}")
    budget_prevu.classer(cfg, mot, body.categorie, body.poste, mv, body.seul)
    budget_prevu.save(_budget_file(), cfg)
    return {"ok": True}


@app.get("/api/projection")
def projection(epargne: float | None = None, place: float | None = None, rendement: float | None = None):
    if any(x is not None and not 0 <= x <= 100000 for x in (epargne, place)) or (rendement is not None and not -5 <= rendement <= 20):
        raise HTTPException(400, "Valeur hors limites.")
    return engine().projection(epargne, place, None if rendement is None else rendement / 100)


@app.get("/api/bilan-mensuel")
def monthly_report(mois: str | None = None):
    if mois and not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", mois):
        raise HTTPException(400, "Mois invalide.")
    return engine().monthly_report(mois)


class ProjetBody(BaseModel):
    id: str | None = None
    nom: str
    cible: float | None = None
    date: dt.date | None = None
    versement: float = 0.0
    reserve: float = 0.0
    comptes: list[str] = []
    placements: float = 0.0             # part des placements qui revient à cette poche, en %
    bourse: float | None = None         # part en Bourse voulue, en %
    securiser: float = 0.0              # années avant la date pendant lesquelles la part en Bourse baisse
    ailleurs: float = 0.0               # argent de cette poche gardé hors de Braquet (PEE, PER…)
    tous_les: int | None = Field(None, ge=6, le=600)    # mois entre deux achats, si la dépense revient


def _save_projects(rows: list[dict]) -> dict:
    conf = db.read_settings()
    conf["projets"] = rows
    conf.pop("avant_scenario", None)         # poches modifiées depuis : plus de retour en arrière possible
    db.write_settings(conf)
    with _lock:
        _cache["key"] = None
    return {"ok": True}


@app.post("/api/projets")
def project_save(body: ProjetBody):
    """Crée ou modifie un projet."""
    nom = " ".join(body.nom.split())[:60]
    if not nom:
        raise HTTPException(400, "Donne un nom à ton projet.")
    if (body.cible is not None and not 0 < body.cible <= 1e8) or not 0 <= body.versement <= 1e6 or not 0 <= body.reserve <= 1e8 or not 0 <= body.ailleurs <= 1e8:
        raise HTTPException(400, "Montant hors limites.")
    if body.date and body.date <= dt.date.today():
        raise HTTPException(400, "Choisis une date à venir.")
    rows = db.read_settings().get("projets", [])
    pid = body.id or secrets.token_hex(4)
    if body.id and all(x["id"] != pid for x in rows):
        raise HTTPException(404, "Projet introuvable.")
    if not 0 <= body.placements <= 100 or (body.bourse is not None and not 0 <= body.bourse <= 100) or not 0 <= body.securiser <= 30:
        raise HTTPException(400, "Pourcentage ou durée hors limites.")
    if not body.comptes and body.placements + sum(float(x.get("placements") or 0) for x in rows if x["id"] != pid) > 100.01:
        raise HTTPException(400, "Tes poches se partageraient plus de 100 % de tes placements.")
    old = next((x for x in rows if x["id"] == pid), {})
    used = {x.get("couleur") for x in rows}
    couleur = old.get("couleur") if old.get("couleur") is not None else next(k for k in range(len(rows) + 1) if k not in used)
    garde = {k: old[k] for k in ("taux", "ferme", "pause", "tous_les") if k in old}      # réglés dans les jauges
    if body.tous_les:
        garde["tous_les"] = body.tous_les
    row = {**garde, "id": pid, "couleur": couleur, "ailleurs": body.ailleurs, "nom": nom, "cible": body.cible, "date": body.date.isoformat() if body.date else None,
           "versement": body.versement, "reserve": 0.0 if body.comptes else body.reserve, "comptes": body.comptes,
           "placements": 0.0 if body.comptes else body.placements, "bourse": body.bourse, "securiser": body.securiser}
    return _save_projects([row if x["id"] == pid else x for x in rows] if body.id else [*rows, row])


@app.delete("/api/projets/{pid}")
def project_delete(pid: str):
    rows = db.read_settings().get("projets", [])
    if all(x["id"] != pid for x in rows):
        raise HTTPException(404, "Projet introuvable.")
    return _save_projects([x for x in rows if x["id"] != pid])


@app.get("/api/dividends")
def dividends():
    return engine().dividends()


@app.get("/api/placements")
def holdings(period: str = "TOUT"):
    return engine().holdings(_period(period))


@app.get("/api/strategie")
def strategy():
    return engine().strategy()


class ReglesBody(BaseModel):
    mois_securite: float = 0
    tolerance: float = 5
    taux_sur: float = 0
    lignes: dict[str, float] = {}
    notes: str = ""


@app.post("/api/strategie")
def strategy_save(body: ReglesBody):
    """Règles d'investissement de l'utilisateur."""
    lignes = {k: v for k, v in body.lignes.items() if v}
    if any(not 0 < v <= 100 for v in lignes.values()) or (lignes and abs(sum(lignes.values()) - 100) > 0.5):
        raise HTTPException(400, "Le total des lignes doit faire 100 %.")
    if not 0 <= body.mois_securite <= 60 or not 0 <= body.tolerance <= 50 or not 0 <= body.taux_sur <= 10:
        raise HTTPException(400, "Valeur hors limites.")
    conf = db.read_settings()
    conf["strategie"] = {**body.model_dump(), "lignes": lignes, "notes": body.notes.strip()[:2000]}
    db.write_settings(conf)
    with _lock:
        _cache["key"] = None
    return {"ok": True}


class SituationBody(BaseModel):
    rattache: bool = False
    lep: bool = False
    tranche: Literal[0, 11, 30, 41, 45] = 11
    mois_securite: float = Field(3, ge=0, le=24)
    or_: bool = Field(False, alias="or")
    or_physique: bool = False
    scpi: bool = False
    paris: bool = False
    crypto: bool = False


@app.get("/api/propositions")
def investment_scenarios():
    return {**engine().investment_scenarios(), "annulable": bool(db.read_settings().get("avant_scenario"))}


class ScenarioBody(BaseModel):
    profil: Literal["prudent", "equilibre", "dynamique"]


REPRIS = ("versement", "bourse", "securiser", "reserve")


@app.post("/api/propositions/reprendre")
def scenario_apply(body: ScenarioBody):
    """Recopie le scénario choisi dans les poches, en gardant de quoi revenir en arrière. Aucun argent ne bouge."""
    d = engine().investment_scenarios()
    if d["vide"]:
        raise HTTPException(400, "Crée d'abord un projet.")
    s = next(x for x in d["scenarios"] if x["id"] == body.profil)
    conf = db.read_settings()
    projets, regles = conf.get("projets", []), conf.get("strategie") or {}
    conf.setdefault("avant_scenario", {"poches": {x["id"]: {k: x.get(k) for k in REPRIS} for x in projets}, "taux_sur": regles.get("taux_sur")})
    conf["projets"] = propositions.reprendre(projets, s)
    if not regles.get("taux_sur"):
        conf["strategie"] = {**regles, "taux_sur": propositions.LIVRETS["Livret A"][0]}
    db.write_settings(conf)
    with _lock:
        _cache["key"] = None
    return {"ok": True}


@app.post("/api/propositions/annuler")
def scenario_undo():
    """Remet les poches comme avant la reprise d'un scénario."""
    conf = db.read_settings()
    avant = conf.pop("avant_scenario", None)
    if not avant:
        raise HTTPException(404, "Rien à annuler.")
    conf["projets"] = [{**x, **avant["poches"].get(x["id"], {})} for x in conf.get("projets", [])]
    if conf.get("strategie"):
        conf["strategie"]["taux_sur"] = avant["taux_sur"] or 0
    db.write_settings(conf)
    with _lock:
        _cache["key"] = None
    return {"ok": True}


@app.post("/api/propositions")
def investment_situation(body: SituationBody):
    """Enregistre la situation et les options choisies ; ne touche ni aux poches ni aux comptes."""
    conf = db.read_settings()
    conf["situation"] = body.model_dump(by_alias=True)
    db.write_settings(conf)
    with _lock:
        _cache["key"] = None
    return investment_scenarios()


# ---------------------------------------------------------------- jauges des poches
class PocheBody(BaseModel):
    id: str
    cible: float = Field(gt=0, le=1e8)
    mois: int = Field(ge=1, le=poches.LIMITE)
    versement: float = Field(ge=0, le=1e6)
    taux: float = Field(0, ge=0, le=15)
    ferme: bool = False
    pause: bool = False
    tous_les: int | None = Field(None, ge=6, le=poches.LIMITE)


class PlanBody(BaseModel):
    salaire: float = Field(ge=0, le=1e6)
    depenses: float = Field(ge=0, le=1e6)
    prime: float = Field(0, ge=0, le=1e6)
    prime_mois: int = Field(6, ge=1, le=12)
    prime_poche: str | None = None
    reste_poche: str | None = None
    poches: list[PocheBody] = []
    change: dict | None = None


def _plan(body: PlanBody) -> dict:
    """Complète les réglages reçus avec ce que l'app sait déjà : nom, argent de côté, taux selon la part en Bourse."""
    e = engine()
    base = e.pocket_plan()
    connues, projets = {p["id"]: p for p in base["poches"]}, {x["id"]: x for x in e.projets}
    if sorted(p.id for p in body.poches) != sorted(connues):
        raise HTTPException(409, "Tes poches ont changé entre-temps : recharge la page.")
    rows = []
    for p in body.poches:
        r = {**connues[p.id], **p.model_dump()}
        if r["taux_auto"]:
            r["taux"] = round(e._pocket_rate({**projets[p.id], "date": _fin_de_mois(e.today, p.mois)}) * 100, 2)
        rows.append(r)
    return {**base, **body.model_dump(exclude={"poches", "change"}), "poches": rows}


def _fin_de_mois(today, n: int) -> str:
    return (pd.Timestamp(today) + pd.DateOffset(months=n) + pd.offsets.MonthEnd(0)).date().isoformat()


@app.get("/api/poches")
def pockets_plan():
    return poches.calculer(engine().pocket_plan())


@app.post("/api/poches/calcul")
def pockets_compute(body: PlanBody):
    """Recalcul en direct : n'enregistre rien."""
    return poches.calculer(_plan(body), body.change)


@app.post("/api/poches")
def pockets_save(body: PlanBody):
    """Enregistre les jauges : chaque poche garde son montant, sa date, son versement et son rang."""
    plan, e = _plan(body), engine()
    conf = db.read_settings()
    rows = {x["id"]: x for x in conf.get("projets", [])}
    out = []
    for p in plan["poches"]:
        x = {**rows[p["id"]], "cible": round(p["cible"], 2), "versement": round(p["versement"], 2), "date": _fin_de_mois(e.today, p["mois"]),
             "ferme": p["ferme"], "pause": p["pause"], "tous_les": p["tous_les"]}
        if not p["taux_auto"]:
            x["taux"] = p["taux"]
        out.append(x)
    conf["projets"] = out
    conf.pop("avant_scenario", None)
    conf["plan"] = {k: plan[k] for k in ("salaire", "depenses", "prime", "prime_mois", "prime_poche", "reste_poche")}
    db.write_settings(conf)
    with _lock:
        _cache["key"] = None
    return {"ok": True}


class CibleBody(BaseModel):
    parts: dict[str, float]


@app.post("/api/cible")
def target_save(body: CibleBody):
    """Répartition visée, en pourcentage ; vide pour l'effacer."""
    parts = {k.strip()[:40]: v for k, v in body.parts.items() if v}
    if any(not 0 < v <= 100 for v in parts.values()) or (parts and abs(sum(parts.values()) - 100) > 0.5):
        raise HTTPException(400, "Le total doit faire 100 %.")
    conf = db.read_settings()
    conf["cible"] = {k: v / 100 for k, v in parts.items()}
    db.write_settings(conf)
    with _lock:
        _cache["key"] = None
    return {"ok": True}


class OuvertureBody(BaseModel):
    id_compte: str
    date: dt.date


@app.post("/api/ouverture")
def opening_date(body: OuvertureBody):
    """Date d'ouverture d'un compte créé dans l'app (utile pour les 5 ans du PEA)."""
    root = app_dir()
    d = next((x for x in root.iterdir() if x.name == body.id_compte), None) if root.exists() else None
    if d is None or not (d / "compte.json").exists():
        raise HTTPException(404, "Ce compte vient de ton classeur : indique la date dans l'onglet Comptes.")
    if not dt.date(1992, 1, 1) <= body.date <= dt.date.today():
        raise HTTPException(400, "Date d'ouverture impossible.")
    info = json.loads((d / "compte.json").read_text(encoding="utf-8"))
    releves.write_account(d, {**info, "date_ouverture": body.date.isoformat()})
    return _reimport()


@app.get("/api/taxes")
def taxes():
    return engine().taxes()


@app.get("/api/rebalance")
def rebalance(versement: float | None = None):
    if versement is not None and not (0 <= versement <= 1000000):
        raise HTTPException(400, "Versement hors limites.")
    return engine().rebalance(versement)


@app.get("/api/credits")
def credits():
    return engine().credits()


@app.get("/api/template")
def template():
    if not TEMPLATE.exists():
        raise HTTPException(404, "Modèle introuvable.")
    return FileResponse(TEMPLATE, filename=TEMPLATE.name)


if DIST.exists():
    app.mount("/assets", StaticFiles(directory=DIST / "assets"), name="assets")

    @app.get("/{full_path:path}")
    def spa(full_path: str):
        f = DIST / full_path
        if full_path and f.is_file():
            return FileResponse(f)
        return FileResponse(DIST / "index.html")
