"""Évalue la méthode sur une vraie pompe : le banc d'essai public SKAB.

SKAB (Skoltech Anomaly Benchmark, GPL-3.0) : https://github.com/waico/SKAB
34 essais d'environ 20 minutes sur UN banc : vanne fermée, fuite, cavitation,
déséquilibre du rotor. Les données ne sont pas redistribuées dans ce dépôt.

Mêmes fenêtres, mêmes variables et même Random Forest que le système. Les essais
de test ne sont jamais dans l'apprentissage. SKAB signale une anomalie EN COURS :
cette évaluation mesure la détection, pas l'annonce à l'avance.

Usage : spark-submit evaluer_reel.py <dossier data de SKAB>
"""
import csv
import glob
import json
import os
import sys
from bisect import bisect_right
from datetime import datetime, timedelta, timezone
from statistics import mean, stdev

from pyspark.ml import Pipeline
from pyspark.ml.classification import RandomForestClassifier
from pyspark.ml.feature import VectorAssembler
from pyspark.sql import SparkSession

from transformations import CAPTEURS as AVEC_DEBIT
from transformations import SEUIL_RISQUE, fenetres_ml, variables

COLONNES = {
    "temperature": "Temperature",
    "pression": "Pressure",
    "vibration": "Accelerometer1RMS",
    "debit": "Volume Flow RateRMS",
}
SANS_DEBIT = [c for c in AVEC_DEBIT if c != "debit"]  # mesure ce que le débit apporte
PLIS = 5
CALIBRAGE_S = 60  # début d'essai, toujours normal, qui sert de référence


def lire(dossier):
    """Retourne les mesures et, par essai, les instants triés avec leur étiquette."""
    mesures, verites = [], {}
    for chemin in sorted(glob.glob(os.path.join(dossier, "*", "*.csv"))):
        essai = "/".join(chemin.replace(os.sep, "/").split("/")[-2:])
        if essai.startswith("anomaly-free"):
            continue
        with open(chemin, encoding="utf-8") as f:
            lignes = list(csv.DictReader(f, delimiter=";"))
        verites[essai] = []
        for x in lignes:
            t = datetime.strptime(x["datetime"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
            verites[essai].append((t, int(float(x["anomaly"]))))
            mesures += [(essai, c, float(x[k]), t) for c, k in COLONNES.items()]
        verites[essai].sort()
    return mesures, verites


def etiqueter(fenetres, verites):
    """Étiquette d'une fenêtre : état à sa dernière mesure, comme à l'entraînement."""
    lignes = []
    for x in fenetres:
        serie = verites[x["machine_id"]]
        fin = x["timestamp"].replace(tzinfo=timezone.utc)
        i = bisect_right(serie, (fin - timedelta(seconds=1), 2)) - 1
        if i >= 0:
            lignes.append({**x, "timestamp": fin, "label": serie[i][1]})
    return lignes


def calibrer(lignes, verites, capteurs):
    """Exprime chaque niveau en écart au début de l'essai."""
    resultat = []
    for essai, serie in verites.items():
        du_run = [x for x in lignes if x["machine_id"] == essai]
        limite = serie[0][0] + timedelta(seconds=CALIBRAGE_S)
        debut = [x for x in du_run if x["timestamp"] <= limite]
        if not debut:
            raise ValueError(f"Pas de fenêtre de calibrage pour {essai}")
        base = {c: mean(x[c] for x in debut) for c in capteurs}
        for x in du_run:
            if x["timestamp"] > limite:
                resultat.append({**x, **{c: x[c] - base[c] for c in capteurs}})
    return resultat


def scores(paires):
    vp = sum(p and y for p, y in paires)
    fp = sum(p and not y for p, y in paires)
    fn = sum(y and not p for p, y in paires)
    vn = len(paires) - vp - fp - fn
    return {
        "precision": round(vp / max(vp + fp, 1), 3),
        "rappel": round(vp / max(vp + fn, 1), 3),
        "f1": round(2 * vp / max(2 * vp + fp + fn, 1), 3),
        "taux_fausses_alertes": round(fp / max(fp + vn, 1), 3),
    }


def evaluer(spark, lignes, capteurs):
    """Validation croisée par essai : chaque essai est testé une fois, jamais appris avant."""
    essais = sorted({x["machine_id"] for x in lignes})
    pli = {e: i % PLIS for i, e in enumerate(essais)}
    entrees = variables(capteurs)
    colonnes = ["machine_id", "label", *entrees]
    df = spark.createDataFrame(
        [(pli[x["machine_id"]], *(x[c] for c in colonnes)) for x in lignes],
        "pli int, machine_id string, label int, " + ", ".join(f"{f} double" for f in entrees),
    ).cache()
    foret, seuils = [], []
    for k in range(PLIS):
        modele = Pipeline(
            stages=[
                VectorAssembler(inputCols=entrees, outputCol="features"),
                RandomForestClassifier(numTrees=50, maxDepth=8, seed=42),
            ]
        ).fit(df.filter(df.pli != k))
        sortie = modele.transform(df.filter(df.pli == k)).select("probability", "label").collect()
        foret += [(x.probability[1] >= SEUIL_RISQUE, x.label == 1) for x in sortie]
        # Référence simple : moyenne ± 3 écarts types de la marche normale.
        normales = [x for x in lignes if pli[x["machine_id"]] != k and not x["label"]]
        bornes = {c: (mean(v), 3 * stdev(v)) for c in capteurs for v in [[x[c] for x in normales]]}
        seuils += [
            (any(abs(x[c] - m) > e for c, (m, e) in bornes.items()), x["label"] == 1)
            for x in lignes
            if pli[x["machine_id"]] == k
        ]
    df.unpersist()
    return {
        "random_forest": scores(foret),
        "seuils_3_sigmas": scores(seuils),
        "toujours_alerter": scores([(True, y) for _, y in foret]),
    }


def main(dossier):
    spark = (
        SparkSession.builder.appName("evaluation-reelle")
        .config("spark.sql.session.timeZone", "UTC")
        .config("spark.sql.shuffle.partitions", "4")
        .getOrCreate()
    )
    mesures, verites = lire(dossier)
    brut = spark.createDataFrame(
        mesures, "machine_id string, type_capteur string, valeur double, timestamp timestamp"
    )
    fenetres = [x.asDict() for x in fenetres_ml(brut, AVEC_DEBIT).collect()]
    lignes = etiqueter(fenetres, verites)
    resultat = {
        "essais": len(verites),
        "fenetres": len(lignes),
        "part_anormale": round(mean(x["label"] for x in lignes), 3),
        "valeurs_brutes": evaluer(spark, lignes, SANS_DEBIT),
        "ecart_au_demarrage": evaluer(
            spark, calibrer(lignes, verites, SANS_DEBIT), SANS_DEBIT
        ),
        "avec_debit": evaluer(spark, calibrer(lignes, verites, AVEC_DEBIT), AVEC_DEBIT),
    }
    print("RESULTAT " + json.dumps(resultat, ensure_ascii=False, indent=2))
    spark.stop()


if __name__ == "__main__":
    main(sys.argv[1])
