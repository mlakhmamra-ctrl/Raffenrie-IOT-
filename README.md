# 🛢️ Plateforme IoT - Surveillance de Raffinerie 

Ce projet est une solution complète de surveillance et de maintenance prédictive pour une raffinerie. Il utilise une architecture Big Data moderne pour collecter, traiter et analyser les données de capteurs en temps réel.

## 🏗️ Architecture Technique

- **Acquisition** : MQTT (Mosquitto) & Bridge Python.
- **Transport** : Kafka & Zookeeper.
- **Traitement Streaming** : Apache Spark (PySpark).
- **Intelligence Artificielle** : Random Forest (Spark MLlib) pour la détection d'anomalies.
- **Stockage** : TimescaleDB (Séries temporelles) & MinIO (Stockage objet pour les modèles).
- **Visualisation** : Grafana.
- **Monitoring Infra** : Prometheus.
- **Interface Gestion** : FastAPI & Frontend simple.

## 🚀 Installation Rapide

1. **Cloner le projet**
2. **Configurer l'environnement** : Le fichier `.env` contient les identifiants par défaut.
3. **Lancer la plateforme** :
   ```bash
   docker-compose up --build
   ```
4. **Accéder aux services** :
   - **Dashboard Grafana** : `http://localhost:3000` (voir .env)
   - **API Management** : `http://localhost:8000`
   - **MailHog (Emails de test)** : `http://localhost:8028`
   - **PgAdmin** : `http://localhost:5050`
   - **Spark Master UI** : `http://localhost:8080`
   - **Console MinIO** : `http://localhost:9003`

## Configuration des accès

Copiez `.env.example` vers `.env`, puis renseignez des identifiants uniques
avant de démarrer la plateforme. Ne publiez jamais votre fichier `.env`.

Pour exposer l'application via un tunnel de partage, définissez aussi
`SHARE_USERNAME` et `SHARE_PASSWORD`. Ces variables activent une
authentification HTTP supplémentaire avant l'écran de connexion.

## 📊 Fonctionnement

1. **Simulation** : Le service `simulateur` génère des données de température, pression et vibration pour la pompe `P-101`.
2. **Ingestion** : Les données sont envoyées via MQTT, puis transférées dans Kafka.
3. **Analyse IA** : Spark Streaming récupère les données, applique un modèle Random Forest (entraîné par `spark-train`) et détecte les pannes imminentes.
4. **Alerting** : Si une valeur dépasse les seuils définis dans `alert_rules` (gérables via l'API), une alerte est enregistrée.
5. **Gestion des Erreurs** : Les données malformées ou les erreurs de traitement sont logguées dans la table `error_logs`.

## 🛡️ Sécurité & Robustesse

- **Variables d'environnement** : Toutes les configurations sensibles sont centralisées dans `.env`.
- **Hypertables** : Optimisation des performances avec TimescaleDB pour les gros volumes de données temporelles.
- **Checkpoints** : Spark utilise des checkpoints pour garantir la reprise après panne sans perte de données.
