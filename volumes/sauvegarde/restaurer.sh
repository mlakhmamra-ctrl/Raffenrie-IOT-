#!/bin/sh
# Restaure une sauvegarde dans une NOUVELLE base. La base en service n'est jamais modifiée.
# Usage : restaurer.sh <fichier> <nouvelle base>
set -eu
[ $# -eq 2 ] || { echo "Usage : restaurer.sh <fichier> <nouvelle base>"; ls -1 /sauvegardes; exit 1; }
fichier="/sauvegardes/$1"
base="$2"
[ -f "$fichier" ] || { echo "Fichier introuvable : $1"; exit 1; }
createdb "$base" # échoue si elle existe déjà
psql -q -d "$base" -v ON_ERROR_STOP=1 -c "CREATE EXTENSION IF NOT EXISTS timescaledb"
psql -q -d "$base" -v ON_ERROR_STOP=1 -c "SELECT timescaledb_pre_restore()" >/dev/null
pg_restore -d "$base" --no-owner "$fichier" || echo "pg_restore a signalé des avertissements"
psql -q -d "$base" -v ON_ERROR_STOP=1 -c "SELECT timescaledb_post_restore()" >/dev/null
psql -d "$base" -v ON_ERROR_STOP=1 -c "SELECT count(*) AS mesures, max(timestamp) AS derniere FROM mesures_filtrees"
echo "Base $base prête. Pour l'utiliser : DB_NAME=$base dans .env, puis docker compose up -d"
