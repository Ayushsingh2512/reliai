#!/usr/bin/env python3
"""Send steady, realistic traffic to the demo order service.

Used to populate the rolling metrics window before detection phases run.

Examples:
    python scripts/generate_traffic.py --rate 3 --duration 30
    python scripts/generate_traffic.py --url http://localhost:8082 --rate 0.5 --duration 0
"""

import argparse
from collections import deque
import json
import random
import time

import httpx

SAMPLE_ORDER_IDS = ["A100", "A101", "B200"]
ITEMS = ["Laptop", "Mouse", "Keyboard", "Monitor", "Headphones"]
USERS = ["1", "2", "3"]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://localhost:8082", help="Order service base URL")
    parser.add_argument("--rate", type=float, default=2.0, help="Requests per second")
    parser.add_argument(
        "--duration",
        type=float,
        default=60.0,
        help="Seconds to run; 0 runs until interrupted",
    )
    parser.add_argument("--timeout", type=float, default=10.0, help="Per-request timeout")
    parser.add_argument("--seed", type=int, default=None, help="Optional RNG seed")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.rate <= 0:
        raise SystemExit("--rate must be positive")

    rng = random.Random(args.seed)
    interval = 1.0 / args.rate
    deadline = time.monotonic() + args.duration if args.duration > 0 else None
    known_ids = deque(SAMPLE_ORDER_IDS, maxlen=200)
    sent = ok = failed = 0

    print(
        json.dumps(
            {
                "event": "traffic_start",
                "url": args.url,
                "rate": args.rate,
                "duration": args.duration,
            }
        ),
        flush=True,
    )

    try:
        with httpx.Client(base_url=args.url, timeout=args.timeout) as client:
            while deadline is None or time.monotonic() < deadline:
                started = time.monotonic()
                roll = rng.random()
                try:
                    if roll < 0.20:
                        response = client.post(
                            "/orders",
                            json={
                                "user_id": rng.choice(USERS),
                                "item": rng.choice(ITEMS),
                                "amount": round(rng.uniform(10, 500), 2),
                            },
                        )
                        if response.status_code == 201:
                            known_ids.append(response.json()["id"])
                    elif roll < 0.55:
                        response = client.get(f"/orders/{rng.choice(list(known_ids))}")
                    else:
                        response = client.get("/orders")
                    sent += 1
                    if response.status_code < 400:
                        ok += 1
                    else:
                        failed += 1
                except httpx.HTTPError:
                    sent += 1
                    failed += 1

                remaining = interval - (time.monotonic() - started)
                if remaining > 0:
                    time.sleep(remaining)
    except KeyboardInterrupt:
        pass

    print(
        json.dumps(
            {
                "event": "traffic_summary",
                "sent": sent,
                "ok": ok,
                "failed": failed,
            }
        ),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
