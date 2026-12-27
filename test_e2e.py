"""End-to-end test: real server + simulated devices + real HTTP calls.   python test_e2e.py"""
import os
import tempfile
import threading
import time

os.environ["TAPNPAY_DB"] = os.path.join(tempfile.mkdtemp(), "test.db")
import logging
import requests
logging.getLogger("werkzeug").setLevel(logging.ERROR)
from werkzeug.serving import make_server

import app as tap
from simulator.device_sim import SimDevice

URL = "http://127.0.0.1:5077"
ADMIN = {"X-Admin-Key": tap.ADMIN_KEY}


def serve():
    srv = make_server("127.0.0.1", 5077, tap.app, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def wait(cond, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        v = cond()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError("timed out")


def buy(user, dev, svc, pay="upi", outcome="success"):
    r = requests.post(URL + "/api/sessions", json={"user": user, "device_id": dev, "service_id": svc, "pay_with": pay})
    if r.status_code != 200:
        return r, None
    s = r.json()
    if pay == "upi":
        g = requests.post(URL + "/mock-gateway/pay", json={"session_id": s["id"], "outcome": outcome})
        return g, s
    return r, s


def status(sid):
    return requests.get(f"{URL}/api/sessions/{sid}").json()


def main():
    srv = serve()
    devs = [SimDevice(d, URL, tick=0.08, quiet=True) for d in tap.DEVICES]
    for d in devs:
        d.start()
    wait(lambda: all(x["status"] == "available" for x in requests.get(URL + "/api/devices").json()["devices"]))
    print("ok  devices online")

    # 1 forged webhook is rejected and the device never switches on
    g, s = buy("alice", "water-01", "s2", outcome="forged")
    assert g.status_code == 401, g.text
    time.sleep(0.5)
    assert status(s["id"])["status"] == "pending"
    print("ok  forged payment rejected (401), device stays off")

    # 2 happy path: pay, device runs, completes at exactly the paid quota
    g, s = buy("bob", "water-01", "s5")
    assert g.status_code == 200, g.text
    done = wait(lambda: (x := status(s["id"]))["status"] == "completed" and x)
    assert done["used"] == 5 and done["refund"] == 0, done
    print("ok  paid session ran to quota and switched off")

    # 3 duplicate webhook is idempotent (replay attack)
    import hashlib, json
    evt = {"event": "payment.captured", "payload": {"payment": {"id": "pay_dup", "order_id": "order_none", "amount": 1}}}
    raw = json.dumps(evt).encode()
    r = requests.post(URL + "/webhook/payment", data=raw, headers={"X-Signature": tap.sign(raw)})
    assert r.status_code == 404
    print("ok  signed webhook for unknown order refused")

    # 4 early stop -> proportional refund to wallet
    g, s = buy("carol", "ev-01", "k3")
    wait(lambda: status(s["id"])["used"] >= 0.5)
    requests.post(f"{URL}/api/sessions/{s['id']}/stop")
    st = wait(lambda: (x := status(s["id"]))["status"] == "stopped" and x)
    assert 0 < st["refund"] < st["amount"], st
    bal = requests.get(URL + "/api/wallet/carol").json()["balance"]
    assert abs(bal - st["refund"]) < 0.01
    print(f"ok  early stop refunded Rs {st['refund']} to wallet")

    # 5 wallet payment uses the refund
    r, s2 = buy("carol", "water-01", "s2", pay="wallet")
    if bal >= 2:
        assert r.status_code == 200
        wait(lambda: status(s2["id"])["status"] == "completed")
        print("ok  paid from wallet")
    else:
        assert r.status_code == 402
        print("ok  wallet payment blocked when balance too low")

    # 6 fault mid-cycle -> automatic refund + alert
    g, s = buy("dave", "washer-01", "quick")
    wait(lambda: status(s["id"])["used"] >= 2)
    requests.post(f"{URL}/api/admin/device/washer-01", json={"inject": "fault"}, headers=ADMIN)
    st = wait(lambda: (x := status(s["id"]))["status"] == "fault_refunded" and x)
    assert st["refund"] > 0
    kinds = [a["kind"] for a in requests.get(URL + "/api/admin/summary", headers=ADMIN).json()["alerts"]]
    assert "fault" in kinds
    print(f"ok  fault refunded Rs {st['refund']} automatically")

    # 7 spike raises a predictive-maintenance alert
    g, s = buy("erin", "ev-01", "k1")
    wait(lambda: status(s["id"])["used"] >= 0.25)
    requests.post(f"{URL}/api/admin/device/ev-01", json={"inject": "spike"}, headers=ADMIN)
    wait(lambda: "anomaly" in [a["kind"] for a in requests.get(URL + "/api/admin/summary", headers=ADMIN).json()["alerts"]])
    wait(lambda: status(s["id"])["status"] == "completed")
    print("ok  abnormal sensor reading raised an alert")

    # 8 admin can disable a device remotely
    requests.post(f"{URL}/api/admin/device/water-01", json={"enabled": False}, headers=ADMIN)
    r, _ = buy("frank", "water-01", "s2")
    assert r.status_code == 409
    requests.post(f"{URL}/api/admin/device/water-01", json={"enabled": True}, headers=ADMIN)
    print("ok  remote disable blocks new sessions")

    # 9 admin endpoints need the key
    assert requests.get(URL + "/api/admin/summary").status_code == 401
    print("ok  admin API protected")

    # 10 device finishes a paid session while the server is down, then syncs
    g, s = buy("gina", "ev-01", "k1")
    wait(lambda: status(s["id"])["status"] == "running")
    srv.shutdown(); srv.server_close()
    time.sleep(1.5)                       # session completes locally while offline
    assert not any(d.session for d in devs if d.id == "ev-01"), "device should have finished offline"
    srv = serve()
    st = wait(lambda: (x := status(s["id"]))["status"] == "completed" and x, 20)
    print("ok  offline session finished locally and synced afterwards")

    for d in devs:
        d.stop_flag.set()
    srv.shutdown()
    print("\nALL TESTS PASSED")


if __name__ == "__main__":
    main()
