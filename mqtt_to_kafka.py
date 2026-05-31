from prometheus_client import start_http_server, Counter
import paho.mqtt.client as mqtt
from kafka import KafkaProducer
import json
import time
import os

# =================================================================
# COMPOSANT : Bridge IoT (MQTT vers Kafka)
# RÔLE : Agit comme un concentrateur de données. Il écoute les objets
#        légers (MQTT) et centralise les données dans un cluster Kafka
#        pour garantir la persistance et la scalabilité (Big Data).
# =================================================================

# Configuration via variables d'environnement (Docker)
MQTT_HOST = os.getenv("MQTT_HOST", "localhost")
KAFKA_HOST = os.getenv("KAFKA_HOST", "localhost:9092")
METRICS_PORT = 8001
TOPIC_KAFKA = "sensor-data"

# Metrics Prometheus
MESSAGES_COUNT = Counter('iot_bridge_messages_total', 'Nombre total de messages transférés vers Kafka')

# Lancement du serveur de metrics
print(f"📊 Serveur de metrics Prometheus lancé sur le port {METRICS_PORT}")
start_http_server(METRICS_PORT)

# Initialisation du producteur Kafka
print(f"🔄 Initialisation de la connexion Kafka sur {KAFKA_HOST}...")
while True:
    try:
        producer = KafkaProducer(
            bootstrap_servers=[KAFKA_HOST],
            value_serializer=lambda v: json.dumps(v).encode('utf-8')
        )
        print("✅ Connecté à Kafka avec succès")
        break
    except Exception as e:
        print(f"❌ Échec de connexion à Kafka ({e}), nouvelle tentative dans 5s...")
        time.sleep(5)

def on_connect(client, userdata, flags, rc, properties=None):
    """Callback : s'exécute lors de la connexion au broker MQTT."""
    print(f"✅ Connecté au broker MQTT ({MQTT_HOST})")
    # S'abonner au joker '#' pour récupérer TOUS les messages de tous les capteurs
    client.subscribe("sensors/#")

def on_message(client, userdata, msg):
    """Callback : s'exécute à chaque réception d'un message MQTT."""
    try:
        # Décoder le message JSON reçu du capteur
        data = json.loads(msg.payload.decode('utf-8'))
        
        # Transférer immédiatement vers le topic central Kafka
        producer.send(TOPIC_KAFKA, value=data)
        producer.flush() # Force l'envoi
        
        # Incrémenter le compteur Prometheus
        MESSAGES_COUNT.inc()
        
        print(f"🚀 Message transféré vers Kafka [{TOPIC_KAFKA}]: {data['machine_id']} - {data['valeur']}")
    except Exception as e:
        print(f"⚠️ Erreur lors du transfert : {e}")

# Initialisation du client MQTT
client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
client.on_connect = on_connect
client.on_message = on_message

try:
    print(f"🔄 Connexion au broker MQTT sur {MQTT_HOST}...")
    client.connect(MQTT_HOST, 1883, 60)
    # Boucle permanente pour écouter les messages
    client.loop_forever()
except KeyboardInterrupt:
    print("🛑 Arrêt du bridge.")
    client.disconnect()
