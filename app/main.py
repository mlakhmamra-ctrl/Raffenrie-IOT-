from fastapi import FastAPI, HTTPException, Depends, Request
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
import psycopg2
from psycopg2.extras import RealDictCursor
import os
import smtplib
import docker
import base64
import secrets
from email.mime.text import MIMEText
from datetime import datetime

app = FastAPI(title="Raffinerie IoT Management")

SHARE_USERNAME = os.getenv("SHARE_USERNAME")
SHARE_PASSWORD = os.getenv("SHARE_PASSWORD")

@app.middleware("http")
async def protect_shared_access(request: Request, call_next):
    """Require Basic authentication when the app is exposed through a tunnel."""
    if SHARE_USERNAME and SHARE_PASSWORD:
        authorization = request.headers.get("Authorization", "")
        if authorization.startswith("Basic "):
            try:
                decoded = base64.b64decode(authorization[6:]).decode("utf-8")
                username, password = decoded.split(":", 1)
                if secrets.compare_digest(username, SHARE_USERNAME) and secrets.compare_digest(password, SHARE_PASSWORD):
                    return await call_next(request)
            except (ValueError, UnicodeDecodeError):
                pass
        return Response(
            status_code=401,
            headers={"WWW-Authenticate": 'Basic realm="Raffinerie IoT"'},
        )
    return await call_next(request)

# Client Docker pour gérer les pipelines
try:
    docker_client = docker.from_env()
except Exception as e:
    print(f"Erreur Docker: {e}")
    docker_client = None

PIPELINES = ["simulateur", "bridge", "spark-streaming", "spark-train"]

# Configuration DB via variables d'environnement
DB_CONFIG = {
    "host": os.getenv("DB_HOST", "timescaledb"),
    "database": os.getenv("DB_NAME", "iotdb"),
    "user": os.getenv("DB_USER", "admin"),
    "password": os.getenv("DB_PASS"),
    "port": 5432
}

def get_db_conn():
    try:
        conn = psycopg2.connect(**DB_CONFIG)
        return conn
    except Exception as e:
        print(f"Erreur DB: {e}")
        return None

# Modèles Pydantic
class UserLogin(BaseModel):
    username: str
    password: str

class SensorMetadata(BaseModel):
    machine_id: str
    type_capteur: str
    unite: str
    description: str

class AlertRule(BaseModel):
    type_capteur: str
    seuil_critique: float
    seuil_prevention: float
    message_alerte: str

# --- ENDPOINTS ---

@app.get("/api/pipelines")
async def get_pipelines():
    if not docker_client:
        return []
    
    pipeline_status = []
    for name in PIPELINES:
        try:
            container = docker_client.containers.get(name)
            pipeline_status.append({
                "name": name,
                "status": container.status,
                "state": container.attrs['State']
            })
        except docker.errors.NotFound:
            pipeline_status.append({"name": name, "status": "not_found"})
        except Exception as e:
            pipeline_status.append({"name": name, "status": "error", "detail": str(e)})
    return pipeline_status

@app.post("/api/pipelines/{name}/start")
async def start_pipeline(name: str):
    if not docker_client:
        raise HTTPException(status_code=500, detail="Docker client not available")
    if name not in PIPELINES:
        raise HTTPException(status_code=404, detail="Pipeline not found")
    
    try:
        container = docker_client.containers.get(name)
        container.start()
        return {"status": "success", "message": f"Pipeline {name} started"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/pipelines/{name}/stop")
async def stop_pipeline(name: str):
    if not docker_client:
        raise HTTPException(status_code=500, detail="Docker client not available")
    if name not in PIPELINES:
        raise HTTPException(status_code=404, detail="Pipeline not found")
    
    try:
        container = docker_client.containers.get(name)
        container.stop()
        return {"status": "success", "message": f"Pipeline {name} stopped"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/login")
async def login(user: UserLogin):
    conn = get_db_conn()
    cur = conn.cursor(cursor_factory=RealDictCursor)
    cur.execute("SELECT * FROM users WHERE username = %s AND password = %s", (user.username, user.password))
    db_user = cur.fetchone()
    cur.close()
    conn.close()
    if db_user:
        return {"status": "success", "user": {"username": db_user['username'], "role": db_user['role']}}
    raise HTTPException(status_code=401, detail="Identifiants incorrects")

@app.get("/api/sensors")
async def get_sensors():
    conn = get_db_conn()
    cur = conn.cursor(cursor_factory=RealDictCursor)
    cur.execute("SELECT * FROM metadata_sensors")
    sensors = cur.fetchall()
    cur.close()
    conn.close()
    return sensors

@app.post("/api/sensors")
async def add_sensor(sensor: SensorMetadata):
    conn = get_db_conn()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO metadata_sensors (machine_id, type_capteur, unite, description) VALUES (%s, %s, %s, %s)",
        (sensor.machine_id, sensor.type_capteur, sensor.unite, sensor.description)
    )
    conn.commit()
    cur.close()
    conn.close()
    return {"status": "success"}

@app.get("/api/rules")
async def get_rules():
    conn = get_db_conn()
    cur = conn.cursor(cursor_factory=RealDictCursor)
    cur.execute("SELECT * FROM alert_rules")
    rules = cur.fetchall()
    cur.close()
    conn.close()
    return rules

@app.put("/api/rules/{rule_id}")
async def update_rule(rule_id: int, rule: AlertRule):
    conn = get_db_conn()
    cur = conn.cursor()
    cur.execute(
        "UPDATE alert_rules SET seuil_critique = %s, seuil_prevention = %s, message_alerte = %s WHERE id = %s",
        (rule.seuil_critique, rule.seuil_prevention, rule.message_alerte, rule_id)
    )
    conn.commit()
    cur.close()
    conn.close()
    return {"status": "success"}

@app.delete("/api/sensors/{machine_id}")
async def delete_sensor(machine_id: str):
    conn = get_db_conn()
    if not conn:
        raise HTTPException(status_code=500, detail="Database connection error")
    cur = conn.cursor()
    try:
        # Supprime des métadonnées
        cur.execute("DELETE FROM metadata_sensors WHERE machine_id = %s", (machine_id,))
        # Supprime les mesures associées
        cur.execute("DELETE FROM mesures_filtrees WHERE machine_id = %s", (machine_id,))
        # Supprime les alertes IA associées
        cur.execute("DELETE FROM predictions_ia WHERE machine_id = %s", (machine_id,))
        # Supprime les prédictions ML associées
        cur.execute("DELETE FROM predictions_ml WHERE machine_id = %s", (machine_id,))
        
        conn.commit()
        cur.close()
        conn.close()
        return {"status": "success", "message": f"Asset {machine_id} and associated pipeline data deleted"}
    except Exception as e:
        conn.rollback()
        cur.close()
        conn.close()
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/stats")
async def get_stats():
    conn = get_db_conn()
    cur = conn.cursor(cursor_factory=RealDictCursor)
    # Dernières mesures
    cur.execute("SELECT * FROM mesures_filtrees ORDER BY timestamp DESC LIMIT 10")
    measures = cur.fetchall()
    # Dernières alertes
    cur.execute("SELECT * FROM predictions_ia ORDER BY timestamp DESC LIMIT 10")
    alerts = cur.fetchall()
    cur.close()
    conn.close()
    return {"measures": measures, "alerts": alerts}

class AlertNotification(BaseModel):
    machine_id: str
    message: str
    severity: str

@app.post("/api/notify")
async def send_notification(alert: AlertNotification):
    smtp_server = os.getenv("SMTP_SERVER", "mailhog")
    smtp_port = int(os.getenv("SMTP_PORT", 1025))
    recipient = os.getenv("ALERT_EMAIL_RECIPIENT", "operator@raffinerie.com")
    
    msg_body = f"""
    🛑 ALERTE CRITIQUE - RAFFINERIE IOT
    -----------------------------------
    DATE: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}
    MACHINE: {alert.machine_id}
    MESSAGE: {alert.message}
    SÉVÉRITÉ: {alert.severity}
    -----------------------------------
    Action requise immédiate sur le terminal de contrôle.
    """
    
    msg = MIMEText(msg_body)
    msg['Subject'] = f"🚨 ALERTE {alert.severity}: {alert.machine_id}"
    msg['From'] = "system@raffinerie.io"
    msg['To'] = recipient

    try:
        with smtplib.SMTP(smtp_server, smtp_port) as server:
            server.send_message(msg)
        return {"status": "sent"}
    except Exception as e:
        print(f"Erreur SMTP: {e}")
        return {"status": "error", "detail": str(e)}

# Servir le frontend
app.mount("/", StaticFiles(directory="static", html=True), name="static")
