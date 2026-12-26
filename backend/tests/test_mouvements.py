"""Recherche dans les mouvements et classement de plusieurs paiements à la fois."""
import datetime as dt

import pytest
from fastapi.testclient import TestClient

from app import budget_prevu as bp
from app.engine import Engine
from tests.test_engine import tables

D = dt.date


def moteur():
    mv = [("2025-03-02", "A", "CARTE 01/03 LeBonCoin Paris", -452.69), ("2026-02-10", "A", "VIR LBC payout", 475.0),
          ("2026-02-11", "B", "Café de l'Été", -4.5), ("2026-02-12", "A", "CARTE FNAC 4", -452.0),
          ("2026-02-15", "A", "vers mon livret", -100.0)]
    return Engine(tables(comptes=[{"id_compte": "A", "nom": "Courant", "type": "Compte courant"}, {"id_compte": "B", "nom": "Carte", "type": "Compte courant"}],
                         mouvements=[{"date": D.fromisoformat(d), "id_compte": c, "libelle": x, "montant": m} for d, c, x, m in mv],
                         regles=[{"mot_cle": "vers mon livret", "categorie": "Virement interne", "sous_categorie": None}]),
                  {}, today=D(2026, 3, 1))


def libelles(r):
    return [o["libelle"] for o in r["operations"]]


def test_search_ignores_case_and_accents_and_needs_every_word():
    e = moteur()
    assert libelles(e.movements("cafe ETE")) == ["Café de l'Été"]
    assert libelles(e.movements("leboncoin paris")) == ["CARTE 01/03 LeBonCoin Paris"]
    assert e.movements("cafe paris")["nombre"] == 0 and e.movements("cafe paris")["du"] is None


def test_search_by_amount():
    e = moteur()
    assert len(libelles(e.movements("452"))) == 2                       # les centimes ne comptent pas
    assert libelles(e.movements("452,69")) == ["CARTE 01/03 LeBonCoin Paris"]
    assert libelles(e.movements("452,00")) == ["CARTE FNAC 4"] and libelles(e.movements("4.5")) == ["Café de l'Été"]


def test_totals_leave_own_transfers_out_and_cover_hidden_rows():
    r = moteur().movements(limite=1)
    assert r["nombre"] == 5 and len(r["operations"]) == 1 and r["internes"] == 1
    assert r["sorti"] == pytest.approx(909.19) and r["entre"] == 475
    assert (r["du"], r["au"]) == ("2025-03-02", "2026-02-15")


def test_filters():
    e = moteur()
    assert e.movements(compte="B")["nombre"] == 1 and e.movements(periode="2025")["nombre"] == 1
    assert e.movements(periode="12m")["nombre"] == 5 and e.movements(categorie="Virement interne")["nombre"] == 1
    assert e.movements(compte="B")["annees"] == ["2026", "2025"]        # les choix ne disparaissent pas avec un filtre


def test_batch_and_undo():
    c = {"postes": [], "regles": [], "exceptions": [{"date": "2026-01-01", "libelle": "X", "montant": -1.0, "categorie": "A", "poste": "a"}]}
    debut = bp.exceptions(c)
    vise = {"categorie": "Investissement", "poste": "Achat-revente"}
    avant = bp.classer_lot(c, [{"date": "2026-01-01", "libelle": "X", "montant": -1.0, **vise}, {"date": "2026-01-02", "libelle": "Y", "montant": 5, **vise}])
    assert set(bp.exceptions(c).values()) == {("Investissement", "Achat-revente")} and len(c["exceptions"]) == 2 and c["regles"] == []
    bp.classer_lot(c, avant)
    assert bp.exceptions(c) == debut


def test_api_refuses_unknown_line_and_writes_nothing(tmp_path, monkeypatch):
    from app import db, main
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    bp.save(tmp_path / "budget.json", bp.validate({"postes": [{"categorie": "A", "poste": "a"}], "lieux": [{"nom": "Ici"}]}))
    api = TestClient(main.app)
    m = {"date": "2026-01-02", "libelle": "Y", "montant": 5}
    r = api.post("/api/budget/lot", json={"choix": [{**m, "categorie": "A", "poste": "a"}, {**m, "categorie": "A", "poste": "z"}]})
    assert r.status_code == 400 and bp.load(tmp_path / "budget.json")["exceptions"] == []
    r = api.post("/api/budget/lot", json={"choix": [{**m, "categorie": "A", "poste": "a"}]})
    assert r.json()["avant"] == [{**m, "montant": 5.0, "categorie": None, "poste": None}]
    assert len(bp.load(tmp_path / "budget.json")["exceptions"]) == 1
