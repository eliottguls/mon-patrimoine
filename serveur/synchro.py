"""Lance la synchronisation des banques aux heures de HEURES (ex. 07:30,19:30), via l'API de Braquet."""
import datetime as dt
import json
import os
import time
import urllib.error
import urllib.request

URL = os.environ.get("URL_SYNCHRO", "http://127.0.0.1:8765/api/banque/synchro")


def prochaine(now: dt.datetime, heures: list[dt.time]) -> dt.datetime:
    jours = (now.date(), now.date() + dt.timedelta(days=1))
    return min(t for j in jours for h in heures if (t := dt.datetime.combine(j, h)) > now)


def synchro() -> str:
    try:
        with urllib.request.urlopen(urllib.request.Request(URL, method="POST"), timeout=900) as r:
            res = json.load(r)
    except urllib.error.HTTPError as exc:
        return f"ÉCHEC {exc.code} : {exc.read().decode(errors='replace')[:300]}"
    except (OSError, ValueError) as exc:
        return f"ÉCHEC : {exc}"
    err = len(res.get("erreurs") or [])
    ok = (res.get("import") or {}).get("ok")
    etat = "ok" if ok and not err else "ÉCHEC PARTIEL"
    return f"{etat} : {res.get('comptes')} compte(s), {res.get('mouvements')} mouvement(s) nouveau(x), {err} erreur(s), import {'ok' if ok else 'refusé'}"


def main() -> None:
    heures = [dt.time.fromisoformat(h.strip()) for h in os.environ.get("HEURES", "07:30,19:30").split(",")]
    while True:
        cible = prochaine(dt.datetime.now(), heures)
        print(f"Prochaine synchro : {cible:%d/%m/%Y %H:%M}", flush=True)
        while (reste := (cible - dt.datetime.now()).total_seconds()) > 0:
            time.sleep(min(reste, 60))
        print(f"{dt.datetime.now():%d/%m/%Y %H:%M} {synchro()}", flush=True)


if __name__ == "__main__":
    main()
