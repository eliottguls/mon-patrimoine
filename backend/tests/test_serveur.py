"""Fichiers du serveur : copie des données de Windows et heures de synchronisation."""
import datetime as dt
import importlib.util
import json
from pathlib import Path

SERVEUR = Path(__file__).resolve().parents[2] / "serveur"


def charge(nom):
    spec = importlib.util.spec_from_file_location(nom, SERVEUR / f"{nom}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def source(tmp_path):
    data, docs = tmp_path / "data", tmp_path / "docs"
    (data / "releves" / "pea").mkdir(parents=True)
    (docs / "Relevés" / "livret").mkdir(parents=True)
    (data / "patrimoine.duckdb").write_bytes(b"base")
    (docs / "classeur.xlsx").write_bytes(b"classeur")
    (docs / "Relevés" / "livret" / "a.csv").write_text("x")
    (data / "settings.json").write_text(json.dumps({"excel_path": str(docs / "classeur.xlsx"), "banque": {"app_id": "1"}}))
    return data, docs


def test_copie_sans_chemin_windows(tmp_path):
    data, _ = source(tmp_path)
    avant = (data / "settings.json").read_text()
    dst = tmp_path / "copie"
    assert charge("preparer_data").main(data, dst) == 0
    assert json.loads((dst / "settings.json").read_text()) == {"banque": {"app_id": "1"}}
    assert (dst / "dernier_import.xlsx").read_bytes() == b"classeur"
    assert (dst / "releves" / "livret" / "a.csv").is_file()
    assert (data / "settings.json").read_text() == avant and not (data / "releves" / "livret").exists()


def test_copie_refusee(tmp_path):
    data, docs = source(tmp_path)
    prep = charge("preparer_data")
    (data / "patrimoine.duckdb.wal").write_bytes(b"")
    assert prep.main(data, tmp_path / "c1") == 1          # Braquet encore lancé
    (data / "patrimoine.duckdb.wal").unlink()
    (data / "releves" / "livret").mkdir()
    (data / "releves" / "livret" / "a.csv").write_text("autre")
    assert prep.main(data, tmp_path / "c2") == 1          # deux fichiers différents du même nom
    (docs / "classeur.xlsx").unlink()
    assert prep.main(data, tmp_path / "c3") == 1          # classeur introuvable
    assert not any((tmp_path / c).exists() for c in ("c1", "c2", "c3"))


def test_prochaine_synchro():
    f = charge("synchro").prochaine
    h = [dt.time(7, 30), dt.time(19, 30)]
    assert f(dt.datetime(2026, 12, 31, 7, 30), h) == dt.datetime(2026, 12, 31, 19, 30)
    assert f(dt.datetime(2026, 12, 31, 20, 0), h) == dt.datetime(2027, 1, 1, 7, 30)
