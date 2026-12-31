#!/usr/bin/env python3
"""Send simulated Mode A telemetry packets to Homelab Command Roman page.

Usage:
  python3 scripts/simulate_telemetry.py --url http://localhost:8787
"""
from __future__ import annotations

import argparse
import json
import random
import time
import urllib.request

parser = argparse.ArgumentParser()
parser.add_argument("--url", default="http://localhost:8787", help="Base URL for Homelab Command Roman page")
parser.add_argument("--node", default="tank-sim-1")
parser.add_argument("--interval", type=float, default=5.0)
parser.add_argument("--count", type=int, default=0, help="0 = run forever")
args = parser.parse_args()

level = 55.0
temp = 24.0
hum = 42.0
i = 0
while True:
    i += 1
    # gentle drift + occasional anomaly
    level = max(2.0, min(99.0, level + random.uniform(-2.5, 2.0)))
    temp = max(18.0, min(35.0, temp + random.uniform(-0.4, 0.5)))
    hum = max(20.0, min(75.0, hum + random.uniform(-1.2, 1.2)))
    if args.count and i % 15 == 0:
        level = max(2.0, level - 18.0)  # simulated sudden drop
    distance = 30.0 - (level / 100.0) * (30.0 - 5.0)
    payload = {
        "node": args.node,
        "mode": "tank_level",
        "ts": time.time(),
        "temp_c": round(temp, 2),
        "humidity_pct": round(hum, 2),
        "distance_cm": round(distance, 2),
        "level_pct": round(level, 1),
        "status": "nominal",
    }
    data = json.dumps(payload).encode()
    req = urllib.request.Request(
        args.url.rstrip("/") + "/api/telemetry",
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            body = resp.read().decode()
            print(resp.status, body[:200])
    except Exception as e:
        print("error:", e)
    if args.count and i >= args.count:
        break
    time.sleep(args.interval)
