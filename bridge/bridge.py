"""Bridge : transfère les messages MQTT vers Kafka sans les modifier.

La validation est faite par Spark, qui consigne les messages malformés
dans `error_logs` ; les filtrer ici les ferait disparaître sans trace.
"""
import logging
import os
import time

import paho.mqtt.client as mqtt
from kafka import KafkaProducer
from kafka.errors import KafkaError
from prometheus_client import Counter, start_http_server

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("bridge")

TOPIC_KAFKA = "sensor-data"
TRANSFERES = Counter("iot_bridge_messages_total", "Messages confirmés par Kafka")
ERREURS = Counter("iot_bridge_errors_total", "Messages non transférés vers Kafka")


def cle_kafka(topic_mqtt: str) -> bytes:
    """sensors/<machine>/<type> -> <machine> : conserve l'ordre par machine."""
    morceaux = topic_mqtt.split("/")
    return (morceaux[1] if len(morceaux) > 1 else topic_mqtt).encode()


def _echec(e):
    ERREURS.inc()
    log.error("Transfert vers Kafka échoué : %s", e)


def transferer(producteur, msg):
    try:
        envoi = producteur.send(TOPIC_KAFKA, key=cle_kafka(msg.topic), value=msg.payload)
        envoi.add_callback(lambda _: TRANSFERES.inc())
        envoi.add_errback(_echec)
    except KafkaError as e:
        _echec(e)


def connecter_kafka():
    while True:
        try:
            return KafkaProducer(
                bootstrap_servers=[os.getenv("KAFKA_HOST", "localhost:9092")],
                acks="all",
                retries=5,
                linger_ms=20,
            )
        except KafkaError as e:
            log.warning("Kafka indisponible (%s), nouvel essai dans 5 s", e)
            time.sleep(5)


def main():
    start_http_server(8001)
    producteur = connecter_kafka()

    def on_connect(client, _userdata, _flags, code, _props=None):
        if code.is_failure:
            log.error("Connexion MQTT refusée : %s", code)
            return
        log.info("Connecté à MQTT")
        client.subscribe("sensors/#", qos=1)

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    if os.getenv("MQTT_USER"):
        client.username_pw_set(os.environ["MQTT_USER"], os.environ["MQTT_PASSWORD"])
    client.on_connect = on_connect
    client.on_message = lambda _c, _u, msg: transferer(producteur, msg)
    client.connect_async(os.getenv("MQTT_HOST", "localhost"), 1883, 60)
    client.loop_forever(retry_first_connection=True)


if __name__ == "__main__":
    main()
