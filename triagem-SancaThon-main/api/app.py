"""Triagem API: ingest machine reports into SQLite, serve queries + live SSE.

Run from the repo root with .venv active:
  uvicorn api.app:app --port 8000                 # localhost only
  uvicorn api.app:app --host 0.0.0.0 --port 8000  # LAN (live-USB agents POST here)

MVP notes: no auth (trusted-LAN demo), SQLite with WAL, CORS open.
"""

import asyncio
import json
import os
import sqlite3
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse

from engine.verdict import judge

SCHEMA_VERSION = 1
SSE_HEARTBEAT_S = 15

# (event loop, queue) per SSE subscriber. Ingest endpoints are sync (they run
# in a worker thread), so broadcast() uses call_soon_threadsafe.
subscribers = set()


def now_iso():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def db_path():
    url = os.environ.get("DATABASE_URL", "sqlite:///data/triagem.db")
    if url.startswith("sqlite:///"):
        return url[len("sqlite:///"):]
    if "://" in url:
        raise RuntimeError("only sqlite:/// DATABASE_URL supported in MVP")
    return url


def connect():
    path = db_path()
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


SCHEMA = """
CREATE TABLE IF NOT EXISTS machines (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  hostname TEXT,
  source TEXT NOT NULL,
  anonymized INTEGER NOT NULL DEFAULT 0,
  collected_at TEXT,
  captured_at TEXT,
  received_at TEXT NOT NULL,
  collection_duration_ms INTEGER,
  boot_media_detection TEXT,
  disk_count INTEGER NOT NULL DEFAULT 0,
  ram_modules INTEGER NOT NULL DEFAULT 0,
  total_ram_mb INTEGER,
  manual_time_s INTEGER,
  raw_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS components (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  machine_id INTEGER NOT NULL REFERENCES machines(id) ON DELETE CASCADE,
  kind TEXT NOT NULL,
  name TEXT,
  details_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_components_machine ON components(machine_id);
CREATE TABLE IF NOT EXISTS passports (
  machine_id INTEGER PRIMARY KEY REFERENCES machines(id) ON DELETE CASCADE,
  passport_json TEXT NOT NULL,
  judged_at TEXT NOT NULL
);
"""


def init_db():
    conn = connect()
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


def validate_report(data):
    if not isinstance(data, dict):
        return "body must be a JSON object"
    if data.get("schema_version") != SCHEMA_VERSION:
        return "unsupported schema_version %r (want %d)" % (
            data.get("schema_version"), SCHEMA_VERSION)
    if data.get("source") not in ("real", "simulated"):
        return "source must be 'real' or 'simulated'"
    return None


def as_dict(value):
    return value if isinstance(value, dict) else {}


def insert_machine(conn, data, received_at):
    disks = data.get("disks")
    disks = disks if isinstance(disks, list) else []
    memory = as_dict(data.get("memory"))
    modules = memory.get("modules")
    modules = modules if isinstance(modules, list) else []
    cur = conn.execute(
        """INSERT INTO machines (hostname, source, anonymized, collected_at,
           captured_at, received_at, collection_duration_ms,
           boot_media_detection, disk_count, ram_modules, total_ram_mb,
           raw_json)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (data.get("hostname"), data["source"],
         1 if data.get("anonymized") else 0, data.get("collected_at"),
         data.get("captured_at"), received_at,
         data.get("collection_duration_ms"), data.get("boot_media_detection"),
         len(disks), len(modules), memory.get("total_mb"),
         json.dumps(data)))
    machine_id = cur.lastrowid
    rows = []
    cpu = as_dict(data.get("cpu"))
    rows.append(("cpu", cpu.get("model") or "cpu", cpu))
    board = as_dict(data.get("motherboard"))
    rows.append(("motherboard", board.get("product") or "motherboard", board))
    for i, mod in enumerate(modules):
        mod = as_dict(mod)
        rows.append(("ram", mod.get("slot") or "module-%d" % i, mod))
    for disk in disks:
        disk = as_dict(disk)
        rows.append(("disk", disk.get("name") or "disk", disk))
    conn.executemany(
        "INSERT INTO components (machine_id, kind, name, details_json)"
        " VALUES (?, ?, ?, ?)",
        [(machine_id, kind, name, json.dumps(details))
         for kind, name, details in rows])
    conn.commit()
    return machine_id


def broadcast(payload):
    for loop, queue in list(subscribers):
        try:
            loop.call_soon_threadsafe(queue.put_nowait, payload)
        except RuntimeError:
            pass  # loop closed; the subscriber generator drops it


@asynccontextmanager
async def lifespan(app):
    init_db()
    yield


app = FastAPI(title="Triagem API", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # MVP: trusted-LAN demo; tighten before any exposure
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/")
def root():
    return {"service": "triagem-api", "schema_version": SCHEMA_VERSION,
            "docs": "/docs"}


@app.post("/api/v1/machines", status_code=201)
def ingest_machine(payload: dict):
    error = validate_report(payload)
    if error:
        raise HTTPException(status_code=422, detail=error)
    received_at = now_iso()
    try:
        passport = judge(payload)
    except Exception as exc:  # engine must never break ingest
        passport = {"status": "error",
                    "detail": "%s: %s" % (type(exc).__name__, exc)}
    fate = (passport.get("machine") or {}).get("fate")
    conn = connect()
    try:
        machine_id = insert_machine(conn, payload, received_at)
        conn.execute(
            "INSERT INTO passports (machine_id, passport_json, judged_at)"
            " VALUES (?, ?, ?)",
            (machine_id, json.dumps(passport), now_iso()))
        conn.commit()
    finally:
        conn.close()
    broadcast({"event": "machine.ingested", "id": machine_id,
               "hostname": payload.get("hostname"),
               "source": payload.get("source"), "received_at": received_at,
               "fate": fate})
    return {"id": machine_id, "source": payload.get("source"),
            "received_at": received_at, "fate": fate}


@app.get("/api/v1/machines")
def list_machines(limit: int = 50):
    limit = max(1, min(limit, 500))
    conn = connect()
    try:
        rows = conn.execute(
            """SELECT id, hostname, source, anonymized, collected_at,
                      received_at, collection_duration_ms, disk_count,
                      ram_modules, total_ram_mb
               FROM machines ORDER BY id DESC LIMIT ?""", (limit,)).fetchall()
    finally:
        conn.close()
    machines = [dict(row) for row in rows]
    return {"machines": machines, "count": len(machines)}


@app.get("/api/v1/machines/{machine_id}")
def get_machine(machine_id: int):
    conn = connect()
    try:
        row = conn.execute("SELECT * FROM machines WHERE id = ?",
                           (machine_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="machine not found")
        comps = conn.execute(
            "SELECT kind, name, details_json FROM components"
            " WHERE machine_id = ? ORDER BY id", (machine_id,)).fetchall()
        prow = conn.execute(
            "SELECT passport_json FROM passports WHERE machine_id = ?",
            (machine_id,)).fetchone()
    finally:
        conn.close()
    machine = dict(row)
    machine["passport"] = json.loads(prow["passport_json"]) if prow else None
    machine["anonymized"] = bool(machine["anonymized"])
    machine["components"] = [
        {"kind": comp["kind"], "name": comp["name"],
         "details": json.loads(comp["details_json"])} for comp in comps]
    machine["report"] = json.loads(machine.pop("raw_json"))
    return machine


@app.get("/api/v1/events")
async def events():
    loop = asyncio.get_running_loop()
    queue = asyncio.Queue()
    subscribers.add((loop, queue))

    async def gen():
        yield ": connected\n\n"
        try:
            while True:
                try:
                    msg = await asyncio.wait_for(queue.get(), SSE_HEARTBEAT_S)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    continue
                yield "data: %s\n\n" % json.dumps(msg)
        finally:
            subscribers.discard((loop, queue))

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "Connection": "keep-alive",
                                      "X-Accel-Buffering": "no"})
