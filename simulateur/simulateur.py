"""Simulateur : publie via MQTT les mesures des machines enregistrées en base."""
import json
import logging
import os
import time
from collections import defaultdict
from datetime import datetime, timezone

import paho.mqtt.client as mqtt
import psycopg2

from physique import PERIODE_S, Machine

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("simulateur")
CAPTEURS = ("temperature", "pression", "vibration", "debit")


def lire_capteurs():
    """Relue à chaque cycle : ajouter une machine ne demande aucun redémarrage."""
    conn = psycopg2.connect(
        host=os.getenv("DB_HOST", "timescaledb"),
        dbname=os.getenv("DB_NAME", "iotdb"),
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASS"],
        connect_timeout=5,
    )
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT machine_id, type_capteur, unite FROM metadata_sensors")
            return cur.fetchall()
    finally:
        conn.close()


def construire_messages(capteurs, machines, maintenant):
    """Retourne les couples (topic, charge utile) d'un cycle ; met `machines` à jour."""
    par_machine = defaultdict(dict)
    for machine_id, type_capteur, unite in capteurs:
        if type_capteur in CAPTEURS:
            par_machine[machine_id][type_capteur] = unite
    for disparue in set(machines) - set(par_machine):
        del machines[disparue]

    messages = []
    for machine_id, unites in par_machine.items():
        machine = machines.setdefault(machine_id, Machine())
        avant = machine.etat
        valeurs = machine.avancer()
        if machine.etat != avant:
            log.info("%s : %s -> %s (%s)", machine_id, avant, machine.etat, machine.type_panne)
        for type_capteur, unite in unites.items():
            charge = {
                "machine_id": machine_id,
                "type_capteur": type_capteur,
                "valeur": valeurs[type_capteur],
                "unite": unite,
                "timestamp": maintenant.strftime("%Y-%m-%dT%H:%M:%SZ"),
            }
            messages.append((f"sensors/{machine_id}/{type_capteur}", json.dumps(charge)))
    return messages


def main():
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    if os.getenv("MQTT_USER"):
        client.username_pw_set(os.environ["MQTT_USER"], os.environ["MQTT_PASSWORD"])
    client.connect_async(os.getenv("MQTT_HOST", "mqtt"), 1883, 60)
    client.loop_start()  # connexion et reconnexions gérées en arrière-plan
    machines = {}
    log.info("Simulateur démarré")
    while True:
        try:
            for topic, charge in construire_messages(
                lire_capteurs(), machines, datetime.now(timezone.utc)
            ):
                client.publish(topic, charge, qos=1)
        except psycopg2.Error as e:
            log.error("Lecture des capteurs impossible : %s", e)
        time.sleep(PERIODE_S)


if __name__ == "__main__":
    main()
