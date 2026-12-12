import asyncio
import json
import logging
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from . import brain, catalog, config, linq, llm, privacy, store

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("app")
STATIC = Path(__file__).resolve().parent.parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    store.db()
    task = asyncio.create_task(catalog.refresher_loop())
    asyncio.create_task(linq.ensure_webhook(config.PUBLIC_URL))
    yield
    task.cancel()


app = FastAPI(title="Adi – gift concierge for Mahabaleshwar Hills Hub", lifespan=lifespan)
# public read-only data + the web tester can be used from the Shelled-built dashboard
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["GET", "POST"], allow_headers=["Content-Type"])


@app.api_route("/", methods=["GET", "HEAD"], response_class=HTMLResponse)
async def home():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    number = config.LINQ_NUMBER
    ujs = f'<script src="{config.MS_UJS_URL}" defer></script>' if config.MS_UJS_URL else ""
    pretty = number
    if number.startswith("+1") and len(number) == 12:
        pretty = f"+1 ({number[2:5]}) {number[5:8]}-{number[8:]}"
    return (html.replace("{{LINQ_NUMBER}}", number).replace("{{LINQ_NUMBER_PRETTY}}", pretty)
                .replace("{{UJS}}", ujs).replace("{{STORE_WEB}}", config.STORE_WEB))


@app.api_route("/api/health", methods=["GET", "HEAD"])
async def health():
    return {"ok": True, "catalog_variants": len(catalog.products())}


@app.get("/api/stats")
async def stats():
    return {"nebius": llm.LAST_CALL, "median_reply_latency_ms": store.median_latency_ms(),
            "catalog_variants": len(catalog.products()), "linq_webhook": linq.STATUS}


@app.get("/api/turns")
async def turns():
    out = []
    for t in store.recent_turns(5):
        out.append({
            "user": privacy.hashed_person_id(t["session"])[:10],
            "channel": t["channel"],
            "in": privacy.redact(t["user_text"]),
            "out": privacy.redact(t["bot_text"]),
            "latency_ms": t["latency_ms"],
            "at": int(t["created"]),
        })
    return {"turns": out}


class BrainIn(BaseModel):
    text: str = Field(..., max_length=500)
    session: str | None = Field(None, max_length=64)


@app.post("/api/brain")
async def brain_endpoint(body: BrainIn):
    session = "web-" + (body.session or secrets.token_hex(6))
    reply, ms = await brain.handle(session, "web", body.text)
    return {"reply": reply, "latency_ms": ms, "session": session[4:]}


async def _process(inbound: dict):
    session = f"linq:{inbound['handle']}"
    try:
        reply, ms = await asyncio.wait_for(brain.handle(session, "linq", inbound["text"]), timeout=12)
    except asyncio.TimeoutError:
        reply, ms = "One sec — our shelves are slow right now. Text me again in a moment 🧦", 12000
    await linq.send(inbound["chat_id"], reply)
    await privacy.ping_user(inbound["handle"])
    log.info("replied in %sms", ms)


@app.post("/webhooks/linq")
async def linq_webhook(request: Request, background: BackgroundTasks):
    body = await request.body()
    if not linq.verify(dict(request.headers), body):
        return JSONResponse({"error": "bad signature"}, status_code=401)
    try:
        event = json.loads(body)
    except ValueError:
        return JSONResponse({"error": "bad json"}, status_code=400)
    event_id = event.get("event_id") or request.headers.get("webhook-id")
    if event_id and store.seen_event(event_id):
        return {"ok": True, "duplicate": True}
    inbound = linq.parse_inbound(event)
    if inbound:
        background.add_task(_process, inbound)  # ack within milliseconds, reply right after
    return {"ok": True}
