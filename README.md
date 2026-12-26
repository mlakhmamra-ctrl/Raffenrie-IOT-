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

1. **Simulation.** Chaque machine suit un cycle : nominal, dégradation progressive, panne,
   réparation. Des perturbations passagères imitent un début de panne. Une machine ajoutée
   dans l'interface est simulée au cycle suivant.
2. **Validation.** Spark écrit les messages malformés ou hors plage dans `error_logs`.
3. **Alertes par seuils.** Deux niveaux, prévention et critique, modifiables dans
   l'interface et appliqués au micro-batch suivant.
4. **Prédiction.** Le modèle évalue chaque machine par fenêtre de 5 secondes. Un e-mail part
   au plus toutes les 5 minutes par machine.
5. **KPI.** Moyenne et maximum par capteur et par minute, dans `kpi_indicateurs`.

Les mesures brutes de plus de 90 jours sont supprimées automatiquement (`RETENTION_JOURS`, 0 pour
tout garder). Les alertes, prédictions et KPI sont conservés.

Spark reprend depuis ses checkpoints après un arrêt. La garantie est « au moins une fois » :
un lot interrompu pendant son écriture peut être enregistré deux fois.

## Modèle

L'objectif est de signaler une panne en cours ou à moins de 30 secondes. L'évaluation porte
sur 12 machines simulées absentes de l'entraînement (7 200 fenêtres).

| | Précision | Rappel | F1 | Avant-pannes détectées |
|---|---|---|---|---|
| Random Forest | 0,955 | 0,928 | **0,941** | 82,7 % |
| Seuils de prévention | 0,899 | 0,960 | 0,928 | **90,4 %** |
| Seuils critiques | 0,995 | 0,666 | 0,798 | 20,1 % |

Le modèle anticipe bien mieux que les seuils critiques. Face aux seuils de prévention, il
produit moins de fausses alertes mais manque davantage d'avant-pannes : les deux approches
se complètent.

**Limite :** ces chiffres décrivent des données simulées et ne préjugent pas des résultats
sur de vrais équipements. Un usage industriel demanderait un historique de pannes réel.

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
