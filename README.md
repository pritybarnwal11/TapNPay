# TapNPay: pay-per-use for shared appliances

Scan a QR code on a washing machine, water dispenser or EV charger, pay by UPI, and the machine
unlocks for exactly what you paid for. Built for the Baloon National Hackathon 2.0
(theme: *Smartify the Physical World*, area: *Smart Payments & Transaction Management*).

## Honest disclosure (please read)

| Part | What it really is in this repo |
|---|---|
| Appliances / ESP32 / relay / sensors | **Simulated** in software (`simulator/device_sim.py`). No physical hardware was used. |
| Payment gateway | **Test gateway** (`/mock-gateway/pay`) that sends a signed `payment.captured` webhook, like Razorpay/Stripe do. The webhook verification (HMAC-SHA256, amount check, replay protection) is real. No real money moves. |
| Device transport | HTTP polling with a per-device secret key. Real firmware would use the same API (an ESP32 can do HTTPS polling), and MQTT is a planned upgrade. |
| Wallet top-up | Demo button, not a real payment. |

Open-source used: [Flask](https://flask.palletsprojects.com) (BSD), [Requests](https://requests.readthedocs.io) (Apache-2.0), SQLite (public domain), Gunicorn (MIT, hosting only).
Everything else was written for this project. No previously developed components.

## What works

* QR deep link: `/?device=washer-01` opens that machine directly
* Pay by UPI (test) or from the wallet
* Signed webhook verification, one-time session token, device authentication
* Device meters real usage and **switches off exactly when the paid quota is used**
* **Early stop** gives a proportional refund to the wallet
* **Fault mid-session** gives an automatic refund and raises an alert
* **Offline safety:** device finishes the paid session if the server is unreachable and syncs afterwards
* **Predictive maintenance alert** when the sensor reading is far above normal
* **Off-peak pricing** (20% cheaper 11 pm to 6 am, or forced from the admin page)
* Admin dashboard: revenue, usage per machine, device health, remote on/off, price control, alerts

## Architecture

```
 Phone (web app) --1 create session--> Flask backend <--webhook (signed)-- Payment gateway (test)
        ^                                  |  ^
        | 5 live status                    |  | 4 usage + events (device key + one-time token)
        |                       3 START cmd|  |
        +------------------------------ SQLite    Simulated ESP32 nodes
                                           ^----> (relay + current/flow sensor, offline buffer)
 Admin dashboard <---- /api/admin/* ------+
```

1. User picks a service, backend creates a `pending` session and an order id.
2. Gateway calls `/webhook/payment` with an HMAC signature. Bad signature gives 401, wrong amount gives 400, a repeated payment id is ignored.
3. Backend marks the session `paid` and issues a one-time token. The device's next poll receives `START`.
4. Device switches the relay on, reports usage and sensor readings, then `completed`, `stopped` or `fault`. Backend refunds anything unused.

## Run it locally (about 2 minutes)

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
EMBED_SIM=1 python app.py                               # Windows PowerShell: $env:EMBED_SIM=1; python app.py
```

* User app: http://localhost:5000
* Admin: http://localhost:5000/admin (requires ADMIN_KEY environment variable)
* The simulated devices start inside the same process and print their relay state to the terminal.

Two-process mode (closer to real life): run `python app.py` in one terminal and
`python -m simulator.device_sim --server http://127.0.0.1:5000` in another.

Settings (environment variables): `WEBHOOK_SECRET`, `ADMIN_KEY`, `TAPNPAY_DB`, `SIM_TICK` (real seconds per simulated step, default 1), `TZ_OFFSET_HOURS` (default 5.5).
Change `WEBHOOK_SECRET`, `ADMIN_KEY` and the device keys in `config.py` before any real use.

## Demo script (3 minutes)

1. Open `/?device=water-01` on a phone-sized window. Choose **5 litres**, pay with UPI. Watch the terminal: relay ON, usage counting, relay OFF at 5 L.
2. Start a **washer** session, tap **Stop early**: the unused part lands in the wallet.
3. Start an **EV charger** session, open `/admin`, press **Fault**: automatic refund plus an alert.
4. Press **Spike** on a running machine: maintenance alert.
5. On the payment screen tap **send a forged payment**: rejected with 401, machine stays locked.
6. In admin, switch a machine OFF remotely and change its price.
7. Offline demo: start a session, stop the server for a few seconds, restart it. The device finishes the paid session and syncs.

## Tests

```bash
python test_e2e.py
```
Starts a real server and simulated devices and checks: forged payments rejected, run-to-quota, early-stop refund, wallet payment, fault refund, anomaly alert, remote disable, admin auth, and offline completion with later sync.

## Hosting (optional)

Any Python host works. On Render: new Web Service, build `pip install -r requirements.txt`,
start `EMBED_SIM=1 gunicorn app:app --workers 1 --threads 8 --bind 0.0.0.0:$PORT`.
Keep a single worker because SQLite and the embedded simulator live in one process.
Free hosts sleep when idle, so open the link once before the judges do.

## Roadmap

Real ESP32 firmware on the same API, MQTT transport, live Razorpay/Stripe orders, QR sticker generator, multi-building accounts.

## Project layout

```
app.py               backend + payment webhook + admin API
config.py            device catalogue and services
simulator/           simulated ESP32 nodes
web/                 user app and admin dashboard
test_e2e.py          end-to-end tests
```
