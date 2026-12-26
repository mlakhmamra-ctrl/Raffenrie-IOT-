import base64
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import db
import main
from security import LimiteurTentatives, creer_session, empreinte, hacher_mot_de_passe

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
def client(cur, monkeypatch):
    c = TestClient(main.app)  # sans `with` : pas d'initialisation de la base
    c.compte, original = None, main.compte
    monkeypatch.setattr(main, "compte", lambda nom: c.compte or original(nom))
    return c


HACHE = hacher_mot_de_passe("mot-de-passe-u")


def connecter(client, role):
    client.compte = {"username": "u", "password": HACHE, "role": role}
    client.cookies.set("session", creer_session("u", empreinte(HACHE), main.SESSION_SECRET, 60))
    return client


ROUTES = [
    ("GET", "/api/me"),
    ("GET", "/api/pipelines"),
    ("GET", "/api/sensors"),
    ("GET", "/api/rules"),
    ("GET", "/api/latest"),
    ("POST", "/api/notify"),
    ("GET", "/api/history"),
    ("GET", "/api/alarms"),
    ("GET", "/api/trends"),
    ("GET", "/api/machines"),
    ("GET", "/api/backups"),
    ("POST", "/api/alarms/ack"),
    ("PUT", "/api/me/password"),
    *(RESERVEES := [
        ("POST", "/api/pipelines/bridge/stop"),
        ("POST", "/api/sensors"),
        ("DELETE", "/api/sensors/P-101"),
        ("PUT", "/api/rules/1"),
        ("PUT", "/api/machines/P-1/seuils/debit"),
        ("DELETE", "/api/machines/P-1/seuils/debit"),
        ("PUT", "/api/machines/P-1/maintenance"),
        ("DELETE", "/api/machines/P-1/maintenance"),
        ("GET", "/api/users"),
        ("POST", "/api/users"),
        ("PUT", "/api/users/x"),
        ("DELETE", "/api/users/x"),
        ("GET", "/api/journal"),
    ]),
]
CORPS = {
    "/api/sensors": {"machine_id": "P-1", "type_capteur": "pression"},
    "/api/rules/1": {"seuil_critique": 130, "seuil_prevention": 110},
    "/api/notify": {"machine_id": "P-1", "message": "m", "severity": "CRITICAL"},
    "/api/machines/P-1/seuils/debit": {"seuil_critique": 20, "seuil_prevention": 30},
    "/api/machines/P-1/maintenance": {"motif": "révision"},
    "/api/alarms/ack": {"machine_id": "P-1", "source": "ia", "debut": "2026-01-01T00:00:00"},
    "/api/me/password": {"ancien": "mot-de-passe-u", "nouveau": "nouveau-mot-de-passe"},
    "/api/users": {"username": "x", "password": "mot-de-passe-x", "role": "operator"},
    "/api/users/x": {"role": "admin"},
}


def test_aucune_route_oubliee():
    publiques = {"/api/login", "/api/logout", "/api/health"}
    declarees = {r.path for r in main.app.routes if r.path.startswith("/api/")} - publiques
    modeles = {
        "/api/pipelines/bridge/stop": "/api/pipelines/{nom}/{action}",
        "/api/sensors/P-101": "/api/sensors/{machine_id}",
        "/api/rules/1": "/api/rules/{rule_id}",
        "/api/machines/P-1/seuils/debit": "/api/machines/{machine_id}/seuils/{type_capteur}",
        "/api/machines/P-1/maintenance": "/api/machines/{machine_id}/maintenance",
        "/api/users/x": "/api/users/{username}",
    }
    assert declarees == {modeles.get(chemin, chemin) for _, chemin in ROUTES}


@pytest.mark.parametrize("methode,chemin", ROUTES)
def test_anonyme_refuse(client, cur, methode, chemin):
    assert client.request(methode, chemin, json=CORPS.get(chemin)).status_code == 401
    assert cur.requetes == []


@pytest.mark.parametrize("methode,chemin", RESERVEES)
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
        ("debit", 75, 95, 200),
        ("debit", 95, 75, 422),
    ],
)
def test_ordre_des_seuils(client, cur, capteur, critique, prevention, code):
    cur.reponses["SELECT type_capteur"] = [{"type_capteur": capteur}]
    corps = {"seuil_critique": critique, "seuil_prevention": prevention}
    assert connecter(client, "admin").put("/api/rules/1", json=corps).status_code == code


def test_suppression_nettoie_toutes_les_tables(client, cur):
    assert connecter(client, "admin").delete("/api/sensors/P-101").status_code == 200
    sql = " ".join(s for s, _ in cur.requetes)
    for table in ("metadata_sensors", "journal", *main.TABLES_MACHINE):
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
    v = main.veilleur_mesures()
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

    v = main.veilleur_mesures()
    v.verifier(None, 0)
    monkeypatch.setattr(main, "envoyer_email", panne)
    with pytest.raises(OSError):
        v.verifier(None, 200)
    assert not v.alerte


def test_age_inconnu_si_base_indisponible(monkeypatch):
    def curseur():
        raise main.db.BaseIndisponible

    monkeypatch.setattr(main.db, "curseur", curseur)
    assert main.age("mesures_filtrees") is None


def test_compte_supprime_ou_mot_de_passe_change_ferme_la_session(client, cur):
    connecter(client, "operator")
    assert client.get("/api/me").status_code == 200
    client.compte = {**client.compte, "password": hacher_mot_de_passe("autre")}
    assert client.get("/api/me").status_code == 401
    client.compte = None  # la base ne connaît plus ce compte
    assert client.get("/api/me").status_code == 401


def test_changer_son_mot_de_passe(client, cur):
    connecter(client, "operator")
    corps = CORPS["/api/me/password"]
    assert client.put("/api/me/password", json={**corps, "ancien": "faux"}).status_code == 422
    assert client.put("/api/me/password", json={**corps, "nouveau": "court"}).status_code == 422
    assert cur.requetes == []
    r = client.put("/api/me/password", json=corps)
    assert r.status_code == 200 and "session=" in r.headers["set-cookie"]
    assert corps["nouveau"] not in str(cur.requetes)


def test_un_admin_ne_peut_pas_se_retirer_lui_meme(client, cur):
    connecter(client, "admin")
    assert client.delete("/api/users/u").status_code == 422
    assert client.put("/api/users/u", json={"role": "operator"}).status_code == 422
    assert cur.requetes == []


def test_les_actions_sont_journalisees_sans_secret(client, cur):
    connecter(client, "admin")
    cur.reponses["SELECT type_capteur"] = [{"type_capteur": "debit"}]
    cur.reponses["SELECT 1 FROM predictions_ml"] = [{"1": 1}]
    for methode, chemin in [*RESERVEES, ("POST", "/api/alarms/ack")]:
        if methode == "GET" or "pipelines" in chemin or chemin == "/api/rules/1":
            continue
        cur.requetes.clear()
        r = client.request(methode, chemin, json=CORPS.get(chemin))
        assert r.status_code in (200, 201), (methode, chemin, r.text)
        (trace,) = [p for s, p in cur.requetes if "INTO journal" in s]
        assert trace[0] == "u" and "mot-de-passe" not in trace[1]


def test_acquitter_une_alarme_inconnue(client, cur):
    r = connecter(client, "operator").post("/api/alarms/ack", json=CORPS["/api/alarms/ack"])
    assert r.status_code == 404
    assert not any("INSERT" in s for s, _ in cur.requetes)


@pytest.mark.parametrize(
    "active,par,envois", [(True, "u", 0), (True, None, 1), (False, "u", 1)]
)
def test_alarme_acquittee_sans_nouvel_email(client, cur, monkeypatch, active, par, envois):
    emails = []
    monkeypatch.setattr(main, "envoyer_email", lambda *a: emails.append(a))
    cur.reponses["WITH brut"] = [{"source": "debit", "active": active, "acquittee_par": par}]
    corps = {**CORPS["/api/notify"], "source": "debit"}
    r = client.post("/api/notify", json=corps, headers={"X-Internal-Token": JETON})
    assert r.status_code == 200 and len(emails) == envois


def test_email_envoye_meme_si_la_base_est_en_panne(client, monkeypatch):
    emails = []

    def panne():
        raise db.BaseIndisponible

    monkeypatch.setattr(db, "curseur", panne)
    monkeypatch.setattr(main, "envoyer_email", lambda *a: emails.append(a))
    corps = {**CORPS["/api/notify"], "source": "debit"}
    client.post("/api/notify", json=corps, headers={"X-Internal-Token": JETON})
    assert len(emails) == 1


def test_smtp_authentifie_et_chiffre(monkeypatch):
    appels = []

    class FauxSMTP:
        def __init__(self, hote, port, **_):
            appels.append((hote, port))

        def __enter__(self):
            return self

        def __exit__(self, *_): ...

        def __getattr__(self, nom):
            return lambda *a, **_: appels.append(nom)

    monkeypatch.setattr(main.smtplib, "SMTP", FauxSMTP)
    for k, v in {"SERVER": "s", "PORT": "587", "SECURITE": "starttls", "USER": "u"}.items():
        monkeypatch.setenv(f"SMTP_{k}", v)
    main.envoyer_email("a", "b")
    assert appels == [("s", 587), "starttls", "login", "send_message"]  # jamais login avant


def test_machine_muette(monkeypatch):
    emails, ages = [], {"A": 5, "B": 5}
    monkeypatch.setattr(main, "envoyer_email", lambda sujet, _: emails.append(sujet))
    monkeypatch.setattr(main, "ages_machines", lambda: ages)
    veilleurs = {}
    main.verifier_machines(veilleurs, 0)
    ages["B"] = 400
    main.verifier_machines(veilleurs, 10)
    main.verifier_machines(veilleurs, 80)
    assert len(emails) == 1 and "B ne répond plus" in emails[0]
    ages["A"] = 500  # tout est muet : l'alerte générale s'en charge
    main.verifier_machines(veilleurs, 500)
    assert len(emails) == 1
    del ages["B"]  # passée en maintenance
    ages["A"] = 5
    main.verifier_machines(veilleurs, 600)
    assert set(veilleurs) == {"A"} and len(emails) == 1


@pytest.mark.parametrize("simulation,ajouts", [("1", 1), ("0", 0)])
def test_debit_ajoute_aux_seules_machines_simulees(cur, monkeypatch, simulation, ajouts):
    monkeypatch.setenv("SIMULATION", simulation)
    db.initialiser()
    assert sum("INSERT INTO metadata_sensors" in s for s, _ in cur.requetes) == ajouts
