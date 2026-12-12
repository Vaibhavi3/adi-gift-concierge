"""Linq Partner API v3: verify Standard Webhooks signatures, parse inbound messages, send replies."""
import base64
import hashlib
import hmac
import logging
import time

import httpx

from . import config

log = logging.getLogger("linq")
REPLAY_WINDOW_S = 300


def verify(headers: dict, body: bytes, secret: str | None = None) -> bool:
    """Standard Webhooks: base64(HMAC-SHA256(key, f'{id}.{ts}.{body}')) vs 'v1,<sig>' entries."""
    secret = secret if secret is not None else config.LINQ_WEBHOOK_SECRET
    if not secret:
        return True  # local development only; set LINQ_WEBHOOK_SECRET in production
    h = {k.lower(): v for k, v in headers.items()}
    msg_id, ts, sig_header = h.get("webhook-id"), h.get("webhook-timestamp"), h.get("webhook-signature")
    if not (msg_id and ts and sig_header):
        return False
    try:
        if abs(time.time() - int(ts)) > REPLAY_WINDOW_S:
            return False
    except ValueError:
        return False
    key_b64 = secret[len("whsec_"):] if secret.startswith("whsec_") else secret
    try:
        key = base64.b64decode(key_b64)
    except Exception:
        key = secret.encode()
    expected = base64.b64encode(
        hmac.new(key, f"{msg_id}.{ts}.".encode() + body, hashlib.sha256).digest()
    ).decode()
    for part in sig_header.split():
        version, _, sig = part.partition(",")
        if version == "v1" and hmac.compare_digest(sig, expected):
            return True
    return False


def parse_inbound(event: dict) -> dict | None:
    """Returns {'chat_id','handle','text'} for an inbound text message, else None."""
    if event.get("event_type") != "message.received":
        return None
    d = event.get("data") or {}
    if d.get("direction") not in (None, "inbound") or d.get("is_from_me"):
        return None
    chat = d.get("chat") or {}
    chat_id = chat.get("id") or d.get("chat_id")
    sender = d.get("sender_handle") or {}
    handle = sender.get("handle") if isinstance(sender, dict) else sender
    texts = [p.get("value", "") for p in d.get("parts") or [] if p.get("type") == "text"]
    text = " ".join(t for t in texts if t).strip()
    if not chat_id:
        return None
    return {"chat_id": chat_id, "handle": handle or chat_id, "text": text}


async def send(chat_id: str, text: str) -> bool:
    if not config.LINQ_API_KEY:
        log.info("[dry-run] to %s: %s", chat_id, text)
        return False
    async with httpx.AsyncClient(timeout=8) as client:
        r = await client.post(
            f"{config.LINQ_API_BASE}/chats/{chat_id}/messages",
            headers={"Authorization": f"Bearer {config.LINQ_API_KEY}"},
            json={"parts": [{"type": "text", "value": text}]},
        )
    if r.status_code >= 300:
        log.warning("linq send failed %s: %s", r.status_code, r.text[:300])
        return False
    return True
