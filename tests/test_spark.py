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
            mesure(valeur=85.0),
            mesure(valeur=131.0),
            mesure("vibration", 4.6),
            mesure("pression", 12.0),
            mesure("pression", 10.0),
            mesure("pression", 7.0),
            mesure("debit", 120.0),
            mesure("debit", 60.0),
        )
    )
    obtenu = {
        (x.type_capteur, x.valeur): x.prediction_panne
        for x in T.alertes_seuils(mesures, T.REGLES_DEFAUT).collect()
    }
    assert obtenu == {
        ("temperature", 85.0): "PRÉVENTION : SURCHAUFFE",
        ("temperature", 131.0): "ALERTE : SURCHAUFFE",
        ("vibration", 4.6): "ALERTE : VIBRATION",
        ("pression", 10.0): "PRÉVENTION : PRESSION BASSE",
        ("pression", 7.0): "ALERTE : PRESSION BASSE",
        ("debit", 60.0): "ALERTE : DÉBIT BAS",
    }


def test_seuils_propres_a_une_machine(spark):
    mesures = T.valides(
        decoder(
            spark,
            mesure("debit", 60.0),
            mesure("debit", 60.0, machine="PETITE"),
            mesure("debit", 15.0, machine="PETITE", seconde=2),
            mesure("temperature", 85.0, machine="PETITE"),
        )
    )
    alertes = T.alertes_seuils(mesures, T.REGLES_DEFAUT, [("PETITE", "debit", 20.0, 30.0)])
    assert alertes.columns == [*mesures.columns, "prediction_panne"]
    assert {(x.machine_id, x.valeur) for x in alertes.collect()} == {
        ("P-1", 60.0),
        ("PETITE", 15.0),
        ("PETITE", 85.0),  # sans seuil propre, la règle générale s'applique
    }


def test_machine_en_maintenance_ignoree(spark):
    reglages = traitement_kpi.Reglages()
    mesures = T.valides(decoder(spark, mesure(), mesure(machine="ARRET")))
    assert reglages.surveillees(mesures).count() == 2
    reglages.maintenance = ["ARRET"]
    assert [x.machine_id for x in reglages.surveillees(mesures).collect()] == ["P-1"]


def test_fenetres_ml(spark):
    """Niveau et tendance exacts ; une machine sans vibration est ignorée."""
    messages = []
    for i in range(0, 30, 2):
        messages += [
            mesure("temperature", 50.0 + i, i),
            mesure("pression", 12.0, i),
            mesure("vibration", 1.5, i),
            mesure("debit", 120.0, i),
            mesure("temperature", 50.0, i, machine="INCOMPLETE"),
            mesure("pression", 12.0, i, machine="INCOMPLETE"),
        ]
    lignes = T.fenetres_ml(T.valides(decoder(spark, *messages))).collect()
    assert {x.machine_id for x in lignes} == {"P-1"}
    (x,) = [x for x in lignes if x.timestamp.minute == 0 and x.timestamp.second == 30]
    assert x.temperature == pytest.approx(64.0)
    assert x.temperature_tendance == pytest.approx(1.0)
    assert (x.pression, x.pression_dispersion, x.pression_tendance) == (12.0, 0.0, 0.0)


def test_kpis(spark):
    mesures = T.valides(decoder(spark, mesure(valeur=40.0), mesure(valeur=60.0, seconde=30)))
    obtenu = {x.type_kpi: (x.valeur, x.unite) for x in T.kpis(mesures).collect()}
    assert obtenu == {"moyenne_temperature": (50.0, "°C"), "maximum_temperature": (60.0, "°C")}


def test_generation():
    assert generer(2, 200) == generer(2, 200)
    _, verites = generer(12, 2500)
    assert {v["classe"] for v in verites} == {0, 1, 2, 3}
    assert all(v["delai"] is None or v["delai"] <= 120 for v in verites if v["classe"])


@pytest.fixture(scope="session")
def entraine(spark):
    return entrainer(spark, nb_machines=16, cycles=2000)


def test_modele_compare_aux_seuils(entraine):
    m = entraine[1]
    modele, prevention = m["modele"], m["reference_seuils_prevention"]
    assert modele["f1"] > prevention["f1"]
    assert modele["fausses_alertes"] < prevention["fausses_alertes"]
    assert modele["pannes_annoncees_60s_avant"] >= 0.8 * modele["pannes"]
    assert m["diagnostic_exact"] > 0.9


@pytest.fixture
def predicteur(spark, entraine, tmp_path, monkeypatch):
    """Predicteur branché sur un modèle publié ; écritures et envois sont capturés."""
    monkeypatch.setattr(modeles, "RACINE", str(tmp_path))
    monkeypatch.setattr(modeles.lire_courant, "__defaults__", (str(tmp_path),))
    entraine[0].write().save(f"file://{tmp_path}/v1")
    modeles.publier("v1", {"donnees": "simulées"}, T.FEATURES, tmp_path)
    p = traitement_kpi.Predicteur(traitement_kpi.Notificateur(), traitement_kpi.Reglages())
    p.ecrits, p.notifies = [], []
    monkeypatch.setattr(traitement_kpi, "ecrire", lambda df, t: p.ecrits.extend(df.collect()))
    monkeypatch.setattr(p.notificateur, "envoyer", lambda m, _: p.notifies.append(m))
    return p


def lot_ml(spark):
    # machine, puis (niveau, dispersion, tendance) de température, pression, vibration, débit
    lignes = [
        ("t", "OK", 50.0, 0.3, 0.0, 12.7, 0.1, 0.0, 1.5, 0.1, 0.0, 120.0, 1.0, 0.0),
        ("t", "PALIER", 95.0, 4.0, 0.3, 12.7, 0.1, 0.0, 6.4, 0.2, 0.01, 116.0, 1.0, 0.0),
        ("t", "FUITE", 54.0, 0.3, 0.0, 6.2, 0.2, 0.0, 1.9, 0.1, 0.0, 70.0, 1.0, 0.0),
    ]
    return spark.createDataFrame(lignes, ["timestamp", "machine_id", *T.FEATURES])


def test_prediction_et_diagnostic(spark, predicteur):
    predicteur.traiter(lot_ml(spark), 0)
    messages = {x.machine_id: x.message for x in predicteur.ecrits}
    assert set(messages) == set(predicteur.notifies) == {"PALIER", "FUITE"}
    assert messages["PALIER"].startswith("IA : usure de palier probable")
    assert messages["FUITE"].startswith("IA : fuite probable")


def test_flux_demarre_avant_le_modele(spark, entraine, tmp_path, monkeypatch):
    """Régression : les lots ignorés faute de modèle tuaient le flux à l'arrivée du modèle."""
    monkeypatch.setattr(modeles, "RACINE", str(tmp_path))
    monkeypatch.setattr(modeles.lire_courant, "__defaults__", (str(tmp_path),))
    source = tmp_path / "source"
    source.mkdir()
    predicteur = traitement_kpi.Predicteur(
        traitement_kpi.Notificateur(), traitement_kpi.Reglages()
    )
    monkeypatch.setattr(traitement_kpi, "ecrire", lambda df, _: df.collect())
    monkeypatch.setattr(predicteur.notificateur, "envoyer", lambda *_: None)
    for lot in range(3):
        if lot == 2:
            entraine[0].write().save(f"file://{tmp_path}/v1")
            modeles.publier("v1", {"donnees": "simulées"}, T.FEATURES, tmp_path)
        lignes = [mesure(t, 5.0, s) for t in T.CAPTEURS for s in range(lot * 15, lot * 15 + 15, 2)]
        (source / f"{lot}.txt").write_text("\n".join(lignes), encoding="utf-8")
        flux = T.valides(T.decoder(spark.readStream.text(str(source))))
        requete = (
            T.fenetres_ml(flux.withWatermark("timestamp", "10 seconds"))
            .writeStream.foreachBatch(predicteur.traiter)
            .option("checkpointLocation", str(tmp_path / "checkpoint"))
            .trigger(availableNow=True)
            .start()
        )
        requete.awaitTermination(60)
        assert requete.exception() is None
    assert predicteur.modele is not None


def test_modele_simule_desactive_sur_capteurs_reels(spark, predicteur, monkeypatch):
    monkeypatch.setattr(traitement_kpi, "SIMULATION", False)
    predicteur.traiter(lot_ml(spark), 0)
    assert predicteur.modele is None and predicteur.ecrits == []


def test_modele_d_une_autre_version_ignore(spark, predicteur, tmp_path):
    modeles.publier("v0", {}, ["temperature"], tmp_path)
    predicteur.traiter(lot_ml(spark), 0)
    assert predicteur.modele is None and predicteur.ecrits == []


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
    n.envoyer("A", "m", source="pression")
    assert [e["machine_id"] for e in envois] == ["A", "B", "A"]


def test_publication(tmp_path):
    assert modeles.lire_courant(tmp_path) is None
    modeles.publier("v1", {"f1": 0.9}, T.FEATURES, tmp_path)
    modeles.publier("v2", {"f1": 0.95}, T.FEATURES, tmp_path)
    assert modeles.lire_courant(tmp_path)["version"] == "v2"
    assert not (tmp_path / "courant.json.tmp").exists()
