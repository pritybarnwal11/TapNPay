"""Shared device catalogue used by the backend and the device simulator.

Each device has a secret key (what a real ESP32 would store in flash),
a normal sensor baseline (used for anomaly alerts) and the services it sells.
"""

DEVICES = {
    "washer-01": {
        "name": "Washing Machine #2",
        "location": "Hostel Block B",
        "kind": "washer",
        "key": "dev-key-washer-01",
        "baseline": 2.0,            # normal current draw (A)
        "reading_unit": "A",
        "unit": "min",               # what the quota is measured in
        "unit_per_tick": 1.0,        # simulated: 1 minute of washing per tick
        "services": [
            {"id": "quick", "label": "Quick wash", "quota": 15, "price": 20},
            {"id": "normal", "label": "Normal wash", "quota": 45, "price": 40},
        ],
    },
    "water-01": {
        "name": "Water Dispenser",
        "location": "Ground floor",
        "kind": "water",
        "key": "dev-key-water-01",
        "baseline": 1.5,            # normal flow (L/min)
        "reading_unit": "L/min",
        "unit": "L",
        "unit_per_tick": 0.5,
        "services": [
            {"id": "s2", "label": "2 litres", "quota": 2, "price": 2},
            {"id": "s5", "label": "5 litres", "quota": 5, "price": 5},
            {"id": "s20", "label": "20 litre can", "quota": 20, "price": 15},
        ],
    },
    "ev-01": {
        "name": "EV Charger",
        "location": "Parking bay 3",
        "kind": "ev",
        "key": "dev-key-ev-01",
        "baseline": 14.0,           # normal charging current (A)
        "reading_unit": "A",
        "unit": "kWh",
        "unit_per_tick": 0.25,
        "services": [
            {"id": "k1", "label": "1 kWh top-up", "quota": 1, "price": 12},
            {"id": "k3", "label": "3 kWh charge", "quota": 3, "price": 33},
        ],
    },
}

ANOMALY_FACTOR = 1.5   # reading above baseline * this raises a maintenance alert
