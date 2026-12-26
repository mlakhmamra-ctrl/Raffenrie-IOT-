import json
import random
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from kafka.errors import KafkaTimeoutError
from kafka.future import Future

import bridge
from physique import DEGRADATION, PANNE, TYPES_PANNE, Machine
from simulateur import construire_messages

CRITIQUES = {
    "palier": lambda v: v["vibration"] > 4.5 and v["temperature"] > 95,
    "fuite": lambda v: v["pression"] < 8,
    "cavitation": lambda v: v["pression"] < 8 or v["vibration"] > 4.5,
}


def jouer_panne(type_panne, graine=1):
    machine = Machine(random.Random(graine), p_degradation=0, p_perturbation=0)
    machine.type_panne = type_panne
    machine._passer(DEGRADATION, 120, 120)
    mesures = []
    while machine.etat in (DEGRADATION, PANNE):
        mesures.append((machine.etat, machine.avancer()))
    return mesures


@pytest.mark.parametrize("type_panne", TYPES_PANNE)
def test_chaque_panne_finit_par_franchir_un_seuil_critique(type_panne):
    mesures = jouer_panne(type_panne)
    assert not CRITIQUES[type_panne](mesures[0][1])
    assert CRITIQUES[type_panne](mesures[-2][1])


def test_signatures_distinctes():
    palier, fuite = (jouer_panne(t)[-2][1] for t in ("palier", "fuite"))
    assert palier["pression"] > 11 and palier["temperature"] > 90
    assert fuite["pression"] < 8 and fuite["temperature"] < 70 and fuite["vibration"] < 3
    assert palier["debit"] > 95 and fuite["debit"] < 80


def test_la_temperature_ne_saute_jamais():
    """Régression : elle pouvait varier de 20 °C en deux secondes."""
    machine = Machine(random.Random(4), p_degradation=0.02)
    t = [machine.avancer()["temperature"] for _ in range(5000)]
    assert max(abs(a - b) for a, b in zip(t, t[1:])) < 6
    assert max(t) > 90


def test_marche_normale_sous_les_seuils():
    machine = Machine(random.Random(3), p_degradation=0, p_perturbation=0)
    for _ in range(5000):
        v = machine.avancer()
        assert 40 < v["temperature"] < 65
        assert 11 < v["pression"] < 14.5
        assert 0.8 < v["vibration"] < 2.8
        assert 95 < v["debit"] < 145


def test_une_panne_est_toujours_precedee_d_une_degradation():
    machine = Machine(random.Random(2), p_degradation=0.05)
    precedent, vues = machine.etat, 0
    for _ in range(5000):
        machine.avancer()
        if machine.etat == PANNE and precedent != PANNE:
            assert precedent == DEGRADATION
            vues += 1
        precedent = machine.etat
    assert vues > 5


def test_messages_du_simulateur():
    machines = {"DISPARUE": Machine()}
    capteurs = [("P-1", "temperature", "°C"), ("P-1", "inconnu", "x"), ("P-2", "pression", "bar")]
    messages = construire_messages(capteurs, machines, datetime(2026, 1, 2, tzinfo=timezone.utc))
    assert [t for t, _ in messages] == ["sensors/P-1/temperature", "sensors/P-2/pression"]
    assert json.loads(messages[0][1])["timestamp"] == "2026-01-02T00:00:00Z"
    assert set(machines) == {"P-1", "P-2"}


class Client:
    def __init__(self):
        self.acquittes, self.deconnexions = [], 0

    def ack(self, mid, qos):
        self.acquittes.append((mid, qos))

    def disconnect(self):
        self.deconnexions += 1


MESSAGE = SimpleNamespace(topic="sensors/P-1/x", payload=b"{casse", mid=7, qos=1)


def test_bridge_acquitte_seulement_apres_confirmation_de_kafka():
    recus, envoi, client = [], Future(), Client()

    class Producteur:
        def send(self, topic, key, value):
            recus.append((topic, key, value))
            return envoi

    bridge.transferer(Producteur(), MESSAGE, client)
    assert recus == [("sensor-data", b"P-1", b"{casse")]  # même malformé, sans modification
    assert client.acquittes == []
    envoi.success(None)
    assert client.acquittes == [(7, 1)] and client.deconnexions == 0


def test_bridge_redemande_un_message_refuse_par_kafka():
    envoi, client = Future(), Client()
    avant = bridge.ERREURS._value.get()
    bridge.transferer(SimpleNamespace(send=lambda *_, **__: envoi), MESSAGE, client)
    envoi.failure(KafkaTimeoutError("expiré"))
    assert client.acquittes == [] and client.deconnexions == 1
    assert bridge.ERREURS._value.get() == avant + 1


def test_bridge_survit_a_une_erreur_kafka():
    class Producteur:
        def send(self, *_, **__):
            raise KafkaTimeoutError("plein")

    client = Client()
    bridge.transferer(Producteur(), MESSAGE, client)
    assert client.acquittes == [] and client.deconnexions == 1
