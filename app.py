"""TapNPay backend: pay-per-use sessions for shared appliances.

Flow: user creates a session -> pays (UPI gateway webhook or wallet) ->
backend verifies the signed webhook, issues a one-time token -> device polls
and receives a START command -> device meters real usage and reports back ->
backend closes the session and refunds anything unused.
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timedelta

from flask import Flask, jsonify, request, send_from_directory

from config import ANOMALY_FACTOR, DEVICES

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("TAPNPAY_DB", os.path.join(BASE, "tapnpay.db"))
<<<<<<< HEAD
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "dev-webhook-secret")
ADMIN_KEY = os.environ.get("ADMIN_KEY", "admin123")
=======
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET")
ADMIN_KEY = os.environ.get("ADMIN_KEY")
>>>>>>> 137a0641806b3caeafcaef7f67bf91fc977dc42d
TZ_OFFSET_HOURS = float(os.environ.get("TZ_OFFSET_HOURS", "5.5"))  # IST
ONLINE_WINDOW = 6          # seconds without a poll before a device counts as offline
PENDING_TTL = 600          # unpaid sessions expire after 10 minutes
ACTIVE = ("paid", "running", "stop_requested")

app = Flask(__name__, static_folder=None)
_lock = threading.RLock()
_db = sqlite3.connect(DB_PATH, check_same_thread=False)
_db.row_factory = sqlite3.Row


# ------------------------------------------------------------------ db helpers
def q(sql, args=()):
    with _lock:
        return [dict(r) for r in _db.execute(sql, args).fetchall()]


def one(sql, args=()):
    rows = q(sql, args)
    return rows[0] if rows else None


def ex(sql, args=()):
    with _lock:
        cur = _db.execute(sql, args)
        _db.commit()
        return cur.lastrowid


def init_db():
    with _lock:
        _db.executescript(
            """
            CREATE TABLE IF NOT EXISTS devices(
              id TEXT PRIMARY KEY, enabled INTEGER DEFAULT 1, price_factor REAL DEFAULT 1.0,
              last_seen REAL DEFAULT 0, last_reading REAL DEFAULT 0, inject TEXT);
            CREATE TABLE IF NOT EXISTS sessions(
              id TEXT PRIMARY KEY, device_id TEXT, service_id TEXT, user TEXT,
              amount REAL, quota REAL, used REAL DEFAULT 0, status TEXT,
              order_id TEXT UNIQUE, payment_id TEXT UNIQUE, token TEXT,
              refund REAL DEFAULT 0, created_at REAL, started_at REAL, ended_at REAL);
            CREATE TABLE IF NOT EXISTS wallets(user TEXT PRIMARY KEY, balance REAL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS wallet_tx(
              id INTEGER PRIMARY KEY AUTOINCREMENT, user TEXT, delta REAL, reason TEXT, ts REAL);
            CREATE TABLE IF NOT EXISTS alerts(
              id INTEGER PRIMARY KEY AUTOINCREMENT, device_id TEXT, kind TEXT, message TEXT, ts REAL);
            CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT);
            """
        )
        for did in DEVICES:
            _db.execute("INSERT OR IGNORE INTO devices(id) VALUES(?)", (did,))
        _db.execute("INSERT OR IGNORE INTO settings VALUES('offpeak_mode','auto')")
        _db.commit()


init_db()


def alert(device_id, kind, message):
    ex("INSERT INTO alerts(device_id,kind,message,ts) VALUES(?,?,?,?)", (device_id, kind, message, time.time()))


def wallet_balance(user):
    r = one("SELECT balance FROM wallets WHERE user=?", (user,))
    return round(r["balance"], 2) if r else 0.0


def wallet_add(user, delta, reason):
    with _lock:
        _db.execute("INSERT OR IGNORE INTO wallets(user,balance) VALUES(?,0)", (user,))
        _db.execute("UPDATE wallets SET balance=ROUND(balance+?,2) WHERE user=?", (delta, user))
        _db.execute("INSERT INTO wallet_tx(user,delta,reason,ts) VALUES(?,?,?,?)", (user, delta, reason, time.time()))
        _db.commit()


# --------------------------------------------------------------------- pricing
def local_hour():
    return (datetime.utcnow() + timedelta(hours=TZ_OFFSET_HOURS)).hour


def offpeak_active():
    mode = (one("SELECT v FROM settings WHERE k='offpeak_mode'") or {"v": "auto"})["v"]
    if mode == "on":
        return True
    if mode == "off":
        return False
    h = local_hour()
    return h >= 23 or h < 6      # auto: 11 pm to 6 am


def price_for(dev_row, svc):
    factor = dev_row["price_factor"] * (0.8 if offpeak_active() else 1.0)
    return round(svc["price"] * factor, 2)


def device_status(row, now):
    online = (now - row["last_seen"]) < ONLINE_WINDOW
    busy = one("SELECT 1 AS b FROM sessions WHERE device_id=? AND status IN ('paid','running','stop_requested')", (row["id"],))
    if not online:
        return "offline"
    if not row["enabled"]:
        return "disabled"
    return "in use" if busy else "available"


def public_session(s):
    d = DEVICES[s["device_id"]]
    svc = next(x for x in d["services"] if x["id"] == s["service_id"])
    return {
        "id": s["id"], "device_id": s["device_id"], "device_name": d["name"], "service": svc["label"],
        "unit": d["unit"], "reading_unit": d["reading_unit"], "user": s["user"],
        "amount": s["amount"], "quota": s["quota"], "used": round(s["used"], 2),
        "status": s["status"], "refund": s["refund"], "order_id": s["order_id"],
        "reading": one("SELECT last_reading FROM devices WHERE id=?", (s["device_id"],))["last_reading"],
    }


def expire_pending():
    ex("UPDATE sessions SET status='expired' WHERE status='pending' AND created_at<?", (time.time() - PENDING_TTL,))


def sign(raw: bytes) -> str:
    return hmac.new(WEBHOOK_SECRET.encode(), raw, hashlib.sha256).hexdigest()


def mark_paid(sess_id, payment_id):
    ex("UPDATE sessions SET status='paid', payment_id=?, token=? WHERE id=?", (payment_id, secrets.token_urlsafe(16), sess_id))


# ----------------------------------------------------------------- user routes
@app.get("/")
def home():
    return send_from_directory(os.path.join(BASE, "web"), "index.html")


@app.get("/admin")
def admin_page():
    return send_from_directory(os.path.join(BASE, "web"), "admin.html")


@app.get("/api/devices")
def list_devices():
    now = time.time()
    out = []
    for did, d in DEVICES.items():
        row = one("SELECT * FROM devices WHERE id=?", (did,))
        out.append({
            "id": did, "name": d["name"], "location": d["location"], "kind": d["kind"],
            "status": device_status(row, now), "unit": d["unit"],
            "services": [{"id": s["id"], "label": s["label"], "quota": s["quota"], "price": price_for(row, s)} for s in d["services"]],
        })
    return jsonify({"devices": out, "offpeak": offpeak_active()})


@app.post("/api/sessions")
def create_session():
    body = request.get_json(silent=True) or {}
    user = str(body.get("user", ""))
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,32}", user):
        return jsonify(error="user must be 1-32 letters, digits, _ . -"), 400
    did = body.get("device_id")
    if did not in DEVICES:
        return jsonify(error="unknown device"), 404
    svc = next((s for s in DEVICES[did]["services"] if s["id"] == body.get("service_id")), None)
    if not svc:
        return jsonify(error="unknown service"), 404
    expire_pending()
    with _lock:
        row = one("SELECT * FROM devices WHERE id=?", (did,))
        status = device_status(row, time.time())
        if status != "available":
            return jsonify(error=f"device is {status}"), 409
        amount = price_for(row, svc)
        sid = secrets.token_hex(4)
        ex("INSERT INTO sessions(id,device_id,service_id,user,amount,quota,status,order_id,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
           (sid, did, svc["id"], user, amount, svc["quota"], "pending", "order_" + secrets.token_hex(6), time.time()))
        if body.get("pay_with") == "wallet":
            if wallet_balance(user) < amount:
                ex("UPDATE sessions SET status='failed' WHERE id=?", (sid,))
                return jsonify(error="insufficient wallet balance"), 402
            wallet_add(user, -amount, f"Session {sid}")
            mark_paid(sid, "wallet_" + secrets.token_hex(5))
    return jsonify(public_session(one("SELECT * FROM sessions WHERE id=?", (sid,))))


@app.get("/api/sessions/<sid>")
def get_session(sid):
    s = one("SELECT * FROM sessions WHERE id=?", (sid,))
    return (jsonify(public_session(s)) if s else (jsonify(error="not found"), 404))


@app.post("/api/sessions/<sid>/stop")
def stop_session(sid):
    with _lock:
        s = one("SELECT * FROM sessions WHERE id=?", (sid,))
        if not s:
            return jsonify(error="not found"), 404
        if s["status"] in ("paid", "running"):
            ex("UPDATE sessions SET status='stop_requested' WHERE id=?", (sid,))
    return jsonify(public_session(one("SELECT * FROM sessions WHERE id=?", (sid,))))


@app.get("/api/wallet/<user>")
def wallet(user):
    tx = q("SELECT delta,reason,ts FROM wallet_tx WHERE user=? ORDER BY id DESC LIMIT 8", (user,))
    return jsonify(balance=wallet_balance(user), history=tx)


@app.post("/api/wallet/topup")   # demo only: stands in for a real top-up payment
def topup():
    body = request.get_json(silent=True) or {}
    user, amt = str(body.get("user", "")), float(body.get("amount", 0))
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,32}", user) or not (0 < amt <= 500):
        return jsonify(error="invalid top-up"), 400
    wallet_add(user, amt, "Top-up (demo)")
    return jsonify(balance=wallet_balance(user))


# ------------------------------------------------------------ payment webhook
@app.post("/webhook/payment")
def payment_webhook():
    raw = request.get_data()
    if not hmac.compare_digest(request.headers.get("X-Signature", ""), sign(raw)):
        alert(None, "security", "Rejected payment webhook with invalid signature")
        return jsonify(error="invalid signature"), 401
    try:
        evt = json.loads(raw)
        pay = evt["payload"]["payment"]
    except (ValueError, KeyError, TypeError):
        return jsonify(error="bad payload"), 400
    if evt.get("event") != "payment.captured":
        return jsonify(status="ignored")
    with _lock:
        if one("SELECT 1 AS x FROM sessions WHERE payment_id=?", (pay.get("id"),)):
            return jsonify(status="duplicate")           # idempotent: gateways retry
        s = one("SELECT * FROM sessions WHERE order_id=?", (pay.get("order_id"),))
        if not s:
            return jsonify(error="unknown order"), 404
        if pay.get("amount") != int(round(s["amount"] * 100)):
            alert(s["device_id"], "security", f"Amount mismatch on {s['order_id']}")
            return jsonify(error="amount mismatch"), 400
        if s["status"] != "pending":
            return jsonify(error=f"session is {s['status']}"), 409
        mark_paid(s["id"], pay["id"])
    return jsonify(status="ok", session_id=s["id"])


@app.post("/mock-gateway/pay")
def mock_gateway():
    """Stands in for Razorpay/Stripe checkout. It does what the real gateway does:
    sends a signed `payment.captured` webhook to /webhook/payment."""
    body = request.get_json(silent=True) or {}
    s = one("SELECT * FROM sessions WHERE id=?", (body.get("session_id"),))
    if not s or s["status"] != "pending":
        return jsonify(error="no pending session"), 404
    outcome = body.get("outcome", "success")
    if outcome == "fail":
        ex("UPDATE sessions SET status='failed' WHERE id=?", (s["id"],))
        return jsonify(status="payment failed")
    evt = {"event": "payment.captured", "payload": {"payment": {
        "id": "pay_" + secrets.token_hex(6), "order_id": s["order_id"],
        "amount": int(round(s["amount"] * 100)), "currency": "INR", "status": "captured"}}}
    raw = json.dumps(evt).encode()
    sig = sign(raw) if outcome == "success" else "forged" + "0" * 58
    r = app.test_client().post("/webhook/payment", data=raw, headers={"X-Signature": sig, "Content-Type": "application/json"})
    return jsonify(webhook_status=r.status_code, **r.get_json()), (200 if r.status_code == 200 else r.status_code)


# ---------------------------------------------------------------- device API
def device_auth():
    did = request.args.get("device_id") or (request.get_json(silent=True) or {}).get("device_id")
    d = DEVICES.get(did)
    if not d or not hmac.compare_digest(request.headers.get("X-Device-Key", ""), d["key"]):
        return None
    return did


@app.get("/api/device/poll")
def device_poll():
    did = device_auth()
    if not did:
        return jsonify(error="unauthorized"), 401
    expire_pending()
    device_busy = request.args.get("busy") == "1"
    with _lock:
        row = one("SELECT * FROM devices WHERE id=?", (did,))
        ex("UPDATE devices SET last_seen=?, inject=NULL WHERE id=?", (time.time(), did))
        cmd = None
        live = one("SELECT * FROM sessions WHERE device_id=? AND status IN ('running','stop_requested') ORDER BY created_at LIMIT 1", (did,))
        if live and (live["status"] == "stop_requested" or not row["enabled"]):
            cmd = {"type": "stop", "session_id": live["id"]}
        elif live and not device_busy:
            cmd = {"type": "start", "session_id": live["id"], "token": live["token"], "quota": live["quota"]}   # re-delivery
        elif not live and row["enabled"]:
            nxt = one("SELECT * FROM sessions WHERE device_id=? AND status='paid' ORDER BY created_at LIMIT 1", (did,))
            if nxt:
                ex("UPDATE sessions SET status='running', started_at=? WHERE id=?", (time.time(), nxt["id"]))
                cmd = {"type": "start", "session_id": nxt["id"], "token": nxt["token"], "quota": nxt["quota"]}
    return jsonify(enabled=bool(row["enabled"]), command=cmd, simulate=row["inject"])


def close_session(s, used, status):
    used = min(max(float(used), 0.0), s["quota"])
    refund = 0.0
    if status == "completed":
        used = s["quota"]
    else:
        refund = round(s["amount"] * (s["quota"] - used) / s["quota"], 2)
    ex("UPDATE sessions SET status=?, used=?, refund=?, token=NULL, ended_at=? WHERE id=?", (status, used, refund, time.time(), s["id"]))
    if refund > 0:
        wallet_add(s["user"], refund, f"Refund for session {s['id']}")


@app.post("/api/device/telemetry")
def device_telemetry():
    did = device_auth()
    if not did:
        return jsonify(error="unauthorized"), 401
    b = request.get_json(silent=True) or {}
    with _lock:
        s = one("SELECT * FROM sessions WHERE id=? AND device_id=?", (b.get("session_id"), did))
        if not s:
            return jsonify(error="unknown session"), 404
        if s["status"] not in ("running", "stop_requested"):
            return jsonify(ok=True, duplicate=True)        # already closed: buffered events can repeat
        if not s["token"] or not hmac.compare_digest(str(b.get("token", "")), s["token"]):
            alert(did, "security", f"Telemetry with wrong session token for {s['id']}")
            return jsonify(error="bad token"), 403
        reading = float(b.get("reading", 0))
        ex("UPDATE devices SET last_reading=?, last_seen=? WHERE id=?", (reading, time.time(), did))
        ex("UPDATE sessions SET used=? WHERE id=?", (min(float(b.get("used", 0)), s["quota"]), s["id"]))
        base = DEVICES[did]["baseline"]
        recent = one("SELECT 1 AS x FROM alerts WHERE device_id=? AND kind='anomaly' AND ts>?", (did, time.time() - 30))
        if reading > base * ANOMALY_FACTOR and not recent:
            alert(did, "anomaly", f"Abnormal reading {reading:.1f} {DEVICES[did]['reading_unit']} (normal ~{base}). Check machine.")
        ev = b.get("event", "tick")
        if ev == "completed":
            close_session(s, b.get("used", s["quota"]), "completed")
        elif ev == "stopped":
            close_session(s, b.get("used", 0), "stopped")
        elif ev == "fault":
            close_session(s, b.get("used", 0), "fault_refunded")
            alert(did, "fault", f"Fault mid-session {s['id']}: user refunded automatically")
        return jsonify(ok=True)


# ------------------------------------------------------------------ admin API
def admin_ok():
    return hmac.compare_digest(request.headers.get("X-Admin-Key", ""), ADMIN_KEY)


@app.get("/api/admin/summary")
def admin_summary():
    if not admin_ok():
        return jsonify(error="unauthorized"), 401
    now = time.time()
    devs = []
    for did, d in DEVICES.items():
        row = one("SELECT * FROM devices WHERE id=?", (did,))
        agg = one("SELECT COUNT(*) AS n, COALESCE(SUM(amount-refund),0) AS rev, COALESCE(SUM(used),0) AS used FROM sessions "
                  "WHERE device_id=? AND status IN ('completed','stopped','fault_refunded')", (did,))
        devs.append({"id": did, "name": d["name"], "status": device_status(row, now), "enabled": bool(row["enabled"]),
                     "price_factor": row["price_factor"], "sessions": agg["n"], "revenue": round(agg["rev"], 2),
                     "used": round(agg["used"], 2), "unit": d["unit"], "reading": row["last_reading"], "reading_unit": d["reading_unit"]})
    tot = one("SELECT COUNT(*) AS n, COALESCE(SUM(amount-refund),0) AS rev, COALESCE(SUM(refund),0) AS ref FROM sessions "
              "WHERE status IN ('completed','stopped','fault_refunded')")
    mode = one("SELECT v FROM settings WHERE k='offpeak_mode'")["v"]
    return jsonify(devices=devs, revenue=round(tot["rev"], 2), refunds=round(tot["ref"], 2), sessions=tot["n"],
                   offpeak_mode=mode, offpeak_active=offpeak_active(),
                   alerts=q("SELECT device_id,kind,message,ts FROM alerts ORDER BY id DESC LIMIT 8"),
                   recent=q("SELECT id,device_id,user,amount,used,quota,status,refund FROM sessions WHERE status!='pending' ORDER BY created_at DESC LIMIT 10"))


@app.post("/api/admin/device/<did>")
def admin_device(did):
    if not admin_ok():
        return jsonify(error="unauthorized"), 401
    if did not in DEVICES:
        return jsonify(error="unknown device"), 404
    b = request.get_json(silent=True) or {}
    if "enabled" in b:
        ex("UPDATE devices SET enabled=? WHERE id=?", (1 if b["enabled"] else 0, did))
    if "price_factor" in b:
        f = float(b["price_factor"])
        if not 0.1 <= f <= 5:
            return jsonify(error="price_factor must be 0.1-5"), 400
        ex("UPDATE devices SET price_factor=? WHERE id=?", (f, did))
    if b.get("inject") in ("fault", "spike"):     # demo helper: make the simulated device misbehave
        ex("UPDATE devices SET inject=? WHERE id=?", (b["inject"], did))
    return jsonify(ok=True)


@app.post("/api/admin/settings")
def admin_settings():
    if not admin_ok():
        return jsonify(error="unauthorized"), 401
    mode = (request.get_json(silent=True) or {}).get("offpeak_mode")
    if mode not in ("auto", "on", "off"):
        return jsonify(error="offpeak_mode must be auto, on or off"), 400
    ex("UPDATE settings SET v=? WHERE k='offpeak_mode'", (mode,))
    return jsonify(ok=True)


# ------------------------------------------------------- embedded simulator
def start_embedded_simulator(port):
    from simulator.device_sim import run_fleet
    threading.Thread(target=run_fleet, args=(f"http://127.0.0.1:{port}",), daemon=True).start()


if os.environ.get("EMBED_SIM") == "1":       # one-process demo mode (used for hosting)
    start_embedded_simulator(int(os.environ.get("PORT", "5000")))

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port, threaded=True)
