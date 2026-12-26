import json

import pytest

pytest.importorskip("pyspark")
pytestmark = pytest.mark.spark

from pyspark.sql import SparkSession  # noqa: E402

import modeles  # noqa: E402
import traitement_kpi  # noqa: E402
import transformations as T  # noqa: E402
from train_model import entrainer, generer  # noqa: E402


@pytest.fixture(scope="session")
def spark():
    s = (
        SparkSession.builder.master("local[2]")
        .config("spark.sql.shuffle.partitions", "2")
        .config("spark.sql.session.timeZone", "UTC")
        .config("spark.ui.enabled", "false")
        .getOrCreate()
    )
    yield s
    s.stop()


def mesure(type_capteur="temperature", valeur=50.0, seconde=0, machine="P-1"):
    return json.dumps(
        {
            "machine_id": machine,
            "type_capteur": type_capteur,
            "valeur": valeur,
            "timestamp": f"2026-01-01T00:00:{seconde:02d}Z",
        }
    )


def decoder(spark, *messages):
    return T.decoder(spark.createDataFrame([(m,) for m in messages], "value string"))


def test_validation(spark):
    lignes = decoder(
        spark,
        mesure(),
        "{casse",
        '{"machine_id": "P-1"}',
        mesure(valeur=9999.0),
        mesure("inconnu"),
        mesure().replace("2026-01-01T", "hier "),
    ).collect()
    assert [x.erreur is None for x in lignes] == [True] + [False] * 5
    assert all(x.raw for x in lignes)


def test_alertes(spark):
    mesures = T.valides(
        decoder(
            spark,
            mesure(valeur=50.0),
            mesure(valeur=120.0),
            mesure(valeur=131.0),
            mesure("vibration", 4.6),
            mesure("pression", 12.0),
            mesure("pression", 10.0),
            mesure("pression", 7.0),
        )
    )
    obtenu = {
        (x.type_capteur, x.valeur): x.prediction_panne
        for x in T.alertes_seuils(mesures, T.REGLES_DEFAUT).collect()
    }
    assert obtenu == {
        ("temperature", 120.0): "PRÉVENTION : SURCHAUFFE",
        ("temperature", 131.0): "ALERTE : SURCHAUFFE",
        ("vibration", 4.6): "ALERTE : VIBRATION",
        ("pression", 10.0): "PRÉVENTION : PRESSION BASSE",
        ("pression", 7.0): "ALERTE : PRESSION BASSE",
    }


def test_fenetres_ml_ignore_les_fenetres_incompletes(spark):
    mesures = T.valides(
        decoder(
            spark,
            mesure("temperature", 40.0, 0),
            mesure("temperature", 60.0, 2),
            mesure("pression", 12.0, 1),
            mesure("vibration", 1.0, 1),
            mesure("temperature", 50.0, 7),
        )
    )
    (ligne,) = T.fenetres_ml(mesures).collect()
    assert (ligne.temperature, ligne.pression, ligne.vibration) == (50.0, 12.0, 1.0)


def test_kpis(spark):
    mesures = T.valides(decoder(spark, mesure(valeur=40.0), mesure(valeur=60.0, seconde=30)))
    obtenu = {x.type_kpi: (x.valeur, x.unite) for x in T.kpis(mesures).collect()}
    assert obtenu == {"moyenne_temperature": (50.0, "°C"), "maximum_temperature": (60.0, "°C")}


def test_generation_reproductible():
    assert generer(2, 200) == generer(2, 200)
    assert {x[4] for x in generer(3, 1000)} == {0, 1}


def test_modele_compare_aux_seuils(spark):
    _, m = entrainer(spark, nb_machines=20, cycles=800)
    assert m["modele"]["f1"] > 0.8
    critiques, prevention = m["reference_seuils_critiques"], m["reference_seuils_prevention"]
    assert m["modele"]["rappel_avant_panne"] > critiques["rappel_avant_panne"]
    # Face aux seuils de prévention, le gain porte sur les fausses alertes, pas sur le rappel.
    assert m["modele"]["precision"] > prevention["precision"]


def test_prediction_de_bout_en_bout(spark, tmp_path, monkeypatch):
    """Publie un modèle, le recharge et vérifie l'alerte produite sur une machine en panne."""
    monkeypatch.setattr(modeles, "RACINE", str(tmp_path))
    monkeypatch.setattr(modeles.lire_courant, "__defaults__", (str(tmp_path),))
    modele, _ = entrainer(spark, nb_machines=10, cycles=600)
    modele.write().save(f"file://{tmp_path}/v1")
    modeles.publier("v1", {}, tmp_path)

    ecrits, notifies = [], []
    monkeypatch.setattr(traitement_kpi, "ecrire", lambda df, t: ecrits.extend(df.collect()))
    predicteur = traitement_kpi.Predicteur()
    monkeypatch.setattr(predicteur.notificateur, "envoyer", lambda m, _: notifies.append(m))
    lot = spark.createDataFrame(
        [("t", "OK", 50.0, 12.5, 1.5), ("t", "KO", 138.0, 6.0, 5.5)],
        "timestamp string, machine_id string, "
        "temperature double, pression double, vibration double",
    )
    predicteur.traiter(lot, 0)
    assert [x.machine_id for x in ecrits] == notifies == ["KO"]
    assert ecrits[0].message.startswith("IA : panne imminente (")


def test_notification_limitee_par_machine(monkeypatch):
    envois = []

    class Reponse:
        def raise_for_status(self): ...

    monkeypatch.setattr(
        traitement_kpi.requests, "post", lambda *_, **k: envois.append(k["json"]) or Reponse()
    )
    n = traitement_kpi.Notificateur()
    for machine in ("A", "A", "B"):
        n.envoyer(machine, "m")
    assert [e["machine_id"] for e in envois] == ["A", "B"]


def test_publication(tmp_path):
    assert modeles.lire_courant(tmp_path) is None
    modeles.publier("v1", {"f1": 0.9}, tmp_path)
    modeles.publier("v2", {"f1": 0.95}, tmp_path)
    assert modeles.lire_courant(tmp_path)["version"] == "v2"
    assert not (tmp_path / "courant.json.tmp").exists()
