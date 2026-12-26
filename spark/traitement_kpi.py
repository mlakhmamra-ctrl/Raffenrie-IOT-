"""Streaming : Kafka -> mesures, erreurs, alertes par seuils, prédictions IA et KPI."""
import logging
import os
import time
from contextlib import closing

import psycopg2
import requests
from psycopg2.extras import execute_values
from pyspark.ml import PipelineModel
from pyspark.sql import SparkSession
from pyspark.sql import functions as F
from pyspark.sql.types import IntegerType

import modeles
from transformations import (
    REGLES_DEFAUT,
    alertes_seuils,
    decoder,
    fenetres_ml,
    kpis,
    valides,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logging.getLogger("py4j").setLevel(logging.WARNING)
log = logging.getLogger("streaming")

DB = {
    "host": os.getenv("DB_HOST", "timescaledb"),
    "dbname": os.getenv("DB_NAME", "iotdb"),
    "user": os.getenv("DB_USER"),
    "password": os.getenv("DB_PASS"),
}
CHECKPOINTS = os.getenv("CHECKPOINT_DIR", "/data/checkpoints")
MAX_ERREURS_PAR_LOT = 500

# pyspark.ml.functions.vector_to_array ferait la même chose mais impose pandas.
pourcentage = F.udf(lambda v: int(round(float(v[1]) * 100)), IntegerType())


def ecrire(df, table):
    (
        df.write.format("jdbc")
        .option("url", f"jdbc:postgresql://{DB['host']}:5432/{DB['dbname']}")
        .option("dbtable", table)
        .option("user", DB["user"])
        .option("password", DB["password"])
        .option("driver", "org.postgresql.Driver")
        .mode("append")
        .save()
    )


def lire_regles():
    """Seuils en base ; valeurs par défaut si elle ne répond pas."""
    try:
        with closing(psycopg2.connect(connect_timeout=5, **DB)) as conn, conn.cursor() as cur:
            cur.execute("SELECT type_capteur, seuil_critique, seuil_prevention FROM alert_rules")
            lues = {t: {"critique": c, "prevention": p} for t, c, p in cur.fetchall()}
            return {**REGLES_DEFAUT, **lues}
    except psycopg2.Error as e:
        log.error("Lecture des règles impossible, seuils par défaut utilisés : %s", e)
        return REGLES_DEFAUT


def journaliser_erreurs(decode):
    lignes = decode.filter("erreur IS NOT NULL").select("erreur", "raw").limit(MAX_ERREURS_PAR_LOT)
    # PostgreSQL refuse le caractère NUL dans un texte.
    lignes = [
        ("spark-streaming", x.erreur, (x.raw or "")[:2000].replace("\x00", ""))
        for x in lignes.collect()
    ]
    if not lignes:
        return
    with closing(psycopg2.connect(connect_timeout=5, **DB)) as conn, conn, conn.cursor() as cur:
        execute_values(
            cur, "INSERT INTO error_logs (service, error_message, raw_data) VALUES %s", lignes
        )
    log.warning("%d message(s) rejeté(s)", len(lignes))


def traiter_mesures(lot, _id):
    lot.persist()
    try:
        journaliser_erreurs(lot)
        mesures = valides(lot)
        ecrire(mesures, "mesures_filtrees")
        ecrire(alertes_seuils(mesures, lire_regles()), "predictions_ia")
    finally:
        lot.unpersist()


class Notificateur:
    """Un e-mail par machine et par période, pas un toutes les cinq secondes."""

    def __init__(self, delai=300):
        self.delai, self.derniers = delai, {}

    def envoyer(self, machine_id, message):
        maintenant = time.monotonic()
        if maintenant - self.derniers.get(machine_id, float("-inf")) < self.delai:
            return
        try:
            requests.post(
                os.getenv("NOTIFY_URL", "http://webapp:8000/api/notify"),
                json={"machine_id": machine_id, "message": message, "severity": "CRITICAL"},
                headers={"X-Internal-Token": os.getenv("INTERNAL_API_TOKEN", "")},
                timeout=5,
            ).raise_for_status()
            self.derniers[machine_id] = maintenant
        except requests.RequestException as e:
            log.error("Notification pour %s non envoyée : %s", machine_id, e)


class Predicteur:
    """Applique le modèle courant et le recharge quand une version est publiée."""

    def __init__(self):
        self.version, self.modele, self.notificateur = None, None, Notificateur()

    def _actualiser(self):
        courant = modeles.lire_courant()
        if courant and courant["version"] != self.version:
            self.modele = PipelineModel.load(f"file://{modeles.RACINE}/{courant['version']}")
            self.version = courant["version"]
            log.info("Modèle %s chargé", self.version)

    def traiter(self, lot, _id):
        self._actualiser()
        if self.modele is None:
            log.warning("Aucun modèle publié : prédiction ignorée")
            return
        pannes = (
            self.modele.transform(lot)
            .filter("prediction = 1")
            .withColumn("proba", pourcentage("probability"))
            .withColumn("message", F.format_string("IA : panne imminente (%d %%)", "proba"))
            .select("timestamp", "machine_id", "temperature", "pression", "vibration", "message")
            .persist()
        )
        try:
            ecrire(pannes, "predictions_ml")
            for ligne in pannes.collect():
                self.notificateur.envoyer(ligne.machine_id, ligne.message)
        finally:
            pannes.unpersist()


def main():
    spark = (
        SparkSession.builder.appName("raffinerie-streaming")
        .config("spark.sql.shuffle.partitions", "2")
        .config("spark.sql.session.timeZone", "UTC")
        .getOrCreate()
    )
    kafka = (
        spark.readStream.format("kafka")
        .option("kafka.bootstrap.servers", os.getenv("KAFKA_HOST", "kafka:29092"))
        .option("subscribe", "sensor-data")
        .option("startingOffsets", "latest")
        .option("failOnDataLoss", "false")
        .load()
    )
    decode = decoder(kafka)
    mesures = valides(decode).withWatermark("timestamp", "10 seconds")

    def lancer(df, nom, fonction, periode):
        return (
            df.writeStream.queryName(nom)
            .foreachBatch(fonction)
            .trigger(processingTime=periode)
            .option("checkpointLocation", f"{CHECKPOINTS}/{nom}")
            .start()
        )

    lancer(decode, "mesures", traiter_mesures, "2 seconds")
    lancer(fenetres_ml(mesures), "ia", Predicteur().traiter, "5 seconds")
    lancer(kpis(mesures), "kpi", lambda lot, _id: ecrire(lot, "kpi_indicateurs"), "30 seconds")
    # Si un flux échoue, le programme s'arrête et Docker le relance depuis ses checkpoints.
    spark.streams.awaitAnyTermination()


if __name__ == "__main__":
    main()
