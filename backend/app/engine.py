"""Moteur de calcul : valeurs quotidiennes, positions, performance, objectifs, crédits.

Tout part des tables importées de l'Excel et du cache des cours.
Conventions :
- montants des Opérations toujours positifs, le type donne le sens ;
- PRU au coût moyen pondéré, frais d'achat inclus ;
- si les achats d'un compte dépassent ses liquidités, la différence est comptée
  comme un versement implicite (on ne saisit souvent que ses achats) ;
- l'abondement est un gain, pas un versement personnel.
"""
from __future__ import annotations

import datetime as dt
import math
import re
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

CATEGORY_OF_TYPE = {
    "Livret A": "Livrets", "LDDS": "Livrets", "LEP": "Livrets", "Livret Jeune": "Livrets", "Livret": "Livrets",
    "PEL": "Livrets", "Compte courant": "Comptes bancaires",
    "PEA": "Comptes d'investissement", "CTO": "Comptes d'investissement",
    "Assurance-vie": "Assurance-vie",
    "PER": "Épargne retraite et salariale", "PERCOL": "Épargne retraite et salariale",
    "PEE": "Épargne retraite et salariale",
    "Crypto": "Crypto", "Immobilier": "Immobilier", "Crédit": "Crédits",
}
CATEGORY_ORDER = ["Comptes bancaires", "Livrets", "Comptes d'investissement", "Assurance-vie",
                  "Épargne retraite et salariale", "Crypto", "Immobilier", "Autres", "Crédits"]
FINANCIAL_TYPES = {"PEA", "CTO", "Assurance-vie", "PER", "PERCOL", "PEE", "Crypto"}
CASH_IS_LIQUID = {"PEA", "CTO", "Crypto"}
CLASS_LABEL = {"action": "Actions", "obligation": "Obligations", "monétaire": "Monétaire",
               "fonds euros": "Fonds euros", "crypto": "Crypto", "or": "Or",
               "immobilier": "Immobilier"}
OP_ORDER = {"dépôt": 0, "abondement": 1, "intérêts": 2, "dividende": 3, "vente": 4,
            "achat": 5, "retrait": 6, "frais": 7}
PERIODS = ["7J", "1M", "YTD", "1A", "TOUT"]


def default_class(acc_type: str) -> str:
    if acc_type in ("Livret A", "LDDS", "LEP", "Livret Jeune", "Livret", "PEL"):
        return "Livrets"
    if acc_type == "Compte courant":
        return "Liquidités"
    if acc_type == "Immobilier":
        return "Immobilier"
    if acc_type == "Crypto":
        return "Crypto"
    return "Non détaillé"


def _r(x, n=2):
    if x is None:
        return None
    try:
        if math.isnan(x) or math.isinf(x):
            return None
    except TypeError:
        return None
    return round(float(x), n)


def xirr(flows: list[tuple[pd.Timestamp, float]]) -> float | None:
    """Taux de rendement interne annualisé (convention : versements négatifs)."""
    flows = [(d, a) for d, a in flows if abs(a) > 1e-9]
    if len(flows) < 2 or not any(a > 0 for _, a in flows) or not any(a < 0 for _, a in flows):
        return None
    d0 = min(d for d, _ in flows)
    span = (max(d for d, _ in flows) - d0).days
    if span < 60:   # annualiser quelques semaines donnerait un taux absurde
        return None

    def npv(r):
        return sum(a / (1 + r) ** ((d - d0).days / 365.0) for d, a in flows)

    lo, hi = -0.99, 10.0
    f_lo, f_hi = npv(lo), npv(hi)
    if f_lo * f_hi > 0:
        return None
    for _ in range(200):
        mid = (lo + hi) / 2
        f_mid = npv(mid)
        if abs(f_mid) < 1e-7:
            break
        if f_lo * f_mid < 0:
            hi, f_hi = mid, f_mid
        else:
            lo, f_lo = mid, f_mid
    return (lo + hi) / 2


def credit_crd(montant: float, taux: float, n: int, start: dt.date, d: pd.Timestamp) -> float:
    """Capital restant dû après les mensualités échues à la date d (prêt amortissable)."""
    start_ts = pd.Timestamp(start)
    if d < start_ts:
        return 0.0
    k = (d.year - start_ts.year) * 12 + (d.month - start_ts.month) - (1 if d.day < start_ts.day else 0)
    k = max(0, min(int(n), k))
    r = (taux or 0) / 12
    if r == 0:
        return montant * (1 - k / n)
    annuity = montant * r / (1 - (1 + r) ** -n)
    return montant * (1 + r) ** k - annuity * ((1 + r) ** k - 1) / r


def credit_schedule(montant: float, taux: float, n: int, start: dt.date) -> list[dict]:
    r = (taux or 0) / 12
    annuity = montant / n if r == 0 else montant * r / (1 - (1 + r) ** -n)
    crd = montant
    rows = []
    for i in range(1, int(n) + 1):
        interest = crd * r
        principal = annuity - interest
        crd = max(0.0, crd - principal)
        due = (pd.Timestamp(start) + pd.DateOffset(months=i)).date()
        rows.append({"n": i, "date": due.isoformat(), "mensualite": _r(annuity),
                     "interets": _r(interest), "capital": _r(principal), "crd": _r(crd)})
    return rows


@dataclass
class Account:
    id: str
    nom: str
    type: str
    poche: str | None
    etablissement: str | None
    info: dict
    kind: str = "vide"                      # operations | soldes | manuel | credit | vide
    value: pd.Series | None = None          # valeur quotidienne (négative pour un crédit)
    ext_flows: pd.Series | None = None      # versements nets externes par jour
    cash: pd.Series | None = None
    qty: pd.DataFrame | None = None         # quantités par ISIN et par jour
    manual_active: pd.Series | None = None  # True les jours où une valeur manuelle prime
    positions: dict = field(default_factory=dict)   # isin -> {qty, cost}
    realized: float = 0.0
    dividends: float = 0.0
    fees: float = 0.0
    abondement: float = 0.0
    implicit_deposits: float = 0.0
    history: str | None = None              # passé recalculé : « operations » ou « constant »
    gain_before: float = 0.0                # plus-values réalisées avant la reprise du compte
    ops: list = field(default_factory=list)

    @property
    def category(self) -> str:
        return CATEGORY_OF_TYPE.get(self.type, "Autres")

    @property
    def is_liability(self) -> bool:
        return self.type == "Crédit"


from . import budget_prevu, compositions, economies, propositions, recurrents  # noqa: E402


class Engine:
    def __init__(self, tables: dict[str, pd.DataFrame], prices: pd.DataFrame | None = None,
                 today: dt.date | None = None):
        self.today = pd.Timestamp(today or dt.date.today()).normalize()
        self.t = tables
        self.prices = prices if prices is not None else pd.DataFrame(columns=["ticker", "date", "close_eur"])
        self.warnings: list[str] = []
        hyp = tables.get("hypotheses", pd.DataFrame(columns=["cle", "valeur"]))
        self.hyp = {str(k): v for k, v in zip(hyp["cle"], hyp["valeur"]) if k}
        sup = tables.get("supports", pd.DataFrame(columns=["isin"]))
        self.supports = {r["isin"]: r for r in sup.to_dict("records") if r.get("isin")}
        self._build()

    # ------------------------------------------------------------------ helpers
    def hyp_num(self, key: str, default: float | None = None) -> float | None:
        v = self.hyp.get(key)
        try:
            return float(v) if v is not None and str(v).strip() != "" else default
        except (TypeError, ValueError):
            return default

    def hyp_str(self, key: str, default: str | None = None) -> str | None:
        v = self.hyp.get(key)
        return str(v).strip() if v is not None and str(v).strip() else default

    @property
    def has_data(self) -> bool:
        return len(self.accounts) > 0

    def classe_of(self, isin: str) -> str:
        s = self.supports.get(isin) or {}
        return CLASS_LABEL.get((s.get("classe") or "").strip(), "Autres")

    # ------------------------------------------------------------------ build
    def _build(self):
        t = self.t
        comptes = t.get("comptes", pd.DataFrame())
        ops = t.get("operations", pd.DataFrame())
        soldes = t.get("soldes", pd.DataFrame())
        vm = t.get("valeurs_manuelles", pd.DataFrame())
        credits = t.get("credits", pd.DataFrame())

        dates = []
        for df, col in ((ops, "date"), (soldes, "date"), (vm, "date"), (credits, "date_debut")):
            if len(df):
                dates += [d for d in df[col] if d is not None]
        start = pd.Timestamp(min(dates)) if dates else self.today
        # comptes suivis par leur solde : leurs opérations permettent de remonter avant le premier solde connu
        mv = t.get("mouvements", pd.DataFrame())
        self._flows: dict[str, pd.Series] = {}
        if len(mv) and len(soldes):
            m = mv[mv["id_compte"].isin(set(soldes["id_compte"])) & mv["date"].notna() & mv["montant"].notna()]
            for cid, g in m.groupby("id_compte"):
                self._flows[cid] = pd.Series(g["montant"].astype(float).values, index=pd.to_datetime(g["date"].values)).groupby(level=0).sum().sort_index()
        taken = [pd.Timestamp(d) for d in comptes["reprise_au"] if d is not None and not pd.isna(d)] if "reprise_au" in comptes else []
        if self._flows:
            start = min([start] + [f.index[0] for f in self._flows.values()])
        start = min(start, self.today)
        self.days = pd.date_range(start, self.today, freq="D")
        self.start = self.days[0]
        # premier jour où tous les placements sont connus : aucune performance n'est calculée avant
        self.inv_start = max([self.start, *(d for d in taken if d <= self.today)])

        self._build_prices(ops, vm)

        self.accounts: dict[str, Account] = {}
        for r in comptes.to_dict("records"):
            if not r.get("id_compte"):
                continue
            a = Account(id=r["id_compte"], nom=r.get("nom") or r["id_compte"], type=r.get("type") or "",
                        poche=r.get("poche"), etablissement=r.get("etablissement"),
                        info={k: (v.isoformat() if isinstance(v, dt.date) else v) for k, v in r.items()
                              if not str(k).startswith("_")})
            before = lambda k: 0.0 if r.get(k) is None or pd.isna(r.get(k)) else float(r[k])  # noqa: E731
            a.gain_before = before("gains_anterieurs")
            a.realized, a.fees = a.gain_before, before("frais_anterieurs")
            self.accounts[a.id] = a

        zeros = pd.Series(0.0, index=self.days)
        for a in self.accounts.values():
            a_ops = ops[ops["id_compte"] == a.id] if len(ops) else ops
            a_sol = soldes[soldes["id_compte"] == a.id] if len(soldes) else soldes
            a_vm = vm[(vm["id_compte"] == a.id) & (vm["isin"].isna() | (vm["isin"] == ""))] if len(vm) else vm
            a_cr = credits[credits["id_compte"] == a.id] if len(credits) else credits
            a.ext_flows = zeros.copy()
            if a.is_liability:
                self._build_credit(a, a_cr, a_sol)
            elif len(a_ops):
                self._build_ops(a, a_ops, a_vm)
            elif len(a_sol):
                a.kind = "soldes"
                s = pd.Series({pd.Timestamp(d): v for d, v in zip(a_sol["date"], a_sol["solde"])})
                s = s.groupby(level=0).last()
                a.value = self._balance_history(a, s)
            elif len(a_vm):
                a.kind = "manuel"
                s = pd.Series({pd.Timestamp(d): v for d, v in zip(a_vm["date"], a_vm["valeur"])})
                s = s.groupby(level=0).last()
                a.value = s.reindex(self.days.union(s.index)).sort_index().ffill().reindex(self.days).fillna(0.0)
                a.manual_active = a.value > 0
            else:
                a.kind = "vide"
                a.value = zeros.copy()

    def _balance_history(self, a: Account, s: pd.Series) -> pd.Series:
        """Solde quotidien : soldes connus, reliés et prolongés vers le passé par les opérations du compte."""
        f = self._flows.get(a.id)
        s = s.astype(float).sort_index()
        full = self.days.union(s.index)
        base = s.reindex(full).ffill()
        first = s.index[0]
        if f is not None:
            cum = f.reindex(full.union(f.index)).fillna(0.0).cumsum()
            for i, d in enumerate(s.index):      # entre deux soldes : opérations, seulement si elles expliquent l'écart
                nxt = s.index[i + 1] if i + 1 < len(s) else None      # après le dernier solde, on garde celui de la banque
                if nxt is None or abs(s.iloc[i] + cum[nxt] - cum[d] - s.iloc[i + 1]) > 1:
                    continue
                span = full[(full >= d) & (full < nxt)]
                base.loc[span] = s.iloc[i] + (cum.reindex(span) - cum[d])
            back = full[full < first]
            if len(back) and f.index[0] < first:
                base.loc[back] = s.iloc[0] - (cum[first] - cum.reindex(back))
                a.history = "operations"
        if a.history is None and a.info.get("solde_constant"):      # aucun historique : on suppose le solde inchangé
            base = base.fillna(s.iloc[0])
            a.history = "constant"
        opened = a.info.get("date_ouverture")
        if isinstance(opened, str):
            base.loc[base.index < pd.Timestamp(opened)] = 0.0
        return base.reindex(self.days).fillna(0.0)

    def _build_prices(self, ops: pd.DataFrame, vm: pd.DataFrame):
        isins = sorted(set(self.supports) | set(ops["isin"].dropna()) if len(ops) else set(self.supports))
        frames = []
        # 1. cours en cache (priorité la plus haute)
        cache = pd.DataFrame(index=self.days)
        if len(self.prices):
            by_ticker = {tk: g.set_index("date")["close_eur"] for tk, g in self.prices.groupby("ticker")}
            for isin in isins:
                s = self.supports.get(isin) or {}
                tk = (s.get("ticker") or "").strip()
                auto = (s.get("cours_auto") or "oui").strip().lower() != "non"
                if tk and auto and tk in by_ticker:
                    ser = by_ticker[tk]
                    ser = ser[~ser.index.duplicated(keep="last")]
                    cache[isin] = ser.reindex(self.days.union(ser.index)).sort_index().ffill().reindex(self.days)
        frames.append(cache)
        # 2. valeurs liquidatives saisies à la main
        manual = pd.DataFrame(index=self.days)
        if len(vm):
            for isin, g in vm[vm["isin"].notna() & (vm["isin"] != "")].groupby("isin"):
                ser = pd.Series({pd.Timestamp(d): v for d, v in zip(g["date"], g["valeur"])}).groupby(level=0).last()
                manual[isin] = ser.reindex(self.days.union(ser.index)).sort_index().ffill().reindex(self.days)
        frames.append(manual)
        # 3. prix des transactions (dernier recours)
        txn = pd.DataFrame(index=self.days)
        if len(ops):
            tr = ops[ops["type"].isin(["achat", "vente"]) & ops["isin"].notna()]
            for isin, g in tr.groupby("isin"):
                pts = {}
                for r in g.to_dict("records"):
                    p = r.get("prix_unitaire")
                    if (p is None or pd.isna(p)) and r.get("quantite"):
                        p = r["montant"] / r["quantite"]
                    if p is not None and not pd.isna(p):
                        pts[pd.Timestamp(r["date"])] = float(p)
                if pts:
                    ser = pd.Series(pts).sort_index()
                    txn[isin] = ser.reindex(self.days.union(ser.index)).sort_index().ffill().reindex(self.days)
        frames.append(txn)
        P = pd.DataFrame(index=self.days, columns=isins, dtype=float)
        for f in frames:
            for c in f.columns:
                P[c] = P[c].combine_first(f[c]) if c in P else f[c]
        self.P = P.astype(float)
        self.price_source = {}
        for isin in isins:
            if isin in cache and cache[isin].notna().any():
                self.price_source[isin] = "cours en ligne"
            elif isin in manual and manual[isin].notna().any():
                self.price_source[isin] = "valeur saisie"
            else:
                self.price_source[isin] = "dernier prix d'opération"

    def _build_ops(self, a: Account, a_ops: pd.DataFrame, a_vm: pd.DataFrame):
        a.kind = "operations"
        recs = sorted(a_ops.to_dict("records"),
                      key=lambda r: (r["date"], OP_ORDER.get(r["type"], 9), r.get("_ligne", 0)))
        cash = 0.0
        qty: dict[str, float] = {}
        cost: dict[str, float] = {}
        cash_eod, qty_eod, ext, inflow = {}, {}, {}, {}
        for r in recs:
            d = pd.Timestamp(r["date"])
            typ, m = r["type"], float(r["montant"] or 0)
            f = float(r.get("frais") or 0) if r.get("frais") is not None and not pd.isna(r.get("frais")) else 0.0
            q = float(r.get("quantite") or 0) if r.get("quantite") is not None and not pd.isna(r.get("quantite")) else 0.0
            isin = r.get("isin")
            e = 0.0
            inn = 0.0
            if typ == "dépôt":
                cash += m; e += m; inn += m
            elif typ == "retrait":
                cash -= m; e -= m; inn -= m
            elif typ == "abondement":
                cash += m; a.abondement += m; inn += m
            elif typ == "intérêts":
                cash += m - f; inn += m - f
            elif typ == "dividende":
                cash += m - f; a.dividends += m - f; inn += m - f
            elif typ == "frais":
                cash -= m; a.fees += m; inn -= m
            elif typ == "achat":
                cash -= m + f
                qty[isin] = qty.get(isin, 0.0) + q
                cost[isin] = cost.get(isin, 0.0) + m + f
                a.fees += f
            elif typ == "vente":
                held = qty.get(isin, 0.0)
                pru = cost.get(isin, 0.0) / held if held else 0.0
                cash += m - f
                a.realized += (m - f) - pru * q
                cost[isin] = cost.get(isin, 0.0) - pru * q
                qty[isin] = held - q
                a.fees += f
            if cash < -0.005:
                a.implicit_deposits += -cash
                e += -cash
                inn += -cash
                cash = 0.0
            ext[d] = ext.get(d, 0.0) + e
            inflow[d] = inflow.get(d, 0.0) + inn
            cash_eod[d] = cash
            qty_eod[d] = dict(qty)
            a.ops.append({"date": r["date"].isoformat(), "type": typ, "isin": isin,
                          "nom": (self.supports.get(isin) or {}).get("nom") if isin else None,
                          "quantite": _r(q, 6) if q else None,
                          "prix_unitaire": _r(r.get("prix_unitaire")) if r.get("prix_unitaire") is not None and not pd.isna(r.get("prix_unitaire")) else None,
                          "montant": _r(m), "frais": _r(f) if f else None, "libelle": r.get("libelle")})
        a.positions = {i: {"qty": qty[i], "cost": cost.get(i, 0.0)} for i in qty if abs(qty[i]) > 1e-9}

        idx = self.days
        a.cash = pd.Series(cash_eod).reindex(idx.union(pd.Index(list(cash_eod)))).sort_index().ffill().reindex(idx).fillna(0.0)
        isins = sorted({i for snap in qty_eod.values() for i in snap})
        Q = pd.DataFrame({d: snap for d, snap in qty_eod.items()}).T.reindex(columns=isins)
        Q = Q.reindex(idx.union(Q.index)).sort_index().ffill().reindex(idx).fillna(0.0)
        a.qty = Q
        P = self.P.reindex(columns=isins)
        missing = (Q > 0) & P.isna()
        if missing.any().any():
            self.warnings.append(f"{a.nom} : prix manquant pour certaines positions, valorisées à 0.")
        pos_val = (Q * P).where(Q != 0, 0.0).fillna(0.0).sum(axis=1)
        computed = a.cash + pos_val
        a.ext_flows = pd.Series(ext).reindex(idx).fillna(0.0)

        if len(a_vm):
            cum_in = pd.Series(inflow).reindex(idx).fillna(0.0).cumsum()
            mv = pd.Series({pd.Timestamp(d): v for d, v in zip(a_vm["date"], a_vm["valeur"])}).groupby(level=0).last()
            m_val = mv.reindex(idx.union(mv.index)).sort_index().ffill().reindex(idx)
            m_date = pd.Series(mv.index, index=mv.index)
            m_date = m_date.reindex(idx.union(mv.index)).sort_index().ffill().reindex(idx)
            cum_at_m = pd.Series([cum_in.get(d, 0.0) if pd.notna(d) else np.nan for d in m_date], index=idx)
            override = m_val + (cum_in - cum_at_m)
            a.manual_active = m_val.notna()
            a.value = computed.where(m_val.isna(), override)
        else:
            a.manual_active = pd.Series(False, index=idx)
            a.value = computed
        self._before_takeover(a)

    def _before_takeover(self, a: Account) -> None:
        """Compte repris en route : avant cette date, sa valeur est inconnue. On garde celle de la reprise, sans gain ni versement,
        pour que le patrimoine ne fasse pas un faux saut ; l'écran le signale."""
        taken = a.info.get("reprise_au")
        if not isinstance(taken, str) or not self.start < pd.Timestamp(taken) <= self.today:
            return
        d = pd.Timestamp(taken)
        old, opened = a.value.index < d, a.info.get("date_ouverture")
        a.value = a.value.where(~old, float(a.value[d]))
        a.cash = a.cash.where(~old, float(a.cash[d]))
        moved = float(a.ext_flows[a.ext_flows.index <= d].sum())
        day = self.start
        if isinstance(opened, str) and self.start < pd.Timestamp(opened) < d:
            day = pd.Timestamp(opened)
            a.value.loc[a.value.index < day] = 0.0
            a.cash.loc[a.cash.index < day] = 0.0
        a.ext_flows.loc[a.ext_flows.index <= d] = 0.0
        a.ext_flows.loc[day] = moved            # l'argent était déjà là : ce n'est pas un versement du jour de la reprise
        a.history = "reprise"

    def inv_from(self, s: pd.Timestamp, a: Account | None = None) -> pd.Timestamp:
        """Début de période pour une performance : jamais avant que les placements soient connus."""
        taken = a.info.get("reprise_au") if a is not None else None
        return max(s, min(pd.Timestamp(taken), self.today) if isinstance(taken, str) else self.start if a is not None else self.inv_start)

    def _build_credit(self, a: Account, a_cr: pd.DataFrame, a_sol: pd.DataFrame):
        a.kind = "credit"
        if len(a_cr):
            total = pd.Series(0.0, index=self.days)
            for r in a_cr.to_dict("records"):
                vals = [credit_crd(r["montant"], r["taux"], int(r["duree_mois"]), r["date_debut"], d)
                        for d in self.days]
                total += pd.Series(vals, index=self.days)
            a.value = -total
        elif len(a_sol):
            s = pd.Series({pd.Timestamp(d): abs(v) for d, v in zip(a_sol["date"], a_sol["solde"])}).groupby(level=0).last()
            a.value = -s.reindex(self.days.union(s.index)).sort_index().ffill().reindex(self.days).fillna(0.0)
        else:
            a.value = pd.Series(0.0, index=self.days)

    # ------------------------------------------------------------------ périodes
    def period_start(self, period: str) -> pd.Timestamp:
        p = (period or "TOUT").upper()
        t = self.today
        if p == "7J":
            s = t - pd.Timedelta(days=7)
        elif p == "1M":
            s = t - pd.DateOffset(months=1)
        elif p == "YTD":
            s = pd.Timestamp(t.year, 1, 1) - pd.Timedelta(days=1)
        elif p == "1A":
            s = t - pd.DateOffset(years=1)
        else:
            s = self.start
        return max(pd.Timestamp(s), self.start)

    def accounts_for_view(self, view: str) -> list[Account]:
        v = (view or "net").lower()
        accs = list(self.accounts.values())
        if v == "brut":
            return [a for a in accs if not a.is_liability]
        if v == "financier":
            return [a for a in accs if a.type in FINANCIAL_TYPES]
        return accs

    def total_series(self, accs: list[Account]) -> pd.Series:
        s = pd.Series(0.0, index=self.days)
        for a in accs:
            s = s + a.value
        return s

    @staticmethod
    def downsample(s: pd.Series, start: pd.Timestamp, max_points: int = 400) -> list[dict]:
        s = s[s.index >= start]
        if len(s) > max_points:
            step = math.ceil(len(s) / max_points)
            keep = list(range(0, len(s), step))
            if keep[-1] != len(s) - 1:
                keep.append(len(s) - 1)
            s = s.iloc[keep]
        return [{"d": d.date().isoformat(), "v": _r(v)} for d, v in s.items()]

    def period_gain(self, a: Account, s: pd.Timestamp, e: pd.Timestamp | None = None) -> tuple[float, float]:
        """(gain hors versements, base) d'un compte suivi par opérations. Seule définition du gain, pour tous les écrans.

        Depuis l'origine, le premier jour compte aussi (achats au prix payé), sauf pour un compte repris en route :
        ses gains d'avant la reprise n'appartiennent pas à la période."""
        e = e or self.today
        taken = a.info.get("reprise_au")
        v_s = float(a.value.get(s, 0.0))
        f = a.ext_flows[(a.ext_flows.index > s) & (a.ext_flows.index <= e)]
        if s <= self.start and (taken is None or pd.isna(taken)):
            v_s, f = 0.0, a.ext_flows[a.ext_flows.index <= e]
        flows = float(f.sum())
        return float(a.value.get(e, 0.0)) - v_s - flows, v_s + max(flows, 0.0)

    def total_gain(self, accs: list[Account]) -> tuple[float, float]:
        """(gain depuis l'ouverture, argent versé) : valeur du jour moins tout ce qui a été versé, y compris avant une reprise."""
        verse = sum(float(a.ext_flows.sum()) - a.gain_before for a in accs)
        return sum(float(a.value.iloc[-1]) for a in accs) - verse, verse

    def variation(self, accs: list[Account], s: pd.Timestamp, e: pd.Timestamp | None = None) -> dict:
        e = e or self.today
        tot = self.total_series(accs)
        v_s, v_e = float(tot.get(s, 0.0)), float(tot.get(e, 0.0))
        assets = [a for a in accs if not a.is_liability]
        flows_known = bool(assets) and all(a.kind in ("operations", "vide") for a in assets)
        net_flows = sum(float(a.ext_flows[(a.ext_flows.index > s) & (a.ext_flows.index <= e)].sum())
                        for a in accs if a.ext_flows is not None)
        out = {"debut": _r(v_s), "fin": _r(v_e), "variation": _r(v_e - v_s),
               "variation_pct": _r((v_e - v_s) / abs(v_s) * 100) if abs(v_s) > 0.005 else None,
               "versements": _r(net_flows) if flows_known else None}
        if flows_known:
            parts = [self.period_gain(a, s, e) for a in assets if a.kind == "operations"]
            gain, base = sum(g for g, _ in parts), sum(b for _, b in parts)
            out["plus_value"] = _r(gain)
            out["plus_value_pct"] = _r(gain / base * 100) if base > 0.005 else None
        else:
            out["plus_value"] = None
            out["plus_value_pct"] = None
        return out

    def twr(self, accs: list[Account], s: pd.Timestamp, e: pd.Timestamp | None = None) -> tuple[float | None, pd.Series]:
        """Performance pondérée dans le temps, et son indice base 100."""
        e = e or self.today
        V = self.total_series(accs)
        F = pd.Series(0.0, index=self.days)
        for a in accs:
            F = F + a.ext_flows
        V, F = V[(V.index >= s) & (V.index <= e)], F[(F.index >= s) & (F.index <= e)]
        idx_vals, level, prev, started = [], 1.0, None, False
        for d in V.index:
            v = V[d]
            if prev is None:
                prev = v
                idx_vals.append(100.0)
                started = v > 0.005
                continue
            if prev > 0.005:
                r = (v - F[d]) / prev - 1
                level *= 1 + r
                started = True
            idx_vals.append(level * 100)
            prev = v
        index = pd.Series(idx_vals, index=V.index)
        if not started or len(index) < 2:
            return None, index
        return level - 1, index

    def irr(self, accs: list[Account], s: pd.Timestamp, e: pd.Timestamp | None = None) -> float | None:
        e = e or self.today
        V = self.total_series(accs)
        flows = []
        if V.get(s, 0) > 0.005:
            flows.append((s, -float(V[s])))
        for a in accs:
            f = a.ext_flows[(a.ext_flows.index > s) & (a.ext_flows.index <= e)]
            flows += [(d, -float(x)) for d, x in f.items() if abs(x) > 1e-9]
        flows.append((e, float(V.get(e, 0.0))))
        return xirr(flows)

    def benchmark(self, s: pd.Timestamp, e: pd.Timestamp | None = None) -> tuple[str | None, float | None, pd.Series | None]:
        e = e or self.today
        tk = self.hyp_str("indice_reference", "CW8.PA")
        if not tk or not len(self.prices):
            return tk, None, None
        g = self.prices[self.prices["ticker"] == tk]
        if not len(g):
            return tk, None, None
        ser = g.set_index("date")["close_eur"]
        ser = ser[~ser.index.duplicated(keep="last")]
        ser = ser.reindex(self.days.union(ser.index)).sort_index().ffill().reindex(self.days)
        ser = ser[(ser.index >= s) & (ser.index <= e)].dropna()
        if len(ser) < 2:
            return tk, None, None
        return tk, float(ser.iloc[-1] / ser.iloc[0] - 1), ser / ser.iloc[0] * 100

    # ------------------------------------------------------------------ répartition
    def breakdown(self, a: Account, d: pd.Timestamp) -> dict[str, float]:
        """Valeur d'un compte à la date d, ventilée par classe d'actifs."""
        if a.is_liability:
            return {}
        v = float(a.value.get(d, 0.0))
        if a.kind != "operations" or (a.manual_active is not None and bool(a.manual_active.get(d, False))):
            return {default_class(a.type): v} if abs(v) > 0.005 else {}
        out: dict[str, float] = {}
        cash = float(a.cash.get(d, 0.0))
        if abs(cash) > 0.005:
            k = "Liquidités" if a.type in CASH_IS_LIQUID else default_class(a.type)
            out[k] = out.get(k, 0.0) + cash
        if a.qty is not None and len(a.qty.columns):
            q = a.qty.loc[d]
            p = self.P.reindex(columns=a.qty.columns).loc[d]
            for isin in a.qty.columns:
                val = float(q[isin] * p[isin]) if q[isin] and not pd.isna(p[isin]) else 0.0
                if abs(val) > 0.005:
                    k = self.classe_of(isin)
                    out[k] = out.get(k, 0.0) + val
        return out

    def allocation(self, d: pd.Timestamp | None = None) -> dict:
        d = d or self.today
        by_class: dict[str, float] = {}
        by_poche: dict[str, float] = {}
        by_cat: dict[str, float] = {}
        for a in self.accounts.values():
            if a.is_liability:
                continue
            for k, v in self.breakdown(a, d).items():
                by_class[k] = by_class.get(k, 0.0) + v
            v = float(a.value.get(d, 0.0))
            pk = a.poche or "Sans poche"
            by_poche[pk] = by_poche.get(pk, 0.0) + v
            by_cat[a.category] = by_cat.get(a.category, 0.0) + v

        def fmt(dct):
            tot = sum(v for v in dct.values() if v > 0)
            rows = [{"nom": k, "valeur": _r(v), "part": _r(v / tot * 100, 1) if tot else None}
                    for k, v in dct.items() if abs(v) > 0.005]
            return sorted(rows, key=lambda r: -(r["valeur"] or 0))
        return {"classes": fmt(by_class), "poches": fmt(by_poche), "categories": fmt(by_cat)}

    # ------------------------------------------------------------------ vues API
    def summary(self, view: str, period: str) -> dict:
        s = self.period_start(period)
        accs = self.accounts_for_view(view)
        tot = self.total_series(accs)
        var = self.variation(accs, s)
        inv = [a for a in self.accounts.values() if a.kind == "operations"]
        ps = self.inv_from(s)
        perf, perf_index = self.twr(inv, ps) if inv else (None, None)
        tk, bench, bench_index = self.benchmark(ps)
        cats = {}
        for a in self.accounts.values():
            if view != "net" and a not in accs:
                continue
            cats.setdefault(a.category, []).append(a)
        categories = []
        for cat in sorted(cats, key=lambda c: CATEGORY_ORDER.index(c) if c in CATEGORY_ORDER else 99):
            al = cats[cat]
            v = self.variation(al, s)
            categories.append({"categorie": cat, "comptes": len(al), "valeur": v["fin"],
                               "variation": v["variation"], "variation_pct": v["variation_pct"],
                               "passif": all(a.is_liability for a in al),
                               "serie": self.downsample(self.total_series(al), s, 40)})
        brut = self.total_series(self.accounts_for_view("brut"))
        net = self.total_series(self.accounts_for_view("net"))
        fin = self.total_series(self.accounts_for_view("financier"))
        # d'où vient la variation : placements, crédits, et le reste est de l'argent mis de côté (ou dépensé)
        gain = sum(self.period_gain(a, s)[0] for a in accs if a.kind == "operations")
        credit = sum(float(a.value.iloc[-1]) - float(a.value.get(s, 0.0)) for a in accs if a.is_liability)
        origin = {"epargne": _r((var["variation"] or 0) - gain - credit),
                  "bourse": _r(gain) if any(a.kind == "operations" for a in accs) else None,
                  "bourse_total": _r(self.total_gain([a for a in accs if a.kind == "operations"])[0]) if any(a.kind == "operations" for a in accs) else None,
                  "credit": _r(credit) if any(a.is_liability for a in accs) else None}
        return {
            "origine": origin, "historique_estime": [a.nom for a in accs if a.history == "constant"],
            "vue": view, "periode": period, "debut": s.date().isoformat(), "fin": self.today.date().isoformat(),
            "total": _r(float(tot.iloc[-1])) if len(tot) else 0,
            "totaux": {"brut": _r(float(brut.iloc[-1])), "net": _r(float(net.iloc[-1])),
                       "financier": _r(float(fin.iloc[-1]))},
            "variation": var,
            "serie": self.downsample(tot, s),
            "repartition": self.allocation(),
            "categories": categories,
            "reprises": [{"nom": a.nom, "date": a.info["reprise_au"]} for a in accs if a.history == "reprise" and s < pd.Timestamp(a.info["reprise_au"])],
            "performance": {"debut": ps.date().isoformat(), "twr": _r(perf * 100) if perf is not None else None,
                            "indice": tk, "indice_perf": _r(bench * 100) if bench is not None else None,
                            "serie": self._compare(perf_index, bench_index)},
            "objectifs": [{k: g[k] for k in ("poche", "nom", "actuel", "cible", "progression", "statut")}
                          for g in self.goals()["objectifs"]],
            "alertes": self.warnings,
        }

    @staticmethod
    def _compare(perf_index, bench_index, max_points=200) -> list[dict]:
        if perf_index is None or not len(perf_index):
            return []
        df = pd.DataFrame({"moi": perf_index})
        if bench_index is not None:
            df["indice"] = bench_index.reindex(df.index).ffill()
        if len(df) > max_points:
            step = math.ceil(len(df) / max_points)
            df = pd.concat([df.iloc[::step], df.iloc[[-1]]]).drop_duplicates()
        return [{"d": d.date().isoformat(), "moi": _r(r["moi"]),
                 "indice": _r(r.get("indice")) if "indice" in df else None} for d, r in df.iterrows()]

    def account_row(self, a: Account, s: pd.Timestamp) -> dict:
        v = self.variation([a], s)
        return {"id": a.id, "nom": a.nom, "type": a.type, "categorie": a.category, "poche": a.poche,
                "etablissement": a.etablissement, "source": a.kind, "passif": a.is_liability,
                "valeur": v["fin"], "variation": v["variation"], "variation_pct": v["variation_pct"],
                "plus_value": v["plus_value"], "plus_value_pct": v["plus_value_pct"], "historique": a.history,
                "serie": self.downsample(a.value, s, 40)}

    def accounts_list(self, period: str) -> dict:
        s = self.period_start(period)
        groups: dict[str, list] = {}
        for a in self.accounts.values():
            groups.setdefault(a.category, []).append(self.account_row(a, s))
        out = []
        for cat in sorted(groups, key=lambda c: CATEGORY_ORDER.index(c) if c in CATEGORY_ORDER else 99):
            rows = sorted(groups[cat], key=lambda r: -abs(r["valeur"] or 0))
            out.append({"categorie": cat, "total": _r(sum(r["valeur"] or 0 for r in rows)), "comptes": rows})
        return {"periode": period, "debut": s.date().isoformat(), "groupes": out}

    def _position_row(self, isin: str, qty: float, cost: float, s: pd.Timestamp, holders: list[dict]) -> dict:
        sup = self.supports.get(isin) or {}
        p_e = self.P[isin].get(self.today) if isin in self.P else None
        p_s = self.P[isin].get(s) if isin in self.P else None
        p_e = None if p_e is None or pd.isna(p_e) else float(p_e)
        p_s = None if p_s is None or pd.isna(p_s) else float(p_s)
        value = qty * p_e if p_e is not None else None
        pv = value - cost if value is not None else None
        var_eur = qty * (p_e - p_s) if p_e is not None and p_s is not None else None
        return {"isin": isin, "nom": sup.get("nom") or isin, "ticker": sup.get("ticker"),
                "classe": self.classe_of(isin), "quantite": _r(qty, 6),
                "pru": _r(cost / qty) if qty else None, "prix_de_revient": _r(cost),
                "prix_actuel": _r(p_e, 4), "valeur": _r(value), "plus_value": _r(pv),
                "plus_value_pct": _r(pv / cost * 100) if pv is not None and cost else None,
                "variation_periode": _r(var_eur),
                "variation_periode_pct": _r((p_e / p_s - 1) * 100) if p_e and p_s else None,
                "source_prix": self.price_source.get(isin), "ter": sup.get("ter"),
                "comptes": holders}

    def positions(self, period: str) -> dict:
        s = self.inv_from(self.period_start(period))
        agg: dict[str, dict] = {}
        for a in self.accounts.values():
            for isin, p in a.positions.items():
                g = agg.setdefault(isin, {"qty": 0.0, "cost": 0.0, "holders": []})
                g["qty"] += p["qty"]
                g["cost"] += p["cost"]
                g["holders"].append({"id": a.id, "nom": a.nom, "quantite": _r(p["qty"], 6)})
        rows = [self._position_row(i, g["qty"], g["cost"], s, g["holders"]) for i, g in agg.items()]
        groups: dict[str, list] = {}
        for r in rows:
            groups.setdefault(r["classe"], []).append(r)
        out = []
        for k, rs in sorted(groups.items(), key=lambda kv: -sum(r["valeur"] or 0 for r in kv[1])):
            rs.sort(key=lambda r: -(r["valeur"] or 0))
            tot = sum(r["valeur"] or 0 for r in rs)
            var = sum(r["variation_periode"] or 0 for r in rs)
            out.append({"classe": k, "total": _r(tot), "variation_periode": _r(var),
                        "variation_periode_pct": _r(var / (tot - var) * 100) if abs(tot - var) > 0.005 else None,
                        "positions": rs})
        return {"periode": period, "debut": s.date().isoformat(), "groupes": out}

    def account_detail(self, account_id: str, period: str) -> dict | None:
        a = self.accounts.get(account_id)
        if not a:
            return None
        s = self.inv_from(self.period_start(period), a)
        row = self.account_row(a, s)
        row["serie"] = self.downsample(a.value, s)
        row["info"] = a.info
        positions = [self._position_row(i, p["qty"], p["cost"], s, [{"id": a.id, "nom": a.nom, "quantite": _r(p["qty"], 6)}])
                     for i, p in a.positions.items()]
        positions.sort(key=lambda r: -(r["valeur"] or 0))
        twr, _ = self.twr([a], s) if a.kind == "operations" else (None, None)
        irr = self.irr([a], s) if a.kind == "operations" else None
        tk, bench, _ = self.benchmark(s)
        row.update({
            "positions": positions,
            "liquidites": _r(float(a.cash.iloc[-1])) if a.cash is not None else None,
            "operations": list(reversed(a.ops)),
            "analyse": {"twr": _r(twr * 100) if twr is not None else None,
                        "tri": _r(irr * 100) if irr is not None else None,
                        "indice": tk, "indice_perf": _r(bench * 100) if bench is not None else None,
                        "plus_values_realisees": _r(a.realized), "dividendes": _r(a.dividends),
                        "frais": _r(a.fees), "abondement": _r(a.abondement),
                        "versements_deduits": _r(a.implicit_deposits),
                        "versements_nets": _r(float(a.ext_flows.sum()) - a.gain_before) if a.ext_flows is not None else None,
                        "repartition": [{"nom": k, "valeur": _r(v)} for k, v in sorted(
                            self.breakdown(a, self.today).items(), key=lambda kv: -kv[1])]},
        })
        if a.is_liability:
            row["echeanciers"] = [
                {"montant": r["montant"], "taux": r["taux"], "duree_mois": r["duree_mois"],
                 "date_debut": r["date_debut"].isoformat() if r["date_debut"] else None,
                 "lignes": credit_schedule(r["montant"], r["taux"], int(r["duree_mois"]), r["date_debut"])}
                for r in self.t["credits"][self.t["credits"]["id_compte"] == a.id].to_dict("records")]
        return row

    # ------------------------------------------------------------------ fiche d'un titre
    def security(self, isin: str, period: str) -> dict | None:
        """Cours d'un titre sur la période, opérations sur ce titre (tous comptes) et PRU dans le temps."""
        held = [(a, a.positions.get(isin)) for a in self.accounts.values()]
        ops = [(a, o) for a in self.accounts.values() for o in a.ops if o.get("isin") == isin]
        if isin not in self.supports and not ops:
            return None
        s = self.period_start(period)
        qty = sum(p["qty"] for _, p in held if p)
        cost = sum(p["cost"] for _, p in held if p)
        holders = [{"id": a.id, "nom": a.nom, "quantite": _r(p["qty"], 6)} for a, p in held if p]
        row = self._position_row(isin, qty, cost, s, holders)
        px = self.P[isin].dropna() if isin in self.P else pd.Series(dtype=float)
        # PRU après chaque opération, tous comptes confondus (coût moyen pondéré, frais d'achat inclus)
        q_run, c_run, pru_pts, events = 0.0, 0.0, [], []
        for a, o in sorted(ops, key=lambda x: (x[1]["date"], OP_ORDER.get(x[1]["type"], 9))):
            q = o.get("quantite") or 0.0
            if o["type"] == "achat":
                q_run += q
                c_run += (o["montant"] or 0.0) + (o["frais"] or 0.0)
            elif o["type"] == "vente" and q_run:
                c_run -= c_run / q_run * q
                q_run -= q
            pru_pts.append((pd.Timestamp(o["date"]), c_run / q_run if q_run > 1e-9 else None))
            events.append({"date": o["date"], "type": o["type"], "compte": a.nom, "quantite": o.get("quantite"),
                           "prix_unitaire": o.get("prix_unitaire"), "montant": o["montant"], "frais": o.get("frais")})
        pru = pd.Series({d: v for d, v in pru_pts}, dtype=float).groupby(level=0).last() if pru_pts else pd.Series(dtype=float)
        serie = []
        if len(px):
            window = px[px.index >= s]
            if len(window) > 400:
                window = window.iloc[np.linspace(0, len(window) - 1, 400).astype(int)]
            pru_d = pru.reindex(px.index.union(pru.index)).sort_index().ffill().reindex(window.index) if len(pru) else None
            for d, v in window.items():
                pv = pru_d.get(d) if pru_d is not None else None
                serie.append({"d": d.date().isoformat(), "cours": _r(float(v), 4),
                              "pru": _r(float(pv), 4) if pv is not None and not pd.isna(pv) else None})
        first = float(px[px.index >= s].iloc[0]) if len(px[px.index >= s]) else None
        last = float(px.iloc[-1]) if len(px) else None
        sup = self.supports.get(isin) or {}
        c = compositions.of(isin)
        contenu = {**{k: c[k] for k in ("indice", "date", "source", "entreprises", "capitalisant")},
                   **{k: [{"nom": n, "part": v} for n, v in c[k].items()] for k in ("pays", "secteurs", "top")}} if c else None
        return {**row, "contenu": contenu, "zone": sup.get("zone"), "secteur": sup.get("secteur"), "devise": sup.get("devise"),
                "periode": period, "debut": s.date().isoformat(),
                "perf_periode": _r((last / first - 1) * 100) if first and last else None,
                "plus_haut": _r(float(px[px.index >= s].max()), 4) if len(px[px.index >= s]) else None,
                "plus_bas": _r(float(px[px.index >= s].min()), 4) if len(px[px.index >= s]) else None,
                "serie": serie, "operations": list(reversed(events)),
                "dividendes": _r(sum((e["montant"] or 0) - (e["frais"] or 0) for e in events if e["type"] == "dividende"))}

    # ------------------------------------------------------------------ objectifs
    def goals(self) -> dict:
        obj = self.t.get("objectifs", pd.DataFrame())
        depenses = self.hyp_num("depenses_mensuelles")
        out = []
        for r in obj.to_dict("records") + [self._project_row(x) for x in self.projets]:
            poche = r.get("poche")
            if not poche:
                continue
            app = r.get("app")
            accs = [a for a in self.accounts.values() if not a.is_liability and (a.id in app["comptes"] if app else (a.poche or "") == poche)]
            serie = self.total_series(accs) if accs else pd.Series(0.0, index=self.days)
            if app and not accs:
                serie = pd.Series(sum(self._pocket_money(app)), index=self.days)
            if app and app.get("ailleurs"):
                serie = serie + float(app["ailleurs"])
            current = float(serie.iloc[-1]) if len(serie) else 0.0
            target = r.get("montant_cible")
            target = float(target) if target is not None and not pd.isna(target) else None
            date_cible = r.get("date_cible")
            monthly = r.get("versement_mensuel")
            monthly = float(monthly) if monthly is not None and not pd.isna(monthly) else 0.0
            rate = r.get("rendement_vise")
            rate = float(rate) if rate is not None and not pd.isna(rate) else 0.0
            rm = (1 + rate) ** (1 / 12) - 1
            months_left = None
            if date_cible:
                dc = pd.Timestamp(date_cible)
                months_left = max(0, (dc.year - self.today.year) * 12 + dc.month - self.today.month)

            def fv(n, p=monthly, c=current):
                if rm == 0:
                    return c + p * n
                g = (1 + rm) ** n
                return c * g + p * (g - 1) / rm

            est = None
            if target is not None and current < target and (monthly > 0 or rm > 0):
                for n in range(0, 12 * 80 + 1):
                    if fv(n) >= target:
                        est = (self.today + pd.DateOffset(months=n)).date()
                        break
            needed = None
            if target is not None and months_left:
                g = (1 + rm) ** months_left
                rest = target - current * g
                needed = max(0.0, rest * rm / (g - 1)) if rm else max(0.0, rest / months_left)
            needed_rate = None
            if target is not None and months_left and current < target:
                lo, hi = -0.5, 1.0

                def gap(rr):
                    m = (1 + rr) ** (1 / 12) - 1
                    g2 = (1 + m) ** months_left
                    return (current * g2 + (monthly * (g2 - 1) / m if m else monthly * months_left)) - target
                if gap(lo) < 0 < gap(hi):
                    for _ in range(80):
                        mid = (lo + hi) / 2
                        if gap(mid) > 0:
                            hi = mid
                        else:
                            lo = mid
                    needed_rate = (lo + hi) / 2
            if target is None:
                statut = "Sans cible"
            elif current >= target - 0.005:
                statut = "Atteint"
            elif not date_cible:
                statut = "En cours"
            elif est is not None and pd.Timestamp(est) <= pd.Timestamp(date_cible):
                statut = "Dans les temps"
            else:
                statut = "En retard"
            proj = []
            horizon = months_left if months_left else (
                max(1, (pd.Timestamp(est).year - self.today.year) * 12 + pd.Timestamp(est).month - self.today.month) if est else 24)
            for n in range(0, min(horizon, 12 * 50) + 1, max(1, horizon // 60 or 1)):
                proj.append({"d": (self.today + pd.DateOffset(months=n)).date().isoformat(), "v": _r(fv(n))})
            g = {
                "poche": poche, "nom": r.get("nom") or poche, "actuel": _r(current), "cible": _r(target),
                "progression": _r(min(current / target * 100, 999), 1) if target else None,
                "date_cible": date_cible.isoformat() if date_cible else None, "mois_restants": months_left,
                "versement_prevu": _r(monthly), "versement_necessaire": _r(needed),
                "rendement_vise": _r(rate * 100), "rendement_necessaire": _r(needed_rate * 100) if needed_rate is not None else None,
                "date_estimee": est.isoformat() if est else None, "statut": statut,
                "cible_atteignable": _r(fv(months_left)) if months_left else None,
                "profil_risque": r.get("profil_risque"), "supports_adaptes": r.get("supports_adaptes"),
                "regle_de_gestion": r.get("regle_de_gestion"),
                "comptes": [{"id": a.id, "nom": a.nom, "valeur": _r(float(a.value.iloc[-1]))} for a in accs],
                "historique": self.downsample(serie, self.start, 120) if accs else [], "projection": proj,
                "app": app,
            }
            if depenses and poche.lower().startswith("s") and "curit" in poche.lower():
                g["mois_couverts"] = _r(current / depenses, 1)
                g["mois_vises"] = self.hyp_num("mois_securite")
            out.append(g)
        reserve = sum(float(x.get("reserve") or 0) for x in self.projets if not x.get("comptes"))
        free = sum(float(a.value.iloc[-1]) for a in self.accounts.values() if a.category in ("Comptes bancaires", "Livrets"))
        return {"objectifs": out, "depenses_mensuelles": depenses, "reserve": _r(reserve), "disponible": _r(free),
                "versements": _r(sum(g["versement_prevu"] or 0 for g in out if g["statut"] != "Atteint")),
                "epargne_habituelle": _r(self.saving_habits()["epargne"]),
                "comptes": [{"id": a.id, "nom": a.nom, "valeur": _r(float(a.value.iloc[-1]))} for a in self.accounts.values() if not a.is_liability]}

    def last_price(self, isin: str) -> float | None:
        v = self.P[isin].iloc[-1] if isin in self.P else None
        return float(v) if v is not None and not pd.isna(v) else None

    def _placed(self) -> list[Account]:
        return [a for a in self.accounts.values() if a.kind == "operations"]

    def _pocket_money(self, x: dict) -> tuple[float, float]:
        """(argent sûr, argent en Bourse) d'une poche : comptes entiers, ou montant réservé et part des placements."""
        accs = [self.accounts[i] for i in x.get("comptes") or [] if i in self.accounts]
        if accs:
            placed = sum(float(a.value.iloc[-1]) for a in accs if a.kind == "operations")
            return sum(float(a.value.iloc[-1]) for a in accs) - placed, placed
        total = sum(float(a.value.iloc[-1]) for a in self._placed())
        return float(x.get("reserve") or 0.0), total * float(x.get("placements") or 0.0) / 100

    @staticmethod
    def _months_to(today: pd.Timestamp, date: str | None) -> int | None:
        if not date:
            return None
        d = pd.Timestamp(date)
        return max(0, (d.year - today.year) * 12 + d.month - today.month)

    def prochaine(self, x: dict) -> str | None:
        """Date d'une poche ; si la dépense revient, une date passée avance jusqu'à la prochaine."""
        if not x.get("date") or not x.get("tous_les"):
            return x.get("date")
        d, k = pd.Timestamp(x["date"]), 0
        while d + pd.DateOffset(months=k) <= self.today:
            k += int(x["tous_les"])
        return (d + pd.DateOffset(months=k)).date().isoformat()

    @staticmethod
    def _part_at(part: float, months_left, secure_years: float):
        """Part en Bourse à n mois de la date : elle baisse régulièrement jusqu'à 0 pendant les dernières années choisies."""
        return part * np.minimum(1.0, np.asarray(months_left, dtype=float) / (12 * secure_years)) if secure_years else part

    def _project_row(self, x: dict) -> dict:
        """Projet créé dans l'app, au format d'un objectif du classeur."""
        accs = [self.accounts[i] for i in x.get("comptes") or [] if i in self.accounts]
        return {"poche": f"projet-{x['id']}", "nom": x["nom"], "montant_cible": x.get("cible") or None,
                "date_cible": dt.date.fromisoformat(x["date"]) if x.get("date") else None, "versement_mensuel": 0.0 if x.get("pause") else x.get("versement") or 0.0,
                "rendement_vise": self._pocket_rate(x), "app": {**x, "comptes": [a.id for a in accs]}}

    def _pocket_rate(self, x: dict) -> float:
        """Rendement par an supposé : selon la part en Bourse choisie, sinon le taux saisi, sinon la Bourse si tout est placé."""
        accs = [self.accounts[i] for i in x.get("comptes") or [] if i in self.accounts]
        stocks = self.hyp_num("rendement_actions", 0.05)
        if x.get("bourse") is not None:
            n, part = self._months_to(self.today, x.get("date")), float(x["bourse"]) / 100
            if n:       # part moyenne d'ici la date
                part = float(np.mean(np.broadcast_to(self._part_at(part, np.arange(n, 0, -1), float(x.get("securiser") or 0)), n)))
            return part * stocks + (1 - part) * float(self.strategie.get("taux_sur") or 0) / 100
        if x.get("taux") is not None:
            return float(x["taux"]) / 100
        return stocks if accs and all(a.kind == "operations" for a in accs) else 0.0

    def pocket_plan(self) -> dict:
        """Point de départ des jauges : revenus et dépenses du plan (sinon tes moyennes), et tes poches dans l'ordre choisi."""
        c, hab = self.plan, self.saving_habits()
        dep = c.get("depenses") if c.get("depenses") is not None else max(0.0, hab["depenses"] or 0.0)
        sal = c.get("salaire") if c.get("salaire") is not None else dep + max(0.0, hab["epargne"] or 0.0)
        rows = []
        for x in self.projets:
            now = sum(self._pocket_money(x)) + float(x.get("ailleurs") or 0)
            n = self._months_to(self.today, x.get("date")) or 60
            v = float(x.get("versement") or 0)
            rows.append({"id": x["id"], "nom": x["nom"], "debut": _r(now), "cible": float(x.get("cible") or max(1000.0, round(now + v * n))), "mois": min(n, 600),
                         "versement": v, "taux": _r(self._pocket_rate(x) * 100), "taux_auto": x.get("bourse") is not None,
                         "couleur": x.get("couleur"), "ferme": bool(x.get("ferme")), "pause": bool(x.get("pause")), "tous_les": x.get("tous_les"), "regle": bool(x.get("cible") and x.get("date"))})
        ids = {r["id"] for r in rows}
        return {"salaire": _r(sal), "depenses": _r(dep), "mesure": c.get("salaire") is None, "prime": float(c.get("prime") or 0), "prime_mois": int(c.get("prime_mois") or 6),
                "prime_poche": c.get("prime_poche") if c.get("prime_poche") in ids else None, "reste_poche": c.get("reste_poche") if c.get("reste_poche") in ids else None,
                "annee": self.today.year, "mois_actuel": self.today.month, "poches": rows}

    # ------------------------------------------------------------------ stratégie
    def pocket_odds(self, start: float, monthly: float, months: int, part: float, secure_years: float = 0.0,
                    target: float | None = None, scenarios: int = 2000, seed: int = 7) -> dict:
        """Résultats possibles d'une poche à sa date, pour une part en Bourse donnée (rééquilibrée chaque mois).

        En euros courants, comme le montant visé. La part sûre rapporte le taux choisi par l'utilisateur."""
        r, vol = self.hyp_num("rendement_actions", 0.05), self.hyp_num("volatilite_actions", 0.15)
        safe = (1 + float(self.strategie.get("taux_sur") or 0) / 100) ** (1 / 12) - 1
        mu, s = math.log(1 + r) / 12, vol / math.sqrt(12)
        rng = np.random.default_rng(seed)
        A, B = np.ones(scenarios), np.zeros(scenarios)      # ce que devient 1 € déjà là, et 1 € versé chaque mois
        for left in range(months, 0, -1):
            p = float(self._part_at(part, left, secure_years))
            stock = np.exp(mu - 0.5 * s * s + s * rng.standard_normal(scenarios)) - 1
            g = 1 + p * stock + (1 - p) * safe
            A, B = A * g, B * g + 1
        W = start * A + monthly * B
        paid = start + monthly * months
        p10, p50, p90 = np.percentile(W, [10, 50, 90])
        return {"bourse": _r(part * 100, 0), "p10": _r(p10), "p50": _r(p50), "p90": _r(p90), "verse": _r(paid),
                "chance": _r(float(np.mean(W >= target - 0.01)) * 100, 0) if target else None,
                # versement mensuel qui atteint le montant dans 8 simulations sur 10
                "besoin": _r(max(0.0, float(np.percentile((target - start * A) / B, 80)))) if target and months else None,
                "perte": _r(float(np.mean(W < paid - 0.01)) * 100, 0)}

    @staticmethod
    def _fill(cur: dict, targets: dict, amount: float) -> dict:
        """Répartit un versement pour se rapprocher des parts visées, sans rien vendre."""
        after = sum(cur.get(k, 0.0) for k in targets) + amount
        gaps = {k: max(0.0, t * after - cur.get(k, 0.0)) for k, t in targets.items()}
        g = sum(gaps.values())
        if g >= amount and g > 0:
            return {k: amount * v / g for k, v in gaps.items()}
        return {k: v + (amount - g) * targets[k] for k, v in gaps.items()}

    def strategy(self) -> dict:
        """Applique les règles choisies par l'utilisateur : poches, part en Bourse, lignes visées, contrôles."""
        c, hab = self.strategie, self.saving_habits()
        inv = self._placed()
        placed = sum(float(a.value.iloc[-1]) for a in inv)
        cash = sum(float(a.value.iloc[-1]) for a in self.accounts.values() if a.category in ("Comptes bancaires", "Livrets"))
        tol = float(c.get("tolerance") if c.get("tolerance") is not None else 5)
        pockets, sure_used, placed_used, to_stock, once, monthly, want_now, chosen = [], 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0
        for x in self.projets:
            safe, stock = self._pocket_money(x)
            sure_used, placed_used = sure_used + safe, placed_used + stock
            here, v = safe + stock, 0.0 if x.get("pause") else float(x.get("versement") or 0)
            now = here + float(x.get("ailleurs") or 0)      # argent hors de l'app : compte pour le montant visé, pas pour la part en Bourse
            n, target = self._months_to(self.today, x.get("date")), x.get("cible") or None
            done = bool(target and now >= target - 0.005)
            v = 0.0 if done else v
            monthly += v
            row = {"id": x["id"], "nom": x["nom"], "app": x, "actuel": _r(now), "sur": _r(safe), "en_bourse": _r(stock), "cible": _r(target) if target else None,
                   "date": x.get("date"), "mois_restants": n, "versement": _r(v), "atteint": done,
                   "part": _r(stock / here * 100, 0) if here > 0.005 else None, "part_visee": None, "resultat": None, "choix": []}
            if x.get("bourse") is not None:
                part, sec = float(x["bourse"]) / 100, float(x.get("securiser") or 0)
                eff = float(self._part_at(part, n, sec)) if n is not None else part
                row["part_visee"] = _r(eff * 100, 0)
                want_now, chosen = want_now + eff * here, chosen + here + v
                to_stock += eff * v                             # chaque versement suit la part voulue
                once += max(0.0, eff * here - stock)            # argent déjà réservé, pas encore en Bourse
                if n:
                    row["resultat"] = self.pocket_odds(now, v, n, part, sec, target)
                    row["choix"] = [self.pocket_odds(now, v, n, p, sec, target) for p in (0, 0.25, 0.5, 0.75, 1.0)]
            else:       # part non choisie : on garde la répartition actuelle
                want_now += stock
            pockets.append(row)
        total = sure_used + placed_used
        free_stock = placed - placed_used

        # lignes
        lines = {i: float(p) / 100 for i, p in (c.get("lignes") or {}).items() if p}
        held: dict[str, float] = {}
        for a in inv:
            for i, p in a.positions.items():
                held[i] = held.get(i, 0.0) + (p["qty"] * (self.last_price(i) or 0.0))
        keys = list(dict.fromkeys([*sorted(held, key=lambda i: -held[i]), *lines]))
        base = sum(held.values())
        buy = self._fill(held, lines, to_stock) if lines and to_stock > 0 else {}
        rows = []
        for i in keys:
            px, b = self.last_price(i), buy.get(i, 0.0)
            rows.append({"isin": i, "nom": (self.supports.get(i) or {}).get("nom") or i, "valeur": _r(held.get(i, 0.0)), "cours": _r(px),
                         "part": _r(held.get(i, 0.0) / base * 100, 1) if base else None, "visee": _r(lines[i] * 100, 1) if i in lines else (0.0 if lines else None),
                         "achat": _r(b), "parts": int(b // px) if px and b else 0})

        # contrôles
        checks = []
        def check(ok, nom, texte):
            checks.append({"ok": bool(ok), "nom": nom, "texte": texte})
        eur = lambda v: f"{v:,.0f} €".replace(",", "\u202f")  # noqa: E731
        months, free_cash = float(c.get("mois_securite") or 0), cash - sure_used
        if months and hab["depenses"]:
            need = months * hab["depenses"]
            check(free_cash >= need, "Réserve de sécurité", f"{eur(max(free_cash, 0))} sans poche, pour {eur(need)} voulus ({months:g} mois de dépenses)")
        if sure_used > cash + 1:
            check(False, "Argent réservé", f"tes poches réservent {eur(sure_used)}, tu as {eur(cash)} sur tes comptes et livrets")
        if placed_used > placed + 1:
            check(False, "Placements partagés", "tes poches se partagent plus de 100 % de tes placements")
        if monthly and self.plan.get("salaire") is not None:
            cap = float(self.plan["salaire"]) - float(self.plan.get("depenses") or 0)
            check(monthly <= cap + 1, "Versements", f"{eur(monthly)} prévus par mois, {eur(max(cap, 0))} possibles selon tes jauges")
        elif monthly and hab["epargne"] is not None:
            check(monthly <= hab["epargne"] + 1, "Versements", f"{eur(monthly)} prévus par mois, {eur(max(hab['epargne'], 0))} mis de côté en moyenne")
        gap = None
        if chosen and total > 0.005:
            gap = want_now - placed_used
            pts = gap / total * 100
            check(abs(pts) <= tol, "Part en Bourse", f"{placed_used / total * 100:.0f} % aujourd'hui dans tes poches, {want_now / total * 100:.0f} % voulus")
        if lines and base:
            w = max(rows, key=lambda r: abs((r["part"] or 0) - r["visee"]))
            check(abs((w["part"] or 0) - w["visee"]) <= tol, "Lignes", f"plus grand écart : {w['nom']}, {w['part']:.0f} % au lieu de {w['visee']:.0f} %")
        return {"poches": pockets, "total": _r(total), "sans_poche": {"sur": _r(free_cash), "en_bourse": _r(free_stock)},
                "mois": {"total": _r(monthly), "bourse": _r(to_stock), "sur": _r(monthly - to_stock), "habituel_bourse": _r(hab["place"]), "une_fois": _r(once)},
                "ecart_bourse": _r(gap), "lignes": rows, "controles": checks,
                "regles": {"mois_securite": c.get("mois_securite"), "tolerance": tol, "taux_sur": float(c.get("taux_sur") or 0), "lignes": c.get("lignes") or {}, "notes": c.get("notes") or ""},
                "depenses": _r(hab["depenses"]), "epargne": _r(hab["epargne"]), "comptes": self.goals()["comptes"],
                "hypotheses": {"rendement": _r(self.hyp_num("rendement_actions", 0.05) * 100, 1), "volatilite": _r(self.hyp_num("volatilite_actions", 0.15) * 100, 1)}}

    def investment_scenarios(self) -> dict:
        """Trois scénarios d'investissement calculés sur les comptes, les poches et le budget (voir `propositions`)."""
        c, hab = self.plan, self.saving_habits()
        comptes: dict[str, float] = {}
        salariale = 0.0
        for a in self.accounts.values():
            v = float(a.value.iloc[-1])
            t = "Livret Jeune" if a.category == "Livrets" and "jeune" in a.nom.lower() else a.type
            if a.category == "Livrets" and t not in propositions.LIVRETS:
                t = "Compte courant"        # livret bancaire : argent disponible, à replacer
            if t == "Compte courant" or t in propositions.LIVRETS:
                comptes[t] = comptes.get(t, 0.0) + v
            elif t in ("PEE", "PERCOL"):
                salariale += v
        poches = []
        for x in (x for x in self.projets if not x.get("pause")):
            _, stock = self._pocket_money(x)
            poches.append({"id": x["id"], "nom": x["nom"], "cible": float(x["cible"]) if x.get("cible") else None, "date": x.get("date"), "couleur": x.get("couleur"),
                           "mois": self._months_to(self.today, x.get("date")), "bourse": stock, "ailleurs": float(x.get("ailleurs") or 0), "ferme": bool(x.get("ferme")), "tous_les": x.get("tous_les")})
        dep = c.get("depenses") if c.get("depenses") is not None else max(0.0, hab["depenses"] or 0.0)
        capacite = float(c["salaire"]) - float(dep) if c.get("salaire") is not None else float(hab["epargne"] or 0.0)
        suivis = self._suivis(self._budget_frame()) if self.suivis else []
        inv = self._placed()
        return propositions.calculer({
            "comptes": comptes, "salariale": salariale, "poches": poches, "depenses": float(dep), "capacite": capacite, "prime": float(c.get("prime") or 0),
            "proches": sum(max(0.0, s["reste"] or 0.0) for s in suivis), "bourse": sum(float(a.value.iloc[-1]) for a in inv),
            "pea_verse": sum(max(0.0, float(a.ext_flows.sum())) for a in inv if a.type == "PEA"),
            "rendement": self.hyp_num("rendement_actions", 0.05) * 100, "volatilite": self.hyp_num("volatilite_actions", 0.15) * 100}, self.situation)

    def analysis(self, period: str) -> dict:
        s = self.inv_from(self.period_start(period))
        inv = [a for a in self.accounts.values() if a.kind == "operations"]
        twr, idx = self.twr(inv, s) if inv else (None, None)
        irr = self.irr(inv, s) if inv else None
        tk, bench, bidx = self.benchmark(s)
        # performance par classe : rendement des cours pondéré par les quantités détenues
        Q = None
        for a in inv:
            if a.qty is None or not len(a.qty.columns):
                continue
            Q = a.qty if Q is None else Q.add(a.qty, fill_value=0.0)
        classes = []
        if Q is not None:
            P = self.P.reindex(columns=Q.columns)
            Qs, Ps = Q[Q.index >= s], P[P.index >= s]
            groups: dict[str, list] = {}
            for isin in Q.columns:
                groups.setdefault(self.classe_of(isin), []).append(isin)
            for k, cols in groups.items():
                q_prev = Qs[cols].shift(1)
                p_prev = Ps[cols].shift(1)
                pnl = (q_prev * (Ps[cols] - p_prev)).sum(axis=1, min_count=1)
                base = (q_prev * p_prev).sum(axis=1, min_count=1)
                r = (pnl / base).where(base > 0.005).fillna(0.0)
                level = (1 + r).cumprod() * 100
                val = float((Q.loc[self.today, cols] * P.loc[self.today, cols]).fillna(0).sum())
                classes.append({"classe": k, "valeur": _r(val), "perf": _r(level.iloc[-1] - 100) if len(level) else None,
                                "serie": self.downsample(level, s, 120)})
            classes.sort(key=lambda c: -(c["valeur"] or 0))
        # dividendes par mois
        div = {}
        for a in inv:
            for o in a.ops:
                if o["type"] in ("dividende", "intérêts"):
                    m = o["date"][:7]
                    div[m] = div.get(m, 0.0) + (o["montant"] or 0) - (o["frais"] or 0)
        last12 = sum(v for m, v in div.items() if m >= (self.today - pd.DateOffset(months=12)).strftime("%Y-%m"))
        months = [(self.today - pd.DateOffset(months=i)).strftime("%Y-%m") for i in range(23, -1, -1)]
        nxt = [(self.today + pd.DateOffset(months=i)).strftime("%Y-%m") for i in range(1, 13)]
        fin_value = float(self.total_series(inv).iloc[-1]) if inv else 0.0
        # versements nets par mois
        flows = pd.Series(0.0, index=self.days)
        for a in inv:
            taken = a.info.get("reprise_au")
            f = a.ext_flows
            if isinstance(taken, str):      # la ligne de reprise n'est pas un vrai versement du mois
                f = f.where(f.index > pd.Timestamp(taken), 0.0)
            flows = flows + f
        fm = flows.groupby(flows.index.strftime("%Y-%m")).sum()
        return {
            "periode": period, "debut": s.date().isoformat(),
            "portefeuille": {"twr": _r(twr * 100) if twr is not None else None,
                             "tri": _r(irr * 100) if irr is not None else None,
                             "indice": tk, "indice_perf": _r(bench * 100) if bench is not None else None,
                             "serie": self._compare(idx, bidx),
                             "plus_values_realisees": _r(sum(a.realized for a in inv)),
                             "frais": _r(sum(a.fees for a in inv)),
                             "abondement": _r(sum(a.abondement for a in inv))},
            "classes": classes,
            "repartition": self.allocation(),
            "dividendes": {"par_mois": [{"mois": m, "montant": _r(div.get(m, 0.0))} for m in months],
                           "projection": [{"mois": m, "montant": _r(div.get(
                               (pd.Timestamp(m + "-01") - pd.DateOffset(years=1)).strftime("%Y-%m"), 0.0))} for m in nxt],
                           "douze_mois": _r(last12),
                           "rendement": _r(last12 / fin_value * 100) if fin_value > 0 else None},
            "versements": [{"mois": m, "montant": _r(fm.get(m, 0.0))} for m in months],
        }

    # ------------------------------------------------------------------ frais
    def fees(self, years: int = 30) -> dict:
        """Scanner de frais : frais des supports (TER) et des enveloppes, coût projeté.

        Projection sur le capital actuel, sans nouveaux versements, au rendement
        `rendement_actions` des Hypothèses (5 % si absent).
        """
        r = self.hyp_num("rendement_actions", 0.05)
        ref = self.hyp_num("frais_etf")

        def cost(value, rate, n=years):
            return value * ((1 + r) ** n - (1 + r - rate) ** n)

        def level(rate, kind):
            hi, mid = (0.006, 0.003) if kind == "enveloppe" else (0.005, 0.002)
            return "élevé" if rate >= hi else "moyen" if rate >= mid else "faible"

        rows, base = [], 0.0
        for a in self.accounts.values():
            if a.is_liability:
                continue
            v_acc = float(a.value.iloc[-1])
            if v_acc <= 0.005:
                continue
            env = a.info.get("frais_enveloppe")
            env = float(env) if env is not None and not pd.isna(env) else 0.0
            counted = False
            for isin, p in a.positions.items():
                price = self.P[isin].get(self.today) if isin in self.P else None
                if price is None or pd.isna(price):
                    continue
                val = p["qty"] * float(price)
                ter = (self.supports.get(isin) or {}).get("ter")
                if ter is None or pd.isna(ter):
                    continue
                ter = float(ter)
                counted = True
                rows.append({"compte": a.nom, "compte_id": a.id, "support": (self.supports.get(isin) or {}).get("nom") or isin,
                             "isin": isin, "type": "support", "valeur": _r(val), "taux": _r(ter * 100, 3),
                             "frais_annuels": _r(val * ter), f"cout_{years}_ans": _r(cost(val, ter)),
                             "niveau": level(ter, "support"),
                             "economie_possible": _r(cost(val, ter) - cost(val, ref)) if ref is not None and ter > ref else None})
            if env > 0:
                counted = True
                rows.append({"compte": a.nom, "compte_id": a.id, "support": "Frais de l'enveloppe", "isin": None,
                             "type": "enveloppe", "valeur": _r(v_acc), "taux": _r(env * 100, 3),
                             "frais_annuels": _r(v_acc * env), f"cout_{years}_ans": _r(cost(v_acc, env)),
                             "niveau": level(env, "enveloppe"), "economie_possible": None})
            if counted:
                base += v_acc
        total = sum(x["frais_annuels"] or 0 for x in rows)
        rate = total / base if base > 0.005 else 0.0
        proj = [{"annee": y, "sans_frais": _r(base * (1 + r) ** y), "avec_frais": _r(base * (1 + r - rate) ** y)}
                for y in range(0, years + 1)]
        rows.sort(key=lambda x: -(x["frais_annuels"] or 0))
        return {"capital": _r(base), "frais_annuels": _r(total), "taux_moyen": _r(rate * 100, 3),
                "cout_total": _r(cost(base, rate)), "annees": years, "rendement_suppose": _r(r * 100),
                "repere": _r(ref * 100, 3) if ref is not None else None,
                "economie_possible": _r(sum(x["economie_possible"] or 0 for x in rows)),
                "lignes": rows, "projection": proj}

    # ------------------------------------------------------------------ diversification
    def diversification(self) -> dict:
        """Exposition des placements cotés par zone, secteur et taille, et concentration."""
        lines = []
        for a in self.accounts.values():
            for isin, p in a.positions.items():
                price = self.P[isin].get(self.today) if isin in self.P else None
                if price is None or pd.isna(price):
                    continue
                lines.append((isin, p["qty"] * float(price)))
        by_isin: dict[str, float] = {}
        for isin, v in lines:
            by_isin[isin] = by_isin.get(isin, 0.0) + v
        total = sum(v for v in by_isin.values() if v > 0)

        def split(field):
            out: dict[str, float] = {}
            for isin, v in by_isin.items():
                k = self._sup_txt(isin, field) or "Non renseigné"
                out[k] = out.get(k, 0.0) + v
            return sorted(({"nom": k, "valeur": _r(v), "part": _r(v / total * 100, 1) if total else None}
                           for k, v in out.items() if v > 0.005), key=lambda x: -(x["valeur"] or 0))

        weights = [v / total for v in by_isin.values() if v > 0] if total else []
        hhi = sum(w * w for w in weights)
        top = max(by_isin.items(), key=lambda kv: kv[1]) if by_isin else None
        return {"total": _r(total), "lignes": len(weights),
                "plus_grosse_ligne": {"nom": (self.supports.get(top[0]) or {}).get("nom") or top[0],
                                      "part": _r(top[1] / total * 100, 1)} if top and total else None,
                "lignes_equivalentes": _r(1 / hhi, 1) if hhi else None,
                "zones": split("zone"), "secteurs": split("secteur"), "tailles": split("taille"),
                **self._look_through({i: v / total for i, v in by_isin.items() if v > 0} if total else {})}

    def _sup_txt(self, isin: str, field: str) -> str:
        v = (self.supports.get(isin) or {}).get(field)
        return v.strip() if isinstance(v, str) else ""

    def _look_through(self, weights: dict[str, float]) -> dict:
        """Pays, secteurs et entreprises réellement détenus, en regardant à l'intérieur des ETF."""
        pays: dict[str, float] = {}
        sect: dict[str, float] = {}
        top: dict[str, float] = {}
        known, n, inconnus, sources, seen = 0.0, 0, [], [], set()
        keys = {c["cle"] for i in weights if (c := compositions.of(i))}
        for isin, w in weights.items():
            c, sup = compositions.of(isin), self.supports.get(isin) or {}
            nom, ter = sup.get("nom") or isin, sup.get("ter")
            if c:
                for src, dst in ((c["pays"], pays), (c["secteurs"], sect), (c["top"], top)):
                    for k, v in src.items():
                        dst[k] = dst.get(k, 0.0) + w * v
                if c["cle"] not in seen and c.get("inclus_dans") not in keys:   # mêmes entreprises : comptées une fois
                    n += c["entreprises"]
                seen.add(c["cle"])
                sources.append({"nom": nom, "indice": c["indice"], "date": c["date"], "source": c["source"]})
            elif (ter is None or pd.isna(ter)) and (zone := self._sup_txt(isin, "zone")) and self.classe_of(isin) == "Actions":   # action en direct
                pays[zone] = pays.get(zone, 0.0) + w * 100
                k = self._sup_txt(isin, "secteur") or "Non renseigné"
                sect[k] = sect.get(k, 0.0) + w * 100
                top[nom] = top.get(nom, 0.0) + w * 100
                n += 1
            else:
                inconnus.append(nom)
                continue
            known += w

        def rows(d):
            return [{"nom": k, "part": _r(v / known, 1)} for k, v in sorted(d.items(), key=lambda x: -x[1])] if known else []

        p, s, t = rows(pays), rows(sect), rows(top)
        note = None
        if known >= 0.8:
            named = [x for x in p if x["nom"] != compositions.AUTRES]
            nb = sum(1 for x in named if x["part"] >= 2)
            sector, firm = s[0], t[0]
            crit = [
                {"nom": "Entreprises", "points": 3 if n >= 500 else 2 if n >= 100 else 1 if n >= 20 else 0, "sur": 3,
                 "texte": f"environ {round(n, -2) if n >= 1000 else n}" if n > 1 else "une seule"},
                {"nom": "Pays", "points": (2 if nb >= 5 else 1 if nb >= 2 else 0) + (1 if named[0]["part"] <= 65 else 0), "sur": 3,
                 "texte": f"{nb}, dont {named[0]['nom']} {named[0]['part']:.0f} %"},
                {"nom": "Secteurs", "points": 2 if sector["part"] <= 30 else 1 if sector["part"] <= 45 else 0, "sur": 2,
                 "texte": f"le premier : {sector['nom']}, {sector['part']:.0f} %"},
                {"nom": "Plus grosse entreprise", "points": 2 if firm["part"] <= 5 else 1 if firm["part"] <= 10 else 0, "sur": 2,
                 "texte": f"{firm['nom']}, {firm['part']:.0f} %"}]
            note = {"points": sum(c["points"] for c in crit), "sur": 10, "criteres": crit}
        return {"pays": p, "secteurs_reels": s, "entreprises": t[:10], "nb_entreprises": n, "couverture": _r(known * 100, 1),
                "sans_detail": inconnus, "sources": sources, "note": note}

    def holdings(self, period: str) -> dict:
        """Résumé de l'écran Placements : valeur, versé, lignes et équivalent en ETF Monde."""
        s = self.inv_from(self.period_start(period))
        inv = [a for a in self.accounts.values() if a.kind == "operations"]
        if not inv:
            return {"vide": True}
        value = float(self.total_series(inv).iloc[-1])
        gain, verse = self.total_gain(inv)
        rows = [p for g in self.positions(period)["groupes"] for p in g["positions"] if p["quantite"] and p["quantite"] > 1e-9]
        rows.sort(key=lambda p: -(p["valeur"] or 0))
        for p in rows:
            p["part"] = _r(p["valeur"] / value * 100, 1) if p["valeur"] is not None and value > 0.005 else None
        var = self.variation(inv, s)
        cash = sum(float(a.cash.iloc[-1]) for a in inv if a.cash is not None)
        return {"vide": False, "debut": s.date().isoformat(), "repris": s > self.period_start(period), "valeur": _r(value), "verse": _r(verse), "gain": _r(gain),
                "gain_pct": _r(gain / verse * 100) if verse > 0.005 else None,
                "gain_periode": var["plus_value"], "gain_periode_pct": var["plus_value_pct"],
                "especes": _r(cash), "lignes": rows, "equivalent": self.index_equivalent(inv, s, value)}

    def index_equivalent(self, accs: list[Account], s: pd.Timestamp, value: float) -> dict | None:
        """Valeur obtenue si, depuis s, le même argent aux mêmes dates était allé dans l'ETF de référence."""
        tk, _, idx = self.benchmark(s)
        if idx is None:
            return None
        idx = idx.reindex(self.days).ffill().bfill()
        parts = float(self.total_series(accs).get(s, 0.0)) / float(idx[s])
        for a in accs:
            f = a.ext_flows[a.ext_flows.index > s]
            parts += sum(float(x) / float(idx[d]) for d, x in f.items() if abs(x) > 1e-9)
        v = parts * float(idx.iloc[-1])
        return {"indice": tk, "valeur": _r(v), "ecart": _r(value - v)}

    # ------------------------------------------------------------------ budget
    INTERNAL = {"virement interne"}
    SAVINGS = {"épargne", "epargne"}
    INVEST = {budget_prevu.INVEST.lower()}

    def _budget_frame(self) -> pd.DataFrame:
        mv = self.t.get("mouvements", pd.DataFrame())
        if not len(mv):
            return pd.DataFrame(columns=["date", "id_compte", "libelle", "montant", "categorie", "sous_categorie", "mois"])
        rules = [(" ".join(str(r["mot_cle"]).lower().split()) + (" " if str(r["mot_cle"]).endswith(" ") else ""), r["categorie"], r.get("sous_categorie"))
                 for r in self.t.get("regles", pd.DataFrame()).to_dict("records") if r.get("mot_cle") and r.get("categorie")]
        rows = []
        for r in mv.to_dict("records"):
            if r.get("date") is None or r.get("montant") is None:
                continue
            lib = str(r.get("libelle") or "")
            cat, sub, auto = r.get("categorie"), None, False
            soi = recurrents.own_transfer(lib, set(self.owner))
            seul = self.exceptions.get(budget_prevu.cle(r["date"], lib, r["montant"])) if self.exceptions else None
            if seul:                               # ce paiement a été classé à part
                cat, sub = seul
            elif cat is None or (isinstance(cat, float) and math.isnan(cat)) or not str(cat).strip():
                hit = next(((c, sc) for k, c, sc in rules if budget_prevu.contient(k, lib)), None)
                bank = r.get("categorie_banque")
                bank = str(bank).strip() if bank is not None and not (isinstance(bank, float) and math.isnan(bank)) else ""
                auto = not hit
                own = None if hit else soi
                if own and float(r["montant"]) > 0:
                    own = "Virement interne"       # l'arrivée ne compte pas : le départ est déjà compté
                cat, sub = hit if hit else (own, None) if own else ((bank, None) if bank else ("À catégoriser", None))
            rows.append({"date": pd.Timestamp(r["date"]), "id_compte": r.get("id_compte"), "libelle": lib,
                         "montant": float(r["montant"]), "categorie": cat, "sous_categorie": sub, "auto": auto, "own": bool(soi), "fixe": bool(seul)})
        recurrents.pair_transfers(rows, self.INTERNAL | self.SAVINGS)
        df = pd.DataFrame(rows).drop(columns=["auto", "own", "fixe"])
        df["mois"] = df["date"].dt.strftime("%Y-%m")
        return df

    exceptions: dict = {}                   # un paiement (date, libellé, montant) -> (catégorie, poste)
    suivis: list = []                       # postes suivis depuis le début (budget_prevu, « suivi »)
    owner: frozenset = frozenset()          # prénom et nom du titulaire, pour reconnaître ses propres virements
    banques_vides: list = []                # banques reliées qui n'ont transmis aucun compte
    abos_ignores: frozenset = frozenset()
    annuels: frozenset = frozenset()        # services payés une fois, déclarés annuels
    cible: dict = {}                        # classe -> part visée (0 à 1)
    situation: dict = {}                    # réponses utiles aux scénarios d'investissement
    strategie: dict = {}                    # règles d'investissement choisies dans l'app
    plan: dict = {}                         # revenus, dépenses et prime réglés dans les jauges
    projets: list = []                      # projets créés dans l'app
    noms: dict = {}                         # clé de libellé -> nom choisi

    def _with_nature(self, df: pd.DataFrame) -> pd.DataFrame:
        low = df["categorie"].str.lower()
        return df.assign(nature=np.where(low.isin(self.INTERNAL), "interne", np.where(low.isin(self.SAVINGS), "epargne",
                                np.where(low.isin(self.INVEST), "invest", np.where(df["montant"] >= 0, "revenu", "depense")))))

    def recurring(self) -> list[dict]:
        df = self._budget_frame()
        if not len(df):
            return []
        df = self._with_nature(df)
        df = df[(df["nature"] != "invest") & ~((df["nature"] == "interne") & (df["montant"] > 0))]   # virement à soi-même : montré une fois, au départ
        out = recurrents.detect(df, self.today, self.abos_ignores)
        if self.annuels:
            once = recurrents.seen_once(df, self.today, {r["cle"] for r in out}, self.abos_ignores)
            out = sorted(out + [recurrents.as_yearly(x, self.today) for x in once if x["cle"] in self.annuels],
                         key=lambda r: (r["type"] != "abonnement", -r["par_mois"]))
        return [{**r, "nom": self.noms.get(r["cle"], r["nom"])} for r in out]

    def label_name(self, lib: str) -> str:
        """Nom choisi par l'utilisateur, sinon nom lisible tiré du libellé."""
        return self.noms.get(recurrents.key(lib)) or recurrents.nice(lib)

    def subscriptions(self, df: pd.DataFrame | None = None) -> list[dict]:
        """Résumé pour l'écran Budget."""
        return [{"nom": r["nom"], "categorie": r["categorie"], "montant_mensuel": r["par_mois"],
                 "prochain": r["prochain"].date().isoformat()} for r in self.recurring() if r["type"] == "abonnement"]

    def subscription_calendar(self, mois: str | None = None) -> dict:
        subs = self.recurring()
        mois = mois or self.today.strftime("%Y-%m")
        iso = lambda d: d.date().isoformat()  # noqa: E731
        abos = [r for r in subs if r["type"] == "abonnement"]
        ev = recurrents.month_events(subs, mois, self.today)
        mv = self._budget_frame()
        vus = mv.groupby("id_compte")["date"].agg(["min", "count"]).to_dict("index") if len(mv) else {}
        nom = lambda i: self.accounts[i].nom if i in self.accounts else i  # noqa: E731
        return {"comptes": [{"id": i, "nom": nom(i), "operations": int(x["count"]), "depuis": iso(x["min"])} for i, x in sorted(vus.items())]
                + [{"id": a.id, "nom": a.nom, "operations": 0, "depuis": None} for a in self.accounts.values() if a.type == "Compte courant" and a.id not in vus],
                "banques_vides": self.banques_vides,
                "vus_une_fois": [{**{k: v for k, v in x.items() if k != "categorie"}, "nom": self.noms.get(x["cle"], x["nom"]), "date": iso(x["date"]), "si_annuel": iso(x["si_annuel"]), "compte": nom(x["id_compte"])}
                                 for x in recurrents.seen_once(mv, self.today, {r["cle"] for r in subs}, self.abos_ignores)] if len(mv) else [],
                "mois": mois, "aujourdhui": iso(self.today),
                "par_mois": _r(sum(r["par_mois"] for r in abos)), "par_an": _r(sum(r["par_an"] for r in abos)),
                "reste_a_prelever": _r(sum(e["montant"] for e in ev if e["prevu"] and e["type"] == "abonnement")),
                "evenements": [{**e, "date": iso(e["date"])} for e in ev],
                "series": [{**{k: v for k, v in r.items() if k not in ("passes", "pas", "cycle")}, "compte": nom(r["id_compte"]), "dernier": iso(r["dernier"]),
                            "prochain": iso(r["prochain"]), "depuis": iso(r["depuis"])} for r in subs]}

    def savings_leads(self) -> dict:
        """Pistes d'économies sur les 12 derniers mois complets."""
        df = self._budget_frame()
        if not len(df):
            return {"vide": True}
        cash = sum(float(a.value.iloc[-1]) for a in self.accounts.values() if a.type == "Compte courant")
        return economies.compute(self._with_nature(df), self.today, self.recurring(), self.label_name, {s["poste"] for s in self.suivis}, cash,
                                 sum(float(a.value.iloc[-1]) for a in self.accounts.values() if a.type == "Livret A"))

    def insights(self) -> dict:
        """Prévision de fin de mois et points à retenir, à partir des comptes courants."""
        df = self._budget_frame()
        if not len(df):
            return {"vide": True}
        df = self._with_nature(df)
        t, mois = self.today, self.today.strftime("%Y-%m")
        end = t + pd.offsets.MonthEnd(0)
        subs = self.recurring()
        coming = [e for e in recurrents.month_events(subs, mois, t) if e["prevu"]]
        nxt = [e for e in recurrents.month_events(subs, (t + pd.DateOffset(months=1)).strftime("%Y-%m"), t)
               if e["prevu"] and (e["date"] - t).days <= 31]
        cash = sum(float(a.value.iloc[-1]) for a in self.accounts.values() if a.type == "Compte courant")
        out_ = sum(e["montant"] for e in coming if e["sens"] == "sortie")
        in_ = sum(e["montant"] for e in coming if e["sens"] == "entree")
        # dépenses courantes : médiane par jour des mois complets précédents, hors récurrents
        keys = {r["cle"] for r in subs}
        dep = df[(df["nature"] == "depense")]
        free = dep[~recurrents.keys(dep).isin(keys)]
        full = sorted(m for m in df["mois"].unique() if m < mois)[1:][-6:]
        per_month = [-float(free.loc[free["mois"] == m, "montant"].sum()) for m in full]
        daily = float(np.median(per_month)) / 30.4 if per_month else 0.0
        left = (end - t).days
        notes = []
        cur, same_day = dep[dep["mois"] == mois], t.day
        spent = -float(cur["montant"].sum())
        prev = [-float(dep.loc[(dep["mois"] == m) & (dep["date"].dt.day <= same_day), "montant"].sum()) for m in full]
        if prev and np.median(prev) > 20:
            ref = float(np.median(prev)); diff = spent - ref
            if abs(diff) > 0.1 * ref:
                notes.append({"ton": "bas" if diff > 0 else "haut", "titre": f"{abs(diff) / ref * 100:.0f} % de dépenses {'en plus' if diff > 0 else 'en moins'}",
                              "texte": "par rapport à d'habitude à la même date", "montant": _r(diff)})
            for c, g in cur.groupby("categorie"):
                if c == "À catégoriser":
                    continue
                v = -float(g["montant"].sum())
                med = float(np.median([-float(dep.loc[(dep["mois"] == m) & (dep["categorie"] == c) & (dep["date"].dt.day <= same_day), "montant"].sum()) for m in full]))
                if v - med > max(40, 0.5 * med):
                    notes.append({"ton": "bas", "titre": f"{c} : plus que d'habitude", "texte": "écart à la même date des mois précédents", "montant": _r(v - med)})
        for r in subs:
            if r["hausse"]:
                notes.append({"ton": "bas", "titre": f"{r['nom']} a augmenté", "texte": f"par {'mois' if r['frequence'] == 'mensuel' else 'an'}", "montant": r["hausse"]})
        big = cur.nsmallest(1, "montant")
        if len(big) and -float(big["montant"].iloc[0]) > 100:
            notes.append({"ton": "neutre", "titre": "Plus grosse dépense du mois", "texte": self.label_name(big["libelle"].iloc[0]), "montant": _r(-float(big["montant"].iloc[0]))})
        todo = cur[cur["categorie"] == "À catégoriser"]
        if spent > 0 and -float(todo["montant"].sum()) > 0.3 * spent:
            notes.append({"ton": "neutre", "titre": f"{len(todo)} dépenses à classer", "texte": "classe-les pour des conseils plus justes", "montant": _r(-float(todo["montant"].sum()))})
        return {"vide": False, "solde": _r(cash), "sorties_prevues": _r(out_), "entrees_prevues": _r(in_),
                "depenses_courantes": _r(daily * left), "jours_restants": int(left),
                "solde_fin_mois": _r(cash - out_ + in_ - daily * left), "notes": notes[:6],
                "a_venir": [{"nom": e["nom"], "date": e["date"].date().isoformat(), "montant": e["montant"], "sens": e["sens"],
                             "categorie": e["categorie"], "type": e["type"]} for e in coming + nxt][:5]}

    def monthly_performance(self) -> dict:
        """Performance des placements mois par mois (TWR), par année."""
        inv = [a for a in self.accounts.values() if a.kind == "operations"]
        if not inv:
            return {"annees": []}
        _, idx = self.twr(inv, self.inv_start)
        V = self.total_series(inv)
        idx = idx[V.reindex(idx.index) > 0.005]
        if len(idx) < 2:
            return {"annees": []}
        last = idx.groupby(idx.index.strftime("%Y-%m")).last()
        base, rows = float(idx.iloc[0]), {}
        for m, v in last.items():
            rows.setdefault(m[:4], {})[int(m[5:])] = _r((float(v) / base - 1) * 100)
            base = float(v)
        out = []
        for y, r in sorted(rows.items(), reverse=True):
            tot = 1.0
            for v in r.values():
                tot *= 1 + v / 100
            out.append({"annee": y, "mois": [r.get(i) for i in range(1, 13)], "total": _r((tot - 1) * 100)})
        return {"annees": out}

    def _suivis(self, df: pd.DataFrame) -> list[dict]:
        """Projets payés petit à petit : total depuis le premier paiement, tous mois confondus."""
        out = []
        for s in self.suivis:
            g = df[(df["categorie"] == s["categorie"]) & (df["sous_categorie"] == s["poste"])].sort_values("date", ascending=False)
            paye = float(-g["montant"].sum()) + s["hors_comptes"]
            out.append({**s, "paye": _r(paye), "reste": _r(s["budget"] - paye) if s["budget"] else None,
                        "depuis": g["date"].min().date().isoformat() if len(g) else None,
                        "paiements": [{"date": r["date"].date().isoformat(), "nom": self.label_name(r["libelle"]), "montant": _r(-r["montant"])}
                                      for r in g.to_dict("records")]})
        return out

    def movements(self, q: str = "", compte: str = "", categorie: str = "", periode: str = "", limite: int = 100) -> dict:
        """Recherche dans les mouvements de tous les comptes. Chaque mot de `q` doit se trouver dans le libellé, le nom, la catégorie ou le montant."""
        df = self._budget_frame()
        if not len(df):
            return {"vide": True}
        nom = lambda i: self.accounts[i].nom if i in self.accounts else i  # noqa: E731
        choix = {"comptes": sorted(({"id": i, "nom": nom(i)} for i in df["id_compte"].dropna().unique()), key=lambda x: x["nom"]),
                 "categories": sorted(df["categorie"].unique(), key=recurrents.fold),
                 "annees": sorted(df["mois"].str[:4].unique(), reverse=True)}
        if compte:
            df = df[df["id_compte"] == compte]
        if categorie:
            df = df[df["categorie"] == categorie]
        if periode == "12m":
            df = df[df["date"] > self.today - pd.DateOffset(months=12)]
        elif periode:
            df = df[df["mois"].str[:4] == periode]
        df = df.assign(nom=[self.label_name(x) for x in df["libelle"]])
        for mot in recurrents.fold(q).split():
            somme = re.fullmatch(r"[+-]?(\d+)(?:[.,](\d{1,2}))?", mot)
            texte = (df["libelle"] + " " + df["nom"] + " " + df["categorie"] + " " + df["sous_categorie"].fillna("")).map(recurrents.fold)
            ok = texte.str.contains(mot, regex=False)
            if somme:                              # « 452 » trouve 452,69 ; « 452,69 » le montant exact
                cents = (df["montant"].abs() * 100).round().astype("int64")
                ok |= cents // 100 == int(somme[1]) if somme[2] is None else cents == int(somme[1]) * 100 + int(somme[2].ljust(2, "0"))
            df = df[ok]
        df = self._with_nature(df).sort_values("date", ascending=False, kind="stable")
        reel = df[df["nature"] != "interne"]       # un virement entre ses comptes n'est ni une entrée ni une sortie
        iso = lambda d: d.date().isoformat()  # noqa: E731
        return {"vide": False, **choix, "nombre": int(len(df)), "internes": int(len(df) - len(reel)),
                "sorti": _r(float(-reel.loc[reel["montant"] < 0, "montant"].sum()) + 0.0), "entre": _r(float(reel.loc[reel["montant"] > 0, "montant"].sum())),
                "du": iso(df["date"].min()) if len(df) else None, "au": iso(df["date"].max()) if len(df) else None,
                "operations": [{"date": iso(r["date"]), "libelle": r["libelle"], "nom": r["nom"], "montant": _r(r["montant"]), "compte": nom(r["id_compte"]),
                                "categorie": r["categorie"], "sous_categorie": r["sous_categorie"] if isinstance(r["sous_categorie"], str) else None}
                               for r in df.head(limite).to_dict("records")]}

    def _investi(self, df: pd.DataFrame) -> list[dict]:
        """Achat-revente : acheté, vendu et différence depuis le début, tous mois confondus."""
        out = []
        for poste, g in df[df["nature"] == "invest"].sort_values("date", ascending=False).groupby("sous_categorie"):
            out.append({"poste": poste, "achete": _r(float(-g.loc[g["montant"] < 0, "montant"].sum())), "vendu": _r(float(g.loc[g["montant"] > 0, "montant"].sum())),
                        "difference": _r(float(g["montant"].sum())), "depuis": g["date"].min().date().isoformat(),
                        "operations": [{"date": r["date"].date().isoformat(), "nom": self.label_name(r["libelle"]), "montant": _r(r["montant"])} for r in g.to_dict("records")]})
        return out

    def budget(self, mois: str | None = None) -> dict:
        df = self._budget_frame()
        if not len(df):
            return {"mois": None, "mois_disponibles": [], "vide": True}
        months = sorted(df["mois"].unique())
        with_income = sorted(df.loc[df["montant"] > 0, "mois"].unique())
        mois = mois if mois in months else (with_income[-1] if with_income else months[-1])
        df = self._with_nature(df)

        def totals(g):
            rev = float(g.loc[g["nature"] == "revenu", "montant"].sum())
            dep = float(-g.loc[g["nature"] == "depense", "montant"].sum())
            epa = float(-g.loc[g["nature"] == "epargne", "montant"].sum())
            return rev, dep, epa

        m = df[df["mois"] == mois]
        rev, dep, epa = totals(m)
        cats = []
        dm = m[m["nature"] == "depense"]
        for c, g in dm.groupby("categorie"):
            val = float(-g["montant"].sum())
            subs = [{"nom": k, "montant": _r(float(-x["montant"].sum()))} for k, x in g.groupby(g["sous_categorie"].fillna("Autre"))]
            cats.append({"nom": c, "valeur": _r(val), "part": _r(val / dep * 100, 1) if dep else None,
                         "transactions": int(len(g)), "sous_categories": sorted(subs, key=lambda x: -x["montant"])})
        # mois précédent ; pour le mois en cours, comparé à la même date
        prev = (pd.Timestamp(mois + "-01") - pd.DateOffset(months=1)).strftime("%Y-%m")
        partial = mois == self.today.strftime("%Y-%m")
        before = df[(df["mois"] == prev) & ((df["date"].dt.day <= self.today.day) | (not partial))]
        precedent = None
        if prev in months:
            pr, pd_, pe = totals(before)
            precedent = {"mois": prev, "meme_date": partial, "revenus": _r(pr), "depenses": _r(pd_), "epargne": _r(pe)}
            old = -before[before["nature"] == "depense"].groupby("categorie")["montant"].sum()
            for c in cats:
                c["precedent"] = _r(float(old.get(c["nom"], 0.0)))
            cats += [{"nom": k, "valeur": 0.0, "part": 0.0, "transactions": 0, "sous_categories": [], "precedent": _r(float(v))}
                     for k, v in old.items() if v > 0.5 and k not in {c["nom"] for c in cats}]
        cats.sort(key=lambda x: -(x["valeur"] or 0))
        # à classer : regroupé par marchand sur 12 mois, le plus gros d'abord
        todo = df[(df["categorie"] == "À catégoriser") & (df["date"] > self.today - pd.DateOffset(months=12))]
        groups = []
        for _k, g in todo.groupby(todo["libelle"].map(recurrents.key)):
            groups.append({"nom": self.label_name(g["libelle"].iloc[-1]), "libelle": g["libelle"].iloc[-1], "nb": int(len(g)),
                           "montant": _r(float(g["montant"].sum())), "dernier": g["date"].max().date().isoformat(), "categorie": "À catégoriser"})
        groups.sort(key=lambda x: -abs(x["montant"]))
        incomes = [{"nom": c, "valeur": _r(float(g["montant"].sum()))} for c, g in m[m["nature"] == "revenu"].groupby("categorie")]
        # flux : revenus -> budget -> dépenses, épargne, reste
        nodes = [{"name": i["nom"]} for i in incomes] + [{"name": "Budget du mois"}]
        hub = len(nodes) - 1
        links = [{"source": k, "target": hub, "value": i["valeur"]} for k, i in enumerate(incomes) if i["valeur"] and i["valeur"] > 0]
        outs = [(c["nom"], c["valeur"]) for c in cats] + ([("Épargne", _r(epa))] if epa > 0.005 else [])
        rest = rev - dep - epa
        if rest > 0.005:
            outs.append(("Reste", _r(rest)))
        for name, val in outs:
            nodes.append({"name": name})
            links.append({"source": hub, "target": len(nodes) - 1, "value": val})
        trend = []
        for mo in months[-12:]:
            r_, d_, e_ = totals(df[df["mois"] == mo])
            trend.append({"mois": mo, "revenus": _r(r_), "depenses": _r(d_), "epargne": _r(e_)})
        tx = m.sort_values("date", ascending=False)
        subs = self.subscriptions(df)
        return {"mois": mois, "mois_disponibles": months, "vide": False, "precedent": precedent,
                "a_classer": groups[:30], "a_classer_total": len(groups),
                "revenus": _r(rev), "depenses": _r(dep), "epargne": _r(epa), "restant": _r(rev - dep - epa),
                "taux_epargne": _r(epa / rev * 100, 1) if rev > 0 else None,
                "suivis": self._suivis(df), "investi": self._investi(df),
                "categories": cats, "revenus_detail": incomes,
                "flux": {"nodes": nodes, "links": links} if links else None,
                "tendance": trend,
                "abonnements": subs, "abonnements_total": _r(sum(x["montant_mensuel"] or 0 for x in subs)),
                "a_categoriser": int((m["categorie"] == "À catégoriser").sum()),
                "transactions": [{"date": r["date"].date().isoformat(), "libelle": r["libelle"], "nom": self.label_name(r["libelle"]), "categorie": r["categorie"],
                                  "sous_categorie": r["sous_categorie"], "montant": _r(r["montant"]), "nature": r["nature"]}
                                 for r in tx.to_dict("records")]}

    # ------------------------------------------------------------------ simulation
    def saving_habits(self, n: int = 12) -> dict:
        """Moyennes par mois sur les 12 derniers mois complets : mis de côté, placé en Bourse, dépensé.

        La moyenne, et pas la médiane : les gros achats ponctuels font partie de la vie, les ignorer rendrait la projection trop belle."""
        accs = [a for a in self.accounts.values() if a.type != "Immobilier"]
        inv = [a for a in accs if a.kind == "operations"]
        net, rows = self.total_series(accs), []
        first = self.today.to_period("M")
        for k in range(1, n + 1):
            m = first - k
            s, e = m.start_time.normalize() - pd.Timedelta(days=1), m.end_time.normalize()
            if s < self.inv_start:      # versements sur les placements inconnus avant
                break
            gain = sum(float(a.value[e]) - float(a.value[s]) - float(a.ext_flows[(a.ext_flows.index > s) & (a.ext_flows.index <= e)].sum()) for a in inv)
            put = sum(float(a.ext_flows[(a.ext_flows.index > s) & (a.ext_flows.index <= e)].sum()) for a in inv)
            rows.append((float(net[e]) - float(net[s]) - gain, put))
        df = self._budget_frame()
        dep = []
        if len(df):
            df = self._with_nature(df)
            full = sorted(m for m in df["mois"].unique() if m < str(first))[1:][-n:]     # le premier mois est souvent incomplet
            dep = [-float(df.loc[(df["mois"] == m) & (df["nature"] == "depense"), "montant"].sum()) for m in full]
        avg = lambda v: float(np.mean(v)) if len(v) >= 3 else None  # noqa: E731
        return {"mois": len(rows), "epargne": avg([r[0] for r in rows]), "place": avg([r[1] for r in rows]), "depenses": avg(dep)}

    # comptes qui ne vivent pas au rythme de la Bourse : l'argent y dort (compte courant) ou suit à peu près les prix (livrets)
    DORMANT = {"Compte courant"}

    def projection(self, epargne: float | None = None, place: float | None = None, rendement: float | None = None,
                   volatilite: float | None = None, annees: int = 30, scenarios: int = 2000, seed: int = 42) -> dict:
        """Patrimoine futur (hors immobilier), en euros d'aujourd'hui.

        Seul l'argent placé suit la Bourse (rendements mensuels log-normaux). Le compte courant perd l'inflation,
        les livrets sont supposés suivre les prix. epargne : mis de côté par mois ; place : la part qui va en Bourse."""
        accs = [a for a in self.accounts.values() if not a.is_liability and a.type != "Immobilier"]
        val = lambda t: float(sum(float(a.value.iloc[-1]) for a in accs if t(a)))  # noqa: E731
        sleep = val(lambda a: a.type in self.DORMANT)
        safe = val(lambda a: a.category == "Livrets")
        bourse = val(lambda a: a.type not in self.DORMANT and a.category != "Livrets")
        start = sleep + safe + bourse
        hab = self.saving_habits()
        obj = self.t.get("objectifs", pd.DataFrame())
        planned = float(pd.to_numeric(obj.get("versement_mensuel", pd.Series(dtype=float)), errors="coerce").fillna(0).sum()) if len(obj) else 0.0
        source = "choisi" if epargne is not None else "habitudes" if hab["epargne"] is not None else "classeur" if planned else "aucun"
        if epargne is None:
            epargne = max(0.0, hab["epargne"]) if hab["epargne"] is not None else planned
        if place is None:
            place = max(0.0, hab["place"]) if hab["place"] is not None else epargne
        place = min(place, epargne)
        r = rendement if rendement is not None else self.hyp_num("rendement_actions", 0.05)
        vol = volatilite if volatilite is not None else self.hyp_num("volatilite_actions", 0.15)
        infl, withdraw = self.hyp_num("inflation", 0.02), self.hyp_num("taux_retrait", 0.04)
        dep = self.hyp_num("depenses_mensuelles") or hab["depenses"]
        target = dep * 12 / withdraw if dep and withdraw else None
        rng = np.random.default_rng(seed)
        mu, s, defl = math.log(1 + r) / 12, vol / math.sqrt(12), (1 + infl) ** (-1 / 12)
        W, cash = np.full(scenarios, bourse, dtype=float), sleep
        serie = [{"annee": 0, "p10": _r(start), "p50": _r(start), "p90": _r(start), "verse": _r(start)}]
        reach = None
        for y in range(1, annees + 1):
            for _ in range(12):
                W = W * np.exp(mu - 0.5 * s * s + s * rng.standard_normal(scenarios)) * defl + place
                cash = cash * defl + epargne - place
            p10, p50, p90 = np.percentile(W, [10, 50, 90]) + cash + safe
            serie.append({"annee": y, "p10": _r(p10), "p50": _r(p50), "p90": _r(p90), "verse": _r(start + epargne * 12 * y)})
            if target and reach is None and p50 >= target:
                reach = self.today.year + y
        return {"depart": _r(start), "en_bourse": _r(bourse), "compte_courant": _r(sleep), "livrets": _r(safe),
                "epargne": _r(epargne), "place": _r(place), "source": source, "mois_observes": hab["mois"],
                "habitudes": {k: _r(hab[k]) for k in ("epargne", "place", "depenses")},
                "rendement": _r(r * 100, 2), "volatilite": _r(vol * 100, 2), "inflation": _r(infl * 100, 2), "taux_retrait": _r(withdraw * 100, 2),
                "depenses_mensuelles": _r(dep), "cible": _r(target), "annee_cible": reach, "scenarios": scenarios, "annees": annees, "serie": serie}

    # ------------------------------------------------------------------ bilan du mois
    def monthly_report(self, mois: str | None = None) -> dict:
        """Un mois raconté simplement : patrimoine, argent mis de côté, Bourse, budget."""
        cur, first = self.today.to_period("M"), (self.start + pd.Timedelta(days=1)).to_period("M")
        if not self.has_data or first > cur:
            return {"vide": True}
        months = [str(first + k) for k in range((cur - first).n + 1)]
        mois = mois if mois in months else months[-2] if len(months) > 1 else months[-1]     # par défaut : dernier mois complet
        m = pd.Period(mois, "M")
        s, e = max(m.start_time.normalize() - pd.Timedelta(days=1), self.start), min(m.end_time.normalize(), self.today)
        accs = list(self.accounts.values())
        inv = [a for a in accs if a.kind == "operations"]
        tot = self.total_series(accs)
        v = self.variation(accs, s, e)
        gain = sum(self.period_gain(a, s, e)[0] for a in inv)
        credit = sum(float(a.value[e]) - float(a.value[s]) for a in accs if a.is_liability)
        saved = (v["variation"] or 0) - gain - credit
        ps = self.inv_from(s)
        inv = inv if ps < e else []             # placements pas encore connus ce mois-là
        twr = self.twr(inv, ps, e)[0] if inv else None
        tk, bench, _ = self.benchmark(ps, e) if inv else (None, None, None)
        b = self.budget(mois) if len(self._budget_frame()) else {"vide": True}
        out = {"vide": False, "mois": mois, "mois_disponibles": months, "du": (s + pd.Timedelta(days=1)).date().isoformat(), "au": e.date().isoformat(),
               "en_cours": m == cur, "debut": v["debut"], "fin": v["fin"], "variation": v["variation"],
               "mis_de_cote": _r(saved), "bourse": _r(gain) if inv else None, "credit": _r(credit) if any(a.is_liability for a in accs) else None,
               "perf": _r(twr * 100) if twr is not None else None, "indice": tk, "indice_perf": _r(bench * 100) if bench is not None else None,
               "serie": self.downsample(tot[tot.index <= e], s), "budget": None}
        if not b.get("vide") and b["mois"] == mois:
            df = self._with_nature(self._budget_frame())
            df = df[(df["mois"] == mois) & (df["nature"] == "depense")].nsmallest(5, "montant")
            ecarts = [{"nom": c["nom"], "ecart": _r(c["valeur"] - c["precedent"]), "valeur": c["valeur"]} for c in b["categories"]
                      if c.get("precedent") is not None and abs(c["valeur"] - c["precedent"]) >= 10]
            ecarts.sort(key=lambda x: -abs(x["ecart"]))
            flow = b["revenus"] - b["depenses"]
            out["budget"] = {"recu": b["revenus"], "depense": b["depenses"], "reste": _r(flow), "precedent": b["precedent"],
                             "ecarts": ecarts[:4], "autres_mouvements": _r(saved - flow),
                             "plus_gros": [{"date": r["date"].date().isoformat(), "nom": self.label_name(r["libelle"]), "montant": _r(-r["montant"])} for r in df.to_dict("records")],
                             "hausses": [{"nom": r["nom"], "hausse": r["hausse"]} for r in self.recurring() if r["hausse"] and r["dernier"].strftime("%Y-%m") == mois]}
        return out

    # ------------------------------------------------------------------ dividendes
    def dividends(self) -> dict:
        """Dividendes reçus (opérations « dividende », nets de frais) et projection sur 12 mois.

        Projection : chaque dividende des 12 derniers mois revient un an plus tard, au même montant
        par part, multiplié par la quantité détenue aujourd'hui. Sans ISIN : même montant."""
        t = self.today
        y1 = t - pd.DateOffset(years=1)
        recs = []
        for a in self.accounts.values():
            if a.kind != "operations":
                continue
            for o in a.ops:
                if o["type"] != "dividende":
                    continue
                d = pd.Timestamp(o["date"])
                isin = o["isin"] or None
                held = None
                if isin and a.qty is not None and isin in a.qty.columns:
                    col = a.qty[isin]
                    prev = col[col.index < d]
                    held = float(prev.iloc[-1]) if len(prev) else float(col.get(d, 0.0) or 0.0)
                now_q = a.positions.get(isin, {}).get("qty", 0.0) if isin else None
                recs.append({"date": d, "compte": a.nom, "isin": isin, "montant": (o["montant"] or 0.0) - (o["frais"] or 0.0),
                             "held": held, "now_q": now_q})
        proj = []
        for r in recs:
            if r["date"] <= y1:
                continue
            if r["isin"]:
                if not r["now_q"]:
                    continue
                amt = r["montant"] / r["held"] * r["now_q"] if r["held"] else r["montant"]
            else:
                amt = r["montant"]
            proj.append({"date": r["date"] + pd.DateOffset(years=1), "isin": r["isin"], "compte": r["compte"], "montant": amt})

        def name(isin, compte):
            return (self.supports.get(isin) or {}).get("nom") or isin if isin else f"{compte} (sans titre)"

        months = [(t.to_period("M") + k) for k in range(-11, 13)]
        mois = []
        for m in months:
            recu = sum(r["montant"] for r in recs if r["date"].to_period("M") == m)
            prevu = sum(r["montant"] for r in proj if r["date"].to_period("M") == m)
            mois.append({"mois": str(m), "recu": _r(recu), "prevu": _r(prevu), "futur": m > t.to_period("M")})

        qty: dict[str, float] = {}
        cost: dict[str, float] = {}
        for a in self.accounts.values():
            for isin, p in a.positions.items():
                qty[isin] = qty.get(isin, 0.0) + p["qty"]
                cost[isin] = cost.get(isin, 0.0) + p["cost"]

        def price(isin):
            v = self.P[isin].get(t) if isin in self.P else None
            return None if v is None or pd.isna(v) else float(v)

        titres: dict[str, dict] = {}
        for r in recs + proj:
            titres.setdefault(r["isin"] or f"_{r['compte']}", {"isin": r["isin"], "nom": name(r["isin"], r["compte"]), "recu_12m": 0.0, "a_venir_12m": 0.0, "recu_total": 0.0})
        for r in recs:
            g = titres[r["isin"] or f"_{r['compte']}"]
            g["recu_total"] += r["montant"]
            if r["date"] > y1:
                g["recu_12m"] += r["montant"]
        for r in proj:
            titres[r["isin"] or f"_{r['compte']}"]["a_venir_12m"] += r["montant"]
        rows = []
        for g in titres.values():
            i = g["isin"]
            val = qty.get(i, 0.0) * price(i) if i and price(i) is not None else None
            c = cost.get(i) if i else None
            rows.append({**{k: (_r(v) if isinstance(v, float) else v) for k, v in g.items()},
                         "valeur": _r(val),
                         "rendement": _r(g["a_venir_12m"] / val * 100) if val else None,
                         "rendement_prix_revient": _r(g["a_venir_12m"] / c * 100) if c else None})
        rows.sort(key=lambda r: -(r["a_venir_12m"] or 0) - (r["recu_12m"] or 0) / 1000)

        titres_val = sum(q * price(i) for i, q in qty.items() if price(i) is not None)
        a_venir = sum(r["montant"] for r in proj)
        par_annee: dict[int, float] = {}
        for r in recs:
            par_annee[r["date"].year] = par_annee.get(r["date"].year, 0.0) + r["montant"]
        return {
            "reinvestis": [name(i, "") for i, q in qty.items() if q > 1e-9 and (compositions.of(i) or {}).get("capitalisant")
                           and not any(r["isin"] == i for r in recs)],
            "titres_detenus": sum(1 for q in qty.values() if q > 1e-9),
            "recu_12m": _r(sum(r["montant"] for r in recs if r["date"] > y1)),
            "recu_total": _r(sum(r["montant"] for r in recs)),
            "a_venir_12m": _r(a_venir),
            "par_mois": round(a_venir / 12, 2),
            "valeur_titres": _r(titres_val),
            "rendement_portefeuille": _r(a_venir / titres_val * 100) if titres_val else None,
            "par_annee": [{"annee": y, "montant": _r(v)} for y, v in sorted(par_annee.items())],
            "mois": mois,
            "titres": rows,
            "prochains": [{"date": r["date"].date().isoformat(), "nom": name(r["isin"], r["compte"]), "compte": r["compte"],
                           "montant": _r(r["montant"])} for r in sorted(proj, key=lambda r: r["date"])][:8],
        }

    # ------------------------------------------------------------------ fiscalité latente
    PFU, PS, PS_AV, IR_AV8, AV_ABATTEMENT = 0.314, 0.186, 0.172, 0.075, 4600.0

    def taxes(self) -> dict:
        """Impôt estimé si tout était vendu aujourd'hui (taux 2026, personne seule, sans option barème).

        Plus-value latente = valeur - versements nets (dépôts, retraits, versements implicites)."""
        rows = []
        for a in self.accounts.values():
            if a.is_liability:
                continue
            v = float(a.value.get(self.today, 0.0))
            if abs(v) < 0.005:
                continue
            gain = v - float(a.ext_flows.sum()) + a.gain_before if a.kind == "operations" else None
            opened = a.info.get("date_ouverture")
            if opened is None or (isinstance(opened, float) and pd.isna(opened)):
                taken = a.info.get("reprise_au")      # compte plus ancien que son historique : date inconnue
                known = taken is None or (isinstance(taken, float) and pd.isna(taken))
                opened = a.ops[0]["date"] if a.ops and known else None
            age = (self.today - pd.Timestamp(opened)).days / 365.25 if opened else None
            typ, rate, regime, note = a.type, None, "Non estimé", None
            if typ in ("Livret A", "LDDS", "LEP", "Livret Jeune", "Compte courant"):
                rate, regime = 0.0, "Exonéré"
            elif typ in ("PEL", "CEL"):
                rate, regime = 0.0, "Intérêts déjà imposés chaque année"
            elif typ in ("CTO", "Crypto"):
                rate, regime = self.PFU, "Flat tax 31,4 %"
            elif typ == "PEA":
                if age is not None and age >= 5:
                    rate, regime = self.PS, "Prélèvements sociaux 18,6 % (plus de 5 ans)"
                else:
                    rate, regime = self.PFU, "Flat tax 31,4 % (moins de 5 ans)"
                    if age is not None:
                        note = f"5 ans le {(pd.Timestamp(opened) + pd.DateOffset(years=5)).strftime('%d/%m/%Y')}"
                    else:
                        note = "Date d'ouverture inconnue"
            elif typ == "Assurance-vie":
                if age is not None and age >= 8:
                    rate, regime = None, "17,2 % + 7,5 % au-delà de 4 600 € (plus de 8 ans)"
                else:
                    rate, regime = 0.30, "30 % (moins de 8 ans)"
            elif typ in ("PEE", "PERCOL"):
                rate, regime = self.PS, "Prélèvements sociaux 18,6 % à la sortie"
            elif typ == "PER":
                regime, note = "Dépend de la sortie (capital ou rente)", "Non estimé"
            impot = None
            if gain is not None:
                g = max(0.0, gain)
                if typ == "Assurance-vie" and age is not None and age >= 8:
                    impot = g * self.PS_AV + max(0.0, g - self.AV_ABATTEMENT) * self.IR_AV8
                elif rate is not None:
                    impot = g * rate
            elif rate == 0.0:
                impot = 0.0
            elif rate is not None:
                note = "Plus-value inconnue : compte suivi par soldes"
            rows.append({"id": a.id, "compte": a.nom, "type": typ, "valeur": _r(v), "plus_value": _r(gain),
                         "regime": regime, "taux": _r(rate * 100, 1) if rate is not None else None,
                         "impot": _r(impot), "net": _r(v - impot) if impot is not None else None, "note": note})
        rows.sort(key=lambda r: -(r["impot"] or 0))
        known = [r for r in rows if r["impot"] is not None]
        tot_v = sum(r["valeur"] for r in rows)
        tot_i = sum(r["impot"] for r in known)
        return {"valeur": _r(tot_v), "impot": _r(tot_i), "net": _r(tot_v - tot_i),
                "taux_moyen": _r(tot_i / sum(r["valeur"] for r in known) * 100) if known and sum(r["valeur"] for r in known) else None,
                "non_estime": len(rows) - len(known), "comptes": rows}

    # ------------------------------------------------------------------ rééquilibrage
    def rebalance(self, versement: float | None = None) -> dict:
        """Écart à l'allocation cible et répartition du prochain versement, sans rien vendre.

        Le versement comble d'abord les classes sous leur cible ; s'il en reste, il suit la cible."""
        tg = self.t.get("allocation_cible")
        targets: dict[str, float] = {}
        if tg is not None and len(tg):
            labels = {v.lower(): v for v in CLASS_LABEL.values()} | {"liquidités": "Liquidités", "livrets": "Livrets"}
            for r in tg.to_dict("records"):
                raw = str(r.get("classe") or "").strip()
                if not raw or r.get("part_cible") is None or pd.isna(r.get("part_cible")):
                    continue
                k = CLASS_LABEL.get(raw.lower()) or labels.get(raw.lower()) or raw
                targets[k] = targets.get(k, 0.0) + float(r["part_cible"])
        obj = self.t.get("objectifs", pd.DataFrame())
        planned = float(pd.to_numeric(obj.get("versement_mensuel", pd.Series(dtype=float)), errors="coerce").fillna(0).sum()) if len(obj) else 0.0
        if versement is None:
            versement = planned if planned > 0 else (self.hyp_num("solde_mensuel_prevu", 0.0) or 0.0)
        if self.cible:                            # choix fait dans l'app
            targets = {k: float(v) for k, v in self.cible.items() if v and float(v) > 0}
        cur = {r["nom"]: float(r["valeur"]) for r in self.allocation()["classes"] if r["valeur"] and r["valeur"] > 0}
        total = sum(cur.values())
        if not targets:
            return {"cible_definie": False, "versement": _r(versement), "total": _r(total),
                    "lignes": [{"classe": k, "part": _r(v / total * 100, 1), "cible": None} for k, v in sorted(cur.items(), key=lambda x: -x[1])]}
        s_t = sum(targets.values())
        note = None
        if abs(s_t - 1) > 0.005:
            note = f"Les parts cibles font {s_t * 100:.0f} % : elles sont ramenées à 100 %."
            targets = {k: v / s_t for k, v in targets.items()}
        after = total + versement
        keys = sorted(targets, key=lambda k: -targets[k]) + sorted((k for k in cur if k not in targets), key=lambda k: -cur[k])
        gaps = {k: max(0.0, targets.get(k, 0.0) * after - cur.get(k, 0.0)) for k in keys}
        G = sum(gaps.values())
        if G >= versement and G > 0:
            put = {k: versement * gaps[k] / G for k in keys}
        else:
            put = {k: gaps[k] + (versement - G) * targets.get(k, 0.0) for k in keys}
        rows = []
        for k in keys:
            c = cur.get(k, 0.0)
            part = c / total * 100 if total else 0.0
            cible = targets.get(k, 0.0) * 100
            rows.append({"classe": k, "valeur": _r(c), "part": _r(part, 1), "cible": _r(cible, 1), "ecart": _r(part - cible, 1),
                         "a_placer": _r(put[k]), "part_apres": _r((c + put[k]) / after * 100, 1) if after else None})
        return {"cible_definie": True, "versement": _r(versement), "total": _r(total), "note": note,
                "ecart_max": _r(max(abs(r["ecart"]) for r in rows), 1) if rows else None, "lignes": rows}

    def credits(self) -> list[dict]:
        out = []
        cr = self.t.get("credits", pd.DataFrame())
        for r in cr.to_dict("records"):
            out.append({"id_compte": r["id_compte"], "montant": r["montant"], "taux": r["taux"],
                        "duree_mois": r["duree_mois"],
                        "crd": _r(credit_crd(r["montant"], r["taux"], int(r["duree_mois"]), r["date_debut"], self.today)),
                        "lignes": credit_schedule(r["montant"], r["taux"], int(r["duree_mois"]), r["date_debut"])})
        return out
