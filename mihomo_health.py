#!/usr/bin/env python3
"""Select the fastest healthy Mihomo node while preserving region priority."""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


def request(method: str, url: str, payload: dict | None = None) -> tuple[int, bytes]:
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=8) as response:
            return response.status, response.read(65536)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(65536)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--controller", default="http://127.0.0.1:9090")
    parser.add_argument("--priority-file", default="/tmp/mihomo/priority.json")
    parser.add_argument("--test-url", default="https://www.gstatic.com/generate_204")
    parser.add_argument("--threshold", type=int, default=800)
    parser.add_argument("--interval", type=float, default=60)
    args = parser.parse_args()
    with open(args.priority_file, encoding="utf-8") as handle:
        plan = json.load(handle)
    groups = [g for g in plan.get("groups") or [] if isinstance(g, dict) and g.get("nodes")]
    all_nodes = [str(n) for n in plan.get("all") or []]
    selected = None
    while True:
        delays: dict[str, int] = {}
        for node in all_nodes:
            path = urllib.parse.quote(node, safe="")
            url = (args.controller.rstrip("/") + "/proxies/" + path + "/delay?url="
                   + urllib.parse.quote(args.test_url, safe="") + "&timeout=3000")
            status, body = request("GET", url)
            if status != 200:
                continue
            try:
                value = json.loads(body).get("delay")
            except (ValueError, AttributeError):
                continue
            if isinstance(value, int) and value > 0:
                delays[node] = value
        chosen = None
        for group in groups:
            candidates = [(delays[n], n) for n in group["nodes"]
                          if n in delays and delays[n] <= args.threshold]
            if candidates:
                chosen = min(candidates)[1]
                break
        if chosen is None:
            candidates = [(d, n) for n, d in delays.items()]
            chosen = min(candidates)[1] if candidates else None
        if chosen and chosen != selected:
            status, body = request("PUT", args.controller.rstrip("/") + "/proxies/PRIORITY",
                                   {"name": chosen})
            if status in (200, 204):
                selected = chosen
                print("%s selected %s delay=%sms" % (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                                     chosen, delays.get(chosen)), flush=True)
            else:
                print("switch failed HTTP %s %s" % (status, body[:200]), file=sys.stderr, flush=True)
        time.sleep(max(10, args.interval))


if __name__ == "__main__":
    raise SystemExit(main())
