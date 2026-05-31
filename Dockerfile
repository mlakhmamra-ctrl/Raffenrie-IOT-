FROM python:3.11-slim

WORKDIR /app

# Installation des dépendances
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copie des scripts
COPY mqtt_to_kafka.py .
COPY simulateur_capteurs.py .

# Par défaut, on ne lance rien, on précisera dans le docker-compose
