#!/bin/sh
# Sauvegarde la base chaque jour. Avec « une-fois » : une seule sauvegarde, puis fin.
set -u
dossier=/sauvegardes
umask 077

sauvegarder() {
    nom="$PGDATABASE-$(date -u +%Y%m%dT%H%M%SZ).dump"
    # Nom provisoire : un fichier incomplet n'est jamais pris pour une sauvegarde.
    # pg_dump avertit de clés circulaires dans le catalogue TimescaleDB : sans effet ici.
    pg_dump -Fc -f "$dossier/.en-cours" 2>/tmp/erreurs &&
        pg_restore -l "$dossier/.en-cours" >/dev/null &&
        mv "$dossier/.en-cours" "$dossier/$nom" || {
        cat /tmp/erreurs
        echo "ÉCHEC de la sauvegarde"
        return 1
    }
    octets=$(stat -c %s "$dossier/$nom")
    psql -q -c "INSERT INTO sauvegardes (fichier, octets) VALUES ('$nom', $octets)" || return 1
    # Seulement après une réussite : on ne supprime jamais les anciennes sans en avoir une neuve.
    find "$dossier" -name "$PGDATABASE-*.dump" -mtime "+${SAUVEGARDE_JOURS:-14}" -delete
    echo "Sauvegarde $nom ($octets octets)"
}

if [ "${1:-}" = "une-fois" ]; then
    sauvegarder
    exit
fi
while true; do
    # Un redémarrage ne crée pas de copie de plus si la dernière a moins de 23 heures.
    if [ -n "$(find "$dossier" -name "$PGDATABASE-*.dump" -mmin -1380)" ]; then
        sleep 600
    elif ! sauvegarder; then
        sleep 600
    fi
done
