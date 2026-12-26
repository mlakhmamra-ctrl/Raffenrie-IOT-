"""API de gestion de la raffinerie : capteurs, règles, alertes et pipelines."""
import base64
import logging
import mimetypes
import os
import secrets
import smtplib
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Literal, Optional

import docker
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import db
from security import (
    HACHE_FACTICE,
    LimiteurTentatives,
    creer_session,
    lire_session,
    verifier_mot_de_passe,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("raffinerie.api")

SHARE_USERNAME = os.getenv("SHARE_USERNAME")
SHARE_PASSWORD = os.getenv("SHARE_PASSWORD")
INTERNAL_API_TOKEN = os.getenv("INTERNAL_API_TOKEN")
SESSION_SECRET = os.getenv("SESSION_SECRET")
if not SESSION_SECRET:
    SESSION_SECRET = secrets.token_hex(32)
    log.warning("SESSION_SECRET absent : les sessions seront perdues au redémarrage")

COOKIE = "session"
DUREE_SESSION = 8 * 3600
# Unité imposée : un seuil en bar n'a aucun sens pour une mesure en psi.
UNITES = {"temperature": "°C", "pression": "bar", "vibration": "mm/s"}
SIMULATION = os.getenv("SIMULATION", "1") == "1"
PIPELINES = ["simulateur", "bridge", "spark-streaming", "spark-train"]
limiteur = LimiteurTentatives()


@asynccontextmanager
async def cycle_de_vie(_: FastAPI):
    db.initialiser()
    threading.Thread(target=surveiller, daemon=True).start()
    yield


app = FastAPI(title="Raffinerie IoT Management", version="3.0.0", lifespan=cycle_de_vie)


def _egal(a: str, b: str) -> bool:
    return secrets.compare_digest(a.encode(), b.encode())


def _jeton_interne_valide(jeton: Optional[str]) -> bool:
    return bool(INTERNAL_API_TOKEN and jeton and _egal(jeton, INTERNAL_API_TOKEN))


def _basic_valide(entete: str) -> bool:
    if not entete.startswith("Basic "):
        return False
    try:
        nom, mdp = base64.b64decode(entete[6:]).decode("utf-8").split(":", 1)
    except ValueError:
        return False
    return _egal(nom, SHARE_USERNAME) and _egal(mdp, SHARE_PASSWORD)


@app.middleware("http")
async def proteger_acces_partage(request: Request, call_next):
    """Authentification Basic supplémentaire lors d'un partage par tunnel."""
    exempte = request.url.path == "/api/health" or (
        request.url.path == "/api/notify"
        and _jeton_interne_valide(request.headers.get("X-Internal-Token"))
    )
    if SHARE_USERNAME and SHARE_PASSWORD and not exempte:
        if not _basic_valide(request.headers.get("Authorization", "")):
            return Response(
                status_code=401,
                headers={"WWW-Authenticate": 'Basic realm="Raffinerie IoT"'},
            )
    reponse = await call_next(request)
    reponse.headers["X-Content-Type-Options"] = "nosniff"
    reponse.headers["X-Frame-Options"] = "DENY"
    reponse.headers["Referrer-Policy"] = "same-origin"
    # Tout est servi localement : l'interface marche sans Internet et refuse tout script externe.
    if not request.url.path.startswith(("/docs", "/redoc")):
        reponse.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; object-src 'none'; "
            "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
        )
    reponse.headers.setdefault("Cache-Control", "no-cache")
    return reponse


@app.exception_handler(db.BaseIndisponible)
async def base_indisponible(_: Request, __: db.BaseIndisponible):
    return JSONResponse(status_code=503, content={"detail": "Base de données indisponible"})


# --- Modèles ---
TypeCapteur = Literal["temperature", "pression", "vibration"]
Identifiant = r"^[A-Za-z0-9_-]+$"


class Connexion(BaseModel):
    username: str = Field(min_length=1, max_length=50)
    password: str = Field(min_length=1, max_length=255)


class Capteur(BaseModel):
    machine_id: str = Field(pattern=Identifiant, max_length=50)
    type_capteur: TypeCapteur
    description: str = Field(default="", max_length=500)


class Regle(BaseModel):
    seuil_critique: float = Field(ge=0, le=1000)
    seuil_prevention: float = Field(ge=0, le=1000)
    message_alerte: str = Field(default="", max_length=500)


class Notification(BaseModel):
    machine_id: str = Field(pattern=Identifiant, max_length=50)
    message: str = Field(max_length=500)
    severity: Literal["INFO", "WARNING", "CRITICAL"]


# --- Authentification ---
def utilisateur(request: Request) -> dict:
    session = lire_session(request.cookies.get(COOKIE, ""), SESSION_SECRET)
    if not session:
        raise HTTPException(401, "Authentification requise")
    return session


def administrateur(user: dict = Depends(utilisateur)) -> dict:
    if user["role"] != "admin":
        raise HTTPException(403, "Réservé aux administrateurs")
    return user


@app.post("/api/login")
def login(identifiants: Connexion, request: Request, response: Response):
    cle = (request.client.host if request.client else "", identifiants.username)
    if limiteur.est_bloque(cle):
        raise HTTPException(429, "Trop de tentatives, réessayez dans quelques minutes")
    with db.curseur() as cur:
        cur.execute(
            "SELECT username, password, role FROM users WHERE username = %s",
            (identifiants.username,),
        )
        trouve = cur.fetchone()
    valide = verifier_mot_de_passe(
        identifiants.password, trouve["password"] if trouve else HACHE_FACTICE
    )
    if not (trouve and valide):
        limiteur.echec(cle)
        raise HTTPException(401, "Identifiants incorrects")
    limiteur.succes(cle)
    https = "https" in (request.url.scheme, request.headers.get("X-Forwarded-Proto"))
    response.set_cookie(
        COOKIE,
        creer_session(trouve["username"], trouve["role"], SESSION_SECRET, DUREE_SESSION),
        max_age=DUREE_SESSION,
        httponly=True,
        samesite="strict",
        secure=https,
    )
    return {"username": trouve["username"], "role": trouve["role"]}


@app.post("/api/logout")
def logout(response: Response):
    response.delete_cookie(COOKIE)
    return {"status": "success"}


@app.get("/api/me")
def moi(user: dict = Depends(utilisateur)):
    return {**user, "simulation": SIMULATION}


@app.get("/api/health")
def sante():
    with db.curseur() as cur:
        cur.execute("SELECT 1")
    return {"status": "ok"}


# --- Pipelines ---
def client_docker():
    # API bas niveau : elle adresse les conteneurs par nom, seule forme
    # acceptée par le proxy qui filtre l'accès au démon Docker.
    return docker.APIClient(base_url=os.getenv("DOCKER_HOST"), version="auto", timeout=40)


@app.get("/api/pipelines", dependencies=[Depends(utilisateur)])
def lister_pipelines():
    try:
        client = client_docker()
    except docker.errors.DockerException as e:
        log.error("Docker indisponible : %s", e)
        return [{"name": nom, "status": "unavailable"} for nom in PIPELINES]
    resultat = []
    for nom in PIPELINES:
        try:
            etat = client.inspect_container(nom)["State"]
            resultat.append(
                {"name": nom, "status": etat["Status"], "exit_code": etat.get("ExitCode")}
            )
        except docker.errors.NotFound:
            resultat.append({"name": nom, "status": "not_found"})
        except docker.errors.DockerException as e:
            log.error("Lecture de %s impossible : %s", nom, e)
            resultat.append({"name": nom, "status": "unavailable"})
    return resultat


@app.post("/api/pipelines/{nom}/{action}")
def piloter_pipeline(
    nom: str, action: Literal["start", "stop"], user: dict = Depends(administrateur)
):
    if nom not in PIPELINES:
        raise HTTPException(404, "Pipeline inconnu")
    try:
        getattr(client_docker(), action)(nom)
    except docker.errors.NotFound:
        raise HTTPException(404, "Conteneur introuvable") from None
    except docker.errors.DockerException as e:
        log.error("Échec %s sur %s : %s", action, nom, e)
        raise HTTPException(502, f"Échec de l'action sur {nom}") from None
    log.info("%s : %s par %s", nom, action, user["username"])
    return {"status": "success"}


# --- Capteurs ---
@app.get("/api/sensors", dependencies=[Depends(utilisateur)])
def lister_capteurs():
    with db.curseur() as cur:
        cur.execute("SELECT * FROM metadata_sensors ORDER BY machine_id, type_capteur")
        return cur.fetchall()


@app.post("/api/sensors", status_code=201, dependencies=[Depends(administrateur)])
def ajouter_capteur(c: Capteur):
    with db.curseur() as cur:
        # WHERE NOT EXISTS : les bases antérieures n'ont pas la contrainte UNIQUE.
        cur.execute(
            "INSERT INTO metadata_sensors (machine_id, type_capteur, unite, description) "
            "SELECT %s, %s, %s, %s WHERE NOT EXISTS "
            "(SELECT 1 FROM metadata_sensors WHERE machine_id = %s AND type_capteur = %s)",
            (
                c.machine_id,
                c.type_capteur,
                UNITES[c.type_capteur],
                c.description,
                c.machine_id,
                c.type_capteur,
            ),
        )
        if cur.rowcount == 0:
            raise HTTPException(409, "Ce capteur existe déjà")
    return {"status": "success"}


@app.delete("/api/sensors/{machine_id}")
def supprimer_machine(machine_id: str, user: dict = Depends(administrateur)):
    with db.curseur() as cur:
        cur.execute("DELETE FROM metadata_sensors WHERE machine_id = %s", (machine_id,))
        if cur.rowcount == 0:
            raise HTTPException(404, "Machine inconnue")
        for table in ("mesures_filtrees", "predictions_ia", "predictions_ml", "kpi_indicateurs"):
            cur.execute(f"DELETE FROM {table} WHERE machine_id = %s", (machine_id,))
    log.info("Machine %s supprimée par %s", machine_id, user["username"])
    return {"status": "success"}


# --- Règles ---
@app.get("/api/rules", dependencies=[Depends(utilisateur)])
def lister_regles():
    with db.curseur() as cur:
        cur.execute("SELECT * FROM alert_rules ORDER BY id")
        return cur.fetchall()


@app.put("/api/rules/{rule_id}", dependencies=[Depends(administrateur)])
def modifier_regle(rule_id: int, r: Regle):
    with db.curseur() as cur:
        cur.execute("SELECT type_capteur FROM alert_rules WHERE id = %s", (rule_id,))
        regle = cur.fetchone()
        if not regle:
            raise HTTPException(404, "Règle inconnue")
        # La pression est dangereuse quand elle est basse, les autres quand elles sont hautes.
        ecart = r.seuil_critique - r.seuil_prevention
        if (ecart if regle["type_capteur"] != "pression" else -ecart) < 0:
            raise HTTPException(422, "Le seuil de prévention doit être atteint avant le critique")
        cur.execute(
            "UPDATE alert_rules SET seuil_critique = %s, seuil_prevention = %s, "
            "message_alerte = %s WHERE id = %s",
            (r.seuil_critique, r.seuil_prevention, r.message_alerte, rule_id),
        )
    return {"status": "success"}


# --- Données ---
# Les alertes sont enregistrées à chaque mesure (toutes les 2 s). Un opérateur veut voir
# UNE alarme avec un début et une fin : on regroupe celles séparées de moins d'une minute.
ALARMES_SQL = """
WITH brut AS (
    SELECT timestamp, machine_id, type_capteur AS source, valeur,
           prediction_panne LIKE 'ALERTE%%' AS critique, NULL AS cause
    FROM predictions_ia
    WHERE timestamp > (now() AT TIME ZONE 'utc') - make_interval(hours => %(heures)s)
    UNION ALL
    SELECT timestamp, machine_id, 'ia', substring(message FROM '([0-9]+) %%')::float,
           FALSE, substring(message FROM 'IA : (.*) \\(')
    FROM predictions_ml
    WHERE timestamp > (now() AT TIME ZONE 'utc') - make_interval(hours => %(heures)s)
), marques AS (
    SELECT *, CASE WHEN timestamp - lag(timestamp) OVER w > INTERVAL '1 minute'
                   THEN 1 ELSE 0 END AS rupture
    FROM brut WINDOW w AS (PARTITION BY machine_id, source ORDER BY timestamp)
), episodes AS (
    SELECT *, sum(rupture) OVER (PARTITION BY machine_id, source ORDER BY timestamp) AS episode
    FROM marques
)
SELECT machine_id, source, min(timestamp) AS debut, max(timestamp) AS fin,
       min(timestamp) FILTER (WHERE critique) AS critique_debut,
       CASE WHEN source = 'ia' THEN 'prediction'
            WHEN bool_or(critique) THEN 'critique' ELSE 'attention' END AS niveau,
       CASE WHEN source = 'pression' THEN min(valeur) ELSE max(valeur) END AS extreme,
       (array_agg(cause ORDER BY timestamp DESC))[1] AS cause,
       max(timestamp) > (now() AT TIME ZONE 'utc') - INTERVAL '30 seconds' AS active
FROM episodes
WHERE %(machine)s::text IS NULL OR machine_id = %(machine)s
GROUP BY machine_id, source, episode
ORDER BY active DESC, debut DESC
LIMIT 500
"""


@app.get("/api/alarms", dependencies=[Depends(utilisateur)])
def alarmes(
    heures: int = Query(24, ge=1, le=720), machine_id: Optional[str] = Query(None, max_length=50)
):
    with db.curseur() as cur:
        cur.execute(ALARMES_SQL, {"heures": heures, "machine": machine_id})
        return cur.fetchall()


@app.get("/api/latest", dependencies=[Depends(utilisateur)])
def dernieres_mesures():
    """Dernière mesure de chaque capteur. Au-delà de 24 h, il est considéré comme muet."""
    with db.curseur() as cur:
        cur.execute(
            "SELECT DISTINCT ON (machine_id, type_capteur) * FROM mesures_filtrees "
            "WHERE timestamp > (now() AT TIME ZONE 'utc') - INTERVAL '24 hours' "
            "ORDER BY machine_id, type_capteur, timestamp DESC"
        )
        return cur.fetchall()


@app.get("/api/trends", dependencies=[Depends(utilisateur)])
def tendances():
    """Trente dernières minutes de toutes les machines, en 60 points par capteur."""
    with db.curseur() as cur:
        cur.execute(
            "SELECT machine_id, type_capteur, avg(valeur) AS valeur, "
            "time_bucket(INTERVAL '30 seconds', timestamp) AS timestamp FROM mesures_filtrees "
            "WHERE timestamp > (now() AT TIME ZONE 'utc') - INTERVAL '30 minutes' "
            "GROUP BY 1, 2, 4 ORDER BY 4"
        )
        return cur.fetchall()


@app.get("/api/history", dependencies=[Depends(utilisateur)])
def historique(machine_id: str = Query(max_length=50), minutes: int = Query(10, ge=1, le=1440)):
    """Courbes d'une machine, réduites à 300 points par capteur.

    Chaque point garde la valeur la plus défavorable de son intervalle : une
    moyenne ferait disparaître les pics.
    """
    with db.curseur() as cur:
        cur.execute(
            "SELECT time_bucket(make_interval(secs => %s), timestamp) AS timestamp, type_capteur, "
            "CASE WHEN type_capteur = 'pression' THEN min(valeur) ELSE max(valeur) END AS valeur "
            "FROM mesures_filtrees WHERE machine_id = %s "
            "AND timestamp > (now() AT TIME ZONE 'utc') - make_interval(mins => %s) "
            "GROUP BY 1, 2 ORDER BY 1",
            (max(2, minutes * 60 // 300), machine_id, minutes),
        )
        return cur.fetchall()


@app.post("/api/notify")
def notifier(n: Notification, x_internal_token: Optional[str] = Header(None)):
    """Appelé par Spark uniquement, avec le jeton interne partagé."""
    if not _jeton_interne_valide(x_internal_token):
        raise HTTPException(401, "Jeton interne invalide")
    try:
        envoyer_email(
            f"ALERTE {n.severity} : {n.machine_id}",
            f"Machine : {n.machine_id}\nSévérité : {n.severity}\n\n{n.message}",
        )
    except OSError as e:
        log.error("Envoi SMTP impossible : %s", e)
        raise HTTPException(502, "Envoi de l'e-mail impossible") from None
    return {"status": "sent"}


def envoyer_email(sujet: str, texte: str):
    msg = EmailMessage()
    msg["Subject"] = sujet
    msg["From"] = "system@raffinerie.example"
    msg["To"] = os.getenv("ALERT_EMAIL_RECIPIENT", "operator@example.com")
    msg.set_content(f"Date : {datetime.now(timezone.utc):%Y-%m-%d %H:%M:%S} UTC\n{texte}\n")
    with smtplib.SMTP(
        os.getenv("SMTP_SERVER", "mailhog"), int(os.getenv("SMTP_PORT", "1025")), timeout=10
    ) as smtp:
        smtp.send_message(msg)


# --- Surveillance de la chaîne ---
class Veilleur:
    """Un e-mail si plus aucune mesure n'arrive, un autre au retour. Pas de répétition.

    L'absence de mesures révèle toute panne de la chaîne : capteurs, MQTT, Kafka ou Spark.
    """

    MUET_S, DELAI_S = 60, 180  # le délai laisse à la chaîne le temps de démarrer

    def __init__(self):
        self.depuis, self.alerte = None, False

    def verifier(self, retard, maintenant):
        """`retard` : âge en secondes de la dernière mesure, None si inconnu."""
        if retard is not None and retard <= self.MUET_S:
            if self.alerte:
                envoyer_email("RETOUR À LA NORMALE", "Les mesures arrivent de nouveau.")
            self.depuis, self.alerte = None, False
            return
        if self.depuis is None:
            self.depuis = maintenant
        if not self.alerte and maintenant - self.depuis >= self.DELAI_S:
            envoyer_email(
                "ALERTE CRITICAL : plus aucune mesure",
                "La surveillance ne reçoit plus de mesures : les pannes ne sont plus détectées.\n"
                "Vérifier la page Services de l'interface.",
            )
            self.alerte = True


def age_derniere_mesure():
    try:
        with db.curseur() as cur:
            cur.execute(
                "SELECT extract(epoch FROM (now() AT TIME ZONE 'utc') - max(timestamp))::float "
                "AS retard FROM mesures_filtrees"
            )
            return cur.fetchone()["retard"]
    except db.BaseIndisponible:
        return None


def surveiller(periode=15):
    veilleur = Veilleur()
    while True:
        try:
            veilleur.verifier(age_derniere_mesure(), time.monotonic())
        except Exception:  # la surveillance ne doit jamais s'arrêter
            log.exception("Contrôle des mesures échoué, nouvel essai")
        time.sleep(periode)


# Type absent de l'image Python allégée.
mimetypes.add_type("image/webp", ".webp")
app.mount("/", StaticFiles(directory=Path(__file__).parent / "static", html=True), name="static")
