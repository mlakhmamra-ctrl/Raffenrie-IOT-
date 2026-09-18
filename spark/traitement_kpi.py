from pyspark.sql import SparkSession
from pyspark.sql.functions import col, from_json, window, avg, expr, to_timestamp, first
from pyspark.sql.types import StructType, StringType, FloatType
from pyspark.ml import PipelineModel
import os

# 1. Définir le schéma
schema = StructType() \
    .add("machine_id", StringType()) \
    .add("valeur", FloatType()) \
    .add("timestamp", StringType()) \
    .add("type_capteur", StringType())

# 2. Démarrer Spark
spark = SparkSession.builder \
    .appName("raffinerie-iot") \
    .master("local[*]") \
    .config("spark.hadoop.fs.s3a.access.key", os.getenv("MINIO_ROOT_USER")) \
    .config("spark.hadoop.fs.s3a.secret.key", os.getenv("MINIO_ROOT_PASSWORD")) \
    .config("spark.hadoop.fs.s3a.endpoint", "http://minio:9000") \
    .config("spark.hadoop.fs.s3a.path.style.access", "true") \
    .config("spark.hadoop.fs.s3a.impl", "org.apache.hadoop.fs.s3a.S3AFileSystem") \
    .getOrCreate()

# Configuration DB via variables d'environnement
DB_HOST = os.getenv("DB_HOST", "timescaledb")
DB_DB = os.getenv("DB_NAME", "iotdb")
DB_USER = os.getenv("DB_USER", "admin")
DB_PASS = os.getenv("DB_PASS")
DB_URL = f"jdbc:postgresql://{DB_HOST}:5432/{DB_DB}"

# CHARGEMENT DU MODÈLE IA
MODEL_PATH = "/app/data/models/rf_model"
try:
    ml_model = PipelineModel.load(MODEL_PATH)
    if ml_model:
        # Ajustement du seuil de détection : on passe de 0.5 à 0.1 (via setThresholds)
        # [0.9, 0.1] signifie que si la probabilité d'anomalie > 10%, on déclenche l'alerte.
        ml_model.stages[-1].setThresholds([0.9, 0.1])
        print(">>> MODÈLE IA CHARGÉ ET SEUIL AJUSTÉ À 0.1")
except Exception as e:
    print(f">>> ATTENTION : Erreur chargement modèle IA ({e})")
    ml_model = None

spark.conf.set("spark.sql.shuffle.partitions", "2")

# 3. Lecture Kafka
df = spark.readStream.format("kafka") \
    .option("kafka.bootstrap.servers", os.getenv("KAFKA_HOST", "kafka:29092")) \
    .option("subscribe", "sensor-data") \
    .option("startingOffsets", "latest") \
    .option("failOnDataLoss", "false") \
    .load()

# 4. Décodage avec gestion d'erreurs
json_df = df.selectExpr("CAST(value AS STRING)") \
    .select(from_json(col("value"), schema).alias("data"), col("value").alias("raw")) \
    .select("data.*", "raw") \
    .withColumn("timestamp", to_timestamp(col("timestamp"), "yyyy-MM-dd'T'HH:mm:ss'Z'"))

filtrees_only = json_df.filter(col("machine_id").isNotNull()).filter(
    ((col("type_capteur") == "temperature") & (col("valeur").between(30, 200))) |
    ((col("type_capteur") == "vibration") & (col("valeur").between(0, 10))) |
    ((col("type_capteur") == "pression") & (col("valeur").between(0, 50)))
)

# 6. Fonctions de sauvegarde
def process_all(batch_df, batch_id):
    # Log les malformés (ceux qui n'ont pas de machine_id après parsing)
    malformed = batch_df.filter(col("machine_id").isNull())
    if malformed.count() > 0:
        import psycopg2
        try:
            conn = psycopg2.connect(host=DB_HOST, database=DB_DB, user=DB_USER, password=DB_PASS)
            for row in malformed.collect():
                cur = conn.cursor()
                cur.execute("INSERT INTO error_logs (service, error_message, raw_data) VALUES (%s, %s, %s)", 
                            ("Spark-Streaming", "JSON Malformé ou schéma invalide", row.raw))
                conn.commit()
                cur.close()
            conn.close()
        except Exception as e:
            print(f"Erreur logging: {e}")

    # Filtrage des données valides pour la suite
    clean_df = batch_df.filter(col("machine_id").isNotNull()).filter(
        ((col("type_capteur") == "temperature") & (col("valeur").between(30, 200))) |
        ((col("type_capteur") == "vibration") & (col("valeur").between(0, 10))) |
        ((col("type_capteur") == "pression") & (col("valeur").between(0, 50)))
    ).drop("raw")

    if clean_df.count() == 0:
        return

    # Sauvegarde dans mesures_filtrees
    clean_df.write.format("jdbc") \
        .option("url", DB_URL) \
        .option("dbtable", "mesures_filtrees") \
        .option("user", DB_USER).option("password", DB_PASS) \
        .option("driver", "org.postgresql.Driver").mode("append").save()

    # Logique des seuils (Alertes simples)
    import psycopg2
    try:
        conn = psycopg2.connect(host=DB_HOST, database=DB_DB, user=DB_USER, password=DB_PASS)
        cur = conn.cursor()
        cur.execute("SELECT type_capteur, seuil_critique, seuil_prevention FROM alert_rules")
        rules = {r[0]: {"crit": r[1], "prev": r[2]} for r in cur.fetchall()}
        cur.close()
        conn.close()
    except:
        rules = {}

    t_crit = rules.get('temperature', {}).get('crit', 130)
    v_crit = rules.get('vibration', {}).get('crit', 4.5)
    p_crit = rules.get('pression', {}).get('crit', 8)

    alerts = clean_df.withColumn("prediction_panne", 
        expr(f"""CASE 
             WHEN type_capteur = 'temperature' AND valeur > {t_crit} THEN 'ALERTE : SURCHAUFFE'
             WHEN type_capteur = 'vibration' AND valeur > {v_crit} THEN 'ALERTE : VIBRATION'
             WHEN type_capteur = 'pression' AND valeur < {p_crit} THEN 'ALERTE : PRESSION BASSE'
             ELSE 'OK' END""")) \
        .filter(col("prediction_panne") != "OK")

    if alerts.count() > 0:
        alerts.select("timestamp", "machine_id", "type_capteur", "valeur", "prediction_panne") \
            .write.format("jdbc").option("url", DB_URL) \
            .option("dbtable", "predictions_ia").option("user", DB_USER).option("password", DB_PASS) \
            .option("driver", "org.postgresql.Driver").mode("append").save()

# 7. Inférence IA (Random Forest) regroupée par 5s
def process_ml(batch_df, batch_id):
    if ml_model and batch_df.count() > 0:
        complete_data = batch_df.filter("temperature IS NOT NULL AND pression IS NOT NULL AND vibration IS NOT NULL")
        
        if complete_data.count() > 0:
            predictions = ml_model.transform(complete_data)
            anomalies = predictions.filter(col("prediction") == 1)
            
            if anomalies.count() > 0:
                # Sauvegarde DB
                anomalies.select(col("window.start").alias("timestamp"), "machine_id", "temperature", "pression", "vibration") \
                    .withColumn("message", expr("'DÉTECTION IA : Anomalie détectée'")) \
                    .write.format("jdbc").option("url", DB_URL) \
                    .option("dbtable", "predictions_ml").option("user", DB_USER).option("password", DB_PASS) \
                    .option("driver", "org.postgresql.Driver").mode("append").save()
                
                # Notification Mail (via API webapp)
                import requests
                for row in anomalies.collect():
                    try:
                        payload = {
                            "machine_id": row.machine_id,
                            "message": "DÉTECTION IA : Comportement anormal détecté par Random Forest",
                            "severity": "CRITICAL"
                        }
                        requests.post("http://webapp:8000/api/notify", json=payload, timeout=2)
                    except:
                        pass

# 8. Lancement des flux
# Flux 1 : Mesures, alertes simples et LOGS D'ERREURS (on passe le flux complet)
query_main = json_df.writeStream.foreachBatch(process_all) \
    .option("checkpointLocation", "/app/data/checkpoint_main").start()

# Flux 2 : IA avec regroupement 5s (on utilise les données déjà filtrées)
ml_input = filtrees_only.withWatermark("timestamp", "10 seconds") \
    .groupBy(window("timestamp", "5 seconds"), "machine_id") \
    .pivot("type_capteur", ["temperature", "pression", "vibration"]) \
    .agg(avg("valeur"))

query_ml = ml_input.writeStream.foreachBatch(process_ml) \
    .option("checkpointLocation", "/app/data/checkpoint_ml").start()

spark.streams.awaitAnyTermination()
