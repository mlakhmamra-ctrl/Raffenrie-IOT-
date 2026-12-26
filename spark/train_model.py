"""Entraîne le modèle qui annonce une panne avant le franchissement des seuils critiques.

Les données sont simulées. L'évaluation porte sur des machines absentes de
l'entraînement et compare le modèle aux seuils fixes. Un modèle insuffisant
n'est pas publié.
"""
import logging
import os
import random
import sys
from datetime import datetime, timezone

from pyspark.ml import Pipeline
from pyspark.ml.classification import RandomForestClassifier
from pyspark.ml.evaluation import BinaryClassificationEvaluator
from pyspark.ml.feature import VectorAssembler
from pyspark.sql import SparkSession
from pyspark.sql import functions as F

import modeles
from physique import DEGRADATION, PANNE, PERIODE_S, PLAGES, Machine
from transformations import FEATURES, REGLES_DEFAUT

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("entrainement")

HORIZON_S = 30  # on veut être prévenu au moins 30 s avant la panne
FENETRE_S = 5
F1_MINIMUM = 0.80


def generer(nb_machines, cycles, graine=42):
    """Lignes (machine, temperature, pression, vibration, label, avant_panne) par fenêtre de 5 s.

    label = 1 si la machine est en panne ou le sera dans moins de HORIZON_S.
    """
    lignes = []
    for m in range(nb_machines):
        machine = Machine(random.Random(graine * 100_003 + m))
        serie = [(machine.avancer(), machine.etat) for _ in range(cycles)]
        prochaine, delais = None, [None] * cycles
        for i in range(cycles - 1, -1, -1):
            if serie[i][1] == PANNE:
                prochaine = i
            delais[i] = None if prochaine is None else (prochaine - i) * PERIODE_S

        fenetres = {}
        for i in range(cycles):
            fenetres.setdefault(i * PERIODE_S // FENETRE_S, []).append(i)
        for indices in fenetres.values():
            i = indices[-1]
            etat = serie[i][1]
            imminente = etat == DEGRADATION and delais[i] is not None and delais[i] <= HORIZON_S
            moyennes = [sum(serie[j][0][t] for j in indices) / len(indices) for t in FEATURES]
            lignes.append((m, *moyennes, int(etat == PANNE or imminente), imminente))
    return lignes


def mesurer(predictions, colonne):
    """Précision, rappel et F1, plus le rappel sur les seules fenêtres d'avant-panne."""
    p, y = F.col(colonne) == 1, F.col("label") == 1
    r = predictions.agg(
        F.sum((p & y).cast("int")).alias("vp"),
        F.sum((p & ~y).cast("int")).alias("fp"),
        F.sum((~p & y).cast("int")).alias("fn"),
        F.sum((p & F.col("avant_panne")).cast("int")).alias("anticipees"),
        F.sum(F.col("avant_panne").cast("int")).alias("a_anticiper"),
    ).first()
    precision = r.vp / max(r.vp + r.fp, 1)
    rappel = r.vp / max(r.vp + r.fn, 1)
    return {
        "precision": round(precision, 4),
        "rappel": round(rappel, 4),
        "f1": round(2 * precision * rappel / max(precision + rappel, 1e-9), 4),
        "rappel_avant_panne": round(r.anticipees / max(r.a_anticiper, 1), 4),
    }


def regle_seuils(niveau):
    """Référence sans IA : 1 dès qu'un seul capteur franchit son seuil."""
    s = {t: v[niveau] for t, v in REGLES_DEFAUT.items()}
    return (
        (F.col("temperature") > s["temperature"])
        | (F.col("vibration") > s["vibration"])
        | (F.col("pression") < s["pression"])
    ).cast("int")


def entrainer(spark, nb_machines=60, cycles=1500):
    donnees = spark.createDataFrame(
        generer(nb_machines, cycles),
        "machine int, temperature double, pression double, vibration double, "
        "label int, avant_panne boolean",
    ).cache()
    # Séparation par machine : des fenêtres voisines ne se retrouvent jamais des deux côtés.
    limite = int(nb_machines * 0.8)
    apprentissage = donnees.filter(F.col("machine") < limite)
    test = donnees.filter(F.col("machine") >= limite)

    modele = Pipeline(
        stages=[
            VectorAssembler(inputCols=FEATURES, outputCol="features"),
            RandomForestClassifier(
                labelCol="label", featuresCol="features", numTrees=40, maxDepth=6, seed=42
            ),
        ]
    ).fit(apprentissage)

    predictions = (
        modele.transform(test)
        .withColumn("critique", regle_seuils("critique"))
        .withColumn("prevention", regle_seuils("prevention"))
        .cache()
    )
    metriques = {
        "modele": mesurer(predictions, "prediction"),
        "reference_seuils_critiques": mesurer(predictions, "critique"),
        "reference_seuils_prevention": mesurer(predictions, "prevention"),
        "auc_pr": round(
            BinaryClassificationEvaluator(labelCol="label", metricName="areaUnderPR").evaluate(
                predictions
            ),
            4,
        ),
        "importance": dict(
            zip(FEATURES, [round(float(x), 4) for x in modele.stages[-1].featureImportances])
        ),
        "fenetres_apprentissage": apprentissage.count(),
        "fenetres_test": test.count(),
        "horizon_s": HORIZON_S,
        "donnees": "simulées",
    }
    return modele, metriques


def main():
    assert set(FEATURES) == set(PLAGES)
    spark = SparkSession.builder.appName("raffinerie-entrainement").getOrCreate()
    modele, metriques = entrainer(spark)
    log.info("Métriques : %s", metriques)
    if metriques["modele"]["f1"] < F1_MINIMUM:
        log.error("F1 inférieur à %.2f : modèle non publié", F1_MINIMUM)
        return 1
    version = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    os.makedirs(modeles.RACINE, exist_ok=True)
    modele.write().save(f"file://{modeles.RACINE}/{version}")
    modeles.publier(version, metriques)
    log.info("Modèle %s publié", version)
    try:
        modeles.archiver_minio(version)
        log.info("Modèle archivé dans MinIO")
    except Exception:  # l'archive est secondaire : le modèle local est déjà actif
        log.exception("Archivage MinIO échoué")
    spark.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
