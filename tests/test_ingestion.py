import json
import random
from datetime import datetime, timezone
from types import SimpleNamespace

from kafka.errors import KafkaTimeoutError

import bridge
from physique import DEGRADATION, PANNE, PLAGES, Machine
from simulateur import construire_messages

SEUILS = {"temperature": 130, "vibration": 4.5, "pression": 8}


def test_une_panne_franchit_tous_les_seuils_critiques():
    """Régression : la vibration simulée plafonnait sous son seuil d'alerte."""
    machine = Machine(random.Random(1), p_degradation=1, p_perturbation=0)
    pannes = [v for v in (machine.avancer() for _ in range(500)) if machine.etat == PANNE]
    assert pannes
    for v in pannes:
        assert v["temperature"] > SEUILS["temperature"]
        assert v["vibration"] > SEUILS["vibration"]
        assert v["pression"] < SEUILS["pression"]


def test_une_panne_est_toujours_precedee_d_une_degradation():
    machine = Machine(random.Random(2), p_degradation=0.05)
    precedent, vues = machine.etat, 0
    for _ in range(3000):
        machine.avancer()
        if machine.etat == PANNE and precedent != PANNE:
            assert precedent == DEGRADATION
            vues += 1
        precedent = machine.etat
    assert vues > 5


def test_fonctionnement_nominal():
    machine = Machine(random.Random(3), p_degradation=0, p_perturbation=0)
    for _ in range(200):
        for t, v in machine.avancer().items():
            mini, maxi = PLAGES[t]["nominal"]
            assert mini <= v <= maxi


def test_messages_du_simulateur():
    machines = {"DISPARUE": Machine()}
    capteurs = [("P-1", "temperature", "°C"), ("P-1", "inconnu", "x"), ("P-2", "pression", "bar")]
    messages = construire_messages(capteurs, machines, datetime(2026, 1, 2, tzinfo=timezone.utc))
    assert [t for t, _ in messages] == ["sensors/P-1/temperature", "sensors/P-2/pression"]
    assert json.loads(messages[0][1])["timestamp"] == "2026-01-02T00:00:00Z"
    assert set(machines) == {"P-1", "P-2"}


def test_bridge_transmet_meme_un_message_malforme():
    recus = []

    class Producteur:
        def send(self, topic, key, value):
            recus.append((topic, key, value))
            return SimpleNamespace(add_callback=lambda f: None, add_errback=lambda f: None)

    bridge.transferer(Producteur(), SimpleNamespace(topic="sensors/P-1/x", payload=b"{casse"))
    assert recus == [("sensor-data", b"P-1", b"{casse")]


def test_bridge_survit_a_une_erreur_kafka():
    class Producteur:
        def send(self, *_, **__):
            raise KafkaTimeoutError("plein")

    avant = bridge.ERREURS._value.get()
    bridge.transferer(Producteur(), SimpleNamespace(topic="sensors/P-1/x", payload=b"{}"))
    assert bridge.ERREURS._value.get() == avant + 1
