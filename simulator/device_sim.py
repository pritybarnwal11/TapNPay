"""SIMULATED ESP32 nodes.

No hardware is used. Each SimDevice behaves like the firmware would:
  * polls the backend with its device key,
  * on START it switches a virtual relay ON and meters usage with a virtual sensor,
  * switches the relay OFF when the paid quota is used up (or on STOP / fault),
  * keeps running its paid session if the network drops and syncs events later.

Run on its own:   python -m simulator.device_sim --server http://127.0.0.1:5000
"""
import argparse
import os
import random
import sys
import threading
import time

import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from config import DEVICES  # noqa: E402

TICK = float(os.environ.get("SIM_TICK", "1.0"))   # real seconds per simulated step


class SimDevice(threading.Thread):
    def __init__(self, device_id, base_url, tick=TICK, quiet=False):
        super().__init__(daemon=True)
        self.id, self.cfg = device_id, DEVICES[device_id]
        self.base, self.tick, self.quiet = base_url.rstrip("/"), tick, quiet
        self.http = requests.Session()
        self.http.headers["X-Device-Key"] = self.cfg["key"]
        self.relay = False
        self.session = None          # dict: id, token, quota, used
        self.outbox = []             # events waiting to reach the server (offline buffer)
        self.spike_ticks = 0
        self.fault_next = False
        self.stop_flag = threading.Event()

    # ---- helpers
    def log(self, msg):
        if not self.quiet:
            print(f"[{self.id}] {msg}", flush=True)

    def post(self, event):
        # keep only the newest tick for a session while offline; terminal events are never dropped
        if event["event"] == "tick":
            self.outbox = [e for e in self.outbox if not (e["event"] == "tick" and e["session_id"] == event["session_id"])]
        self.outbox.append(event)

    def flush(self):
        """Try to deliver buffered events in order. Returns True if the outbox is empty."""
        while self.outbox:
            ev = dict(self.outbox[0], device_id=self.id)
            try:
                r = self.http.post(self.base + "/api/device/telemetry", json=ev, timeout=3)
            except requests.RequestException:
                return False
            if r.status_code in (200, 403, 404):      # delivered, or will never be accepted
                self.outbox.pop(0)
            else:
                return False
        return True

    def poll(self):
        try:
            r = self.http.get(self.base + "/api/device/poll", timeout=3,
                              params={"device_id": self.id, "busy": "1" if self.session else "0"})
            return r.json() if r.status_code == 200 else None
        except requests.RequestException:
            return None

    def reading(self):
        value = self.cfg["baseline"] * random.uniform(0.92, 1.08)
        if self.spike_ticks > 0:
            self.spike_ticks -= 1
            value *= 2.4
        return round(value, 2)

    # ---- main loop
    def run(self):
        self.log("booted (SIMULATED hardware), relay OFF")
        while not self.stop_flag.is_set():
            delivered = self.flush()
            reply = self.poll() if delivered else None
            if reply:
                if reply.get("simulate") == "fault":
                    self.fault_next = True
                elif reply.get("simulate") == "spike":
                    self.spike_ticks = 4
                cmd = reply.get("command")
                if cmd and cmd["type"] == "start" and not self.session:
                    self.session = {"id": cmd["session_id"], "token": cmd["token"], "quota": cmd["quota"], "used": 0.0}
                    self.relay = True
                    self.log(f"START session {cmd['session_id']}: relay ON, quota {cmd['quota']} {self.cfg['unit']}")
                elif cmd and cmd["type"] == "stop" and self.session and cmd["session_id"] == self.session["id"]:
                    self.finish("stopped")
            if self.session:
                self.step()
            self.stop_flag.wait(self.tick)

    def step(self):
        s = self.session
        if self.fault_next:
            self.fault_next = False
            self.finish("fault")
            return
        s["used"] = round(s["used"] + self.cfg["unit_per_tick"], 2)
        reading = self.reading()
        self.log(f"relay ON  used {min(s['used'], s['quota'])}/{s['quota']} {self.cfg['unit']}  sensor {reading} {self.cfg['reading_unit']}")
        self.post({"session_id": s["id"], "token": s["token"], "event": "tick", "used": s["used"], "reading": reading})
        if s["used"] >= s["quota"]:
            self.finish("completed")
        else:
            self.flush()

    def finish(self, event):
        s = self.session
        self.relay, self.session = False, None
        self.log(f"{event.upper()}: relay OFF after {min(s['used'], s['quota'])} {self.cfg['unit']}")
        self.post({"session_id": s["id"], "token": s["token"], "event": event, "used": min(s["used"], s["quota"]), "reading": 0.0})
        self.flush()


def run_fleet(base_url, tick=TICK, quiet=False):
    fleet = [SimDevice(d, base_url, tick, quiet) for d in DEVICES]
    for d in fleet:
        d.start()
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Simulated TapNPay devices")
    ap.add_argument("--server", default="http://127.0.0.1:5000")
    ap.add_argument("--tick", type=float, default=TICK)
    a = ap.parse_args()
    run_fleet(a.server, a.tick)
