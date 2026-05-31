from pyspark.sql import SparkSession
from pyspark.ml.feature import VectorAssembler
from pyspark.ml.classification import RandomForestClassifier
from pyspark.ml import Pipeline
from pyspark.sql.functions import rand, when, col
import os

# Initialiser Spark
spark = SparkSession.builder \
    .appName("Train-IA-Raffinerie") \
    .master("local[*]") \
    .getOrCreate()

print("Génération des données d'entraînement synthétiques...")
 
# Générer un dataset de 10 000 lignes
# On simule 3 capteurs : temperature, pression, vibration
data = spark.range(0, 10000).select(
    (rand(seed=42) * 100 + 40).alias("temperature"),
    (rand(seed=43) * 15).alias("pression"),
    (rand(seed=44) * 8).alias("vibration")
)

# Définir la logique de panne (Label)
# Panne si : Temp > 110 OU Vib > 3.0 OU Press < 8 (correspond aux anomalies du simulateur)
data = data.withColumn("label", when(
    (col("temperature") > 110) |
    (col("vibration") > 3.0) |
    (col("pression") < 8), 1
).otherwise(0))

print("Distribution des classes (0: Normal, 1: Panne) :")
data.groupBy("label").count().show()

# Préparation des features
assembler = VectorAssembler(
    inputCols=["temperature", "pression", "vibration"],
    outputCol="features"
)

# Modèle Random Forest
rf = RandomForestClassifier(labelCol="label", featuresCol="features", numTrees=20)

# Pipeline
pipeline = Pipeline(stages=[assembler, rf])

# Entraînement
print("Entraînement du modèle...")
model = pipeline.fit(data)
 
# Sauvegarde
model_path = "/app/data/models/rf_model"
if not os.path.exists("/app/data/models"):
    os.makedirs("/app/data/models")

model.write().overwrite().save(model_path)
print(f"Modèle sauvegardé avec succès dans {model_path}")

spark.stop()
