"""Tiny SQLite layer: conversation state, turn log, webhook dedupe, catalog cache."""
import json
import sqlite3
import threading
import time

from . import config

_lock = threading.Lock()
_conn = None


def db() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        _conn = sqlite3.connect(config.DB_PATH, check_same_thread=False)
        _conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS state (session TEXT PRIMARY KEY, data TEXT, updated REAL);
            CREATE TABLE IF NOT EXISTS turns (
                id INTEGER PRIMARY KEY AUTOINCREMENT, session TEXT, channel TEXT,
                user_text TEXT, bot_text TEXT, latency_ms INTEGER, created REAL);
            CREATE TABLE IF NOT EXISTS events (event_id TEXT PRIMARY KEY, created REAL);
            CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
            """
        )
    return _conn


def get_state(session: str) -> dict:
    with _lock:
        row = db().execute("SELECT data, updated FROM state WHERE session=?", (session,)).fetchone()
    if not row:
        return {}
    # forget a conversation after 6 hours of silence
    if time.time() - row[1] > 6 * 3600:
        return {}
    return json.loads(row[0])


def set_state(session: str, data: dict) -> None:
    with _lock:
        db().execute(
            "INSERT INTO state VALUES (?,?,?) ON CONFLICT(session) DO UPDATE SET data=excluded.data, updated=excluded.updated",
            (session, json.dumps(data), time.time()),
        )
        db().commit()


def log_turn(session: str, channel: str, user_text: str, bot_text: str, latency_ms: int) -> None:
    with _lock:
        db().execute(
            "INSERT INTO turns (session, channel, user_text, bot_text, latency_ms, created) VALUES (?,?,?,?,?,?)",
            (session, channel, user_text, bot_text, latency_ms, time.time()),
        )
        db().commit()


def recent_turns(limit: int = 5) -> list[dict]:
    with _lock:
        rows = db().execute(
            "SELECT session, channel, user_text, bot_text, latency_ms, created FROM turns ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    keys = ["session", "channel", "user_text", "bot_text", "latency_ms", "created"]
    return [dict(zip(keys, r)) for r in rows]


def median_latency_ms() -> int | None:
    with _lock:
        rows = db().execute("SELECT latency_ms FROM turns ORDER BY id DESC LIMIT 200").fetchall()
    vals = sorted(r[0] for r in rows if r[0] is not None)
    return vals[len(vals) // 2] if vals else None


def seen_event(event_id: str) -> bool:
    """Returns True if already processed; otherwise records it."""
    with _lock:
        try:
            db().execute("INSERT INTO events VALUES (?,?)", (event_id, time.time()))
            db().commit()
            return False
        except sqlite3.IntegrityError:
            return True


def kv_get(k: str):
    with _lock:
        row = db().execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    return json.loads(row[0]) if row else None


def kv_set(k: str, v) -> None:
    with _lock:
        db().execute(
            "INSERT INTO kv VALUES (?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, json.dumps(v))
        )
        db().commit()
