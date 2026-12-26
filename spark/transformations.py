"""Transformations Spark sans effet de bord, donc testables sans Kafka ni base."""
from functools import reduce

from pyspark.sql import DataFrame
from pyspark.sql import functions as F
from pyspark.sql.types import DoubleType, StringType, StructType

SCHEMA = (
    StructType()
    .add("machine_id", StringType())
    .add("valeur", DoubleType())
    .add("timestamp", StringType())
    .add("type_capteur", StringType())
)

# Plages physiquement plausibles : au-delà, c'est le capteur qui est en cause.
PLAGES_VALIDES = {"temperature": (0, 250), "vibration": (0, 20), "pression": (0, 50)}
FEATURES = ["temperature", "pression", "vibration"]
FENETRE = "5 seconds"

REGLES_DEFAUT = {
    "temperature": {"critique": 130.0, "prevention": 110.0},
    "vibration": {"critique": 4.5, "prevention": 3.5},
    "pression": {"critique": 8.0, "prevention": 11.0},
}
LIBELLES = {
    "temperature": "SURCHAUFFE",
    "vibration": "VIBRATION",
    "pression": "PRESSION BASSE",
}


def decoder(df: DataFrame) -> DataFrame:
    """Décode la valeur Kafka et ajoute `erreur`, NULL si la mesure est exploitable."""
    plausible = reduce(
        lambda a, b: a | b,
        [
            (F.col("type_capteur") == t) & F.col("valeur").between(mini, maxi)
            for t, (mini, maxi) in PLAGES_VALIDES.items()
        ],
    )
    return (
        df.select(F.col("value").cast("string").alias("raw"))
        .select(F.from_json("raw", SCHEMA).alias("d"), "raw")
        .select("d.*", "raw")
        .withColumn("timestamp", F.to_timestamp("timestamp", "yyyy-MM-dd'T'HH:mm:ss'Z'"))
        .withColumn(
            "erreur",
            F.when(
                F.col("machine_id").isNull()
                | F.col("valeur").isNull()
                | F.col("timestamp").isNull()
                | F.col("type_capteur").isNull(),
                "JSON malformé ou champ manquant",
            ).when(~plausible, "Capteur inconnu ou valeur hors plage"),
        )
    )


def valides(decode: DataFrame) -> DataFrame:
    return decode.filter(F.col("erreur").isNull()).drop("raw", "erreur")


def alertes_seuils(mesures: DataFrame, regles: dict) -> DataFrame:
    """Compare chaque mesure aux seuils ; le niveau critique prime sur la prévention."""
    message = F.lit(None).cast("string")
    for type_capteur, seuils in regles.items():
        libelle = LIBELLES.get(type_capteur, type_capteur.upper())
        for niveau, prefixe in (("prevention", "PRÉVENTION"), ("critique", "ALERTE")):
            seuil = F.lit(float(seuils[niveau]))
            depasse = (
                F.col("valeur") < seuil if type_capteur == "pression" else F.col("valeur") > seuil
            )
            message = F.when(
                (F.col("type_capteur") == type_capteur) & depasse, f"{prefixe} : {libelle}"
            ).otherwise(message)
    return mesures.withColumn("prediction_panne", message).filter("prediction_panne IS NOT NULL")


def fenetres_ml(mesures: DataFrame) -> DataFrame:
    """Une ligne par machine et par fenêtre, avec la moyenne de chaque capteur."""
    return (
        mesures.groupBy(F.window("timestamp", FENETRE), "machine_id")
        .pivot("type_capteur", FEATURES)
        .agg(F.avg("valeur"))
        .na.drop(subset=FEATURES)
        .select(F.col("window.start").alias("timestamp"), "machine_id", *FEATURES)
    )


def kpis(mesures: DataFrame) -> DataFrame:
    """Moyenne et maximum par machine, par capteur et par minute."""
    unite = F.create_map(
        *[F.lit(x) for x in ("temperature", "°C", "vibration", "mm/s", "pression", "bar")]
    )
    return (
        mesures.groupBy(F.window("timestamp", "1 minute"), "machine_id", "type_capteur")
        .agg(F.avg("valeur").alias("moyenne"), F.max("valeur").alias("maximum"))
        .select(
            F.col("window.start").alias("timestamp"),
            "machine_id",
            "type_capteur",
            F.expr("stack(2, 'moyenne', moyenne, 'maximum', maximum) AS (stat, valeur)"),
        )
        .select(
            "timestamp",
            "machine_id",
            F.concat_ws("_", "stat", "type_capteur").alias("type_kpi"),
            "valeur",
            unite[F.col("type_capteur")].alias("unite"),
        )
    )
