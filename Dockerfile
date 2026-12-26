# Image commune au simulateur, au bridge et à la passerelle OPC UA
FROM python:3.11-slim
ENV PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY common/physique.py simulateur/simulateur.py bridge/bridge.py passerelle/passerelle.py ./
RUN useradd --system appuser
USER appuser
