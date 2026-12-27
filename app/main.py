"""API de gestion de la raffinerie : capteurs, règles, alertes et pipelines."""
import base64
import logging
import mimetypes
import os
import secrets
import smtplib
import ssl
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Annotated, Literal, Optional, Union

import docker
import psycopg2
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi import Path as PathParam
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import db
from security import (
    HACHE_FACTICE,
    LimiteurTentatives,
    creer_session,
    empreinte,
    hacher_mot_de_passe,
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
UNITES = {"temperature": "°C", "pression": "bar", "vibration": "mm/s", "debit": "m³/h"}
BAS = ("pression", "debit")  # dangereux quand ils sont bas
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
TypeCapteur = Literal["temperature", "pression", "vibration", "debit"]
Identifiant = r"^[A-Za-z0-9_-]+$"


class Connexion(BaseModel):
    username: str = Field(min_length=1, max_length=50)
    password: str = Field(min_length=1, max_length=255)


class Capteur(BaseModel):
    machine_id: str = Field(pattern=Identifiant, max_length=50)
    type_capteur: TypeCapteur
    description: str = Field(default="", max_length=500)


class Seuils(BaseModel):
    seuil_critique: float = Field(ge=0, le=5000)
    seuil_prevention: float = Field(ge=0, le=5000)


class Regle(Seuils):
    message_alerte: str = Field(default="", max_length=500)


class Maintenance(BaseModel):
    motif: str = Field(min_length=1, max_length=500)


class Acquittement(BaseModel):
    machine_id: str = Field(pattern=Identifiant, max_length=50)
    source: Union[TypeCapteur, Literal["ia"]]
    debut: datetime
    commentaire: str = Field(default="", max_length=500)


MotDePasse = Field(min_length=10, max_length=255)


class Compte(BaseModel):
    username: str = Field(pattern=r"^[A-Za-z0-9._-]+$", max_length=50)
    password: str = MotDePasse
    role: Literal["operator", "admin"]


class ModificationCompte(BaseModel):
    password: Optional[str] = Field(default=None, min_length=10, max_length=255)
    role: Optional[Literal["operator", "admin"]] = None


class ChangementMotDePasse(BaseModel):
    ancien: str = Field(max_length=255)
    nouveau: str = MotDePasse


class Notification(BaseModel):
    machine_id: str = Field(pattern=Identifiant, max_length=50)
    message: str = Field(max_length=500)
    severity: Literal["INFO", "WARNING", "CRITICAL"]
    source: Optional[str] = Field(default=None, max_length=50)


# --- Authentification ---
def compte(username: str) -> Optional[dict]:
    with db.curseur() as cur:
        cur.execute("SELECT username, password, role FROM users WHERE username = %s", (username,))
        return cur.fetchone()


def utilisateur(request: Request) -> dict:
    """Relit le compte à chaque requête : une suppression ou un nouveau rôle agit aussitôt."""
    session = lire_session(request.cookies.get(COOKIE, ""), SESSION_SECRET)
    trouve = compte(session["username"]) if session else None
    if not trouve or empreinte(trouve["password"]) != session["version"]:
        raise HTTPException(401, "Authentification requise")
    return {"username": trouve["username"], "role": trouve["role"]}


def administrateur(user: dict = Depends(utilisateur)) -> dict:
    if user["role"] != "admin":
        raise HTTPException(403, "Réservé aux administrateurs")
    return user


def ouvrir_session(request: Request, response: Response, username: str, hache: str):
    https = "https" in (request.url.scheme, request.headers.get("X-Forwarded-Proto"))
    response.set_cookie(
        COOKIE,
        creer_session(username, empreinte(hache), SESSION_SECRET, DUREE_SESSION),
        max_age=DUREE_SESSION,
        httponly=True,
        samesite="strict",
        secure=https,
    )


def journaliser(cur, user: dict, action: str):
    """Dans la même transaction que l'action : l'une n'existe jamais sans l'autre."""
    cur.execute(
        "INSERT INTO journal (utilisateur, action) VALUES (%s, %s)", (user["username"], action)
    )


@app.post("/api/login")
def login(identifiants: Connexion, request: Request, response: Response):
    cle = (request.client.host if request.client else "", identifiants.username)
    if limiteur.est_bloque(cle):
        raise HTTPException(429, "Trop de tentatives, réessayez dans quelques minutes")
    trouve = compte(identifiants.username)
    valide = verifier_mot_de_passe(
        identifiants.password, trouve["password"] if trouve else HACHE_FACTICE
    )
    if not (trouve and valide):
        limiteur.echec(cle)
        raise HTTPException(401, "Identifiants incorrects")
    limiteur.succes(cle)
    ouvrir_session(request, response, trouve["username"], trouve["password"])
    return {"username": trouve["username"], "role": trouve["role"]}


@app.post("/api/logout")
def logout(response: Response):
    response.delete_cookie(COOKIE)
    return {"status": "success"}


@app.get("/api/me")
def moi(user: dict = Depends(utilisateur)):
    return {**user, "simulation": SIMULATION}


@app.put("/api/me/password")
def changer_mot_de_passe(
    c: ChangementMotDePasse,
    request: Request,
    response: Response,
    user: dict = Depends(utilisateur),
):
    cle = (request.client.host if request.client else "", user["username"])
    if limiteur.est_bloque(cle):
        raise HTTPException(429, "Trop de tentatives, réessayez dans quelques minutes")
    if not verifier_mot_de_passe(c.ancien, compte(user["username"])["password"]):
        limiteur.echec(cle)
        raise HTTPException(422, "Le mot de passe actuel est incorrect")
    hache = hacher_mot_de_passe(c.nouveau)
    with db.curseur() as cur:
        cur.execute(
            "UPDATE users SET password = %s WHERE username = %s", (hache, user["username"])
        )
        journaliser(cur, user, "Mot de passe changé")
    ouvrir_session(request, response, user["username"], hache)
    return {"status": "success"}


# --- Comptes ---
@app.get("/api/users", dependencies=[Depends(administrateur)])
def lister_comptes():
    with db.curseur() as cur:
        cur.execute("SELECT username, role FROM users ORDER BY username")
        return cur.fetchall()


@app.post("/api/users", status_code=201)
def creer_compte(c: Compte, user: dict = Depends(administrateur)):
    with db.curseur() as cur:
        cur.execute(
            "INSERT INTO users (username, password, role) VALUES (%s, %s, %s) "
            "ON CONFLICT (username) DO NOTHING",
            (c.username, hacher_mot_de_passe(c.password), c.role),
        )
        if cur.rowcount == 0:
            raise HTTPException(409, "Ce compte existe déjà")
        journaliser(cur, user, f"Compte {c.username} créé ({c.role})")
    return {"status": "success"}


def _pas_soi_meme(username: str, user: dict):
    # Il reste ainsi toujours au moins un administrateur : celui qui agit.
    if username == user["username"]:
        raise HTTPException(422, "Un autre administrateur doit modifier votre compte")


@app.put("/api/users/{username}")
def modifier_compte(username: str, m: ModificationCompte, user: dict = Depends(administrateur)):
    _pas_soi_meme(username, user)
    with db.curseur() as cur:
        cur.execute(
            "UPDATE users SET password = COALESCE(%s, password), role = COALESCE(%s, role) "
            "WHERE username = %s",
            (m.password and hacher_mot_de_passe(m.password), m.role, username),
        )
        if cur.rowcount == 0:
            raise HTTPException(404, "Compte inconnu")
        faits = [f"rôle {m.role}"] if m.role else []
        faits += ["mot de passe réinitialisé"] if m.password else []
        journaliser(cur, user, f"Compte {username} : {', '.join(faits) or 'inchangé'}")
    return {"status": "success"}


@app.delete("/api/users/{username}")
def supprimer_compte(username: str, user: dict = Depends(administrateur)):
    _pas_soi_meme(username, user)
    with db.curseur() as cur:
        cur.execute("DELETE FROM users WHERE username = %s", (username,))
        if cur.rowcount == 0:
            raise HTTPException(404, "Compte inconnu")
        journaliser(cur, user, f"Compte {username} supprimé")
    return {"status": "success"}


@app.get("/api/journal", dependencies=[Depends(administrateur)])
def lire_journal():
    with db.curseur() as cur:
        cur.execute("SELECT timestamp, utilisateur, action FROM journal ORDER BY id DESC LIMIT 200")
        return cur.fetchall()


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
    with db.curseur() as cur:
        journaliser(cur, user, f"Service {nom} {'démarré' if action == 'start' else 'arrêté'}")
    return {"status": "success"}


@app.get("/api/backups", dependencies=[Depends(utilisateur)])
def derniere_sauvegarde():
    with db.curseur() as cur:
        cur.execute("SELECT timestamp, fichier, octets FROM sauvegardes ORDER BY id DESC LIMIT 1")
        return cur.fetchone()


# --- Capteurs ---
@app.get("/api/sensors", dependencies=[Depends(utilisateur)])
def lister_capteurs():
    with db.curseur() as cur:
        cur.execute("SELECT * FROM metadata_sensors ORDER BY machine_id, type_capteur")
        return cur.fetchall()


@app.post("/api/sensors", status_code=201)
def ajouter_capteur(c: Capteur, user: dict = Depends(administrateur)):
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
        journaliser(cur, user, f"Capteur {c.type_capteur} ajouté à {c.machine_id}")
    return {"status": "success"}


TABLES_MACHINE = (
    "mesures_filtrees",
    "predictions_ia",
    "predictions_ml",
    "kpi_indicateurs",
    "seuils_machine",
    "maintenance",
    "acquittements",
)


@app.delete("/api/sensors/{machine_id}")
def supprimer_machine(machine_id: str, user: dict = Depends(administrateur)):
    with db.curseur() as cur:
        cur.execute("DELETE FROM metadata_sensors WHERE machine_id = %s", (machine_id,))
        if cur.rowcount == 0:
            raise HTTPException(404, "Machine inconnue")
        for table in TABLES_MACHINE:
            cur.execute(f"DELETE FROM {table} WHERE machine_id = %s", (machine_id,))
        journaliser(cur, user, f"Machine {machine_id} supprimée avec son historique")
    return {"status": "success"}


# --- Règles ---
@app.get("/api/rules", dependencies=[Depends(utilisateur)])
def lister_regles():
    with db.curseur() as cur:
        cur.execute("SELECT * FROM alert_rules ORDER BY id")
        return cur.fetchall()


def verifier_ordre(type_capteur: str, s: Seuils):
    ecart = s.seuil_critique - s.seuil_prevention
    if (-ecart if type_capteur in BAS else ecart) < 0:
        raise HTTPException(422, "Le seuil de prévention doit être atteint avant le critique")


@app.put("/api/rules/{rule_id}")
def modifier_regle(rule_id: int, r: Regle, user: dict = Depends(administrateur)):
    with db.curseur() as cur:
        cur.execute("SELECT type_capteur FROM alert_rules WHERE id = %s", (rule_id,))
        regle = cur.fetchone()
        if not regle:
            raise HTTPException(404, "Règle inconnue")
        verifier_ordre(regle["type_capteur"], r)
        cur.execute(
            "UPDATE alert_rules SET seuil_critique = %s, seuil_prevention = %s, "
            "message_alerte = %s WHERE id = %s",
            (r.seuil_critique, r.seuil_prevention, r.message_alerte, rule_id),
        )
        journaliser(
            cur,
            user,
            f"Seuils généraux, {regle['type_capteur']} : "
            f"attention {r.seuil_prevention:g}, critique {r.seuil_critique:g}",
        )
    return {"status": "success"}


# --- Réglages propres à une machine ---
Machine = Annotated[str, PathParam(pattern=Identifiant, max_length=50)]


@app.get("/api/machines", dependencies=[Depends(utilisateur)])
def reglages_machines():
    with db.curseur() as cur:
        cur.execute("SELECT * FROM seuils_machine")
        seuils = cur.fetchall()
        cur.execute("SELECT * FROM maintenance")
        return {"seuils": seuils, "maintenance": cur.fetchall()}


@app.put("/api/machines/{machine_id}/seuils/{type_capteur}")
def fixer_seuils_machine(
    machine_id: Machine,
    type_capteur: TypeCapteur,
    s: Seuils,
    user: dict = Depends(administrateur),
):
    verifier_ordre(type_capteur, s)
    with db.curseur() as cur:
        cur.execute(
            "INSERT INTO seuils_machine VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (machine_id, type_capteur) DO UPDATE SET "
            "seuil_critique = EXCLUDED.seuil_critique, "
            "seuil_prevention = EXCLUDED.seuil_prevention",
            (machine_id, type_capteur, s.seuil_critique, s.seuil_prevention),
        )
        journaliser(
            cur,
            user,
            f"Seuils de {machine_id}, {type_capteur} : "
            f"attention {s.seuil_prevention:g}, critique {s.seuil_critique:g}",
        )
    return {"status": "success"}


@app.delete("/api/machines/{machine_id}/seuils/{type_capteur}")
def retirer_seuils_machine(
    machine_id: Machine, type_capteur: TypeCapteur, user: dict = Depends(administrateur)
):
    with db.curseur() as cur:
        cur.execute(
            "DELETE FROM seuils_machine WHERE machine_id = %s AND type_capteur = %s",
            (machine_id, type_capteur),
        )
        if cur.rowcount:
            journaliser(cur, user, f"Seuils de {machine_id}, {type_capteur} : retour au général")
    return {"status": "success"}


@app.put("/api/machines/{machine_id}/maintenance")
def commencer_maintenance(
    machine_id: Machine, m: Maintenance, user: dict = Depends(administrateur)
):
    """Suspend les alarmes de la machine ; ses mesures continuent d'être enregistrées."""
    with db.curseur() as cur:
        cur.execute(
            "INSERT INTO maintenance (machine_id, par, motif) VALUES (%s, %s, %s) "
            "ON CONFLICT (machine_id) DO UPDATE SET par = EXCLUDED.par, motif = EXCLUDED.motif",
            (machine_id, user["username"], m.motif),
        )
        journaliser(cur, user, f"{machine_id} mise en maintenance : {m.motif}")
    return {"status": "success"}


@app.delete("/api/machines/{machine_id}/maintenance")
def terminer_maintenance(machine_id: Machine, user: dict = Depends(administrateur)):
    with db.curseur() as cur:
        cur.execute("DELETE FROM maintenance WHERE machine_id = %s", (machine_id,))
        if cur.rowcount:
            journaliser(cur, user, f"{machine_id} remise en surveillance")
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
SELECT x.*, a.par AS acquittee_par, a.timestamp AS acquittee_le, a.commentaire
FROM (
SELECT machine_id, source, min(timestamp) AS debut, max(timestamp) AS fin,
       min(timestamp) FILTER (WHERE critique) AS critique_debut,
       CASE WHEN source = 'ia' THEN 'prediction'
            WHEN bool_or(critique) THEN 'critique' ELSE 'attention' END AS niveau,
       CASE WHEN source IN ('pression', 'debit') THEN min(valeur) ELSE max(valeur) END AS extreme,
       (array_agg(cause ORDER BY timestamp DESC))[1] AS cause,
       max(timestamp) > (now() AT TIME ZONE 'utc') - INTERVAL '30 seconds' AS active
FROM episodes
WHERE %(machine)s::text IS NULL OR machine_id = %(machine)s
GROUP BY machine_id, source, episode
) x
-- Un acquittement ne vaut plus si l'alarme est devenue critique depuis.
LEFT JOIN LATERAL (
    SELECT par, timestamp, commentaire FROM acquittements
    WHERE machine_id = x.machine_id AND source = x.source
      AND debut BETWEEN x.debut AND x.fin
      AND (x.critique_debut IS NULL OR timestamp >= x.critique_debut)
    ORDER BY timestamp DESC LIMIT 1
) a ON TRUE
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


@app.post("/api/alarms/ack", status_code=201)
def acquitter(a: Acquittement, user: dict = Depends(utilisateur)):
    """« Vu, je m'en occupe » : arrête les rappels par e-mail, pas la surveillance."""
    debut = a.debut.astimezone(timezone.utc).replace(tzinfo=None) if a.debut.tzinfo else a.debut
    if a.source == "ia":
        existe = "SELECT 1 FROM predictions_ml WHERE machine_id = %s AND timestamp = %s"
        parametres = (a.machine_id, debut)
    else:
        existe = (
            "SELECT 1 FROM predictions_ia "
            "WHERE machine_id = %s AND timestamp = %s AND type_capteur = %s"
        )
        parametres = (a.machine_id, debut, a.source)
    with db.curseur() as cur:
        cur.execute(existe, parametres)
        if not cur.fetchone():
            raise HTTPException(404, "Alarme inconnue")
        cur.execute(
            "INSERT INTO acquittements (machine_id, source, debut, par, commentaire) "
            "VALUES (%s, %s, %s, %s, %s)",
            (a.machine_id, a.source, debut, user["username"], a.commentaire),
        )
        suite = f" : {a.commentaire}" if a.commentaire else ""
        journaliser(cur, user, f"Alarme {a.source} de {a.machine_id} acquittée{suite}")
    return {"status": "success"}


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
            "CASE WHEN type_capteur IN ('pression', 'debit') THEN min(valeur) "
            "ELSE max(valeur) END AS valeur "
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
    if n.source and deja_acquittee(n.machine_id, n.source):
        return {"status": "acquitted"}
    try:
        envoyer_email(
            f"ALERTE {n.severity} : {n.machine_id}",
            f"Machine : {n.machine_id}\nSévérité : {n.severity}\n\n{n.message}",
        )
    except (OSError, smtplib.SMTPException) as e:
        log.error("Envoi SMTP impossible : %s", e)
        raise HTTPException(502, "Envoi de l'e-mail impossible") from None
    return {"status": "sent"}


def deja_acquittee(machine_id: str, source: str) -> bool:
    try:
        with db.curseur() as cur:
            cur.execute(ALARMES_SQL, {"heures": 24, "machine": machine_id})
            return any(
                a["source"] == source and a["active"] and a["acquittee_par"]
                for a in cur.fetchall()
            )
    except (db.BaseIndisponible, psycopg2.Error):
        return False  # dans le doute, on prévient


def envoyer_email(sujet: str, texte: str):
    msg = EmailMessage()
    msg["Subject"] = sujet
    msg["From"] = os.getenv("SMTP_FROM") or "system@raffinerie.example"
    msg["To"] = os.getenv("ALERT_EMAIL_RECIPIENT", "operator@example.com")
    msg.set_content(f"Date : {datetime.now(timezone.utc):%Y-%m-%d %H:%M:%S} UTC\n{texte}\n")
    serveur, port = os.getenv("SMTP_SERVER", "mailhog"), int(os.getenv("SMTP_PORT", "1025"))
    securite, nom = os.getenv("SMTP_SECURITE", ""), os.getenv("SMTP_USER")
    if securite == "ssl":
        smtp = smtplib.SMTP_SSL(serveur, port, timeout=10, context=ssl.create_default_context())
    else:
        smtp = smtplib.SMTP(serveur, port, timeout=10)
    with smtp:
        if securite == "starttls":
            smtp.starttls(context=ssl.create_default_context())
        if nom:
            smtp.login(nom, os.getenv("SMTP_PASSWORD", ""))
        smtp.send_message(msg)


# --- Surveillance de la chaîne ---
class Veilleur:
    """Un e-mail si un signe de vie manque, un autre au retour. Pas de répétition."""

    def __init__(self, muet_s, delai_s, alerte, retour):
        self.muet_s, self.delai_s = muet_s, delai_s
        self.message_alerte, self.message_retour = alerte, retour
        self.depuis, self.alerte = None, False

    def verifier(self, retard, maintenant):
        """`retard` : âge en secondes du dernier signe de vie, None si inconnu."""
        if retard is not None and retard <= self.muet_s:
            if self.alerte:
                envoyer_email("RETOUR À LA NORMALE", self.message_retour)
            self.depuis, self.alerte = None, False
            return
        if self.depuis is None:
            self.depuis = maintenant
        if not self.alerte and maintenant - self.depuis >= self.delai_s:
            envoyer_email(*self.message_alerte)
            self.alerte = True


def veilleur_mesures():
    # Révèle toute panne de la chaîne : capteurs, MQTT, Kafka ou Spark.
    # Le délai lui laisse le temps de démarrer.
    return Veilleur(
        60,
        180,
        (
            "ALERTE CRITICAL : plus aucune mesure",
            "La surveillance ne reçoit plus de mesures : les pannes ne sont plus détectées.\n"
            "Vérifier la page Services de l'interface.",
        ),
        "Les mesures arrivent de nouveau.",
    )


def veilleur_sauvegardes():
    return Veilleur(
        26 * 3600,
        3600,
        (
            "ALERTE WARNING : sauvegarde absente",
            "La base n'a pas été sauvegardée depuis plus de 26 heures.\n"
            "Consulter : docker compose logs sauvegarde",
        ),
        "La base est de nouveau sauvegardée.",
    )


def age(table):
    try:
        with db.curseur() as cur:
            cur.execute(
                "SELECT extract(epoch FROM (now() AT TIME ZONE 'utc') - max(timestamp))::float "
                f"AS retard FROM {table}"
            )
            return cur.fetchone()["retard"]
    except db.BaseIndisponible:
        return None


def veilleur_machine(machine_id):
    return Veilleur(
        300,
        60,
        (
            f"ALERTE WARNING : {machine_id} ne répond plus",
            f"Un capteur de {machine_id} n'envoie plus de mesures depuis plus de 5 minutes.\n"
            "S'il s'agit d'un arrêt prévu, passer la machine en maintenance.",
        ),
        f"{machine_id} envoie de nouveau toutes ses mesures.",
    )


def ages_machines():
    """Âge de la mesure la plus ancienne parmi les derniers relevés de chaque machine suivie."""
    with db.curseur() as cur:
        cur.execute(
            "SELECT s.machine_id, max(coalesce(extract(epoch FROM "
            "(now() AT TIME ZONE 'utc') - d.timestamp), 1e9))::float AS retard "
            "FROM metadata_sensors s LEFT JOIN LATERAL (SELECT timestamp FROM mesures_filtrees m "
            "WHERE m.machine_id = s.machine_id AND m.type_capteur = s.type_capteur "
            "AND m.timestamp > (now() AT TIME ZONE 'utc') - INTERVAL '1 hour' "
            "ORDER BY timestamp DESC LIMIT 1) d ON TRUE "
            "WHERE s.machine_id NOT IN (SELECT machine_id FROM maintenance) GROUP BY 1"
        )
        return {x["machine_id"]: x["retard"] for x in cur.fetchall()}


def verifier_machines(veilleurs, maintenant):
    ages = ages_machines()
    for disparue in set(veilleurs) - set(ages):
        del veilleurs[disparue]
    # Si tout est muet, l'alerte générale suffit.
    if ages and min(ages.values()) > 60:
        return
    for machine_id, retard in ages.items():
        veilleur = veilleurs.setdefault(machine_id, veilleur_machine(machine_id))
        veilleur.verifier(retard, maintenant)


def surveiller(periode=15):
    veilleurs = {"mesures_filtrees": veilleur_mesures(), "sauvegardes": veilleur_sauvegardes()}
    machines = {}
    while True:
        for table, veilleur in veilleurs.items():
            try:
                veilleur.verifier(age(table), time.monotonic())
            except Exception:  # la surveillance ne doit jamais s'arrêter
                log.exception("Contrôle de %s échoué, nouvel essai", table)
        try:
            verifier_machines(machines, time.monotonic())
        except Exception:
            log.exception("Contrôle des machines échoué, nouvel essai")
        time.sleep(periode)


# Type absent de l'image Python allégée.
mimetypes.add_type("image/webp", ".webp")
app.mount("/", StaticFiles(directory=Path(__file__).parent / "static", html=True), name="static")
