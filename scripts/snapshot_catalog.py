"""Save the live catalog next to the code so a fresh deploy can answer before the store API wakes up.

    python scripts/snapshot_catalog.py
"""
import json
import os
from pathlib import Path

import httpx

API = os.environ.get("STORE_API", "https://mahabaleshwar-hills-hub-api.onrender.com/api")
out = Path(__file__).resolve().parent.parent / "catalog_snapshot.json"
r = httpx.get(f"{API}/products", params={"limit": 1000}, timeout=90)
r.raise_for_status()
items = r.json()
out.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
print(f"saved {len(items)} variants to {out}")
