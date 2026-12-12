# Adi: text a gift concierge (Merry Shipmas 2026 · Linq + Shelled + Nebius)

Text **START** in iMessage. Say who the gift is for ("Christmas gift for my 4 year old niece under ₹800").
Adi searches the live **Mahabaleshwar Hills Hub** catalogue (47 handmade designs, 268 size/colour variants)
and texts back 3 picks that fit the age, budget and vibe. Reply **1/2/3** to get the exact size and colour plus a link
to pay by UPI or card. The whole purchase takes **2–4 messages**, no app and no login.

## Endpoints (what judges check)
| Route | Purpose |
|---|---|
| `GET /` | Companion page with a one-tap `sms:` START button above the fold, a QR code for desktop, a web tester and the live mirror |
| `GET /api/health` | HTTP 200 health check |
| `GET /api/turns` | Last 5 turns; phone numbers hashed, personal details removed |
| `POST /api/brain` | `{"text": "...", "session": "optional"}` → the same reply the iMessage line gives |
| `GET /api/stats` | Nebius badge data (model, latency ms, tok/s) and median reply latency |
| `POST /webhooks/linq` | Linq `message.received` handler: Standard Webhooks signature check, 5-min replay guard, `event_id` dedupe, ack in ms, reply sent in the background |

## How it stays fast and reliable
- **Catalogue cache:** the store API on Render's free plan can take ~50 s to wake up, so the catalogue is cached in SQLite and refreshed every 10 min. The refresh also keeps the store API awake. `catalog_snapshot.json`, if present, covers a brand-new deploy.
- **Nebius open model** (`NEBIUS_MODEL`) parses the request with a 6 s timeout. A rule-based parser always runs too, so a slow model never blocks a reply.
- Phone numbers never leave the server: telemetry sends `u_<24 hex>` (HMAC-SHA256), and the mirror redacts phones and emails.

## Run locally
```bash
pip install -r requirements.txt
cp .env.example .env   # fill in the keys you have; it runs in dry-run mode without Linq keys
python scripts/snapshot_catalog.py          # optional: save the live catalogue
uvicorn app.main:app --reload --port 8000   # open http://localhost:8000
pytest -q
```

## Deploy (Render, always-on)
1. Push this folder to a **public** GitHub repo (Nebius requires a public repo URL).
2. Render → New → Blueprint → pick the repo (uses `render.yaml`, Starter plan, about $7/mo).
   Free alternative: the free plan plus an UptimeRobot ping to `/api/health` every 5 min.
3. Set the env vars from `.env.example`.
4. Create the Linq webhook subscription:
```bash
curl -X POST https://api.linqapp.com/api/partner/v3/webhook-subscriptions \
  -H "Authorization: Bearer $LINQ_API_KEY" -H "Content-Type: application/json" \
  -d '{"target_url":"https://YOUR-APP.onrender.com/webhooks/linq?version=2026-02-03",
       "subscribed_events":["message.received"]}'
```
   Put the returned `whsec_...` secret into `LINQ_WEBHOOK_SECRET`.
