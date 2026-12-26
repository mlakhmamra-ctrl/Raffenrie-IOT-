import pytest

import checkpoints

OFFSET = 'v1\n{"batchWatermarkMs":0}\n{"sensor-data":{"0":1}}'
COMMIT = 'v1\n{"nextBatchWatermarkMs":0}'


@pytest.fixture
def flux(tmp_path):
    f = tmp_path / "checkpoints" / "mesures"
    for d, contenu, lots in (("offsets", OFFSET, range(6)), ("commits", COMMIT, range(5))):
        (f / d).mkdir(parents=True)
        for n in lots:
            (f / d / str(n)).write_text(contenu)
            (f / d / f".{n}.crc").write_text("crc")
    (f / "metadata").write_text('{"id":"x"}')
    (f / "state/0/0").mkdir(parents=True)
    for n in range(1, 6):
        (f / f"state/0/0/{n}.delta").write_text("etat")
    return f


def reparer(flux):
    return checkpoints.reparer(str(flux.parent), flux.name)


def lots(flux, dossier):
    return checkpoints._lots(str(flux / dossier))


def test_checkpoint_sain_inchange(flux):
    assert reparer(flux) == "sain"
    assert lots(flux, "offsets") == list(range(6))
    assert not flux.parent.with_name("checkpoints-ecartes").exists()


def test_flux_jamais_lance(tmp_path):
    assert checkpoints.reparer(str(tmp_path), "absent") == "sain"


def test_cas_du_26_decembre(flux):
    """Deux derniers offsets et deux derniers commits vides, comme après la coupure."""
    for f in ("offsets/4", "offsets/5", "commits/3", "commits/4", "commits/.4.crc"):
        (flux / f).write_text("")
    assert reparer(flux) == "repare"
    assert lots(flux, "offsets") == lots(flux, "commits") == [0, 1, 2]
    ecartes = list(flux.parent.with_name("checkpoints-ecartes").rglob("offsets/5"))
    assert len(ecartes) == 1
    assert reparer(flux) == "sain"


def test_aucun_lot_non_valide_n_est_saute(flux):
    """Commit 3 perdu : le lot 3 doit être rejoué, donc l'offset 3 rester le dernier."""
    (flux / "commits/3").write_text("")
    (flux / "commits/4").write_text("")
    assert reparer(flux) == "repare"
    assert lots(flux, "commits")[-1] == 2
    assert lots(flux, "offsets")[-1] <= 3


@pytest.mark.parametrize("contenu", ["", "\0\0\0", "v1\n{coupé", "v1"])
def test_formes_de_corruption(flux, contenu):
    (flux / "offsets/5").write_text(contenu)
    assert reparer(flux) == "repare"
    assert lots(flux, "offsets")[-1] == 4


def test_etat_necessaire_abime(flux):
    (flux / "state/0/0/4.delta").write_text("")
    assert reparer(flux) == "reinitialise"
    assert not flux.exists()


def test_etat_posterieur_abime_sera_reecrit(flux):
    (flux / "state/0/0/6.delta").write_text("")
    assert reparer(flux) == "sain"


def test_metadata_vide(flux):
    (flux / "metadata").write_text("")
    assert reparer(flux) == "reinitialise"
