"""Accès à TimescaleDB et mise à niveau du schéma."""
import logging
import os
import time
from contextlib import contextmanager

import psycopg2
from psycopg2.extras import RealDictCursor

from security import est_hache, hacher_mot_de_passe

log = logging.getLogger("raffinerie.db")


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


def initialiser(essais: int = 30):
    """Met à niveau une base existante et crée le compte administrateur.

    Idempotent. Les mots de passe en clair des anciennes versions sont hachés.
    """
    for essai in range(essais):
        try:
            with curseur() as cur:
                cur.execute(
                    "ALTER TABLE kpi_indicateurs ADD COLUMN IF NOT EXISTS machine_id VARCHAR(50)"
                )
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
                        "INSERT INTO users (username, password, role) VALUES (%s, %s, 'admin') "
                        "ON CONFLICT (username) DO NOTHING",
                        (nom, hacher_mot_de_passe(mdp)),
                    )
            return
        except BaseIndisponible:
            if essai == essais - 1:
                raise
            time.sleep(2)
