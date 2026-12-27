"""Entraîne le modèle qui annonce une panne et en donne la cause probable.

Les données sont simulées. L'évaluation porte sur des machines absentes de
l'entraînement et compare le modèle aux seuils fixes. Un modèle insuffisant
n'est pas publié.
"""
import logging
import os
import random
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from statistics import median

from pyspark.ml import Pipeline
from pyspark.ml.classification import RandomForestClassifier
from pyspark.ml.feature import VectorAssembler
from pyspark.sql import SparkSession

import modeles
from physique import DEGRADATION, PANNE, PERIODE_S, TYPES_PANNE, Machine
from transformations import BAS, FEATURES, REGLES_DEFAUT, fenetres_ml, interpreter

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logging.getLogger("py4j").setLevel(logging.WARNING)
log = logging.getLogger("entrainement")

HORIZON_S = 120  # panne en cours ou à venir dans ce délai
PAS_S = 5
F1_MINIMUM = 0.80
ORIGINE = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _depasse(mesure, niveau):
    return any(
        mesure[t] < s[niveau] if t in BAS else mesure[t] > s[niveau]
        for t, s in REGLES_DEFAUT.items()
    )


def generer(nb_machines, cycles, graine=42):
    """Retourne les mesures brutes et, toutes les 5 s, la vérité terrain de chaque machine."""
    mesures, verites = [], []
    for m in range(nb_machines):
        machine = Machine(random.Random(graine * 100_003 + m))
        serie = [(machine.avancer(), machine.etat, machine.type_panne) for _ in range(cycles)]
        panne_a = [None] * cycles  # cycle de la prochaine panne
        prochaine = None
        for i in range(cycles - 1, -1, -1):
            if serie[i][1] == PANNE:
                prochaine = i
            panne_a[i] = prochaine

        for i, (valeurs, _, _) in enumerate(serie):
            t = ORIGINE + timedelta(seconds=i * PERIODE_S)
            mesures += [(m, str(m), capteur, v, t) for capteur, v in valeurs.items()]

        for fin in range(PAS_S, cycles * PERIODE_S, PAS_S):
            i = (fin - 1) // PERIODE_S  # dernière mesure de la fenêtre
            _, etat, type_panne = serie[i]
            # Une dégradation en fin de série n'a pas de panne connue : délai indéterminé.
            delai = (
                (panne_a[i] - i) * PERIODE_S
                if etat == DEGRADATION and panne_a[i] is not None
                else None
            )
            positif = etat == PANNE or (delai is not None and delai <= HORIZON_S)
            recentes = [serie[j][0] for j in range(max(0, i - 2), i + 1)]
            verites.append(
                {
                    "machine": m,
                    "t": fin,
                    "classe": TYPES_PANNE.index(type_panne) + 1 if positif else 0,
                    "etat": etat,
                    "delai": delai,
                    "panne": panne_a[i] if etat == DEGRADATION else None,
                    "critique": any(_depasse(x, "critique") for x in recentes),
                    "prevention": any(_depasse(x, "prevention") for x in recentes),
                }
            )
    return mesures, verites


def mesurer(lignes, colonne):
    """Qualité par fenêtre, puis par panne : c'est la seconde qui parle à un exploitant."""
    vp = sum(x[colonne] and x["classe"] > 0 for x in lignes)
    fp = sum(x[colonne] and x["classe"] == 0 for x in lignes)
    fn = sum(not x[colonne] and x["classe"] > 0 for x in lignes)
    precision, rappel = vp / max(vp + fp, 1), vp / max(vp + fn, 1)

    premieres, fausses = {}, 0
    par_machine = defaultdict(list)
    for x in sorted(lignes, key=lambda x: (x["machine"], x["t"])):
        par_machine[x["machine"]].append(x)
    for machine, serie in par_machine.items():
        precedente, fin_panne = False, float("-inf")
        for x in serie:
            if x["etat"] == PANNE:
                fin_panne = x["t"]
            if x["panne"] is not None:
                cle = (machine, x["panne"])
                premieres.setdefault(cle, None)
                if x[colonne] and premieres[cle] is None:
                    premieres[cle] = x["delai"]
            # Hors dégradation, et machine revenue au calme depuis 2 minutes.
            calme = x["etat"] not in (DEGRADATION, PANNE) and x["t"] - fin_panne > 120
            fausses += bool(x[colonne] and calme and not precedente)
            precedente = x[colonne]
    preavis = [d for d in premieres.values() if d is not None]
    return {
        "precision": round(precision, 4),
        "rappel": round(rappel, 4),
        "f1": round(2 * precision * rappel / max(precision + rappel, 1e-9), 4),
        "pannes": len(premieres),
        "pannes_annoncees_60s_avant": sum(d >= 60 for d in preavis),
        "preavis_median_s": median(preavis) if preavis else 0,
        "fausses_alertes": fausses,
    }


def entrainer(spark, nb_machines=48, cycles=2500):
    mesures, verites = generer(nb_machines, cycles)
    brut = spark.createDataFrame(
        mesures,
        "machine int, machine_id string, type_capteur string, valeur double, timestamp timestamp",
    )
    verite = spark.createDataFrame(
        [
            (str(m), ORIGINE + timedelta(seconds=t), m, t, classe)
            for m, t, classe in ((v["machine"], v["t"], v["classe"]) for v in verites)
        ],
        "machine_id string, timestamp timestamp, machine int, t int, label int",
    )
    donnees = fenetres_ml(brut).join(verite, ["machine_id", "timestamp"]).cache()
    # Séparation par machine : des fenêtres voisines ne se retrouvent jamais des deux côtés.
    limite = int(nb_machines * 0.75)
    apprentissage = donnees.filter(donnees.machine < limite)

    modele = Pipeline(
        stages=[
            VectorAssembler(inputCols=FEATURES, outputCol="features"),
            RandomForestClassifier(
                labelCol="label", featuresCol="features", numTrees=50, maxDepth=8, seed=42
            ),
        ]
    ).fit(apprentissage)

    par_cle = {(v["machine"], v["t"]): v for v in verites}
    lignes = [
        {**par_cle[(x.machine, x.t)], "alerte": x.alerte, "diagnostic": x.diagnostic}
        for x in interpreter(modele.transform(donnees.filter(donnees.machine >= limite)))
        .select("machine", "t", "alerte", "diagnostic")
        .collect()
    ]
    vraies = [x for x in lignes if x["alerte"] and x["classe"] > 0]
    justes = sum(TYPES_PANNE[x["classe"] - 1] == x["diagnostic"] for x in vraies)
    poids = modele.stages[-1].featureImportances.toArray()
    importance = zip(FEATURES, (round(float(x), 3) for x in poids))
    metriques = {
        "modele": mesurer(lignes, "alerte"),
        "reference_seuils_prevention": mesurer(lignes, "prevention"),
        "reference_seuils_critiques": mesurer(lignes, "critique"),
        "diagnostic_exact": round(justes / max(len(vraies), 1), 4),
        "importance": dict(sorted(importance, key=lambda x: -x[1])),
        "machines_test": nb_machines - limite,
        "fenetres_test": len(lignes),
        "horizon_s": HORIZON_S,
        "donnees": "simulées",
    }
    donnees.unpersist()
    return modele, metriques


def main():
    spark = (
        SparkSession.builder.appName("raffinerie-entrainement")
        .config("spark.sql.session.timeZone", "UTC")
        .config("spark.sql.shuffle.partitions", "4")
        .getOrCreate()
    )
    modele, metriques = entrainer(spark)
    log.info("Métriques : %s", metriques)
    if metriques["modele"]["f1"] < F1_MINIMUM:
        log.error("F1 inférieur à %.2f : modèle non publié", F1_MINIMUM)
        return 1
    version = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    os.makedirs(modeles.RACINE, exist_ok=True)
    modele.write().save(f"file://{modeles.RACINE}/{version}")
    modeles.publier(version, metriques, FEATURES)
    log.info("Modèle %s publié", version)
    try:
        if modeles.archiver_minio(version):
            log.info("Modèle archivé dans MinIO")
    except Exception:  # l'archive est secondaire : le modèle local est déjà actif
        log.exception("Archivage MinIO échoué")
    spark.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
