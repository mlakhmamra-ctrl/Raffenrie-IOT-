import paho.mqtt.client as mqtt
import json
import time
import random
import os
import psycopg2
from datetime import datetime, timezone

# =================================================================
# COMPOSANT : Simulateur de Capteurs IoT Dynamique
# RÔLE : Simule le comportement physique des équipements (pompes, cuves)
#        en générant des données télémétriques réalistes.
# LOGIQUE : Récupère les actifs actifs en DB et publie via MQTT.
# =================================================================

# --- CONFIGURATION ENVIRONNEMENT ---
# Utilisation de variables d'environnement pour la portabilité Docker
MQTT_HOST = os.getenv("MQTT_HOST", "mqtt")
MQTT_PORT = 1883
DB_HOST = os.getenv("DB_HOST", "timescaledb")
DB_NAME = os.getenv("DB_NAME", "iotdb")
DB_USER = os.getenv("DB_USER", "admin")
DB_PASS = os.getenv("DB_PASS")

# Initialisation du client MQTT (Version 2 du protocole)
client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)

def connect_mqtt():
    """Établit une connexion résiliente avec le broker MQTT (retry infini)."""
    while True:
        try:
            client.connect(MQTT_HOST, MQTT_PORT, 60)
            print(f"✅ Connecté au Broker MQTT sur {MQTT_HOST}")
            break
        except Exception as e:
            print(f"⏳ En attente du broker MQTT ({e})...")
            time.sleep(2)

def get_registered_assets():
    """
    ARCHITECTURE DATA-DRIVEN :
    Interroge la table de métadonnées pour savoir quelles machines simuler.
    Cela permet d'ajouter/supprimer des machines sans redémarrer le script.
    """
    try:
        conn = psycopg2.connect(host=DB_HOST, database=DB_NAME, user=DB_USER, password=DB_PASS)
        cur = conn.cursor()
        cur.execute("SELECT machine_id, type_capteur, unite FROM metadata_sensors")
        assets = cur.fetchall()
        cur.close()
        conn.close()
        return assets
    except Exception as e:
        print(f"❌ Erreur lecture DB: {e}")
        return []

# Connexion initiale
connect_mqtt()

# --- MODÈLES DE COMPORTEMENT PHYSIQUE ---
# Définit les plages de valeurs normales et les seuils d'anomalies pour l'IA
CONFIGS = {
    "temperature": {"min": 40, "max": 60, "anomaly_min": 120, "anomaly_max": 140},
    "pression": {"min": 10, "max": 13, "anomaly_min": 5, "anomaly_max": 7},
    "vibration": {"min": 1, "max": 2, "anomaly_min": 3.5, "anomaly_max": 4.5}
}

# État interne pour la persistance des pannes
# Structure : { "machine_id": { "is_anomaly": bool, "remaining_cycles": int } }
machine_states = {}

print("🚀 Lancement du simulateur RÉALISTE (Anomalies persistantes)...")

try:
    while True:
        # Rafraîchissement de la liste des actifs à chaque cycle (Dynamisme)
        assets = get_registered_assets()

        if not assets:
            print("😴 Aucune machine enregistrée. En attente...")
            time.sleep(5)
            continue

        # Regrouper les capteurs par machine pour une simulation cohérente
        machines = {}
        for mid, t, u in assets:
            if mid not in machines:
                machines[mid] = []
            machines[mid].append({"type": t, "unite": u})

        for machine_id, sensors in machines.items():
            # Initialisation de l'état de la machine si nouveau
            if machine_id not in machine_states:
                machine_states[machine_id] = {"is_anomaly": False, "remaining_cycles": 0}

            state = machine_states[machine_id]

            # GESTION DU CYCLE DE VIE DES PANNES (Une seule fois par machine)
            if state["is_anomaly"]:
                state["remaining_cycles"] -= 1
                if state["remaining_cycles"] <= 0:
                    state["is_anomaly"] = False
                    print(f"🔧 Machine {machine_id} : Réparée / Retour au nominal")
            else:
                # Probabilité d'entrer en panne (2% par cycle)
                if random.random() < 0.02:
                    state["is_anomaly"] = True
                    state["remaining_cycles"] = random.randint(10, 30)
                    print(f"⚠️ Machine {machine_id} : DÉBUT D'UNE ANOMALIE PERSISTANTE")

            mode = "[ANOMALY]" if state["is_anomaly"] else "[NOMINAL]"

            # Génération de données pour chaque capteur de cette machine
            for sensor in sensors:
                type_capteur = sensor["type"]
                unite = sensor["unite"]
                
                # Récupération de la configuration physique
                conf = CONFIGS.get(type_capteur, CONFIGS["temperature"])

                # Génération de la valeur
                if state["is_anomaly"]:
                    valeur = random.uniform(conf["anomaly_min"], conf["anomaly_max"])
                else:
                    valeur = random.uniform(conf["min"], conf["max"])

                # CONSTRUCTION DU PAYLOAD JSON
                payload = {
                    "machine_id": machine_id,
                    "type_capteur": type_capteur,
                    "valeur": round(valeur, 2),
                    "unite": unite,
                    "timestamp": datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
                }

                # PUBLICATION MQTT
                topic = f"sensors/{machine_id}/{type_capteur}"
                client.publish(topic, json.dumps(payload))
                print(f"{mode} Flux: {machine_id} -> {type_capteur}: {round(valeur, 2)} {unite}")

        # Fréquence de rafraîchissement
        time.sleep(2)

except KeyboardInterrupt:
    print("🛑 Arrêt du simulateur.")
    client.disconnect()
