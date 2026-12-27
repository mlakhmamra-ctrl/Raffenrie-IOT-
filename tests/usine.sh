#!/usr/bin/env bash
# Démarre la configuration d'usine sur une machine VIERGE (CI) et vérifie :
# automate OPC UA -> interface en HTTPS, capteur MQTT chiffré, comptes, aucune donnée simulée.
set -euo pipefail
[ ! -e .env ] || { echo "Un .env existe : ce test est réservé à une machine vierge."; exit 1; }

cp .env.example .env
sed -i -e 's/^SIMULATION=.*/SIMULATION=0/' -e 's/^SITE_ADRESSE=.*/SITE_ADRESSE=usine.test/' \
  -e 's/^MQTT_CAPTEURS_PASSWORD=.*/MQTT_CAPTEURS_PASSWORD=capteurs-essai/' \
  -e 's/^HTTPS_PORT=.*/HTTPS_PORT=8443/' -e 's/^HTTP_PORT=.*/HTTP_PORT=8081/' \
  -e 's#^OPCUA_URL=.*#OPCUA_URL=opc.tcp://automate:4840#' .env
echo "COMPOSE_FILE=docker-compose.yml:docker-compose.usine.yml" >>.env
cp volumes/usine/opcua.exemple.csv volumes/usine/opcua.csv

docker compose build --quiet
docker compose --profile opcua up -d --quiet-pull https spark-streaming bridge passerelle sauvegarde
docker run -d --name automate --network "$(basename "$PWD" | tr '[:upper:]' '[:lower:]')_iot-net" \
  -v "$PWD/tests/automate_essai.py:/automate.py:ro" raffinerie-iot-ingestion python /automate.py
docker compose cp https:/certs/ca.crt ca.crt

api() { curl -sS --fail --cacert ca.crt --resolve usine.test:8443:127.0.0.1 -b cookies -c cookies \
  -H 'Content-Type: application/json' "https://usine.test:8443$1" "${@:2}"; }
attendre() { # texte, commande
  for _ in $(seq 90); do if eval "$2" >/dev/null 2>&1; then echo "OK    $1"; return; fi; sleep 2; done
  echo "ÉCHEC $1"; return 1
}

attendre "HTTPS" "api /api/health"
api /api/login -d '{"username":"replace-with-admin-user","password":"replace-with-strong-app-password"}'
grep -q "^#HttpOnly_usine.test.*TRUE.*session" cookies && echo "OK    cookie réservé à HTTPS"

attendre "automate lu, kPa convertis en bar" \
  "api /api/latest | jq -e 'any(.[]; .type_capteur==\"pression\" and .valeur==12.7) and any(.[]; .type_capteur==\"debit\")'"
attendre "simulateur absent" "[ -z \"\$(docker ps -q -f name=simulateur)\" ]"

docker run --rm --add-host usine.test:host-gateway -v "$PWD/ca.crt:/ca.crt:ro" eclipse-mosquitto:2.0 \
  mosquitto_pub --cafile /ca.crt -h usine.test -p 8883 -u capteurs -P capteurs-essai -q 1 \
  -t sensors/P-200/debit \
  -m "{\"machine_id\":\"P-200\",\"type_capteur\":\"debit\",\"valeur\":33,\"timestamp\":\"$(date -u +%FT%TZ)\"}"
attendre "capteur MQTT chiffré" "api /api/latest | jq -e 'any(.[]; .machine_id==\"P-200\" and .valeur==33)'"

api /api/users -d '{"username":"op","password":"mot-de-passe-op","role":"operator"}' >/dev/null
api /api/login -d '{"username":"op","password":"mot-de-passe-op"}' >/dev/null
if api /api/journal 2>/dev/null; then echo "ÉCHEC : l'opérateur lit le journal"; exit 1; fi
echo "OK    rôle opérateur limité"

attendre "sauvegarde faite" "api /api/backups | jq -e .fichier"
if ss -ltnH | awk '{print $4}' | grep -E '^(0\.0\.0\.0|\*|\[::\]):(1883|3000|5434|8000|8080|9002|9003|9090|9092)$'; then
  echo "ÉCHEC : port interne ouvert sur le réseau"; exit 1
fi
echo "OK    seuls HTTPS, sa redirection et MQTT chiffré sont ouverts"
