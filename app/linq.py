"""Linq Partner API v3: verify Standard Webhooks signatures, parse inbound messages, send replies."""
import base64
import hashlib
import hmac
import logging
import time

import httpx

from . import config, store

log = logging.getLogger("linq")
REPLAY_WINDOW_S = 300


def verify(headers: dict, body: bytes, secret: str | None = None) -> bool:
    """Accept a signature from the env secret or the one Adi stored when it created its own subscription."""
    if secret is not None:
        return _verify_one(headers, body, secret)
    secrets_ = [s for s in (config.LINQ_WEBHOOK_SECRET, store.kv_get("linq_whsec")) if s]
    if not secrets_:
        return True  # local development only
    return any(_verify_one(headers, body, s) for s in secrets_)


def _verify_one(headers: dict, body: bytes, secret: str) -> bool:
    """Standard Webhooks: base64(HMAC-SHA256(key, f'{id}.{ts}.{body}')) vs 'v1,<sig>' entries."""
    if not secret:
        return False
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


STATUS = {"state": "not checked"}


def _find_secret(obj):
    if isinstance(obj, str):
        return obj if obj.startswith("whsec_") else None
    if isinstance(obj, dict):
        obj = list(obj.values())
    if isinstance(obj, list):
        for v in obj:
            hit = _find_secret(v)
            if hit:
                return hit
    return None


def _subs(data) -> list:
    if isinstance(data, list):
        return data
    for k in ("webhook_subscriptions", "subscriptions", "data", "items"):
        if isinstance(data.get(k), list):
            return data[k]
    return []


async def ensure_webhook(public_url: str) -> None:
    """Make sure Linq sends message.received to this server; create the subscription if missing."""
    if not (config.LINQ_API_KEY and public_url):
        STATUS["state"] = "skipped (no LINQ_API_KEY or public URL)"
        return
    target = f"{public_url.rstrip('/')}/webhooks/linq?version=2026-02-03"
    headers = {"Authorization": f"Bearer {config.LINQ_API_KEY}"}
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.get(f"{config.LINQ_API_BASE}/webhook-subscriptions", headers=headers)
            existing = _subs(r.json()) if r.status_code < 300 else []
            mine = [s for s in existing if str(s.get("target_url", "")).startswith(target.split("?")[0])]
            if mine:
                STATUS.update(state="ok (already subscribed)", target=target, total=len(existing))
                return
            r = await client.post(f"{config.LINQ_API_BASE}/webhook-subscriptions", headers=headers,
                                  json={"target_url": target, "subscribed_events": ["message.received"]})
            if r.status_code >= 300:
                STATUS.update(state=f"create failed HTTP {r.status_code}", detail=r.text[:200])
                return
            secret = _find_secret(r.json())
            if secret:
                store.kv_set("linq_whsec", secret)
            STATUS.update(state="ok (created)", target=target, secret_stored=bool(secret))
    except Exception as e:
        STATUS.update(state=f"error {type(e).__name__}")
