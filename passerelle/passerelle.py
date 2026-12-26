"""Passerelle : lit les automates d'une usine en OPC UA et publie leurs mesures en MQTT.

LECTURE SEULE : ce programme n'écrit jamais dans un automate.

La correspondance entre les variables de l'automate et les capteurs est dans un fichier
CSV (voir volumes/usine/opcua.exemple.csv).
"""
import asyncio
import csv
import json
import logging
import math
import os
from datetime import datetime, timezone
from typing import NamedTuple

import paho.mqtt.client as mqtt
from asyncua import Client, ua

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logging.getLogger("asyncua").setLevel(logging.WARNING)
log = logging.getLogger("passerelle")

PERIODE_S = 2
TYPES = ("temperature", "pression", "vibration", "debit")


class Point(NamedTuple):
    noeud: str
    machine_id: str
    type_capteur: str
    facteur: float
    decalage: float


def lire_points(chemin):
    """Refuse un fichier incorrect au démarrage plutôt que de publier des mesures fausses."""
    with open(chemin, encoding="utf-8-sig", newline="") as f:
        lignes = list(csv.DictReader(f, delimiter=";"))
    points = []
    for numero, x in enumerate(lignes, start=2):
        try:
            facteur = float((x["facteur"] or "1").replace(",", "."))
            decalage = float((x["decalage"] or "0").replace(",", "."))
            p = Point(
                x["noeud"].strip(), x["machine"].strip(), x["capteur"].strip(), facteur, decalage
            )
            ua.NodeId.from_string(p.noeud)
        except (KeyError, ValueError, AttributeError, ua.UaError) as e:
            raise ValueError(f"{chemin}, ligne {numero} : {e!r}") from e
        if p.type_capteur not in TYPES or not p.machine_id:
            raise ValueError(f"{chemin}, ligne {numero} : machine ou capteur inconnu")
        points.append(p)
    if not points:
        raise ValueError(f"{chemin} : aucun point")
    return points


def construire_message(point, donnee, maintenant):
    """Retourne (topic, charge), ou None si l'automate signale une valeur douteuse."""
    if not donnee.StatusCode.is_good() or donnee.Value is None:
        return None
    try:
        valeur = float(donnee.Value.Value) * point.facteur + point.decalage
    except (TypeError, ValueError):
        return None
    if not math.isfinite(valeur):
        return None
    charge = {
        "machine_id": point.machine_id,
        "type_capteur": point.type_capteur,
        "valeur": round(valeur, 4),
        # Heure de lecture : l'automate ne date une valeur que lorsqu'elle change.
        "timestamp": maintenant.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    return f"sensors/{point.machine_id}/{point.type_capteur}", json.dumps(charge)


async def relever(client, points, publier, douteux):
    """Un relevé de tous les points. `douteux` évite de répéter le même avertissement."""
    noeuds = [client.get_node(p.noeud) for p in points]
    donnees = await client.uaclient.read_attributes(
        [n.nodeid for n in noeuds], ua.AttributeIds.Value
    )
    maintenant = datetime.now(timezone.utc)
    for point, donnee in zip(points, donnees):
        message = construire_message(point, donnee, maintenant)
        if message:
            publier(*message)
            douteux.discard(point)
        elif point not in douteux:
            douteux.add(point)
            log.warning("%s : valeur ignorée (%s)", point.noeud, donnee.StatusCode.name)


async def suivre(url, points, publier, periode=PERIODE_S):
    client = Client(url, timeout=10)
    if os.getenv("OPCUA_USER"):
        client.set_user(os.environ["OPCUA_USER"])
        client.set_password(os.getenv("OPCUA_PASSWORD", ""))
    if os.getenv("OPCUA_SECURITE"):
        await client.set_security_string(os.environ["OPCUA_SECURITE"])
    async with client:
        log.info("Connecté à %s, %d points", url, len(points))
        douteux = set()
        while True:
            await relever(client, points, publier, douteux)
            await asyncio.sleep(periode)


async def main():
    points = lire_points(os.getenv("OPCUA_POINTS", "/config/opcua.csv"))
    sortie = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    if os.getenv("MQTT_USER"):
        sortie.username_pw_set(os.environ["MQTT_USER"], os.environ["MQTT_PASSWORD"])
    sortie.connect_async(os.getenv("MQTT_HOST", "mqtt"), 1883, 60)
    sortie.loop_start()
    while True:
        try:
            await suivre(os.environ["OPCUA_URL"], points, lambda t, c: sortie.publish(t, c, qos=1))
        except (OSError, asyncio.TimeoutError, ua.UaError) as e:
            log.error("Automate injoignable (%r), nouvel essai dans 10 s", e)
            await asyncio.sleep(10)


if __name__ == "__main__":
    asyncio.run(main())
