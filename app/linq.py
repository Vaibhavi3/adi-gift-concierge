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
    """Accept a signature made with the env secret or with the secret Adi stored for its own subscription."""
    if secret is not None:
        return _verify_one(headers, body, secret)
    secrets_ = [s for s in (store.kv_get("linq_whsec"), config.LINQ_WEBHOOK_SECRET) if s]
    if not secrets_:
        return True  # local development only
    ok = any(_verify_one(headers, body, s) for s in secrets_)
    if not ok:
        names = sorted(k.lower() for k in headers if "webhook" in k.lower() or "signature" in k.lower())
        log.warning("webhook signature mismatch; signature headers present: %s", names)
    return ok


def _fresh(ts: str | None) -> bool:
    try:
        return abs(time.time() - int(ts)) <= REPLAY_WINDOW_S
    except (TypeError, ValueError):
        return False


def _verify_one(headers: dict, body: bytes, secret: str) -> bool:
    if not secret:
        return False
    h = {k.lower(): v for k, v in headers.items()}
    keys = []
    raw = secret[len("whsec_"):] if secret.startswith("whsec_") else secret
    try:
        keys.append(base64.b64decode(raw))
    except Exception:
        pass
    keys += [raw.encode(), secret.encode()]

    # Standard Webhooks: base64(HMAC(key, "{id}.{ts}.{body}")) in "v1,<sig>" entries
    msg_id, ts, sig_header = h.get("webhook-id"), h.get("webhook-timestamp"), h.get("webhook-signature")
    if msg_id and ts and sig_header and _fresh(ts):
        sigs = [p.partition(",")[2] for p in sig_header.split() if p.startswith("v1,")]
        for key in keys:
            expected = base64.b64encode(hmac.new(key, f"{msg_id}.{ts}.".encode() + body, hashlib.sha256).digest()).decode()
            if any(hmac.compare_digest(sg, expected) for sg in sigs):
                return True

    # Legacy Linq headers: hex(HMAC(secret, "{ts}.{body}")), optionally prefixed "sha256="
    lts, lsig = h.get("x-webhook-timestamp"), h.get("x-webhook-signature")
    if lts and lsig and _fresh(lts):
        lsig = lsig.split("=", 1)[1] if lsig.startswith("sha256=") else lsig
        for key in keys:
            for msg in (f"{lts}.".encode() + body, body):
                if hmac.compare_digest(lsig, hmac.new(key, msg, hashlib.sha256).hexdigest()):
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
    """POST /v3/chats/{id}/messages. Linq v3 wraps parts in a "message" object; fall back to top-level parts."""
    if not config.LINQ_API_KEY:
        log.info("[dry-run] to %s: %s", chat_id, text)
        return False
    parts = [{"type": "text", "value": text}]
    url = f"{config.LINQ_API_BASE}/chats/{chat_id}/messages"
    headers = {"Authorization": f"Bearer {config.LINQ_API_KEY}"}
    async with httpx.AsyncClient(timeout=8) as client:
        for body in ({"message": {"parts": parts}}, {"parts": parts}):
            r = await client.post(url, headers=headers, json=body)
            if r.status_code < 300:
                return True
            log.warning("linq send failed %s with %s: %s", r.status_code, list(body), r.text[:200])
            if r.status_code != 400:
                break
    return False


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
            if mine and store.kv_get("linq_whsec"):
                STATUS.update(state="ok (own subscription, secret held)", target=target, total=len(existing))
                return
            removed = 0
            for sub in mine:  # stale subscriptions to this same URL whose secret we don't hold
                if sub.get("id"):
                    d = await client.delete(f"{config.LINQ_API_BASE}/webhook-subscriptions/{sub['id']}", headers=headers)
                    removed += d.status_code < 300
            r = await client.post(f"{config.LINQ_API_BASE}/webhook-subscriptions", headers=headers,
                                  json={"target_url": target, "subscribed_events": ["message.received"]})
            if r.status_code >= 300:
                STATUS.update(state=f"create failed HTTP {r.status_code}", detail=r.text[:200])
                return
            body = r.json()
            secret = _find_secret(body)
            if secret:
                store.kv_set("linq_whsec", secret)
            sub_id = body.get("id") if isinstance(body, dict) else None
            STATUS.update(state="ok (created own subscription)", target=target, secret_stored=bool(secret),
                          subscription_id=sub_id, replaced=removed)
    except Exception as e:
        STATUS.update(state=f"error {type(e).__name__}")
