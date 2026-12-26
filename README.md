# Plateforme IoT : surveillance de raffinerie

Collecte en temps réel les mesures de capteurs (température, pression, vibration),
déclenche des alertes par seuils et annonce les pannes avec un modèle Random Forest.
Les capteurs sont simulés.

## Architecture

```mermaid
flowchart LR
    S[Simulateur] -->|MQTT| M[Mosquitto] --> B[Bridge] --> K[Kafka] --> P[Spark Streaming]
    P --> T[(TimescaleDB)]
    P -->|panne imminente| A[API FastAPI] -->|e-mail| H[MailHog]
    E[Entraînement Spark] -->|modèle actif| P
    E -->|archive| N[(MinIO)]
    T --> A --> W[Interface web]
    T --> G[Grafana]
    B & C[Cluster Spark] -.métriques.-> R[Prometheus]
```

| Dossier | Rôle |
|---|---|
| `simulateur/`, `common/` | Publication MQTT et comportement physique des machines |
| `bridge/` | Transfert MQTT vers Kafka |
| `spark/` | Transformations, streaming, entraînement et publication des modèles |
| `app/` | API et interface web |
| `volumes/` | Configuration de Mosquitto, Grafana et du filtre Docker |

Six machines produisent environ 9 mesures par seconde : un simple programme Python suffirait.
Kafka et Spark sont un choix d'apprentissage, qui permet aussi de répartir la charge sur plusieurs
serveurs si le nombre de machines augmente fortement.

## Démarrage

Prérequis : Docker avec Compose 2.24 ou plus, et environ 6 Go de mémoire libre.

```bash
cp .env.example .env    # puis remplacer chaque valeur « replace-with-... »
docker compose up -d --build
```

| Service | Adresse | Compte |
|---|---|---|
| Interface web | http://localhost:8000 | `APP_ADMIN_USERNAME` |
| Grafana | http://localhost:3000 | `admin` / `GRAFANA_ADMIN_PASSWORD` |
| MailHog | http://localhost:8028 | aucun |
| Prometheus | http://localhost:9090 | aucun |
| PgAdmin | http://localhost:5050 | `PGADMIN_DEFAULT_EMAIL` |
| Spark | http://localhost:8080 | aucun |
| MinIO | http://localhost:9003 | `MINIO_ROOT_USER` |

## Fonctionnement

1. **Simulation.** Une pompe évolue lentement avec sa charge, puis peut développer une usure de
   palier (vibration, puis chaleur), une fuite (pression) ou une cavitation (pression instable
   et vibration). **Le temps est accéléré** : une dégradation de plusieurs jours dure quelques
   minutes. L'interface l'affiche en permanence.
2. **Validation.** Spark écrit les messages malformés ou hors plage dans `error_logs`.
3. **Alertes par seuils.** Deux niveaux, prévention et critique, modifiables dans
   l'interface et appliqués au micro-batch suivant.
4. **Prédiction.** Toutes les 5 secondes, le modèle examine les 30 dernières secondes de chaque
   machine (niveau, dispersion, tendance) et donne un risque et une cause probable.
   Un e-mail part pour une prédiction ou un seuil critique, au plus toutes les 5 minutes par
   machine et par source.
5. **KPI.** Moyenne et maximum par capteur et par minute, dans `kpi_indicateurs`.

Les mesures brutes de plus de 90 jours sont supprimées automatiquement (`RETENTION_JOURS`, 0 pour
tout garder). Les alertes, prédictions et KPI sont conservés.

## Fiabilité

- **Kafka ou le bridge s'arrête** : un message n'est acquitté qu'après confirmation de Kafka.
  Mosquitto garde les autres et les renvoie. Testé en coupant Kafka une minute, puis le bridge :
  aucune mesure perdue.
- **Arrêt brutal** : Spark reprend depuis ses checkpoints. S'ils sont incomplets, il revient seul
  au dernier lot sain ; les fichiers abîmés sont mis de côté, pas supprimés.
- **Plus aucune mesure** : un e-mail part après environ 4 minutes, puis un autre au retour.

La garantie est « au moins une fois » : un lot interrompu pendant son écriture peut être
enregistré deux fois. Au-delà de 100 000 messages en attente (environ 3 heures pour 6 machines),
Mosquitto abandonne les nouveaux.

## Interface

L'usine est représentée en 3D (WebGL) et suit les mesures : la vibration des pompes et la rougeur
du moteur viennent des capteurs, les anneaux au sol donnent l'état. L'amplitude des vibrations est
exagérée pour être visible, et le décor est illustratif : ce n'est pas le plan d'un site réel. Sans
WebGL, une photo remplace la 3D et toutes les fonctions restent disponibles.

Pas de couleur d'alarme tant que tout va bien : la couleur est réservée aux alarmes, toujours
doublée d'une forme et d'un texte. Les dépassements successifs sont regroupés en une alarme avec
un début, une durée et une valeur extrême. Les coupures de mesures apparaissent comme telles.

Polices et bibliothèques sont servies localement : l'interface fonctionne sans accès à Internet.

## Seuils par défaut

| | Prévention | Critique |
|---|---|---|
| Température de palier | > 80 °C | > 95 °C |
| Vibration | > 3,5 mm/s | > 4,5 mm/s |
| Pression de refoulement | < 11 bar | < 8 bar |

Ce sont des repères généraux, à remplacer par ceux du constructeur. Ils s'appliquent à toutes
les machines. Ils se règlent dans
l'interface, page Seuils.

## Modèle

L'objectif est de signaler une panne en cours ou à moins de 2 minutes en temps simulé.
L'évaluation porte sur 12 machines simulées absentes de l'entraînement, avec 31 pannes.

| | Pannes annoncées 60 s avant | Fausses alertes | F1 |
|---|---|---|---|
| Random Forest | 30 / 31 | **0** | **0,943** |
| Seuils de prévention | 30 / 31 | 18 | 0,892 |
| Seuils critiques | 6 / 31 | 0 | 0,736 |

Le modèle prévient aussi souvent que les seuils de prévention, sans leurs fausses alertes, et
indique la cause.

**Limite :** ces chiffres ne valent que pour la simulation, où chaque panne a une signature
nette. Ils ne préjugent pas des résultats sur de vrais équipements.

### Essai sur une vraie pompe

La même méthode a été évaluée sur [SKAB](https://github.com/waico/SKAB), un banc d'essai public :
34 essais avec vannes fermées, fuites, cavitation et déséquilibre du rotor. Chaque essai est testé
par un modèle qui ne l'a jamais vu.

| Random Forest réentraîné sur SKAB | Anomalies détectées | Fausses alertes | F1 |
|---|---|---|---|
| Température, pression, vibration | 21 % | 6 % | 0,31 |
| Les mêmes **et le débit** | **69 %** | 6 % | **0,76** |

Les pourcentages portent sur les fenêtres de 30 secondes. Les niveaux sont exprimés en écart à la
première minute de l'essai.

**Conclusion : les trois capteurs du projet ne suffisent pas sur ce banc ; le débit est le premier
capteur à ajouter.** L'essai porte sur un seul banc et mesure la détection d'une anomalie en cours,
pas son annonce à l'avance.

Pour refaire l'essai, avec les données de SKAB dans `skab/` :

```bash
docker run --rm -v "$PWD/skab/data:/skab:ro" raffinerie-iot-spark \
  /opt/spark/bin/spark-submit --master "local[4]" --driver-memory 2g evaluer_reel.py /skab
```

## Brancher de vrais capteurs

1. Dans `.env`, mettre `SIMULATION=0`, et `MQTT_ADRESSE` à l'adresse réseau du serveur.
2. Publier chaque mesure en MQTT sur `sensors/<machine>/<capteur>` :

   ```json
   {"machine_id": "P-101", "type_capteur": "pression", "valeur": 12.6, "timestamp": "2026-01-31T08:00:00Z"}
   ```

   Capteurs : `temperature` (°C), `pression` (bar), `vibration` (mm/s efficaces). Heure en UTC.
   Au moins 5 mesures par capteur toutes les 30 secondes pour la prédiction.
3. Relancer `docker compose up -d` et régler les seuils avec un responsable du site.

En mode réel, le simulateur et **le modèle appris sur simulation sont désactivés** ; les alertes
par seuils restent actives. La prédiction demande un entraînement sur l'historique du site.
MQTT n'étant pas chiffré, il doit rester sur un réseau industriel isolé.

Cette plateforme aide à la surveillance. Elle ne remplace pas les systèmes de sécurité et
d'arrêt d'urgence de l'installation.

Pour réentraîner, relancer `spark-train` depuis l'interface. Un modèle dont le F1 est
inférieur à 0,80 n'est pas publié. Le streaming charge la nouvelle version sans redémarrer.

## Sécurité

- Mots de passe hachés (scrypt), session signée dans un cookie `HttpOnly` et `SameSite=Strict`.
- Deux rôles : `operator` consulte, `admin` modifie. Blocage après 5 échecs de connexion.
- Ports ouverts sur `127.0.0.1` seulement ; MQTT exige un compte.
- L'API n'accède pas directement à Docker : un filtre ne permet que de lire l'état des quatre
  pipelines, de les démarrer et de les arrêter.
- Pour un partage par tunnel, `SHARE_USERNAME` et `SHARE_PASSWORD` ajoutent une
  authentification devant toute l'application.

Les échanges internes (Kafka, MQTT, PostgreSQL) ne sont pas chiffrés et chaque service n'a
qu'une instance : c'est une plateforme de démonstration, pas une installation industrielle.

## Tests

```bash
pip install -r requirements-dev.txt
ruff check .
pytest -m "not spark"
```

Les tests Spark s'exécutent dans l'image du projet ; la commande est dans
[`.github/workflows/ci.yml`](.github/workflows/ci.yml), qui lance tout à chaque push.

## Mise à niveau depuis la version 2

1. Compléter `.env` avec les nouvelles variables de `.env.example`.
2. Lancer `docker compose up -d --build`. L'API adapte la base existante et hache les
   mots de passe en clair.
3. Grafana conserve son ancien mot de passe. Pour le changer :
   `docker exec grafana grafana cli admin reset-admin-password "<nouveau>"`.
