#!/usr/bin/env python3
"""Measure provisioning and deprovisioning of the deployed endpoint.

Runs N rounds against the production endpoint. Each round:

  1. confirm the endpoint is scaled to zero (no running or initializing worker)
  2. send one prompt (each round uses a different prompt) and record
     delayTime (provisioning: queue wait + worker spin-up), executionTime,
     and client wall time
  3. poll worker health until running + initializing returns to zero and
     record the elapsed time since job completion (deprovisioning; includes
     the 30 s idle window, 5 s poll resolution)

Usage: python3 scripts/benchmark_lifecycle.py [--rounds 20] [--out FILE.jsonl]
"""

import argparse
import json
import os
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REST = "https://rest.runpod.io/v1"
RUN = "https://api.runpod.ai/v2"
DEADLINE_S = 900

TOPICS = [
    "photosynthesis", "the water cycle", "binary search", "inflation",
    "plate tectonics", "TCP handshakes", "the Krebs cycle", "supply and demand",
    "neural network backpropagation", "the French Revolution", "black holes",
    "DNS resolution", "compound interest", "the immune system", "sorting algorithms",
    "ocean currents", "the printing press", "public key cryptography",
    "the doppler effect", "cellular respiration",
]


def load_env():
    env = {}
    with open(os.path.join(ROOT, ".env")) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env[k] = v.split(" #")[0].strip().strip('"').strip("'")
    return env


ENV = load_env()
KEY = ENV["RUNPOD_API_KEY"]


def http(method, url, body=None, timeout=90):
    req = urllib.request.Request(url, method=method)
    req.add_header("Authorization", f"Bearer {KEY}")
    req.add_header("Content-Type", "application/json")
    data = json.dumps(body).encode() if body is not None else None
    with urllib.request.urlopen(req, data=data, timeout=timeout) as r:
        raw = r.read()
        return json.loads(raw) if raw else {}


def endpoint_id():
    eps = http("GET", f"{REST}/endpoints")
    eps = eps.get("endpoints", eps) if isinstance(eps, dict) else eps
    for ep in eps:
        if ep["name"] == ENV["ENDPOINT_NAME"]:
            return ep["id"]
    raise SystemExit(f"no endpoint named {ENV['ENDPOINT_NAME']}")


EID = endpoint_id()


def active_workers():
    w = http("GET", f"{RUN}/{EID}/health")["workers"]
    return w["running"] + w["initializing"]


def run_round(i, gap):
    prompt = f"Explain {TOPICS[i % len(TOPICS)]} in about three sentences."
    row = {"round": i + 1, "topic": TOPICS[i % len(TOPICS)]}

    # 1. wait until scaled down, then wait out the idle window plus margin so
    # the next request is a true scale-from-zero provision, not a warm hit
    t0 = time.monotonic()
    while active_workers() > 0:
        if time.monotonic() - t0 > 600:
            row["status"] = "STUCK_ACTIVE"
            print(json.dumps(row), flush=True)
            return row
        time.sleep(5)
    time.sleep(gap)

    # 2. provision + serve
    t0 = time.monotonic()
    job = http("POST", f"{RUN}/{EID}/run",
               {"input": {"prompt": prompt, "max_new_tokens": 64, "temperature": 0}})
    jid = job["id"]
    r = job
    while r.get("status") in ("IN_QUEUE", "IN_PROGRESS", None):
        if time.monotonic() - t0 > DEADLINE_S:
            try:
                http("POST", f"{RUN}/{EID}/cancel/{jid}")
            except Exception:
                pass
            row.update(status="TIMEOUT", wall_s=round(time.monotonic() - t0, 1))
            print(json.dumps(row), flush=True)
            return row
        time.sleep(3)
        r = http("GET", f"{RUN}/{EID}/status/{jid}", timeout=60)
    out = r.get("output") or {}
    row.update(
        status=r.get("status"),
        provision_ms=r.get("delayTime"), exec_ms=r.get("executionTime"),
        wall_s=round(time.monotonic() - t0, 1),
        gpu=out.get("gpu"), worker=r.get("workerId"),
        out_tok=out.get("output_tokens"),
    )

    # 3. deprovision: time from job completion until no active worker
    t0 = time.monotonic()
    while active_workers() > 0:
        if time.monotonic() - t0 > 600:
            row["deprovision_s"] = None
            print(json.dumps(row), flush=True)
            return row
        time.sleep(5)
    row["deprovision_s"] = round(time.monotonic() - t0, 1)
    print(json.dumps(row), flush=True)
    return row


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rounds", type=int, default=20)
    ap.add_argument("--gap", type=int, default=45,
                    help="seconds to wait after scale-down before the next "
                         "prompt (0 measures closely spaced traffic instead)")
    ap.add_argument("--out", default=os.path.join(ROOT, "bench_lifecycle.jsonl"))
    args = ap.parse_args()

    open(args.out, "w").close()
    rows = []
    for i in range(args.rounds):
        row = run_round(i, args.gap)
        rows.append(row)
        with open(args.out, "a") as f:
            f.write(json.dumps(row) + "\n")

    import statistics
    ok = [r for r in rows if r.get("status") == "COMPLETED"]
    prov = sorted(r["provision_ms"] / 1000 for r in ok)
    dep = [r["deprovision_s"] for r in ok if r.get("deprovision_s")]
    def pct(v, p):
        return v[min(len(v) - 1, int(p * len(v)))] if v else None
    print("# summary", flush=True)
    print(json.dumps({
        "rounds": len(rows), "completed": len(ok),
        "timeouts": sum(1 for r in rows if r.get("status") == "TIMEOUT"),
        "provision_s": {
            "min": round(prov[0], 1) if prov else None,
            "median": round(statistics.median(prov), 1) if prov else None,
            "p90": round(pct(prov, 0.9), 1) if prov else None,
            "max": round(prov[-1], 1) if prov else None,
        },
        "deprovision_s_median": round(statistics.median(dep), 1) if dep else None,
        "gpus": sorted({r.get("gpu") for r in ok if r.get("gpu")}),
        "workers": sorted({r.get("worker") for r in ok if r.get("worker")}),
    }, indent=2), flush=True)


if __name__ == "__main__":
    main()
