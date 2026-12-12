"""Intent parsing: a fast open model on Nebius Token Factory, with a rule-based parser as backup.

The rules always run (instant). The model, when configured, fills gaps the rules can't
(e.g. "something for my mom who's always cold"). If the model is slow or down we still reply.
"""
import json
import re
import time

import httpx

from . import config
from .catalog import KNOWN_THEMES, THEME_SYNONYMS

LAST_CALL = {"model": config.NEBIUS_MODEL, "latency_ms": None, "tok_s": None, "ok": None, "at": None}

COLORS = ["red", "blue", "pink", "white", "black", "grey", "gray", "green", "yellow", "purple",
          "brown", "beige", "cream", "orange", "maroon", "navy", "peach", "gold", "golden", "wine",
          "lavender", "violet", "mint", "teal", "multicolor", "multi"]
ADULT_WORDS = ["mom", "mum", "mother", "dad", "father", "wife", "husband", "friend", "sister", "brother",
               "grandma", "grandmother", "grandpa", "nani", "dadi", "aunt", "uncle", "boss", "colleague",
               "girlfriend", "boyfriend", "myself", "me", "partner", "teacher", "her", "him", "adult", "women", "men"]
KID_WORDS = ["niece", "nephew", "son", "daughter", "kid", "kids", "child", "children", "boy", "girl",
             "grandson", "granddaughter", "toddler"]
BABY_WORDS = ["baby", "newborn", "infant", "babies"]

NUM_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
             "nine": 9, "ten": 10, "eleven": 11, "twelve": 12}


def rule_parse(text: str) -> dict:
    t = " " + text.lower().replace("₹", " rs ") + " "
    words = re.findall(r"[a-z]+", t)
    prefs: dict = {"themes": [], "colors": []}

    m = re.search(r"(under|below|less than|max|upto|up to|within|budget)\s*(rs\.?|inr)?\s*(\d{3,5})", t) \
        or re.search(r"(rs\.?|inr)\s*(\d{3,5})", t)
    if m:
        prefs["budget_max"] = int(m.groups()[-1])

    m = re.search(r"(\d{1,2}|" + "|".join(NUM_WORDS) + r")\s*(-|\s)?\s*(yo|y/o|yr|yrs|year|years)\b", t)
    if m:
        n = m.group(1)
        prefs["age_years"] = NUM_WORDS.get(n, None) or int(n)
    m = re.search(r"(\d{1,2})\s*(month|months|mo)\b", t)
    if m:
        prefs["age_years"] = round(int(m.group(1)) / 12, 2)

    if any(w in words for w in BABY_WORDS):
        prefs["recipient"] = "baby"
        prefs.setdefault("age_years", 0.5)
    elif "toddler" in words:
        prefs["recipient"] = "kid"
        prefs.setdefault("age_years", 2)
    elif any(w in words for w in KID_WORDS):
        prefs["recipient"] = "kid"
    elif any(w in words for w in ADULT_WORDS):
        prefs["recipient"] = "adult"
    if prefs.get("age_years") is not None and "recipient" not in prefs:
        prefs["recipient"] = "baby" if prefs["age_years"] < 1.5 else ("kid" if prefs["age_years"] < 13 else "adult")
    if prefs.get("age_years") is not None and prefs["age_years"] >= 13:
        prefs["recipient"] = "adult"

    for w in words:
        if w in COLORS:
            prefs["colors"].append("grey" if w == "gray" else w)
        stem = w.rstrip("s")
        if w in THEME_SYNONYMS or w in KNOWN_THEMES or stem in KNOWN_THEMES:
            prefs["themes"].append(w)
    return prefs


SYSTEM = (
    "You extract gift-shopping preferences for a handmade socks store. Reply with ONLY compact JSON: "
    '{"recipient":"baby|kid|adult|null","age_years":number|null,"budget_max":number|null,'
    '"themes":[short keywords like reindeer,bunny,kitty,panda,unicorn,heart,star,christmas,cute,fun,classic],'
    '"colors":[colors]}. Budget is in Indian rupees. Use null when unknown. No prose.'
)


_model = {"id": config.NEBIUS_MODEL, "checked": False}
# fast, small instruct models first; the first one your account lists wins
PREFERRED = ["Llama-3.1-8B-Instruct-fast", "Llama-3.1-8B-Instruct", "Llama-3.2-3B-Instruct", "Qwen3-4B",
             "Qwen2.5-7B-Instruct", "gemma-2-9b-it", "Mistral-Nemo-Instruct", "Llama-3.3-70B-Instruct"]


async def _pick_model(client: httpx.AsyncClient) -> None:
    """If the configured model isn't on this account, switch to the best one it does list."""
    _model["checked"] = True
    try:
        r = await client.get(f"{config.NEBIUS_BASE_URL.rstrip('/')}/models",
                             headers={"Authorization": f"Bearer {config.NEBIUS_API_KEY}"})
        ids = [m.get("id", "") for m in r.json().get("data", [])]
    except Exception:
        return
    if _model["id"] in ids or not ids:
        return
    for want in PREFERRED:
        hit = next((i for i in ids if want.lower() in i.lower()), None)
        if hit:
            _model["id"] = hit
            return
    instruct = [i for i in ids if "instruct" in i.lower()]
    _model["id"] = (instruct or ids)[0]


async def llm_parse(text: str) -> dict | None:
    if not config.NEBIUS_API_KEY:
        return None
    t0 = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=config.LLM_TIMEOUT_S) as client:
            if not _model["checked"]:
                await _pick_model(client)
            r = await client.post(
                f"{config.NEBIUS_BASE_URL.rstrip('/')}/chat/completions",
                headers={"Authorization": f"Bearer {config.NEBIUS_API_KEY}"},
                json={
                    "model": _model["id"],
                    "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": text[:500]}],
                    "temperature": 0,
                    "max_tokens": 120,
                },
            )
            if r.status_code >= 400:
                LAST_CALL.update(model=_model["id"], ok=False, at=time.time(),
                                 latency_ms=int((time.perf_counter() - t0) * 1000),
                                 error=f"HTTP {r.status_code}: {r.text[:160]}")
                return None
            data = r.json()
        dt = time.perf_counter() - t0
        content = data["choices"][0]["message"]["content"]
        out_tokens = (data.get("usage") or {}).get("completion_tokens") or 0
        LAST_CALL.update(model=data.get("model", _model["id"]), latency_ms=int(dt * 1000),
                         tok_s=round(out_tokens / dt, 1) if dt > 0 else None, ok=True, at=time.time(), error=None)
        m = re.search(r"\{.*\}", content, re.S)
        return json.loads(m.group(0)) if m else None
    except Exception as e:
        LAST_CALL.update(model=_model["id"], latency_ms=int((time.perf_counter() - t0) * 1000), ok=False,
                         at=time.time(), error=type(e).__name__)
        return None


def merge(rules: dict, model: dict | None, text: str = "") -> dict:
    """Rules win on numbers they found explicitly; the model fills gaps, but never invents numbers."""
    out = dict(rules)
    if not model:
        return out
    t = text.lower()
    has_money = bool(re.search(r"\d{3,}|₹|\brs\b|rupee|budget|under|below|cheap|less than|max", t))
    has_age = bool(re.search(r"\d|year|yr|month|baby|newborn|infant|toddler|teen", t))
    for key in ("recipient", "age_years", "budget_max"):
        v = model.get(key)
        if key == "budget_max" and not has_money:
            continue
        if key == "age_years" and not has_age:
            continue
        if out.get(key) is None and v not in (None, "null", ""):
            out[key] = v
    if out.get("recipient") not in ("baby", "kid", "adult"):
        out.pop("recipient", None)
    for key in ("themes", "colors"):
        vals = [str(x).lower() for x in (model.get(key) or []) if x]
        out[key] = list(dict.fromkeys((out.get(key) or []) + vals))
    try:
        if out.get("budget_max") is not None:
            out["budget_max"] = float(out["budget_max"])
        if out.get("age_years") is not None:
            out["age_years"] = float(out["age_years"])
    except (TypeError, ValueError):
        out.pop("budget_max", None)
        out.pop("age_years", None)
    return out


async def parse(text: str) -> dict:
    return merge(rule_parse(text), await llm_parse(text), text)
