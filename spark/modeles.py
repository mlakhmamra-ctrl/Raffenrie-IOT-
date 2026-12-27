"""Publication et chargement des modèles.

Chaque entraînement crée un dossier daté. `courant.json`, remplacé en dernier et
de façon atomique, désigne la version active : le streaming ne lit jamais un
modèle à moitié écrit.
"""
import json
import os
import socket

RACINE = os.getenv("MODEL_DIR", "/data/models")
BUCKET = "models"


def lire_courant(racine=RACINE):
    try:
        with open(os.path.join(racine, "courant.json"), encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return None


def publier(version, metriques, features, racine=RACINE):
    temporaire = os.path.join(racine, "courant.json.tmp")
    with open(temporaire, "w", encoding="utf-8") as f:
        json.dump({"version": version, "features": features, "metriques": metriques}, f, indent=2)
    os.replace(temporaire, os.path.join(racine, "courant.json"))


def archiver_minio(version, racine=RACINE):
    """Copie la version et ses métriques dans MinIO, s'il est installé. Retourne vrai si fait."""
    from minio import Minio

    adresse = os.getenv("MINIO_ENDPOINT", "http://minio:9000").split("://")[-1]
    try:
        socket.getaddrinfo(adresse.split(":")[0], None)
    except socket.gaierror:
        return False
    client = Minio(
        adresse,
        access_key=os.environ["MINIO_ROOT_USER"],
        secret_key=os.environ["MINIO_ROOT_PASSWORD"],
        secure=False,
    )
    if not client.bucket_exists(BUCKET):
        client.make_bucket(BUCKET)
    for dossier, _, fichiers in os.walk(os.path.join(racine, version)):
        for nom in fichiers:
            chemin = os.path.join(dossier, nom)
            client.fput_object(BUCKET, os.path.relpath(chemin, racine).replace(os.sep, "/"), chemin)
    client.fput_object(BUCKET, f"{version}/metriques.json", os.path.join(racine, "courant.json"))
    return True
