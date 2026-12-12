"""Phone numbers never leave this server: hash for telemetry, redact for the public mirror."""
import hashlib
import hmac
import logging
import re

import httpx

from . import config

log = logging.getLogger("privacy")

PHONE_RE = re.compile(r"\+?\d[\d\s().-]{7,}\d")
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


def hashed_person_id(raw_id: str) -> str:
    """Display hash for the public mirror (separate secret from telemetry)."""
    digest = hmac.new(config.HASH_SECRET.encode(), (raw_id or "").encode(), hashlib.sha256).hexdigest()
    return f"u_{digest[:24]}"


def shipmas_person_id(raw_id: str, key: str | None = None, project_id: str | None = None) -> str:
    """Exactly the official Merry Shipmas Linq snippet: HMAC-SHA256(MS_INGEST_KEY, f'{project}:linq:{sender}')."""
    key = (key if key is not None else config.MS_INGEST_KEY).strip()
    project_id = project_id or config.MS_PROJECT_ID
    msg = f"{project_id}:linq:{str(raw_id or '').strip()}"
    return "u_" + hmac.new(key.encode(), msg.encode(), hashlib.sha256).hexdigest()[:24]


def redact(text: str) -> str:
    text = EMAIL_RE.sub("[email]", text or "")
    return PHONE_RE.sub("[phone]", text)


async def ping_user(raw_id: str) -> None:
    """Count one real sender in the Merry Shipmas dashboard. Only the hash is sent."""
    key = config.MS_INGEST_KEY.strip()
    if not key or not str(raw_id or "").strip():
        return
    try:
        async with httpx.AsyncClient(timeout=3, follow_redirects=False) as client:
            await client.post(
                config.MS_USERS_ENDPOINT,
                headers={"Content-Type": "application/json", "X-MS-Ingest-Key": key},
                json={"project_id": config.MS_PROJECT_ID, "channel": "linq",
                      "hashed_person_id": shipmas_person_id(raw_id)},
            )
    except Exception as e:
        log.warning("telemetry ping failed: %s", e)
