#!/usr/bin/env python3
"""Choose a Mihomo exit with region priority, latency and hysteresis.

The monitor deliberately does not chase every small latency change.  A switch
needs repeated evidence, a minimum dwell time and a meaningful improvement;
an unhealthy current node is replaced only after consecutive failures.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque


def request(method: str, url: str, payload: dict | None = None) -> tuple[int, bytes]:
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(method=method, url=url, data=data,
                                 headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=8) as response:
            return response.status, response.read(65536)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(65536)
    except (urllib.error.URLError, OSError):
        return 0, b""


def probe(controller: str, node: str, test_url: str, timeout_ms: int) -> int | None:
    path = urllib.parse.quote(node, safe="")
    url = (controller.rstrip("/") + "/proxies/" + path + "/delay?url="
           + urllib.parse.quote(test_url, safe="") + "&timeout=%d" % timeout_ms)
    status, body = request("GET", url)
    if status != 200:
        return None
    try:
        value = json.loads(body).get("delay")
    except (ValueError, AttributeError):
        return None
    return value if isinstance(value, int) and value > 0 else None


def choose(groups: list[dict], scores: dict[str, float], threshold: int,
           start_group: int = 0) -> tuple[str | None, int]:
    """Return (node, group index) using strict group order and lowest score."""
    order = list(range(start_group, len(groups))) + list(range(0, min(start_group, len(groups))))
    for index in order:
        nodes = [n for n in groups[index].get("nodes") or []
                 if n in scores and scores[n] <= threshold]
        if nodes:
            return min(nodes, key=lambda n: scores[n]), index
    # Last-resort fallback: every node in every group is above the ceiling.
    if scores:
        node = min(scores, key=lambda n: scores[n])
        for index, group in enumerate(groups):
            if node in (group.get("nodes") or []):
                return node, index
        return node, -1
    return None, -1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--controller", default="http://127.0.0.1:9090")
    parser.add_argument("--priority-file", default="/tmp/mihomo/priority.json")
    parser.add_argument("--test-url", default="https://www.gstatic.com/generate_204")
    parser.add_argument("--threshold", type=int, default=800,
                        help="hard ceiling: a node above this is unhealthy for selection")
    parser.add_argument("--target", type=int, default=400,
                        help="preferred latency, reported only; never causes churn by itself")
    parser.add_argument("--interval", type=float, default=60)
    parser.add_argument("--min-hold", type=float, default=600,
                        help="minimum seconds before a latency improvement may switch")
    parser.add_argument("--improvement", type=float, default=0.30,
                        help="fractional improvement required, e.g. 0.30 = 30%%")
    parser.add_argument("--confirm", type=int, default=2,
                        help="consecutive cycles a better candidate must win")
    parser.add_argument("--fail-confirm", type=int, default=2,
                        help="consecutive failed/slow cycles before replacing current")
    parser.add_argument("--max-switches", type=int, default=4,
                        help="maximum latency/health switches in a rolling hour")
    parser.add_argument("--workers", type=int, default=12)
    parser.add_argument("--history", type=int, default=3,
                        help="samples used for a median score")
    args = parser.parse_args()

    with open(args.priority_file, encoding="utf-8") as handle:
        plan = json.load(handle)
    groups = [g for g in plan.get("groups") or []
              if isinstance(g, dict) and g.get("nodes")]
    all_nodes = [str(n) for n in plan.get("all") or []]
    if not all_nodes:
        raise SystemExit("priority file has no nodes")

    selected = None
    status, body = request("GET", args.controller.rstrip("/") + "/proxies/PRIORITY")
    if status == 200:
        try:
            selected = json.loads(body).get("now") or None
        except (ValueError, AttributeError):
            selected = None
    selected_since = time.monotonic()
    samples: dict[str, deque[int]] = {n: deque(maxlen=max(1, args.history)) for n in all_nodes}
    scores: dict[str, float] = {}
    failures: dict[str, int] = {n: 0 for n in all_nodes}
    candidate_votes = 0
    candidate_node = None
    switch_history: deque[float] = deque()
    current_group = -1
    group_failures = 0

    def switch(node: str, reason: str, delay: float | None) -> bool:
        nonlocal selected, selected_since, candidate_votes, candidate_node, current_group
        now = time.monotonic()
        # Health recovery may bypass dwell, but never the rolling switch cap.
        while switch_history and now - switch_history[0] > 3600:
            switch_history.popleft()
        if len(switch_history) >= max(1, args.max_switches):
            print("switch suppressed by hourly cap: %s (%s)" % (node, reason), file=sys.stderr, flush=True)
            return False
        status, body = request("PUT", args.controller.rstrip("/") + "/proxies/PRIORITY", {"name": node})
        if status not in (200, 204):
            print("switch failed HTTP %s %s" % (status, body[:200]), file=sys.stderr, flush=True)
            return False
        selected = node
        selected_since = now
        switch_history.append(now)
        candidate_votes = 0
        candidate_node = None
        for idx, group in enumerate(groups):
            if node in (group.get("nodes") or []):
                current_group = idx
                break
        print("%s selected %s delay=%sms reason=%s" % (
            time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), node,
            ("%.0f" % delay) if delay is not None else "?", reason), flush=True)
        return True

    while True:
        started = time.monotonic()
        results = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            futures = {pool.submit(probe, args.controller, n, args.test_url, 3000): n for n in all_nodes}
            for future in concurrent.futures.as_completed(futures):
                node = futures[future]
                try:
                    results[node] = future.result()
                except Exception:
                    results[node] = None
        for node in all_nodes:
            value = results.get(node)
            if value is None:
                failures[node] += 1
                continue
            failures[node] = 0
            samples[node].append(value)
            ordered = sorted(samples[node])
            scores[node] = float(ordered[len(ordered) // 2])
        if selected is None or selected not in all_nodes:
            node, _ = choose(groups, scores, args.threshold)
            if node:
                switch(node, "initial", scores.get(node))
            time.sleep(max(10, args.interval))
            continue
        if current_group < 0:
            for idx, group in enumerate(groups):
                if selected in (group.get("nodes") or []):
                    current_group = idx
                    break
        current_score = scores.get(selected)
        current_failed = failures.get(selected, 0) >= max(1, args.fail_confirm)
        current_slow = current_score is not None and current_score > args.threshold
        if current_failed or current_slow:
            group_failures += 1
        else:
            group_failures = 0
        if current_failed or group_failures >= max(1, args.fail_confirm):
            node, _ = choose(groups, scores, args.threshold, max(0, current_group))
            if node and node != selected:
                switch(node, "current unhealthy", scores.get(node))
            time.sleep(max(10, args.interval))
            continue
        # Normal latency path: only accept a candidate that is meaningfully
        # better for several consecutive cycles, after the dwell time.
        best_node, best_group = choose(groups, scores, args.threshold, max(0, current_group))
        # Recover a higher-priority group when it becomes healthy again.
        higher = None
        if current_group > 0:
            higher, _ = choose(groups, scores, args.threshold, 0)
        candidate = higher or best_node
        if candidate == selected:
            candidate_votes = 0
            candidate_node = None
        elif candidate is not None:
            if candidate == candidate_node:
                candidate_votes += 1
            else:
                candidate_node = candidate
                candidate_votes = 1
            current_value = current_score if current_score is not None else float("inf")
            candidate_value = scores.get(candidate, float("inf"))
            improvement_ok = (candidate_value <= current_value * (1.0 - max(0.0, args.improvement))
                              or higher is not None and higher != selected)
            held = time.monotonic() - selected_since >= args.min_hold
            if improvement_ok and candidate_votes >= max(1, args.confirm) and held:
                switch(candidate, "better latency" if higher is None else "higher priority recovered",
                       candidate_value)
        time.sleep(max(10, args.interval))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
