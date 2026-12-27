"""Streaming : Kafka -> mesures, erreurs, alertes par seuils, prédictions IA et KPI."""
import logging
import os
import time
from contextlib import closing
from functools import partial

import psycopg2
import requests
from psycopg2.extras import execute_values
from pyspark.ml import PipelineModel
from pyspark.sql import SparkSession
from pyspark.sql import functions as F

import checkpoints
import modeles
from transformations import (
    CAPTEURS,
    FEATURES,
    REGLES_DEFAUT,
    alertes_seuils,
    decoder,
    fenetres_ml,
    interpreter,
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
SIMULATION = os.getenv("SIMULATION", "1") == "1"
CAUSES = {"palier": "usure de palier", "fuite": "fuite", "cavitation": "cavitation"}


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


class Reglages:
    """Seuils et machines en maintenance. Si la base ne répond pas, garde les derniers connus."""

    def __init__(self):
        self.regles, self.particuliers, self.maintenance = REGLES_DEFAUT, [], []

    def actualiser(self):
        try:
            with closing(psycopg2.connect(connect_timeout=5, **DB)) as c, c.cursor() as cur:
                cur.execute(
                    "SELECT type_capteur, seuil_critique, seuil_prevention FROM alert_rules"
                )
                lues = {t: {"critique": k, "prevention": p} for t, k, p in cur.fetchall()}
                cur.execute(
                    "SELECT machine_id, type_capteur, seuil_critique, seuil_prevention "
                    "FROM seuils_machine"
                )
                particuliers = cur.fetchall()
                cur.execute("SELECT machine_id FROM maintenance")
                maintenance = [m for (m,) in cur.fetchall()]
        except psycopg2.Error as e:
            log.error("Lecture des réglages impossible, derniers connus utilisés : %s", e)
            return
        self.regles = {**REGLES_DEFAUT, **lues}
        self.particuliers, self.maintenance = particuliers, maintenance

    def surveillees(self, df):
        """Retire les machines en maintenance : leurs mesures restent, pas leurs alarmes."""
        return df.filter(~F.col("machine_id").isin(self.maintenance)) if self.maintenance else df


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


def notifier_critiques(alertes, notificateur):
    """Un seuil critique franchi est signalé même si le modèle n'a rien vu."""
    critiques = alertes.filter(F.col("prediction_panne").startswith("ALERTE"))
    for x in critiques.dropDuplicates(["machine_id", "type_capteur"]).collect():
        message = f"{x.prediction_panne} ({x.valeur:.2f})"
        notificateur.envoyer(x.machine_id, message, source=x.type_capteur)


def traiter_mesures(lot, _id, notificateur, reglages):
    lot.persist()
    try:
        journaliser_erreurs(lot)
        mesures = valides(lot)
        ecrire(mesures, "mesures_filtrees")
        reglages.actualiser()
        alertes = alertes_seuils(
            reglages.surveillees(mesures), reglages.regles, reglages.particuliers
        ).persist()
        ecrire(alertes, "predictions_ia")
        notifier_critiques(alertes, notificateur)
        alertes.unpersist()
    finally:
        lot.unpersist()


class Notificateur:
    """Un e-mail par machine, par source et par période : pas de rafale."""

    def __init__(self, delai=300):
        self.delai, self.derniers = delai, {}

    def envoyer(self, machine_id, message, source="ia"):
        cle = (machine_id, source)
        maintenant = time.monotonic()
        if maintenant - self.derniers.get(cle, float("-inf")) < self.delai:
            return
        try:
            requests.post(
                os.getenv("NOTIFY_URL", "http://webapp:8000/api/notify"),
                json={
                    "machine_id": machine_id,
                    "message": message,
                    "severity": "CRITICAL",
                    "source": source,
                },
                headers={"X-Internal-Token": os.getenv("INTERNAL_API_TOKEN", "")},
                timeout=5,
            ).raise_for_status()
            self.derniers[cle] = maintenant
        except requests.RequestException as e:
            log.error("Notification pour %s non envoyée : %s", machine_id, e)


class Predicteur:
    """Applique le modèle courant et le recharge quand une version est publiée."""

    def __init__(self, notificateur, reglages):
        self.version, self.modele = None, None
        self.notificateur, self.reglages = notificateur, reglages

    def _actualiser(self):
        courant = modeles.lire_courant()
        if not courant or courant["version"] == self.version:
            return
        self.version, self.modele = courant["version"], None
        if courant.get("features") != FEATURES:
            log.warning("Modèle %s incompatible : relancer spark-train", self.version)
        elif not SIMULATION and courant["metriques"].get("donnees") == "simulées":
            log.warning("Modèle appris sur simulation : désactivé pour des capteurs réels")
        else:
            self.modele = PipelineModel.load(f"file://{modeles.RACINE}/{courant['version']}")
            log.info("Modèle %s chargé", self.version)

    def traiter(self, lot, _id):
        # Lire le lot en entier, même sans modèle : Spark n'enregistre l'état des
        # fenêtres que pour les données lues, et le lot suivant en dépend.
        lot.persist()
        try:
            lot.count()
            self._actualiser()
            if self.modele is not None:
                self._predire(lot)
        finally:
            lot.unpersist()

    def _predire(self, lot):
        cause = F.create_map(*[F.lit(x) for paire in CAUSES.items() for x in paire])
        pannes = (
            interpreter(self.modele.transform(self.reglages.surveillees(lot)))
            .filter("alerte")
            .withColumn(
                "message",
                F.format_string(
                    "IA : %s probable (risque %d %%)",
                    cause[F.col("diagnostic")],
                    F.round(F.col("risque") * 100).cast("int"),
                ),
            )
            .select("timestamp", "machine_id", *CAPTEURS, "message")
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
        checkpoints.reparer(CHECKPOINTS, nom)
        return (
            df.writeStream.queryName(nom)
            .foreachBatch(fonction)
            .trigger(processingTime=periode)
            .option("checkpointLocation", f"{CHECKPOINTS}/{nom}")
            .start()
        )

    notificateur, reglages = Notificateur(), Reglages()
    traiter = partial(traiter_mesures, notificateur=notificateur, reglages=reglages)
    lancer(decode, "mesures", traiter, "2 seconds")
    # « v3 » : un checkpoint est lié à la forme de l'agrégation, qui a changé.
    lancer(fenetres_ml(mesures), "ia-v3", Predicteur(notificateur, reglages).traiter, "5 seconds")
    lancer(kpis(mesures), "kpi", lambda lot, _id: ecrire(lot, "kpi_indicateurs"), "30 seconds")
    # Si un flux échoue, le programme s'arrête et Docker le relance depuis ses checkpoints.
    spark.streams.awaitAnyTermination()


if __name__ == "__main__":
    main()
