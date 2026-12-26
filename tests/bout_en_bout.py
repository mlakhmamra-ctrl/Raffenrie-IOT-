"""Test de toute la chaîne démarrée : MQTT -> Kafka -> Spark -> base -> API -> e-mail.

    docker compose up -d --build
    python tests/bout_en_bout.py

N'utilise que Python. Utilise une machine d'essai, effacée à la fin.
"""
import http.cookiejar
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ENV = dict(
    ligne.split("=", 1)
    for ligne in Path(".env").read_text(encoding="utf-8").splitlines()
    if "=" in ligne and not ligne.startswith("#")
)
API, MAIL = "http://localhost:8000", "http://localhost:8028"
MACHINE = "ESSAI-CHAINE"
client = urllib.request.build_opener(
    urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
)


def appeler(url, methode="GET", corps=None):
    requete = urllib.request.Request(
        url,
        method=methode,
        data=None if corps is None else json.dumps(corps).encode(),
        headers={"Content-Type": "application/json"},
    )
    with client.open(requete, timeout=15) as r:
        return json.load(r)


def attendre(quoi, condition, delai=240):
    debut = time.monotonic()
    while time.monotonic() - debut < delai:
        try:
            resultat = condition()
            if resultat:
                print(f"OK    {quoi} ({time.monotonic() - debut:.0f} s)", flush=True)
                return resultat
        except (OSError, urllib.error.URLError):
            pass
        time.sleep(2)
    sys.exit(f"ÉCHEC {quoi} : rien après {delai} s")


def compose(*args):
    return subprocess.run(
        ["docker", "compose", *args], check=True, capture_output=True, text=True, encoding="utf-8"
    ).stdout


def publier(type_capteur, valeur, texte=None):
    charge = texte or json.dumps(
        {
            "machine_id": MACHINE,
            "type_capteur": type_capteur,
            "valeur": valeur,
            "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
    )
    compose(
        "exec", "-T", "mqtt", "sh", "-c",
        'mosquitto_pub -q 1 -u "$MQTT_USER" -P "$MQTT_PASSWORD" -t "$0" -m "$1"',
        f"sensors/{MACHINE}/{type_capteur}", charge,
    )  # fmt: skip


def alarme():
    return next(iter(appeler(f"{API}/api/alarms?machine_id={MACHINE}")), None)


def courriels():
    messages = appeler(f"{MAIL}/api/v2/messages?limit=200")["items"]
    return sum(MACHINE in m["Content"]["Headers"]["Subject"][0] for m in messages)


def main():
    attendre("API", lambda: appeler(f"{API}/api/health"))
    appeler(
        f"{API}/api/login",
        "POST",
        {"username": ENV["APP_ADMIN_USERNAME"], "password": ENV["APP_ADMIN_PASSWORD"]},
    )
    limite = 20  # secondes

    def recentes():
        maintenant = datetime.now(timezone.utc).replace(tzinfo=None)
        return {
            m["type_capteur"]
            for m in appeler(f"{API}/api/latest")
            if (maintenant - datetime.fromisoformat(m["timestamp"])).total_seconds() < limite
        } >= {"temperature", "pression", "vibration", "debit"}

    attendre("mesures des quatre capteurs simulés", recentes, 420)

    avant = courriels()
    publier("debit", 60)
    attendre("alarme de débit critique", lambda: (alarme() or {}).get("niveau") == "critique", 60)
    attendre("e-mail d'alarme", lambda: courriels() == avant + 1, 60)

    a = alarme()
    appeler(
        f"{API}/api/alarms/ack",
        "POST",
        {"machine_id": MACHINE, "source": a["source"], "debut": a["debut"], "commentaire": "test"},
    )
    attendre("acquittement", lambda: alarme()["acquittee_par"] == ENV["APP_ADMIN_USERNAME"], 10)

    # La mesure de température suffit à savoir que le lot a été traité.
    appeler(f"{API}/api/machines/{MACHINE}/seuils/temperature", "PUT",
            {"seuil_prevention": 40, "seuil_critique": 200})  # fmt: skip
    publier("temperature", 60)
    attendre(
        "seuil propre à la machine",
        lambda: any(
            x["source"] == "temperature"
            for x in appeler(f"{API}/api/alarms?machine_id={MACHINE}")
        ),
        60,
    )
    appeler(f"{API}/api/machines/{MACHINE}/maintenance", "PUT", {"motif": "test"})
    publier("vibration", 9)
    attendre(
        "mesure reçue pendant la maintenance",
        lambda: any(
            m["machine_id"] == MACHINE and m["type_capteur"] == "vibration"
            for m in appeler(f"{API}/api/latest")
        ),
        60,
    )
    time.sleep(6)
    if any(x["source"] == "vibration" for x in appeler(f"{API}/api/alarms?machine_id={MACHINE}")):
        sys.exit("ÉCHEC : alarme déclenchée pendant la maintenance")
    print("OK    aucune alarme pendant la maintenance")

    attendre(
        "modèle entraîné et chargé",
        lambda: "chargé" in compose("logs", "--no-log-prefix", "spark-streaming"),
        420,
    )

    compose("exec", "-T", "sauvegarde", "sh", "/scripts/sauvegarder.sh", "une-fois")
    fichier = appeler(f"{API}/api/backups")["fichier"]
    base = f"essai_restauration_{int(time.time())}"
    try:
        sortie = compose(
            "exec", "-T", "sauvegarde", "sh", "/scripts/restaurer.sh", fichier, base
        )
        requete = f"SELECT count(*) FROM mesures_filtrees WHERE machine_id = '{MACHINE}'"
        n = compose("exec", "-T", "sauvegarde", "psql", "-d", base, "-Atc", requete).strip()
        if n != "3" or "prête" not in sortie:
            sys.exit(f"ÉCHEC de la restauration : {n} mesures d'essai sur 3\n{sortie}")
        print("OK    sauvegarde puis restauration dans une nouvelle base")
    finally:
        compose("exec", "-T", "sauvegarde", "dropdb", "--if-exists", "--force", base)


def nettoyer():
    tables = ("mesures_filtrees", "predictions_ia", "predictions_ml", "kpi_indicateurs",
              "seuils_machine", "maintenance", "acquittements")  # fmt: skip
    sql = "; ".join(f"DELETE FROM {t} WHERE machine_id = '{MACHINE}'" for t in tables)
    compose("exec", "-T", "sauvegarde", "psql", "-qc", sql)


if __name__ == "__main__":
    try:
        main()
    finally:
        nettoyer()
    print("Chaîne complète : OK")
