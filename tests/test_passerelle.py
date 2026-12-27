import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from asyncua import Server, ua

import passerelle

EXEMPLE = Path(__file__).parent.parent / "volumes/usine/opcua.exemple.csv"
T = datetime(2026, 1, 2, tzinfo=timezone.utc)


def test_fichier_d_exemple():
    points = passerelle.lire_points(EXEMPLE)
    assert {p.type_capteur for p in points} == set(passerelle.TYPES)
    assert points[1] == ("ns=2;s=P101.Pression_kPa", "P-101", "pression", 0.01, 0.0)


@pytest.mark.parametrize(
    "ligne",
    ['"ns=2;s=X";P-1;inconnu;1;0', '"ns=2;s=X";;debit;1;0', '"ns=2;s=X";P-1;debit;abc;0', ""],
)
def test_fichier_incorrect_refuse(tmp_path, ligne):
    f = tmp_path / "opcua.csv"
    f.write_text(f"noeud;machine;capteur;facteur;decalage\n{ligne}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="opcua.csv"):
        passerelle.lire_points(f)


@pytest.mark.parametrize("valeur", [float("nan"), "texte", None])
def test_valeur_inexploitable_ignoree(valeur):
    point = passerelle.Point("ns=2;s=X", "P-1", "debit", 1, 0)
    assert passerelle.construire_message(point, ua.DataValue(ua.Variant(valeur)), T) is None


def test_lecture_d_un_vrai_serveur_opcua():
    """Conversion d'unité, valeur douteuse ignorée, et aucune écriture dans l'automate."""

    async def scenario():
        serveur = Server()
        await serveur.init()
        serveur.set_endpoint("opc.tcp://127.0.0.1:48410")
        ns = await serveur.register_namespace("usine")
        bon = await serveur.nodes.objects.add_variable(f"ns={ns};s=kPa", "kPa", 1270.0)
        await serveur.nodes.objects.add_variable(f"ns={ns};s=HS", "HS", 5.0)
        points = [
            passerelle.Point(f"ns={ns};s=kPa", "P-1", "pression", 0.01, 0),
            passerelle.Point(f"ns={ns};s=HS", "P-1", "debit", 1, 0),
            passerelle.Point(f"ns={ns};s=ABSENT", "P-1", "vibration", 1, 0),
        ]
        recus = []
        async with serveur:
            await serveur.write_attribute_value(
                ua.NodeId("HS", ns),
                ua.DataValue(
                    ua.Variant(5.0), StatusCode_=ua.StatusCode(ua.StatusCodes.BadSensorFailure)
                ),
            )
            tache = asyncio.create_task(
                passerelle.suivre(
                    "opc.tcp://127.0.0.1:48410", points, lambda *m: recus.append(m), periode=0.05
                )
            )
            while len(recus) < 3 and not tache.done():
                await asyncio.sleep(0.05)
            tache.cancel()
            await asyncio.gather(tache, return_exceptions=True)
            assert await bon.read_value() == 1270.0
        return recus

    recus = asyncio.run(asyncio.wait_for(scenario(), 30))
    assert {t for t, _ in recus} == {"sensors/P-1/pression"}
    assert json.loads(recus[0][1])["valeur"] == 12.7
