"""Prépare une COPIE du dossier data/ de Windows pour le serveur. À lancer sur le PC Windows, Braquet fermé.
L'original n'est jamais modifié.

    python serveur/preparer_data.py data C:/braquet-data-serveur

Le chemin Windows du classeur n'existe pas sous Linux : le classeur et son dossier « Relevés » sont donc copiés
dans data/, là où Braquet les cherche quand aucun chemin n'est enregistré.
"""
import json
import shutil
import sys
from pathlib import Path


def main(src: Path, dst: Path) -> int:
    if not (src / "patrimoine.duckdb").is_file():
        print(f"Pas de patrimoine.duckdb dans {src}."); return 1
    if dst.exists():
        print(f"{dst} existe déjà : choisis un dossier neuf."); return 1
    if (src / "patrimoine.duckdb.wal").exists():
        print("Braquet semble encore lancé (fichier .wal présent) : ferme-le puis relance."); return 1
    reglages = src / "settings.json"
    conf = json.loads(reglages.read_text(encoding="utf-8")) if reglages.is_file() else {}
    chemin = conf.pop("excel_path", None)
    classeur = Path(chemin) if chemin else None
    if classeur and not classeur.is_file():
        print(f"Classeur introuvable : {classeur}. Réimporte-le dans Braquet, puis relance."); return 1
    releves = classeur.parent / "Relevés" if classeur else None
    fichiers = [f for f in releves.rglob("*") if f.is_file()] if releves and releves.is_dir() else []
    conflits = [f for f in fichiers if (d := src / "releves" / f.relative_to(releves)).exists()
                and d.read_bytes() != f.read_bytes()]
    if conflits:
        print("Mêmes noms mais contenus différents, à trier avant :", *conflits, sep="\n  "); return 1
    shutil.copytree(src, dst)
    if classeur:
        shutil.copy2(classeur, dst / "dernier_import.xlsx")
    for f in fichiers:
        d = dst / "releves" / f.relative_to(releves)
        d.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, d)
    if reglages.is_file():
        (dst / "settings.json").write_text(json.dumps(conf, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Copie prête : {dst} ({len(fichiers)} relevé(s) ajouté(s))"); return 0


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print(__doc__); sys.exit(2)
    sys.exit(main(Path(sys.argv[1]), Path(sys.argv[2])))
