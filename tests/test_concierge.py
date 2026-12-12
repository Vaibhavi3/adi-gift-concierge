import asyncio
import base64
import hashlib
import hmac
import json
import os
import time

os.environ["DB_PATH"] = ":memory:"
os.environ.pop("NEBIUS_API_KEY", None)

from app import brain, catalog, linq, llm, privacy  # noqa: E402


def _p(i, name, parent, price, sub, size, color, mrp=None, stock=10, desc=""):
    return {"id": i, "name": name, "parent_sku": parent, "price": price, "mrp": mrp or price + 300,
            "subcategory": sub, "size": size, "color": color, "stock": stock, "description": desc,
            "category": "socks"}


CATALOG = [
    _p(1, "Baby Lace-Up Booties", "1104", 499, "kids", "0-1 Years", "Blue"),
    _p(2, "Baby Lace-Up Booties", "1104", 499, "kids", "0-1 Years", "Pink"),
    _p(3, "Soft Reindeer Socks", "2201", 999, "kids", "3-5 Years", "Red"),
    _p(4, "Soft Reindeer Socks", "2201", 999, "kids", "6-8 Years", "Grey"),
    _p(5, "Soft Reindeer Socks", "2202", 999, "ankle", "Free Size", "Red"),
    _p(6, "Soft Unicorn Socks", "2301", 999, "kids", "3-5 Years", "Pink"),
    _p(7, "Kids Kitty Booties", "2401", 999, "kids", "3-5 Years", "White"),
    _p(8, "Soft Panda Socks", "2501", 999, "ankle", "Free Size", "Black"),
    _p(9, "Soft Heart Eyes Bunny Socks", "2601", 999, "ankle", "Free Size", "Pink"),
    _p(10, "Gift Knot Socks", "2701", 999, "ankle", "Free Size", "Red"),
    _p(11, "Soft Checkered Pattern Socks", "2801", 999, "ankle", "Free Size", "Blue"),
    _p(12, "Out Of Stock Socks", "2901", 999, "ankle", "Free Size", "Blue", stock=0),
    _p(13, "Baby Polka Dot Booties", "3001", 499, "kids", "1-2 Years", "Yellow"),
]
catalog.set_products(CATALOG)


def run(coro):
    return asyncio.get_event_loop().run_until_complete(coro) if False else asyncio.run(coro)


def test_rule_parse():
    p = llm.rule_parse("Christmas gift for my 4 year old niece under ₹800")
    assert p["age_years"] == 4 and p["recipient"] == "kid" and p["budget_max"] == 800
    assert "christmas" in p["themes"]
    assert llm.rule_parse("baby shower gift")["recipient"] == "baby"
    assert llm.rule_parse("cute pink socks for my wife")["recipient"] == "adult"
    assert "pink" in llm.rule_parse("cute pink socks for my wife")["colors"]


def test_search_respects_age_and_stock():
    picks = catalog.search({"recipient": "kid", "age_years": 4, "themes": ["christmas"]})
    assert picks[0]["name"] == "Soft Reindeer Socks"
    for d in picks:
        for v in d["variants"]:
            assert v["subcategory"] == "kids" and v["stock"] > 0
    adult = catalog.search({"recipient": "adult"}, k=50)
    assert all(v["subcategory"] != "kids" for d in adult for v in d["variants"])
    assert all(d["name"] != "Out Of Stock Socks" for d in adult)


def test_full_conversation_under_four_messages():
    s = "test-flow"
    r1 = run(brain.reply(s, "START"))
    assert "gift concierge" in r1
    r2 = run(brain.reply(s, "xmas gift for my 4 year old niece"))
    assert "1)" in r2 and "Reindeer" in r2 and "Reply" in r2
    r3 = run(brain.reply(s, "1"))
    assert "/products/3" in r3 and "3-5 Years" in r3
    r4 = run(brain.reply(s, "more"))
    assert "1)" in r4


def test_budget_fallback():
    r = run(brain.reply("t-budget", "something for my dad under 300"))
    assert "Nothing under ₹300" in r


def test_baby_gets_baby_sizes():
    r = run(brain.reply("t-baby", "gift for a newborn baby"))
    assert "Baby Lace-Up Booties" in r and "Reindeer" not in r
    r2 = run(brain.reply("t-baby", "1"))
    assert "0-1 Years" in r2


def test_colour_switch():
    s = "t-colour"
    run(brain.reply(s, "baby booties for a newborn"))
    r = run(brain.reply(s, "1"))
    assert "Reply" in r and ("PINK" in r or "BLUE" in r)
    other = "pink" if "PINK" in r else "blue"
    r2 = run(brain.reply(s, other))
    assert other.capitalize() in r2


def test_signature_roundtrip():
    key = os.urandom(24)
    secret = "whsec_" + base64.b64encode(key).decode()
    body = json.dumps({"event_type": "message.received"}).encode()
    ts = str(int(time.time()))
    sig = base64.b64encode(hmac.new(key, f"msg_1.{ts}.".encode() + body, hashlib.sha256).digest()).decode()
    good = {"webhook-id": "msg_1", "webhook-timestamp": ts, "webhook-signature": f"v1,{sig}"}
    assert linq.verify(good, body, secret)
    assert not linq.verify({**good, "webhook-signature": "v1,AAAA"}, body, secret)
    old = {**good, "webhook-timestamp": str(int(time.time()) - 1000)}
    assert not linq.verify(old, body, secret)


def test_parse_inbound_and_privacy():
    ev = {"event_type": "message.received", "data": {"direction": "inbound", "chat": {"id": "chat_9"},
          "sender_handle": {"handle": "+919812345678"}, "parts": [{"type": "text", "value": "hi there"}]}}
    got = linq.parse_inbound(ev)
    assert got == {"chat_id": "chat_9", "handle": "+919812345678", "text": "hi there"}
    assert linq.parse_inbound({**ev, "event_type": "message.sent"}) is None
    assert privacy.redact("call me on +91 98123 45678 or a@b.com") == "call me on [phone] or [email]"
    h = privacy.hashed_person_id("+919812345678")
    assert h.startswith("u_") and len(h) == 26


def test_unavailable_colour_keeps_choice():
    s = "t-grey"
    run(brain.reply(s, "christmas gift for my 4 year old niece"))
    run(brain.reply(s, "1"))
    r = run(brain.reply(s, "grey"))
    assert "comes in Red" in r


def test_unknown_recipient_wording():
    r = run(brain.reply("t-who", "reindeer socks"))
    assert "Top picks for you:" in r and "your them" not in r


def test_shipmas_hash_matches_official_snippet():
    # node: createHmac("sha256", key).update(`${project}:linq:${raw}`).digest("hex").slice(0,24)
    key, proj, raw = "k123", "adi-text-a-gift-concierge-36b367", "+15551234567"
    expected = "u_" + hmac.new(key.encode(), f"{proj}:linq:{raw}".encode(), hashlib.sha256).hexdigest()[:24]
    assert privacy.shipmas_person_id(" " + raw + " ", key=key, project_id=proj) == expected
