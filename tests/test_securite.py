from security import (
    LimiteurTentatives,
    creer_session,
    est_hache,
    hacher_mot_de_passe,
    lire_session,
    verifier_mot_de_passe,
)


def test_mot_de_passe():
    h = hacher_mot_de_passe("été-2026")
    assert est_hache(h) and "2026" not in h
    assert h != hacher_mot_de_passe("été-2026")
    assert verifier_mot_de_passe("été-2026", h)
    assert not verifier_mot_de_passe("autre", h)
    assert not verifier_mot_de_passe("clair", "clair")


def test_session():
    jeton = creer_session("a", "operator", "s", 60)
    assert lire_session(jeton, "s") == {"username": "a", "version": "operator"}
    assert lire_session(jeton, "autre") is None
    assert lire_session(creer_session("a", "admin", "s", -1), "s") is None
    corps_admin = creer_session("a", "admin", "x", 60).split(".")[0]
    assert lire_session(f"{corps_admin}.{jeton.split('.')[1]}", "s") is None
    for invalide in ("", "x", "a.b", "é.é"):
        assert lire_session(invalide, "s") is None


def test_limiteur():
    limite = LimiteurTentatives(maximum=2, fenetre=60)
    limite.echec("a")
    assert not limite.est_bloque("a")
    limite.echec("a")
    assert limite.est_bloque("a") and not limite.est_bloque("b")
    limite.succes("a")
    assert not limite.est_bloque("a")
