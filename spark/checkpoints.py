"""Répare les checkpoints laissés incomplets par un arrêt brutal.

Une coupure de courant peut laisser vides les derniers fichiers écrits : Spark
refuse alors de démarrer, indéfiniment. On revient au dernier lot sain. Rien n'est
supprimé : les fichiers écartés sont rangés dans `<racine>-ecartes/<date>/`.
"""
import json
import logging
import os
import shutil
from datetime import datetime, timezone

log = logging.getLogger("checkpoints")


def _sain(chemin):
    """Un journal Spark est une ligne de version, puis du JSON ou « - »."""
    try:
        with open(chemin, encoding="utf-8") as f:
            version, *lignes = f.read().splitlines()
        if not version.startswith("v") or not lignes:
            return False
        for ligne in lignes:
            if ligne != "-":
                json.loads(ligne)
        return True
    except (OSError, ValueError):
        return False


def _lots(dossier):
    if not os.path.isdir(dossier):
        return []
    return sorted(int(n) for n in os.listdir(dossier) if n.isdigit())


def _etat_abime(flux, reprise):
    """Vrai si l'état des fenêtres nécessaire au lot `reprise` contient un fichier vide."""
    for dossier, _, noms in os.walk(os.path.join(flux, "state")):
        for nom in noms:
            debut = nom.split(".")[0]
            if nom.startswith(".") or os.path.getsize(os.path.join(dossier, nom)):
                continue
            # Une version postérieure sera réécrite par le lot rejoué.
            if not debut.isdigit() or int(debut) <= reprise:
                return True
    return False


def _ecarter(chemin, racine, rebut):
    if os.path.exists(chemin):
        cible = os.path.join(rebut, os.path.relpath(chemin, racine))
        os.makedirs(os.path.dirname(cible), exist_ok=True)
        shutil.move(chemin, cible)


def reparer(racine, nom):
    """À appeler avant de lancer le flux. Retourne « sain », « repare » ou « reinitialise »."""
    flux = os.path.join(racine, nom)
    if not os.path.isdir(flux):
        return "sain"
    date = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
    rebut = os.path.join(f"{racine.rstrip('/')}-ecartes", date)
    offsets, commits = (os.path.join(flux, d) for d in ("offsets", "commits"))

    def premier_abime(dossier):
        return next((n for n in _lots(dossier) if not _sain(os.path.join(dossier, str(n)))), None)

    abimes = [n for n in (premier_abime(offsets), premier_abime(commits)) if n is not None]
    lots, valides = _lots(offsets), _lots(commits)
    if abimes:
        lots = [n for n in lots if n < min(abimes)]
        valides = [n for n in valides if n < min(abimes)]
        # Spark ne rejoue que le dernier lot : garder un offset de plus ferait sauter un lot.
        dernier = valides[-1] if valides else -1
        lots = [n for n in lots if n <= dernier + 1]

    metadata = os.path.join(flux, "metadata")
    irreparable = (
        (os.path.exists(metadata) and not os.path.getsize(metadata))
        or (abimes and not (lots and valides))
        # Le lot N lit la version N de l'état.
        or _etat_abime(flux, valides[-1] + 1 if valides else 0)
    )
    if irreparable:
        _ecarter(flux, racine, rebut)
        log.error("Checkpoint %s irréparable, écarté dans %s : reprise à neuf", nom, rebut)
        return "reinitialise"
    if not abimes:
        return "sain"

    for dossier, gardes in ((offsets, lots), (commits, valides)):
        for n in set(_lots(dossier)) - set(gardes):
            _ecarter(os.path.join(dossier, str(n)), racine, rebut)
            _ecarter(os.path.join(dossier, f".{n}.crc"), racine, rebut)
    log.warning("Checkpoint %s réparé, reprise après le lot %d", nom, valides[-1])
    return "repare"
