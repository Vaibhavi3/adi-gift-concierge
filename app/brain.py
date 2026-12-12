"""The concierge: turns one inbound text into one reply, finishing a purchase in 2-4 messages.

  you:  START                         -> greeting + one example
  you:  xmas gift for my 4yo niece    -> 3 picks that fit age, budget, theme
  you:  2                             -> the exact variant + buy link
  you:  pink                          -> same design in pink (optional)
"""
import re
import time

from . import catalog, llm, store

BRAND = "Mahabaleshwar Hills Hub"
PERKS = "Free pan-India shipping · 7-day returns · UPI/cards"

GREETING = (
    f"Hi! I'm Adi, the gift concierge at {BRAND} 🧦 Handmade cosy socks from Mahabaleshwar artisans.\n\n"
    "Tell me who it's for and I'll find it in seconds, e.g.\n"
    "“Christmas gift for my 4 year old niece under ₹800”"
)
HELP = ("Tell me who the gift is for (age helps), a budget and any vibe — reindeer, bunny, unicorn, cute, classic.\n"
        "Reply MORE for other designs, START to begin again.")


def _rs(n) -> str:
    n = int(round(float(n or 0)))
    s = str(n)
    if len(s) > 3:  # Indian grouping: 1,299 / 12,499
        head, tail = s[:-3], s[-3:]
        head = re.sub(r"(\d)(?=(\d\d)+$)", r"\1,", head)
        s = f"{head},{tail}"
    return f"₹{s}"


def _price_line(d: dict) -> str:
    line = _rs(d["price"])
    if d.get("mrp") and d["mrp"] > d["price"]:
        line += f" (MRP {_rs(d['mrp'])})"
    return line


def _who(prefs: dict) -> str:
    age = prefs.get("age_years")
    if prefs.get("recipient") == "baby" or (age is not None and age < 1.5):
        return "little one"
    if age is not None and age < 13:
        return f"{int(age)}-year-old"
    if prefs.get("recipient") == "kid":
        return "kid"
    return ""


def _search_with_fallback(prefs: dict, exclude: list[str]) -> tuple[list[dict], str]:
    picks = catalog.search(prefs, exclude)
    if picks:
        return picks, ""
    if prefs.get("budget_max"):
        relaxed = {**prefs, "budget_max": None}
        picks = catalog.search(relaxed, exclude)
        if picks:
            return picks, f"Nothing under {_rs(prefs['budget_max'])} for that, so here are the closest:\n"
    relaxed = {k: v for k, v in prefs.items() if k not in ("age_years", "budget_max")}
    picks = catalog.search(relaxed, exclude)
    return picks, ("Closest matches I have:\n" if picks else "")


def _options_message(picks: list[dict], prefs: dict, note: str) -> str:
    who = _who(prefs)
    lines = [note + (f"Top picks for your {who}:" if who else "Top picks for you:")]
    wanted = prefs.get("colors") or []
    for i, d in enumerate(picks, 1):
        colors = catalog.colors_of(d)
        if wanted:
            colors = [c for c in colors if catalog.color_matches(c, wanted)] or colors
        col = f" · {', '.join(colors[:3])}" if colors else ""
        lines.append(f"{i}) {d['name']} – {_price_line(d)}{col}")
    nums = ", ".join(str(i) for i in range(1, len(picks) + 1))
    lines.append(f"\nReply {nums} to get it — or MORE for other designs.")
    return "\n".join(lines)


def _chosen_message(d: dict, v: dict) -> str:
    bits = [b for b in (v.get("color"), v.get("size")) if b]
    detail = f" ({', '.join(bits)})" if bits else ""
    others = [c for c in catalog.colors_of(d) if c != v.get("color")]
    msg = (f"Lovely choice! {d['name']}{detail} – {_price_line(d)}\n"
           f"Tap to order: {catalog.product_url(v)}\n{PERKS}")
    if others:
        msg += f"\n\nWant another colour? Reply {' / '.join(o.upper() for o in others[:3])}"
    return msg


def _match_color(text: str, d: dict) -> str | None:
    t = text.strip().lower()
    cols = catalog.colors_of(d)
    for c in cols:
        if c.lower() == t:
            return c
    for c in cols:
        if catalog.color_matches(c, [t]):
            return c
    return None


async def reply(session: str, text: str) -> str:
    text = (text or "").strip()
    low = text.lower().strip(" .!?")
    st = store.get_state(session)

    if not catalog.products():
        return ("Our shelves are loading — give me 20 seconds and text me again 🧦 "
                f"(Or browse now: {catalog.config.STORE_WEB})")

    if low in ("", "start", "hi", "hello", "hey", "hii", "restart", "menu"):
        store.set_state(session, {"stage": "ask"})
        return GREETING
    if low in ("help", "?"):
        return HELP
    if low in ("stop", "unsubscribe", "cancel"):
        store.set_state(session, {"stage": "stopped"})
        return "Done — I won't message again. Text START anytime 🧦"
    if low in ("thanks", "thank you", "ty", "ok", "okay", "cool", "great", "done"):
        return "Happy gifting! 🎁 Text me anytime you need another one."

    # pick a numbered option
    m = re.fullmatch(r"(?:option\s*|#)?([1-9])", low)
    if m and st.get("options"):
        idx = int(m.group(1)) - 1
        if idx < len(st["options"]):
            d = _design_by_parent(st["options"][idx], st.get("prefs", {}))
            if d:
                v = catalog.best_variant(d, st.get("prefs", {}))
                store.set_state(session, {**st, "stage": "chosen", "chosen": d["parent"]})
                return _chosen_message(d, v)
        return f"Reply a number from 1 to {len(st['options'])} 🙂"

    # change colour of the chosen design
    if st.get("chosen"):
        d = _design_by_parent(st["chosen"], st.get("prefs", {}))
        if d:
            c = _match_color(low, d)
            if c:
                return _chosen_message(d, catalog.best_variant(d, st.get("prefs", {}), color=c))
            if low in llm.COLORS:
                avail = catalog.colors_of(d)
                return (f"{d['name']} comes in {', '.join(avail)} in that size. "
                        "Reply MORE to see other designs, or tell me a new idea.")

    if low in ("more", "other", "others", "next", "something else", "show more") and st.get("prefs") is not None:
        exclude = st.get("shown", [])
        picks, note = _search_with_fallback(st["prefs"], exclude)
        if not picks:
            return "That's every design that fits! Reply 1-3 from the last list, or tell me something new."
        store.set_state(session, {**st, "stage": "options", "options": [p["parent"] for p in picks],
                                  "shown": exclude + [p["parent"] for p in picks]})
        return _options_message(picks, st["prefs"], note)

    # anything else is a (new) gift request
    prefs = await llm.parse(text)
    if not (prefs.get("recipient") or prefs.get("themes") or prefs.get("budget_max") or prefs.get("age_years")
            or prefs.get("colors")):
        if st.get("stage") in (None, "stopped"):
            store.set_state(session, {"stage": "ask"})
            return GREETING
        return "Who's the gift for? An age and budget help, e.g. “my dad, under ₹1000” 🎁"
    picks, note = _search_with_fallback(prefs, [])
    if not picks:
        return f"Hmm, nothing fits that yet. Try a different age or budget — or browse: {catalog.config.STORE_WEB}"
    store.set_state(session, {"stage": "options", "prefs": prefs, "options": [p["parent"] for p in picks],
                              "shown": [p["parent"] for p in picks]})
    return _options_message(picks, prefs, note)


def _design_by_parent(parent: str, prefs: dict) -> dict | None:
    for loose in (prefs, {}):
        for d in catalog.search(loose, k=1000):
            if d["parent"] == parent:
                return d
    return None


async def handle(session: str, channel: str, text: str) -> tuple[str, int]:
    t0 = time.perf_counter()
    out = await reply(session, text)
    ms = int((time.perf_counter() - t0) * 1000)
    store.log_turn(session, channel, text, out, ms)
    return out, ms
