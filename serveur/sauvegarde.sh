#!/usr/bin/env bash
# Sauvegarde chiffrée de data/ : Braquet est arrêté quelques secondes pour que la base DuckDB soit cohérente.
# Usage : sauvegarde.sh <dossier data> <dossier des sauvegardes> <clé publique age1...>. Garde les 14 dernières.
# La clé privée age ne reste pas sur le serveur : sans elle, une archive est illisible.
set -euo pipefail
umask 077
data=$1; dest=$2; cle=$3
cd "$(dirname "$0")"
mkdir -p "$dest"
f="$dest/braquet-$(date +%Y%m%d-%H%M%S).tar.gz.age"
trap 'rm -f "$f.tmp"; docker compose start braquet >/dev/null' EXIT
docker compose stop -t 30 braquet >/dev/null
tar -C "$data" -cz . | age -r "$cle" -o "$f.tmp"
mv "$f.tmp" "$f"
ls -1t "$dest"/braquet-*.tar.gz.age | tail -n +15 | xargs -r rm --
echo "Sauvegarde : $f"
