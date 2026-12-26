"""Accès à TimescaleDB et mise à niveau du schéma."""
import logging
import os
import time
from contextlib import contextmanager

import psycopg2
from psycopg2.extras import RealDictCursor

from security import est_hache, hacher_mot_de_passe

log = logging.getLogger("raffinerie.db")


# Tables ajoutées après la première version : créées au démarrage, sur toute base.
SCHEMA = """
ALTER TABLE kpi_indicateurs ADD COLUMN IF NOT EXISTS machine_id VARCHAR(50);
ALTER TABLE predictions_ml ADD COLUMN IF NOT EXISTS debit FLOAT;
CREATE TABLE IF NOT EXISTS seuils_machine (
    machine_id VARCHAR(50) NOT NULL,
    type_capteur VARCHAR(50) NOT NULL,
    seuil_critique FLOAT NOT NULL,
    seuil_prevention FLOAT NOT NULL,
    PRIMARY KEY (machine_id, type_capteur)
);
CREATE TABLE IF NOT EXISTS maintenance (
    machine_id VARCHAR(50) PRIMARY KEY,
    par VARCHAR(50) NOT NULL,
    motif TEXT NOT NULL,
    depuis TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc')
);
CREATE TABLE IF NOT EXISTS acquittements (
    id SERIAL PRIMARY KEY,
    machine_id VARCHAR(50) NOT NULL,
    source VARCHAR(50) NOT NULL,
    debut TIMESTAMP NOT NULL,
    par VARCHAR(50) NOT NULL,
    commentaire TEXT NOT NULL,
    timestamp TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc')
);
CREATE INDEX IF NOT EXISTS idx_acquittements ON acquittements (machine_id, source, debut);
CREATE TABLE IF NOT EXISTS journal (
    id SERIAL PRIMARY KEY,
    timestamp TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
    utilisateur VARCHAR(50) NOT NULL,
    action TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sauvegardes (
    id SERIAL PRIMARY KEY,
    timestamp TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
    fichier TEXT NOT NULL,
    octets BIGINT NOT NULL
);
"""


class BaseIndisponible(Exception):
    pass


def _connexion():
    return psycopg2.connect(
        host=os.getenv("DB_HOST", "timescaledb"),
        dbname=os.getenv("DB_NAME", "iotdb"),
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASS"],
        port=int(os.getenv("DB_PORT", "5432")),
        connect_timeout=5,
    )


@contextmanager
def curseur():
    """Transaction complète : commit si tout va bien, rollback sinon."""
    try:
        conn = _connexion()
    except psycopg2.OperationalError as e:
        log.error("Connexion à la base impossible : %s", e)
        raise BaseIndisponible from e
    try:
        with conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
            yield cur
    finally:
        conn.close()


def _ajouter_debit(cur):
    """Une seule fois, sur une base antérieure au débit."""
    cur.execute(
        "INSERT INTO alert_rules (type_capteur, seuil_critique, seuil_prevention, message_alerte) "
        "SELECT 'debit', 75, 95, 'Débit insuffisant' "
        "WHERE NOT EXISTS (SELECT 1 FROM alert_rules WHERE type_capteur = 'debit')"
    )
    if cur.rowcount and os.getenv("SIMULATION", "1") == "1":
        # Les machines simulées complètes reçoivent un débitmètre ; les vraies, jamais.
        cur.execute(
            "INSERT INTO metadata_sensors (machine_id, type_capteur, unite, description) "
            "SELECT machine_id, 'debit', 'm³/h', 'Débitmètre' FROM metadata_sensors "
            "WHERE type_capteur IN ('temperature', 'pression', 'vibration') "
            "GROUP BY machine_id HAVING count(DISTINCT type_capteur) = 3"
        )


def initialiser(essais: int = 30):
    """Met à niveau une base existante et crée le compte administrateur.

    Idempotent. Les mots de passe en clair des anciennes versions sont hachés.
    """
    for essai in range(essais):
        try:
            with curseur() as cur:
                cur.execute(SCHEMA)
                _ajouter_debit(cur)
                # Recréée à chaque démarrage pour suivre RETENTION_JOURS ; 0 = tout conserver.
                jours = int(os.getenv("RETENTION_JOURS", "90"))
                cur.execute("SELECT remove_retention_policy('mesures_filtrees', if_exists => TRUE)")
                if jours > 0:
                    cur.execute(
                        "SELECT add_retention_policy("
                        "'mesures_filtrees', make_interval(days => %s))",
                        (jours,),
                    )
                cur.execute("SELECT id, password FROM users")
                for u in cur.fetchall():
                    if not est_hache(u["password"]):
                        cur.execute(
                            "UPDATE users SET password = %s WHERE id = %s",
                            (hacher_mot_de_passe(u["password"]), u["id"]),
                        )
                nom, mdp = os.getenv("APP_ADMIN_USERNAME"), os.getenv("APP_ADMIN_PASSWORD")
                if nom and mdp:
                    cur.execute(
                        # Seulement s'il n'y a aucun administrateur : un compte supprimé
                        # dans l'interface ne doit pas revenir au redémarrage.
                        "INSERT INTO users (username, password, role) SELECT %s, %s, 'admin' "
                        "WHERE NOT EXISTS (SELECT 1 FROM users WHERE role = 'admin') "
                        "ON CONFLICT (username) DO NOTHING",
                        (nom, hacher_mot_de_passe(mdp)),
                    )
            return
        except BaseIndisponible:
            if essai == essais - 1:
                raise
            time.sleep(2)
