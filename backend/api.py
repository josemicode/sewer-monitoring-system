import json
import os
import asyncio
import hashlib
import math
import random
import secrets
from datetime import datetime, timedelta, timezone
from typing import List, Optional
from pydantic import BaseModel, Field

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Depends, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from passlib.context import CryptContext
from sqlalchemy import create_engine, Column, Integer, String, Float, Boolean, DateTime
#from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import declarative_base
from sqlalchemy.orm import sessionmaker, Session
from aiokafka import AIOKafkaConsumer
from kafka import KafkaAdminClient, TopicPartition
from influxdb_client import InfluxDBClient
from dotenv import load_dotenv

import uvicorn

# Load env vars
load_dotenv(os.path.join(os.path.dirname(__file__), '..', '.env'))

# Configuration
KAFKA_BOOTSTRAP_SERVERS = '127.0.0.1:29092'
TOPIC_NAME = 'sensor_stream'
INFLUXDB_URL_PRIMARY = "http://localhost:8086"
INFLUXDB_URL_SECONDARY = "http://localhost:8087"
INFLUXDB_TOKEN = os.getenv("INFLUXDB_TOKEN")
INFLUXDB_ORG = os.getenv("INFLUXDB_ORG")
INFLUXDB_BUCKET = os.getenv("INFLUXDB_BUCKET")
ALERT_THRESHOLD = 28.0  # Trigger alert if value > 28.0
SESSION_TTL_SECONDS = int(os.getenv("SESSION_TTL_SECONDS", str(60 * 60 * 24)))
DEFAULT_FRONTEND_ORIGINS = "http://localhost:5173,http://127.0.0.1:5173"
CORS_ALLOW_ORIGINS = [
    origin.strip()
    for origin in os.getenv("CORS_ALLOW_ORIGINS", DEFAULT_FRONTEND_ORIGINS).split(",")
    if origin.strip()
]
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
bearer_scheme = HTTPBearer(auto_error=False)

# Database Setup (SQLite)
SQLALCHEMY_DATABASE_URL = "sqlite:///./data/alerts.db"
engine = create_engine(SQLALCHEMY_DATABASE_URL, connect_args={"check_same_thread": False})
LocalSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()

# --- Models ---
class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True, index=True)
    username = Column(String, unique=True, index=True)
    password_hash = Column(String)

class AuthSession(Base):
    __tablename__ = "auth_sessions"
    id = Column(Integer, primary_key=True, index=True)
    token_hash = Column(String, unique=True, index=True)
    user_id = Column(Integer, index=True)
    expires_at = Column(DateTime)

class AlarmLog(Base):
    __tablename__ = "alarm_logs"
    id = Column(Integer, primary_key=True, index=True)
    sensor_id = Column(String, index=True)
    value = Column(Float)
    threshold = Column(Float)
    acknowledged = Column(Boolean, default=False)
    timestamp = Column(DateTime, default=datetime.utcnow)

Base.metadata.create_all(bind=engine)

# --- FastAPI App ---
app = FastAPI(title="Sewer Monitoring API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ALLOW_ORIGINS,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# --- Dependencies ---
#? Why does it use yield?
# In this case, it's used to create a generator that can be used to iterate over a sequence of database sessions.
# The generator is then used to yield the database session to the endpoint. This pattern is called "dependency injection".
# If we didn't use yield, we would need to create a new session for each request, which would be less efficient.
def get_db() -> Session:
    db = LocalSession()
    try:
        yield db
    finally:
        db.close()

def get_influx_clients():
    urls = [INFLUXDB_URL_PRIMARY, INFLUXDB_URL_SECONDARY]
    clients = []
    for url in urls:
        client = None
        try:
            client = InfluxDBClient(url=url, token=INFLUXDB_TOKEN, org=INFLUXDB_ORG)
            if client.ping():
                print(f"Connected to InfluxDB at {url}")
                clients.append((url, client))
                continue
            client.close()
        except Exception as e:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass
            print(f"Failed to connect to InfluxDB at {url}: {e}")
    if not clients:
        raise HTTPException(status_code=503, detail="Could not connect to any InfluxDB instance")
    return clients

def get_influx_client():
    clients = get_influx_clients()
    primary_url, primary_client = clients[0]
    for _, client in clients[1:]:
        client.close()
    return primary_client

def get_influx_query_apis():
    clients = get_influx_clients()
    try:
        yield [(url, client.query_api()) for url, client in clients]
    finally:
        for _, client in clients:
            client.close()

def is_password_hash(value: str) -> bool:
    return value.startswith(("$2a$", "$2b$", "$2y$"))

def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)

def hash_password(password: str) -> str:
    return pwd_context.hash(password)

def verify_password(password: str, stored_password: str) -> bool:
    if is_password_hash(stored_password):
        try:
            return pwd_context.verify(password, stored_password)
        except ValueError:
            return False
    # Backwards compatibility for rows created before password hashing.
    return secrets.compare_digest(password, stored_password)

def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()

def create_session(db: Session, user: User) -> dict:
    token = secrets.token_urlsafe(32)
    expires_at = utcnow() + timedelta(seconds=SESSION_TTL_SECONDS)
    session = AuthSession(
        token_hash=hash_token(token),
        user_id=user.id,
        expires_at=expires_at,
    )
    db.add(session)
    db.commit()
    return {"access_token": token, "token_type": "bearer", "expires_at": expires_at}

def get_session_user(token: Optional[str], db: Session) -> Optional[User]:
    if not token:
        return None
    session = (
        db.query(AuthSession)
        .filter(AuthSession.token_hash == hash_token(token))
        .first()
    )
    if not session or session.expires_at <= utcnow():
        if session:
            db.delete(session)
            db.commit()
        return None
    user = db.query(User).filter(User.id == session.user_id).first()
    if not user:
        db.delete(session)
        db.commit()
    return user

def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    if not credentials or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise HTTPException(
            status_code=401,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )
    user = get_session_user(credentials.credentials, db)
    if not user:
        raise HTTPException(
            status_code=401,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user

def authenticate_websocket_token(token: Optional[str], db: Session) -> Optional[User]:
    return get_session_user(token, db)

#* --- Helpers ---
#? Why is it async?
# Because it's a database operation, which is an I/O operation and can block the event loop.
def log_alarm(db: Session, sensor_id: str, value: float) -> AlarmLog:
    #* Log an alarm to SQLite if it's a new high value.
    # Simple logic: Log every violation. If it was in production, I might debounce this.
    alarm = AlarmLog(sensor_id=sensor_id, value=value, threshold=ALERT_THRESHOLD, acknowledged=False, timestamp=datetime.utcnow())
    db.add(alarm)
    db.commit()
    db.refresh(alarm)
    return alarm

def get_consumer_lag(group_id: str) -> int:
    """
    Calculates the total consumer lag for a given group ID.
    """
    try:
        admin_client = KafkaAdminClient(bootstrap_servers=KAFKA_BOOTSTRAP_SERVERS)
        
        # Get partitions for the topic
        # We assume the topic exists and we know the name
        # Ideally we fetch metadata, but for this specific setup we know it's TOPIC_NAME
        # However, AdminClient doesn't have a simple "get partitions" for a topic without describing.
        # A simpler way with AdminClient is list_consumer_group_offsets.
        
        if hasattr(admin_client, "list_group_offsets"):
            result = admin_client.list_group_offsets(group_id)
            group_offsets = result.get(group_id, result)
        else:
            group_offsets = admin_client.list_consumer_group_offsets(group_id)
        
        if not group_offsets:
            return 0
            
        total_lag = 0
        
        # We need to get the end offsets for these partitions to calculate lag
        # AdminClient doesn't fetch end offsets directly easily. 
        # We might need a standard KafkaConsumer for that or use the low-level list_offsets.
        # Actually, creating a temporary KafkaConsumer is often the easiest way to get end_offsets 
        # without joining the group.
        
        from kafka import KafkaConsumer
        consumer = KafkaConsumer(
            bootstrap_servers=KAFKA_BOOTSTRAP_SERVERS,
            group_id=None, # Don't join a group
            enable_auto_commit=False
        )
        
        # Get end offsets for all partitions in the group offsets
        partitions = [tp for tp in group_offsets.keys()]
        end_offsets = consumer.end_offsets(partitions)
        
        for tp, offset_metadata in group_offsets.items():
            current_offset = offset_metadata.offset
            end_offset = end_offsets.get(tp, current_offset)
            total_lag += max(0, end_offset - current_offset)
            
        consumer.close()
        admin_client.close()
        
        return total_lag
    except Exception as e:
        print(f"Error calculating lag: {e}")
        return -1

#* --- Endpoints ---
#? When is this code run?
# When a client connects to the WebSocket endpoint, every time a new message is received, and when the client disconnects.
@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket, db: Session = Depends(get_db)):
    auth_header = websocket.headers.get("authorization", "")
    token = None
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
    token = token or websocket.query_params.get("access_token")
    user = authenticate_websocket_token(token, db)
    if not user:
        await websocket.close(code=1008)
        return
    await websocket.accept()
    
    '''
    Create a unique consumer group for this websocket so it gets all messages
    or use no group_id to act as a standalone consumer
    '''
    consumer = AIOKafkaConsumer(
        TOPIC_NAME,
        bootstrap_servers=KAFKA_BOOTSTRAP_SERVERS,
        group_id=f"ws-client-{random.randint(1, 10000)}",
        auto_offset_reset='latest'
    )
    
    try:
        await consumer.start()
    except Exception as e:
        print(f"Error starting Kafka consumer: {e}")
        await websocket.close(code=1011)
        return

    try:
        async for msg in consumer:
            data = json.loads(msg.value.decode('utf-8'))
            value = float(data.get("value", 0))
            sensor_id = data.get("sensor_id")
            
            # Check Threshold
            alert_triggered = False
            if value > ALERT_THRESHOLD:
                alert_triggered = True
                # Log to DB (Synchronous DB call in async loop - ideally run in executor, but SQLite is fast enough for demo)
                # We need a new DB session or handle concurrency carefully. 
                # For simplicity here, we just mark the flag. 
                # To strictly follow requirements "log it to SQLite", we do it here.
                # Note: 'db' dependency in WebSocket is tricky because of session lifecycle.
                # We'll create a fresh session for the log to be safe.
                with LocalSession() as log_session:
                    await asyncio.to_thread(log_alarm, log_session, sensor_id, value)
            
            # Append Alert Flag
            response_data = {
                **data,
                "is_alert": alert_triggered,
                "threshold": ALERT_THRESHOLD
            }
            #? Why does data have **?
            # because data is a dictionary and **data unpacks it into a new dictionary
            # so we can add new key-value pairs to it
            # otherwise we would have to do something like this:
            # response_data = data.copy()
            # response_data["is_alert"] = alert_triggered
            # response_data["threshold"] = ALERT_THRESHOLD
            
            await websocket.send_json(response_data)
    except WebSocketDisconnect:
        print("Client disconnected")
    except asyncio.CancelledError:
        print("WebSocket task cancelled")
    except Exception as e:
        print(f"WebSocket Error: {e}")
    finally:
        print("Stopping WebSocket consumer...")
        try:
            await asyncio.wait_for(consumer.stop(), timeout=2.0)
        except (Exception, asyncio.CancelledError):
            pass


'''
Params:
    start_date: str, # ISO Format expected
    aggregation: str = "hour", # minute, hour, day
    query_api: QueryApi = Depends(get_influx_query_api) # InfluxDB Query API dependency
'''
def _floor_window(timestamp, window_period):
    step_seconds = {"1m": 60, "1h": 3600, "1d": 86400}[window_period]
    epoch = datetime(1970, 1, 1, tzinfo=timestamp.tzinfo)
    seconds = (timestamp - epoch).total_seconds()
    return epoch + timedelta(seconds=math.floor(seconds / step_seconds) * step_seconds)

def _query_raw_readings(query_apis, query, start_date):
    readings = {}
    errors = []
    for url, query_api in query_apis:
        try:
            result = query_api.query(query=query, org=INFLUXDB_ORG)
        except Exception as e:
            errors.append(e)
            print(f"Failed to query InfluxDB at {url}: {e}")
            continue
        for table in result or []:
            for record in table.records:
                sensor_id = record.values.get("sensor_id")
                timestamp = record.get_time()
                value = record.get_value()
                if sensor_id is None or timestamp is None or value is None:
                    continue
                readings[(sensor_id, timestamp)] = value
    if not readings and errors:
        raise HTTPException(status_code=503, detail="Could not query any InfluxDB instance")
    return readings

def _aggregate_readings(readings, window_period):
    buckets = {}
    for (sensor_id, timestamp), value in readings.items():
        bucket_time = _floor_window(timestamp, window_period)
        buckets.setdefault((sensor_id, bucket_time), []).append(float(value))

    output = []
    for (sensor_id, bucket_time), values in sorted(
        buckets.items(), key=lambda item: (item[0][1], item[0][0])
    ):
        count = len(values)
        mean = sum(values) / count
        variance = sum((v - mean) ** 2 for v in values) / count
        output.append({
            "time": bucket_time,
            "sensor_id": sensor_id,
            "min": min(values),
            "max": max(values),
            "avg": mean,
            "std": math.sqrt(variance),
        })
    return output

@app.get("/history/aggregated")
def get_history_aggregated(
    start_date: str,
    aggregation: str = "hour",
    query_apis = Depends(get_influx_query_apis),
    current_user: User = Depends(get_current_user),
):
    '''
    Query both InfluxDB instances for aggregated statistics.
    start_date example: '-1d', '-1h' or ISO string.
    '''
    window_map = {"minute": "1m", "hour": "1h", "day": "1d"}
    window_period = window_map.get(aggregation, "1h")
    query = f'''
    from(bucket: "{INFLUXDB_BUCKET}")
      |> range(start: {start_date})
      |> filter(fn: (r) => r["_measurement"] == "sensor_reading")
      |> filter(fn: (r) => r["_field"] == "value")
    '''

    readings = _query_raw_readings(query_apis, query, start_date)
    output = _aggregate_readings(readings, window_period)

    if not output:
        raise HTTPException(status_code=404, detail="No data found for the specified time range. Ensure producers.py is running.")

    return output

@app.get("/history/raw")
def get_history_raw(
    sensor_id: str,
    start_date: str,
    query_apis = Depends(get_influx_query_apis),
    current_user: User = Depends(get_current_user),
):
    '''
    Query both InfluxDB instances for raw sensor data and merge duplicates.
    '''
    query = f'''
    from(bucket: "{INFLUXDB_BUCKET}")
      |> range(start: {start_date})
      |> filter(fn: (r) => r["_measurement"] == "sensor_reading")
      |> filter(fn: (r) => r["_field"] == "value")
      |> filter(fn: (r) => r["sensor_id"] == "{sensor_id}")
    '''

    readings = _query_raw_readings(query_apis, query, start_date)
    output = [
        {"time": timestamp, "value": value}
        for (reading_sensor_id, timestamp), value in sorted(
            readings.items(), key=lambda item: item[0][1]
        )
        if reading_sensor_id == sensor_id
    ]

    if not output:
        raise HTTPException(status_code=404, detail="No data found for the specified time range and sensor. Ensure producers.py is running.")

    return output

@app.post("/acknowledge/{alarm_id}")
def acknowledge_alarm(
    alarm_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    alarm = db.query(AlarmLog).filter(AlarmLog.id == alarm_id).first()
    if not alarm:
        raise HTTPException(status_code=404, detail="Alarm not found")
    
    alarm.acknowledged = True
    db.commit()
    return {"status": "success", "message": f"Alarm {alarm_id} acknowledged"}

class CreateUserRequest(BaseModel):
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=8)

@app.post("/users/")
def create_user(request: CreateUserRequest, db: Session = Depends(get_db)):
    user = User(username=request.username, password_hash=hash_password(request.password))
    try:
        db.add(user)
        db.commit()
        db.refresh(user)
        return {"id": user.id, "username": user.username}
    except Exception:
        db.rollback()
        raise HTTPException(status_code=400, detail="User already exists")

class LoginRequest(BaseModel):
    username: str
    password: str

@app.post("/login")
def login(request: LoginRequest, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.username == request.username).first()

    if not user or not verify_password(request.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid credentials")

    if not is_password_hash(user.password_hash):
        user.password_hash = hash_password(request.password)
        db.commit()

    session_data = create_session(db, user)
    return {"username": user.username, "id": user.id, **session_data}

@app.post("/logout")
def logout(
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if credentials:
        session = (
            db.query(AuthSession)
            .filter(AuthSession.token_hash == hash_token(credentials.credentials))
            .first()
        )
        if session:
            db.delete(session)
            db.commit()
    return {"status": "success"}

@app.get("/system/status")
def get_system_status(current_user: User = Depends(get_current_user)):
    """
    Returns system health metrics, including consumer lag.
    """
    # The consumer group ID used in consumer.py is 'sensor_group'
    lag = get_consumer_lag('sensor_group')
    return {
        "status": "ok",
        "consumer_lag": lag,
        "timestamp": utcnow()
    }

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)
