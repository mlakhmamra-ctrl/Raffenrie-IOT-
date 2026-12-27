# Plateforme IoT : surveillance de raffinerie

Collecte en temps réel les mesures des pompes (température, pression, vibration, débit),
déclenche des alarmes, prévient l'équipe par e-mail et annonce les pannes avec un modèle
Random Forest.

![Vue 3D de l'usine](docs/usine.png)

| Une machine | Les alarmes |
|---|---|
| ![Page d'une machine](docs/machine.png) | ![Alarmes et acquittement](docs/alarmes.png) |

- **Essayer sur son PC** : capteurs simulés, voir [Démarrage](#démarrage).
- **Installer sur un site** : automates OPC UA ou capteurs MQTT, HTTPS, comptes et sauvegardes,
  voir [DEPLOIEMENT.md](DEPLOIEMENT.md).

## Architecture

```mermaid
flowchart LR
    S[Simulateur] -->|MQTT| M[Mosquitto]
    O[Automates OPC UA] --> G2[Passerelle] -->|MQTT| M
    M --> B[Bridge] --> K[Kafka] --> P[Spark Streaming]
    P --> T[(TimescaleDB)]
    P -->|panne imminente| A[API FastAPI] -->|e-mail| H[MailHog]
    E[Entraînement Spark] -->|modèle actif| P
    T --> A --> W[Interface web]
    T --> G[Grafana]
    B & C[Cluster Spark] -.métriques.-> R[Prometheus]
```

| Dossier | Rôle |
|---|---|
| `simulateur/`, `common/` | Publication MQTT et comportement physique des machines |
| `bridge/` | Transfert MQTT vers Kafka |
| `passerelle/` | Lecture des automates en OPC UA |
| `spark/` | Transformations, streaming, entraînement et publication des modèles |
| `app/` | API et interface web |
| `volumes/` | Configuration des services, sauvegarde et réglages d'usine |

Six machines produisent environ 12 mesures par seconde : un simple programme Python suffirait.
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
| MinIO (facultatif) | http://localhost:9003 | `MINIO_ROOT_USER` |

## Fonctionnement

1. **Simulation.** Une pompe évolue lentement avec sa charge, puis peut développer une usure de
   palier (vibration, puis chaleur), une fuite (pression et débit) ou une cavitation (pression et
   débit instables, vibration). **Le temps est accéléré** : une dégradation de plusieurs jours dure quelques
   minutes. L'interface l'affiche en permanence.
2. **Validation.** Spark écrit les messages malformés ou hors plage dans `error_logs`.
3. **Alertes par seuils.** Deux niveaux, prévention et critique, généraux ou propres à une
   machine, modifiables dans l'interface et appliqués au micro-batch suivant.
4. **Prédiction.** Toutes les 5 secondes, le modèle examine les 30 dernières secondes de chaque
   machine (niveau, dispersion, tendance) et donne un risque et une cause probable.
   Un e-mail part pour une prédiction ou un seuil critique, au plus toutes les 5 minutes par
   machine et par source.
5. **Suivi.** Un opérateur acquitte une alarme (« vu, je m'en occupe ») : les rappels par e-mail
   s'arrêtent. Si elle devient critique ensuite, elle doit être acquittée de nouveau. Une machine
   en maintenance ne déclenche plus d'alarme, mais ses mesures restent enregistrées.
6. **KPI.** Moyenne et maximum par capteur et par minute, dans `kpi_indicateurs`.

Les mesures brutes de plus de 90 jours sont supprimées automatiquement (`RETENTION_JOURS`, 0 pour
tout garder). Les alertes, prédictions et KPI sont conservés.

## Fiabilité

- **Kafka ou le bridge s'arrête** : un message n'est acquitté qu'après confirmation de Kafka.
  Mosquitto garde les autres et les renvoie. Testé en coupant Kafka une minute, puis le bridge :
  aucune mesure perdue.
- **Arrêt brutal** : Spark reprend depuis ses checkpoints. S'ils sont incomplets, il revient seul
  au dernier lot sain ; les fichiers abîmés sont mis de côté, pas supprimés.
- **Plus aucune mesure** : un e-mail part après environ 4 minutes, puis un autre au retour. De même
  si un seul capteur se tait plus de 5 minutes.
- **Sauvegarde** : la base est copiée chaque jour et gardée 14 jours. Un e-mail part si la dernière
  copie a plus de 26 heures. La restauration est testée à chaque modification du code.

La garantie est « au moins une fois » : un lot interrompu pendant son écriture peut être
enregistré deux fois. Au-delà de 100 000 messages en attente (environ 2 heures pour 6 machines),
Mosquitto abandonne les nouveaux.

MinIO gardait une seconde copie des modèles. Son édition libre n'est plus maintenue et son image
n'est plus publiée : il n'est démarré qu'avec `COMPOSE_PROFILES=minio`, sur un poste qui l'a déjà.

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
| Débit | < 95 m³/h | < 75 m³/h |

Ce sont des repères généraux, à remplacer par ceux du constructeur, dans la page Seuils. Une
machine différente des autres peut avoir ses propres seuils, réglés depuis sa page.

## Modèle

L'objectif est de signaler une panne en cours ou à moins de 2 minutes en temps simulé.
L'évaluation porte sur 12 machines simulées absentes de l'entraînement, avec 30 pannes.

| | Pannes annoncées 60 s avant | Fausses alertes | F1 |
|---|---|---|---|
| Random Forest | 30 / 30 | **0** | **0,942** |
| Seuils de prévention | 30 / 30 | 14 | 0,896 |
| Seuils critiques | 9 / 30 | 0 | 0,732 |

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

**Conclusion : sans le débit, la détection est insuffisante sur ce banc. Il a donc été ajouté à la
plateforme.** L'essai porte sur un seul banc et mesure la détection d'une anomalie en cours,
pas son annonce à l'avance.

Pour refaire l'essai, avec les données de SKAB dans `skab/` :

```bash
docker run --rm -v "$PWD/skab/data:/skab:ro" raffinerie-iot-spark \
  /opt/spark/bin/spark-submit --master "local[4]" --driver-memory 2g evaluer_reel.py /skab
```

## Brancher de vrais capteurs

Voir [DEPLOIEMENT.md](DEPLOIEMENT.md). En mode réel (`SIMULATION=0`), le simulateur et **le modèle
appris sur simulation sont désactivés** ; les alarmes par seuils restent actives. La prédiction
demande un entraînement sur l'historique du site.

Cette plateforme aide à la surveillance. Elle ne remplace pas les systèmes de sécurité et
d'arrêt d'urgence de l'installation.

En démonstration, pour réentraîner, relancer `spark-train` depuis l'interface. Un modèle dont le F1 est
inférieur à 0,80 n'est pas publié. Le streaming charge la nouvelle version sans redémarrer.

## Sécurité

- Mots de passe hachés (scrypt), session signée dans un cookie `HttpOnly` et `SameSite=Strict`.
- Deux rôles : `operator` consulte et acquitte, `admin` modifie. Blocage après 5 échecs de connexion.
- Comptes gérés dans l'interface. Supprimer un compte ou changer son mot de passe ferme ses sessions.
- Les actions (seuils, maintenance, acquittements, comptes, services) sont inscrites dans un journal.
- Ports ouverts sur `127.0.0.1` seulement ; MQTT exige un compte. En configuration d'usine, seuls
  l'interface (HTTPS) et MQTT chiffré sont ouverts sur le réseau.
- L'API n'accède pas directement à Docker : un filtre ne permet que de lire l'état des quatre
  pipelines, de les démarrer et de les arrêter.
- Pour un partage par tunnel, `SHARE_USERNAME` et `SHARE_PASSWORD` ajoutent une
  authentification devant toute l'application.

Les échanges entre conteneurs (Kafka, PostgreSQL) ne sont pas chiffrés : ils ne quittent pas le
serveur. Chaque service n'a qu'une instance : si le serveur s'arrête, la surveillance aussi.

## Tests

```bash
pip install -r requirements-dev.txt
ruff check .
pytest -m "not spark"
```

Les tests Spark s'exécutent dans l'image du projet ; la commande est dans
[`.github/workflows/ci.yml`](.github/workflows/ci.yml), qui lance tout à chaque push. Deux autres tests y démarrent la plateforme entière : la chaîne de
démonstration (`tests/bout_en_bout.py`, utilisable aussi sur son PC) et la configuration d'usine avec
un faux automate (`tests/usine.sh`).

## Mise à niveau

Depuis la version 3 : `docker compose up -d --build`. L'API ajoute les nouvelles tables. En
démonstration, elle ajoute aussi un débitmètre aux machines simulées.

Depuis la version 2 :

1. Compléter `.env` avec les nouvelles variables de `.env.example`.
2. Lancer `docker compose up -d --build`. L'API adapte la base existante et hache les
   mots de passe en clair.
3. Grafana conserve son ancien mot de passe. Pour le changer :
   `docker exec grafana grafana cli admin reset-admin-password "<nouveau>"`.
