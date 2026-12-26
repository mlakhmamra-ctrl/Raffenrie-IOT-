import base64
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import db
import main
from security import LimiteurTentatives, creer_session, hacher_mot_de_passe

JETON = "jeton-interne"


class FauxCurseur:
    """Répond d'après un fragment de requête et garde la trace des exécutions."""

    def __init__(self):
        self.requetes, self.reponses, self.rowcount, self._courant = [], {}, 1, []

    def execute(self, sql, params=None):
        self.requetes.append((sql, params))
        self._courant = next((v for k, v in self.reponses.items() if k in sql), [])

    def fetchone(self):
        return self._courant[0] if self._courant else None

    def fetchall(self):
        return self._courant


@pytest.fixture
def cur(monkeypatch):
    c = FauxCurseur()

    @contextmanager
    def curseur():
        yield c

    monkeypatch.setattr(db, "curseur", curseur)
    monkeypatch.setattr(main, "INTERNAL_API_TOKEN", JETON)
    monkeypatch.setattr(main, "SHARE_USERNAME", None)
    monkeypatch.setattr(main, "SHARE_PASSWORD", None)
    monkeypatch.setattr(main, "limiteur", LimiteurTentatives())
    return c


@pytest.fixture
def client(cur):
    return TestClient(main.app)  # sans `with` : pas d'initialisation de la base


def connecter(client, role):
    client.cookies.set("session", creer_session("u", role, main.SESSION_SECRET, 60))
    return client


ROUTES = [
    ("GET", "/api/me"),
    ("GET", "/api/pipelines"),
    ("GET", "/api/sensors"),
    ("GET", "/api/rules"),
    ("GET", "/api/latest"),
    ("POST", "/api/pipelines/bridge/stop"),
    ("POST", "/api/sensors"),
    ("DELETE", "/api/sensors/P-101"),
    ("PUT", "/api/rules/1"),
    ("POST", "/api/notify"),
    ("GET", "/api/history"),
    ("GET", "/api/alarms"),
    ("GET", "/api/trends"),
]
CORPS = {
    "/api/sensors": {"machine_id": "P-1", "type_capteur": "pression"},
    "/api/rules/1": {"seuil_critique": 130, "seuil_prevention": 110},
    "/api/notify": {"machine_id": "P-1", "message": "m", "severity": "CRITICAL"},
}


def test_aucune_route_oubliee():
    publiques = {"/api/login", "/api/logout", "/api/health"}
    declarees = {r.path for r in main.app.routes if r.path.startswith("/api/")} - publiques
    modeles = {
        "/api/pipelines/bridge/stop": "/api/pipelines/{nom}/{action}",
        "/api/sensors/P-101": "/api/sensors/{machine_id}",
        "/api/rules/1": "/api/rules/{rule_id}",
    }
    assert declarees == {modeles.get(chemin, chemin) for _, chemin in ROUTES}


@pytest.mark.parametrize("methode,chemin", ROUTES)
def test_anonyme_refuse(client, cur, methode, chemin):
    assert client.request(methode, chemin, json=CORPS.get(chemin)).status_code == 401
    assert cur.requetes == []


@pytest.mark.parametrize("methode,chemin", ROUTES[5:9])
def test_operateur_ne_modifie_rien(client, cur, methode, chemin):
    r = connecter(client, "operator").request(methode, chemin, json=CORPS.get(chemin))
    assert r.status_code == 403
    assert cur.requetes == []


def test_connexion_puis_deconnexion(client, cur):
    cur.reponses["FROM users"] = [
        {"username": "a", "password": hacher_mot_de_passe("bon"), "role": "admin"}
    ]
    r = client.post("/api/login", json={"username": "a", "password": "bon"})
    assert r.json() == {"username": "a", "role": "admin"}
    assert "HttpOnly" in r.headers["set-cookie"] and "SameSite=strict" in r.headers["set-cookie"]
    assert client.get("/api/me").json()["username"] == "a"
    client.post("/api/logout")
    assert client.get("/api/me").status_code == 401


def test_cookie_secure_derriere_https(client, cur):
    cur.reponses["FROM users"] = [
        {"username": "a", "password": hacher_mot_de_passe("bon"), "role": "admin"}
    ]
    r = client.post(
        "/api/login",
        json={"username": "a", "password": "bon"},
        headers={"X-Forwarded-Proto": "https"},
    )
    assert "Secure" in r.headers["set-cookie"]


def test_blocage_apres_cinq_echecs(client):
    codes = [
        client.post("/api/login", json={"username": "a", "password": "x"}).status_code
        for _ in range(6)
    ]
    assert codes == [401] * 5 + [429]


def test_unite_imposee_par_le_type(client, cur):
    corps = {**CORPS["/api/sensors"], "unite": "psi"}
    assert connecter(client, "admin").post("/api/sensors", json=corps).status_code == 201
    assert cur.requetes[0][1][2] == "bar"


def test_parametres_de_consultation(client, cur):
    connecter(client, "operator")
    assert client.get("/api/latest").status_code == 200
    assert client.get("/api/history?machine_id=P-1&minutes=1440").status_code == 200
    assert cur.requetes[-1][1] == (288, "P-1", 1440)
    assert client.get("/api/history?machine_id=P-1&minutes=9999").status_code == 422
    assert client.get("/api/alarms?machine_id=P-1").status_code == 200
    assert cur.requetes[-1][1] == {"heures": 24, "machine": "P-1"}


def test_interface_autonome(client):
    """Aucune ressource externe : l'interface doit fonctionner sur un site sans Internet."""
    dossier = Path(main.__file__).parent / "static"
    for nom in ("index.html", "app.css", "app.js", "scene.js"):
        assert "://" not in (dossier / nom).read_text(encoding="utf-8")
    r = client.get("/")
    assert r.status_code == 200 and "default-src 'self'" in r.headers["Content-Security-Policy"]


def test_capteur_en_double(client, cur):
    cur.rowcount = 0
    r = connecter(client, "admin").post("/api/sensors", json=CORPS["/api/sensors"])
    assert r.status_code == 409


@pytest.mark.parametrize("machine_id", ["<img src=x>", "a b", "", "x" * 51])
def test_identifiant_machine_invalide(client, machine_id):
    corps = {**CORPS["/api/sensors"], "machine_id": machine_id}
    assert connecter(client, "admin").post("/api/sensors", json=corps).status_code == 422


@pytest.mark.parametrize(
    "capteur,critique,prevention,code",
    [
        ("temperature", 130, 110, 200),
        ("temperature", 100, 110, 422),
        ("pression", 8, 11, 200),
        ("pression", 11, 8, 422),
    ],
)
def test_ordre_des_seuils(client, cur, capteur, critique, prevention, code):
    cur.reponses["SELECT type_capteur"] = [{"type_capteur": capteur}]
    corps = {"seuil_critique": critique, "seuil_prevention": prevention}
    assert connecter(client, "admin").put("/api/rules/1", json=corps).status_code == code


def test_suppression_nettoie_toutes_les_tables(client, cur):
    assert connecter(client, "admin").delete("/api/sensors/P-101").status_code == 200
    sql = " ".join(s for s, _ in cur.requetes)
    for table in ("metadata_sensors", "mesures_filtrees", "predictions_ia", "predictions_ml"):
        assert table in sql


def test_partage_n_empeche_pas_les_notifications_spark(client, monkeypatch):
    """Régression : avec SHARE_*, Spark recevait un 401 et aucun e-mail ne partait."""
    monkeypatch.setattr(main, "SHARE_USERNAME", "s")
    monkeypatch.setattr(main, "SHARE_PASSWORD", "p")
    envoyes = []

    class FauxSMTP:
        def __init__(self, *_, **__): ...
        def __enter__(self):
            return self

        def __exit__(self, *_): ...
        def send_message(self, m):
            envoyes.append(m)

    monkeypatch.setattr(main.smtplib, "SMTP", FauxSMTP)
    r = client.post("/api/notify", json=CORPS["/api/notify"], headers={"X-Internal-Token": JETON})
    assert r.status_code == 200 and len(envoyes) == 1

    assert client.get("/").status_code == 401
    basic = base64.b64encode(b"s:p").decode()
    assert client.get("/", headers={"Authorization": f"Basic {basic}"}).status_code == 200


def test_base_indisponible(client, monkeypatch):
    @contextmanager
    def panne():
        raise db.BaseIndisponible
        yield

    monkeypatch.setattr(db, "curseur", panne)
    assert client.get("/api/health").status_code == 503


@pytest.mark.parametrize("jours,attendu", [("30", [(30,)]), ("0", [])])
def test_duree_de_conservation(cur, monkeypatch, jours, attendu):
    monkeypatch.setenv("RETENTION_JOURS", jours)
    db.initialiser()
    assert [p for s, p in cur.requetes if "add_retention_policy" in s] == attendu


def test_initialisation_hache_les_anciens_mots_de_passe(cur, monkeypatch):
    monkeypatch.setenv("APP_ADMIN_USERNAME", "admin")
    monkeypatch.setenv("APP_ADMIN_PASSWORD", "secret-admin")
    cur.reponses["SELECT id, password"] = [
        {"id": 1, "password": "en-clair"},
        {"id": 2, "password": hacher_mot_de_passe("x")},
    ]
    db.initialiser()
    maj = [p for s, p in cur.requetes if s.startswith("UPDATE users")]
    assert len(maj) == 1 and maj[0][1] == 1
    assert "en-clair" not in str(maj) and "secret-admin" not in str(cur.requetes)


def test_veilleur_un_seul_email_puis_retour(monkeypatch):
    emails = []
    monkeypatch.setattr(main, "envoyer_email", lambda sujet, _: emails.append(sujet))
    v = main.Veilleur()
    v.verifier(3, 0)
    v.verifier(70, 10)
    v.verifier(50000, 100)
    assert emails == []  # la chaîne a le temps de démarrer
    v.verifier(None, 190)
    v.verifier(400, 500)
    assert len(emails) == 1 and "plus aucune mesure" in emails[0]
    v.verifier(2, 600)
    v.verifier(2, 700)
    assert len(emails) == 2 and "RETOUR" in emails[1]


def test_veilleur_reessaie_si_l_email_echoue(monkeypatch):
    def panne(*_):
        raise OSError("smtp")

    v = main.Veilleur()
    v.verifier(None, 0)
    monkeypatch.setattr(main, "envoyer_email", panne)
    with pytest.raises(OSError):
        v.verifier(None, 200)
    assert not v.alerte


def test_age_inconnu_si_base_indisponible(monkeypatch):
    def curseur():
        raise main.db.BaseIndisponible

    monkeypatch.setattr(main.db, "curseur", curseur)
    assert main.age_derniere_mesure() is None
