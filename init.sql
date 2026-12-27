-- Première installation. Les tables ajoutées depuis sont créées par l'API (app/db.py).
-- Extension TimescaleDB
CREATE EXTENSION IF NOT EXISTS timescaledb CASCADE;

-- Table des utilisateurs
CREATE TABLE IF NOT EXISTS users (
    id SERIAL PRIMARY KEY,
    username VARCHAR(50) UNIQUE NOT NULL,
    password VARCHAR(255) NOT NULL,
    role VARCHAR(20) DEFAULT 'operator'
);

-- Table des métadonnées capteurs
CREATE TABLE IF NOT EXISTS metadata_sensors (
    id SERIAL PRIMARY KEY,
    machine_id VARCHAR(50) NOT NULL,
    type_capteur VARCHAR(50) NOT NULL,
    unite VARCHAR(20),
    description TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (machine_id, type_capteur)
);

-- Table des règles d'alerte
CREATE TABLE IF NOT EXISTS alert_rules (
    id SERIAL PRIMARY KEY,
    type_capteur VARCHAR(50) UNIQUE NOT NULL,
    seuil_critique FLOAT NOT NULL,
    seuil_prevention FLOAT NOT NULL,
    message_alerte TEXT
);

-- Table des mesures filtrées (Time-series)
CREATE TABLE IF NOT EXISTS mesures_filtrees (
    timestamp TIMESTAMP NOT NULL,
    machine_id VARCHAR(50) NOT NULL,
    type_capteur VARCHAR(50) NOT NULL,
    valeur FLOAT NOT NULL
);

-- Table des KPI (Time-series)
CREATE TABLE IF NOT EXISTS kpi_indicateurs (
    timestamp TIMESTAMP NOT NULL,
    machine_id VARCHAR(50),
    type_kpi VARCHAR(50) NOT NULL,
    valeur FLOAT NOT NULL,
    unite VARCHAR(20)
);

-- Table des prédictions IA (Logique seuils)
CREATE TABLE IF NOT EXISTS predictions_ia (
    timestamp TIMESTAMP NOT NULL,
    machine_id VARCHAR(50) NOT NULL,
    type_capteur VARCHAR(50) NOT NULL,
    valeur FLOAT NOT NULL,
    prediction_panne TEXT
);

-- Table des prédictions ML (Random Forest)
CREATE TABLE IF NOT EXISTS predictions_ml (
    timestamp TIMESTAMP NOT NULL,
    machine_id VARCHAR(50) NOT NULL,
    temperature FLOAT,
    pression FLOAT,
    vibration FLOAT,
    debit FLOAT,
    message TEXT
);

-- Table des logs d'erreurs
CREATE TABLE IF NOT EXISTS error_logs (
    id SERIAL,
    timestamp TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    service VARCHAR(50),
    error_message TEXT,
    raw_data TEXT,
    PRIMARY KEY (id, timestamp)
);

-- Conversion en hypertables TimescaleDB pour les performances temporelles
SELECT create_hypertable('mesures_filtrees', 'timestamp', if_not_exists => TRUE);
SELECT create_hypertable('kpi_indicateurs', 'timestamp', if_not_exists => TRUE);
SELECT create_hypertable('predictions_ia', 'timestamp', if_not_exists => TRUE);
SELECT create_hypertable('predictions_ml', 'timestamp', if_not_exists => TRUE);
SELECT create_hypertable('error_logs', 'timestamp', if_not_exists => TRUE);

CREATE INDEX IF NOT EXISTS idx_mesures_machine ON mesures_filtrees (machine_id, timestamp DESC);

-- Le compte administrateur est créé par l'API au démarrage, avec un mot de passe haché.

-- Insertion des données par défaut
INSERT INTO alert_rules (type_capteur, seuil_critique, seuil_prevention, message_alerte) VALUES
('temperature', 95.0, 80.0, 'Surchauffe détectée'),
('vibration', 4.5, 3.5, 'Vibration anormale'),
('pression', 8.0, 11.0, 'Pression instable'),
('debit', 75.0, 95.0, 'Débit insuffisant')
ON CONFLICT (type_capteur) DO NOTHING;

INSERT INTO metadata_sensors (machine_id, type_capteur, unite, description) VALUES
('P-101', 'temperature', '°C', 'Capteur température Pompe Principale'),
('P-101', 'vibration', 'mm/s', 'Accéléromètre Pompe Principale'),
('P-101', 'pression', 'bar', 'Pressostat Sortie Pompe'),
('P-101', 'debit', 'm³/h', 'Débitmètre Sortie Pompe')
ON CONFLICT DO NOTHING;
