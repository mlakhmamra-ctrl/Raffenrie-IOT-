"""Transformations Spark sans effet de bord, donc testables sans Kafka ni base."""
from functools import reduce

from pyspark.sql import DataFrame
from pyspark.sql import functions as F
from pyspark.sql.types import DoubleType, IntegerType, StringType, StructType

from physique import TYPES_PANNE

SCHEMA = (
    StructType()
    .add("machine_id", StringType())
    .add("valeur", DoubleType())
    .add("timestamp", StringType())
    .add("type_capteur", StringType())
)

# Plages physiquement plausibles : au-delà, c'est le capteur qui est en cause.
PLAGES_VALIDES = {
    "temperature": (0, 250),
    "vibration": (0, 20),
    "pression": (0, 50),
    "debit": (0, 5000),
}
CAPTEURS = ["temperature", "pression", "vibration", "debit"]
UNITES = {"temperature": "°C", "pression": "bar", "vibration": "mm/s", "debit": "m³/h"}
BAS = ("pression", "debit")  # dangereux quand ils sont bas ; les autres, quand ils sont hauts


def variables(capteurs):
    return [f"{t}{s}" for t in capteurs for s in ("", "_dispersion", "_tendance")]


FEATURES = variables(CAPTEURS)
FENETRE, PAS = "30 seconds", "5 seconds"
MESURES_MINIMUM = 5  # par capteur et par fenêtre
SEUIL_RISQUE = 0.5

REGLES_DEFAUT = {
    "temperature": {"critique": 95.0, "prevention": 80.0},
    "vibration": {"critique": 4.5, "prevention": 3.5},
    "pression": {"critique": 8.0, "prevention": 11.0},
    "debit": {"critique": 75.0, "prevention": 95.0},
}
NIVEAUX = {"critique": "ALERTE", "prevention": "PRÉVENTION"}
LIBELLES = {
    "temperature": "SURCHAUFFE",
    "vibration": "VIBRATION",
    "pression": "PRESSION BASSE",
    "debit": "DÉBIT BAS",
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


def alertes_seuils(mesures: DataFrame, regles: dict, particuliers=()) -> DataFrame:
    """Compare chaque mesure aux seuils ; le niveau critique prime sur la prévention.

    `particuliers` : (machine, capteur, critique, prévention), prioritaires sur `regles`.
    """
    type_capteur = F.col("type_capteur")

    def par_type(valeurs):
        return F.create_map(*[F.lit(x) for paire in valeurs.items() for x in paire])[type_capteur]

    seuils = {n: par_type({t: float(s[n]) for t, s in regles.items()}) for n in NIVEAUX}
    if particuliers:
        propres = mesures.sparkSession.createDataFrame(
            [(m, t, float(c), float(p)) for m, t, c, p in particuliers],
            "machine_id string, type_capteur string, _critique double, _prevention double",
        )
        jointes = mesures.join(F.broadcast(propres), ["machine_id", "type_capteur"], "left")
        seuils = {n: F.coalesce(F.col(f"_{n}"), s) for n, s in seuils.items()}
    else:
        jointes = mesures

    def message(niveau):
        seuil, valeur = seuils[niveau], F.col("valeur")
        depasse = F.when(type_capteur.isin(*BAS), valeur < seuil).otherwise(valeur > seuil)
        return F.when(depasse, F.concat(F.lit(f"{NIVEAUX[niveau]} : "), par_type(LIBELLES)))

    pire = F.coalesce(message("critique"), message("prevention"))
    return (
        jointes.withColumn("prediction_panne", pire)
        .select(*mesures.columns, "prediction_panne")
        .filter("prediction_panne IS NOT NULL")
    )


def fenetres_ml(mesures: DataFrame, noms=tuple(CAPTEURS)) -> DataFrame:
    """Résume les 30 dernières secondes de chaque machine, toutes les 5 secondes.

    Niveau, dispersion et tendance par capteur. Utilisée telle quelle par
    l'entraînement et par le streaming : les deux voient les mêmes grandeurs.
    """
    capteurs = [(t, F.when(F.col("type_capteur") == t, F.col("valeur"))) for t in noms]
    secondes = F.col("timestamp").cast("double")
    agregats = [
        agregat
        for t, v in capteurs
        for agregat in (
            F.avg(v).alias(t),
            F.stddev(v).alias(f"{t}_dispersion"),
            # Pente des moindres carrés, en unité par seconde.
            (
                F.covar_pop(v, secondes)
                / F.var_pop(F.when(v.isNotNull(), secondes))
            ).alias(f"{t}_tendance"),
            F.count(v).alias(f"{t}_nb"),
        )
    ]
    return (
        mesures.groupBy(F.window("timestamp", FENETRE, PAS), "machine_id")
        .agg(*agregats)
        .filter(" AND ".join(f"{t}_nb >= {MESURES_MINIMUM}" for t in noms))
        .na.drop(subset=variables(noms))
        .select(F.col("window.end").alias("timestamp"), "machine_id", *variables(noms))
    )


def interpreter(predictions: DataFrame) -> DataFrame:
    """Ajoute `risque` (0 à 1), `alerte` et `diagnostic` à la sortie du modèle."""
    # Classe 0 : normal ; classe i : TYPES_PANNE[i - 1].
    risque = F.udf(lambda v: float(1 - v[0]), DoubleType())
    classe = F.udf(lambda v: int(max(range(1, len(v)), key=lambda i: v[i])), IntegerType())
    types = F.array(*[F.lit(t) for t in TYPES_PANNE])
    return (
        predictions.withColumn("risque", risque("probability"))
        .withColumn("alerte", F.col("risque") >= SEUIL_RISQUE)
        .withColumn("diagnostic", F.element_at(types, classe("probability")))
    )


def kpis(mesures: DataFrame) -> DataFrame:
    """Moyenne et maximum par machine, par capteur et par minute."""
    unite = F.create_map(*[F.lit(x) for paire in UNITES.items() for x in paire])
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
