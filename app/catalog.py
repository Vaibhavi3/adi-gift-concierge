"""Live catalog from the Mahabaleshwar Hills Hub API, cached so replies never wait on Render."""
import asyncio
import json
import logging
import re
import time
from pathlib import Path

import httpx

from . import config, store

log = logging.getLogger("catalog")

_products: list[dict] = []
_loaded_at = 0.0

THEME_SYNONYMS = {
    "christmas": ["reindeer", "gift", "star", "knot"],
    "xmas": ["reindeer", "gift", "star", "knot"],
    "santa": ["reindeer", "gift"],
    "winter": ["reindeer", "star", "booties"],
    "cat": ["kitty", "cat"],
    "kitten": ["kitty"],
    "rabbit": ["rabbit", "bunny", "bunnies"],
    "bunny": ["bunny", "bunnies", "rabbit"],
    "dog": ["paw", "puppy"],
    "animal": ["animal", "koala", "panda", "kitty", "bunny", "fishy", "crocodile", "reindeer", "rabbit"],
    "cute": ["kitty", "bunny", "panda", "koala", "unicorn", "heart"],
    "love": ["heart"],
    "valentine": ["heart"],
    "girl": ["unicorn", "heart", "kitty", "bunny"],
    "boy": ["crocodile", "fishy", "panda", "star", "paw"],
    "fun": ["fruity", "eyed", "crocodile", "fishy", "balls"],
    "classic": ["checkered", "patterned", "polka"],
}
KNOWN_THEMES = [
    "reindeer", "gift", "knot", "star", "kitty", "bunny", "bunnies", "rabbit", "panda", "koala", "unicorn",
    "heart", "paw", "fruity", "fishy", "crocodile", "eyed", "balls", "checkered", "polka", "patterned",
    "curly", "diamond", "animal", "booties", "lace",
]


COLOR_FAMILIES = {
    "red": ["red", "maroon", "wine", "cherry", "crimson", "ruby", "scarlet", "burgundy", "rust", "brick"],
    "pink": ["pink", "rose", "blush", "flamingo", "peach", "coral", "salmon", "magenta", "fuchsia"],
    "blue": ["blue", "navy", "sky", "teal", "aqua", "turquoise", "denim", "indigo", "cobalt", "ice"],
    "green": ["green", "olive", "mint", "sage", "emerald", "lime", "forest", "bottle"],
    "yellow": ["yellow", "mustard", "lemon", "gold", "golden", "honey"],
    "orange": ["orange", "tangerine", "amber", "rust"],
    "purple": ["purple", "lavender", "violet", "lilac", "plum", "mauve"],
    "brown": ["brown", "bear", "coffee", "chocolate", "chestnut", "tan", "camel", "caramel", "mocha", "khaki"],
    "beige": ["beige", "cream", "ivory", "champagne", "nude", "sand", "oat"],
    "white": ["white", "ivory", "snow", "pearl", "milk"],
    "black": ["black", "ebony", "jet", "charcoal", "onyx"],
    "grey": ["grey", "gray", "cloud", "ash", "silver", "slate", "smoke"],
}
COLOR_FAMILIES["gray"] = COLOR_FAMILIES["grey"]
COLOR_FAMILIES["maroon"] = COLOR_FAMILIES["red"]


def color_matches(variant_color: str, wanted: list[str]) -> bool:
    """'Cherry Maroon' matches 'red'; 'Bear Brown' matches 'brown'; exact names still match."""
    c = (variant_color or "").lower()
    words = re.findall(r"[a-z]+", c)
    for w in wanted:
        w = w.lower().strip()
        if not w:
            continue
        if w == c or w in words:
            return True
        if any(shade in words for shade in COLOR_FAMILIES.get(w, [])):
            return True
    return False


def products() -> list[dict]:
    return _products


def product_url(p: dict) -> str:
    return f"{config.STORE_WEB}/products/{p['id']}"


def set_products(items: list[dict]) -> None:
    """Used by refresh() and by tests."""
    global _products, _loaded_at
    _products = [p for p in items if p.get("id") is not None and p.get("name")]
    _loaded_at = time.time()


async def refresh(timeout: float = 60.0) -> int:
    """Fetch the whole catalog; Render's free tier can take ~50s to wake, so this runs in the background."""
    async with httpx.AsyncClient(timeout=timeout) as client:
        r = await client.get(f"{config.STORE_API}/products", params={"limit": 500})
        r.raise_for_status()
        data = r.json()
    items = data if isinstance(data, list) else data.get("products") or data.get("items") or []
    if items:
        set_products(items)
        store.kv_set("catalog", items)
        log.info("catalog refreshed: %d variants", len(items))
    return len(items)


SNAPSHOT = Path(__file__).resolve().parent.parent / "catalog_snapshot.json"


def load_cached() -> None:
    """Database copy first, then the snapshot file shipped with the code (scripts/snapshot_catalog.py)."""
    cached = store.kv_get("catalog")
    if not cached and SNAPSHOT.exists():
        try:
            cached = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
        except ValueError:
            cached = None
    if cached and not _products:
        set_products(cached)
        log.info("catalog loaded from cache: %d variants", len(_products))


async def refresher_loop() -> None:
    load_cached()
    while True:
        try:
            await refresh()
        except Exception as e:  # keep serving the cached copy
            log.warning("catalog refresh failed: %s", e)
        await asyncio.sleep(config.CATALOG_REFRESH_S if _products else 30)


# ---------- searching ----------

def _age_range(size: str):
    """'0-1 Years' -> (0, 1); '3-5 Years' -> (3, 5); anything else -> None."""
    m = re.search(r"(\d+)\s*-\s*(\d+)\s*(year|yr|y)", (size or "").lower())
    if m:
        return int(m.group(1)), int(m.group(2))
    m = re.search(r"(\d+)\s*-\s*(\d+)\s*(month|mo|m)\b", (size or "").lower())
    if m:
        return int(m.group(1)) / 12, int(m.group(2)) / 12
    return None


def _is_kids(p: dict) -> bool:
    return (p.get("subcategory") or "").lower() in ("kids", "kid", "baby") or _age_range(p.get("size", "")) is not None


def expand_themes(words: list[str]) -> list[str]:
    out = []
    for w in words:
        w = w.lower().strip()
        if not w:
            continue
        out.extend(THEME_SYNONYMS.get(w, [w.rstrip("s")]))
    return list(dict.fromkeys(out))


def _variant_fits(p: dict, prefs: dict) -> bool:
    if (p.get("stock") or 0) <= 0:
        return False
    budget = prefs.get("budget_max")
    if budget and p.get("price", 0) > budget:
        return False
    who = prefs.get("recipient")  # baby | kid | adult | None
    age = prefs.get("age_years")
    if who in ("baby", "kid") or (age is not None and age < 13):
        if not _is_kids(p):
            return False
        rng = _age_range(p.get("size", ""))
        if age is not None and rng and not (rng[0] <= age <= rng[1] + 0.5):
            return False
    elif who == "adult" and _is_kids(p):
        return False
    return True


def search(prefs: dict, exclude_parents: list[str] | None = None, k: int = 3) -> list[dict]:
    """Returns up to k designs: {'parent', 'name', 'price', 'mrp', 'variants': [...], 'score'}."""
    themes = expand_themes(prefs.get("themes") or [])
    colors = [c.lower() for c in prefs.get("colors") or []]
    exclude = set(exclude_parents or [])
    groups: dict[str, list[dict]] = {}
    color_filter = bool(colors) and any(
        color_matches(p.get("color"), colors) and _variant_fits(p, prefs) for p in _products)
    for p in _products:
        if not _variant_fits(p, prefs):
            continue
        if color_filter and not color_matches(p.get("color"), colors):
            continue
        key = str(p.get("parent_sku") or p["id"])
        if key in exclude:
            continue
        groups.setdefault(key, []).append(p)

    ranked = []
    for key, vs in groups.items():
        head = vs[0]
        text = f"{head.get('name','')} {head.get('description','')}".lower()
        name = head.get("name", "").lower()
        score = 0.0
        for t in themes:
            if t in name:
                score += 4
            elif t in text:
                score += 1
        if colors and any(color_matches(v.get("color"), colors) for v in vs):
            score += 2
        mrp, price = head.get("mrp") or 0, head.get("price") or 0
        if mrp > price:
            score += min(1.0, (mrp - price) / mrp * 2)
        if head.get("is_featured"):
            score += 0.5
        score += min(len(vs), 8) * 0.05  # more choice of size/colour
        ranked.append({"parent": key, "name": _clean_name(head.get("name", "")), "price": price,
                       "mrp": mrp, "variants": vs, "score": score})

    # if themes were asked for but nothing matches them, still return good picks
    ranked.sort(key=lambda d: (-d["score"], d["price"]))
    seen_names, out = set(), []
    for d in ranked:
        if d["name"] in seen_names:
            continue
        seen_names.add(d["name"])
        out.append(d)
        if len(out) == k:
            break
    return out


def _clean_name(name: str) -> str:
    return re.sub(r"\s+[-–|]\s+.*$|\s*\(.*$", "", name).strip() or name


def best_variant(design: dict, prefs: dict, color: str | None = None) -> dict:
    vs = design["variants"]
    if color:
        match = [v for v in vs if (v.get("color") or "").lower() == color.lower()]
        if match:
            vs = match
    wanted = [c.lower() for c in prefs.get("colors") or []]
    pref = [v for v in vs if color_matches(v.get("color"), wanted)] if wanted else []
    return (pref or vs)[0]


def colors_of(design: dict) -> list[str]:
    return list(dict.fromkeys(v.get("color") for v in design["variants"] if v.get("color")))
