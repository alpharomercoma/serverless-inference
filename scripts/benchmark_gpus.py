#!/usr/bin/env python3
"""Race RunPod serverless GPU tiers for cold-start TTFT and reliability.

Creates one temporary endpoint per GPU tier (same image and model as
production), then per tier, sequentially:

  pull   1 request on the fresh endpoint (worker provisioning + image pull)
  cold   4 rounds: wait for scale-down, request, measure delayTime
  warm   3 requests inside the idle window
  ttft   3 one-token requests inside the idle window

Tiers run in parallel with each other. Requests that wait longer than
DEADLINE_S are cancelled and recorded as timeouts. Temporary endpoints and
templates are deleted at the end. The production endpoint is not touched.

Usage: python3 scripts/benchmark_gpus.py [--rounds 4] [--out FILE.jsonl]
"""

import argparse
import concurrent.futures
import json
import os
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REST = "https://rest.runpod.io/v1"
RUN = "https://api.runpod.ai/v2"
DEADLINE_S = 900
PROMPT = "List the numbers from 1 to 200 separated by commas."

TIERS = {
    "pro-24gb": ["NVIDIA GeForce RTX 4090"],
    "std-24gb": ["NVIDIA L4", "NVIDIA RTX A5000", "NVIDIA GeForce RTX 3090"],
    "std-16gb": ["NVIDIA RTX A4000", "NVIDIA RTX A4500",
                 "NVIDIA RTX 4000 Ada Generation", "NVIDIA RTX 2000 Ada Generation"],
}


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
IMAGE = f"docker.io/{ENV['DOCKERHUB_USERNAME']}/{ENV['IMAGE_REPO']}:{ENV['IMAGE_TAG']}"


def http(method, url, body=None, timeout=90):
    req = urllib.request.Request(url, method=method)
    req.add_header("Authorization", f"Bearer {KEY}")
    req.add_header("Content-Type", "application/json")
    data = json.dumps(body).encode() if body is not None else None
    with urllib.request.urlopen(req, data=data, timeout=timeout) as r:
        raw = r.read()
        return json.loads(raw) if raw else {}


def log(msg):
    print(msg, flush=True)


def create_stack(tier, gpus):
    name = f"{ENV['ENDPOINT_NAME']}-bench-{tier}"
    tpl = http("POST", f"{REST}/templates", {
        "name": f"{name}-template", "imageName": IMAGE, "isServerless": True,
        "containerDiskInGb": int(ENV.get("CONTAINER_DISK_GB", "40")),
        "env": {"MODEL_ID": ENV["MODEL_ID"]},
    })
    ep = http("POST", f"{REST}/endpoints", {
        "name": name, "templateId": tpl["id"], "computeType": "GPU",
        "gpuTypeIds": gpus, "gpuCount": 1, "workersMin": 0, "workersMax": 1,
        "idleTimeout": 30, "flashboot": True,
        "scalerType": "QUEUE_DELAY", "scalerValue": 4,
        "executionTimeoutMs": 600000,
    })
    return ep["id"], tpl["id"]


def delete_stack(eid, tid):
    for method, path in (("DELETE", f"{REST}/endpoints/{eid}"),
                         ("DELETE", f"{REST}/templates/{tid}")):
        try:
            http(method, path)
        except Exception as e:
            log(f"# WARN cleanup {path}: {e}")


def active_workers(eid):
    w = http("GET", f"{RUN}/{eid}/health")["workers"]
    return w["running"] + w["initializing"]


def wait_scaledown(eid, max_wait=300):
    t0 = time.monotonic()
    while time.monotonic() - t0 < max_wait:
        if active_workers(eid) == 0:
            time.sleep(5)
            return True
        time.sleep(10)
    return False


def infer(eid, tier, tag, max_new_tokens=64):
    payload = {"input": {"prompt": PROMPT, "max_new_tokens": max_new_tokens,
                         "temperature": 0}}
    t0 = time.monotonic()
    job = http("POST", f"{RUN}/{eid}/run", payload)
    jid = job["id"]
    r = job
    while r.get("status") in ("IN_QUEUE", "IN_PROGRESS", None):
        if time.monotonic() - t0 > DEADLINE_S:
            try:
                http("POST", f"{RUN}/{eid}/cancel/{jid}")
            except Exception:
                pass
            row = {"tier": tier, "tag": tag, "status": "TIMEOUT",
                   "wall_s": round(time.monotonic() - t0, 1)}
            log(json.dumps(row))
            return row
        time.sleep(3)
        r = http("GET", f"{RUN}/{eid}/status/{jid}", timeout=60)
    out = r.get("output") or {}
    row = {
        "tier": tier, "tag": tag, "status": r.get("status"),
        "delay_ms": r.get("delayTime"), "exec_ms": r.get("executionTime"),
        "gen_s": out.get("latency_s"), "out_tok": out.get("output_tokens"),
        "gpu": out.get("gpu"), "worker": r.get("workerId"),
        "wall_s": round(time.monotonic() - t0, 1),
    }
    log(json.dumps(row))
    return row


def run_tier(tier, gpus, rounds):
    rows = []
    eid, tid = create_stack(tier, gpus)
    log(f"# {tier}: endpoint {eid}")
    try:
        rows.append(infer(eid, tier, "pull"))
        for i in range(rounds):
            if not wait_scaledown(eid):
                log(f"# {tier}: cold-{i+1} skipped, no scale-down")
                continue
            rows.append(infer(eid, tier, f"cold-{i+1}"))
        for i in range(3):
            rows.append(infer(eid, tier, f"warm-{i+1}"))
        for i in range(3):
            rows.append(infer(eid, tier, f"ttft-{i+1}", max_new_tokens=1))
    finally:
        delete_stack(eid, tid)
        log(f"# {tier}: cleaned up")
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rounds", type=int, default=4)
    ap.add_argument("--out", default=os.path.join(ROOT, "bench_gpus.jsonl"))
    args = ap.parse_args()

    all_rows = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(TIERS)) as ex:
        futs = {ex.submit(run_tier, t, g, args.rounds): t for t, g in TIERS.items()}
        for f in concurrent.futures.as_completed(futs):
            try:
                all_rows.extend(f.result())
            except Exception as e:
                log(f"# ERROR tier {futs[f]}: {e}")

    with open(args.out, "w") as fh:
        for r in all_rows:
            fh.write(json.dumps(r) + "\n")

    import statistics
    log("# summary")
    for tier in TIERS:
        sel = [r for r in all_rows if r["tier"] == tier]
        cold = [r["delay_ms"] for r in sel if r["tag"].startswith("cold")
                and r["status"] == "COMPLETED"]
        warm = [r["exec_ms"] for r in sel if r["tag"].startswith("warm")
                and r["status"] == "COMPLETED"]
        ttft = [r["exec_ms"] for r in sel if r["tag"].startswith("ttft")
                and r["status"] == "COMPLETED"]
        tps = [r["out_tok"] / r["gen_s"] for r in sel
               if r["tag"].startswith("warm") and r.get("gen_s")]
        timeouts = sum(1 for r in sel if r["status"] == "TIMEOUT")
        pull = next((r for r in sel if r["tag"] == "pull"), {})
        gpu = next((r["gpu"] for r in sel if r.get("gpu")), "?")
        log(json.dumps({
            "tier": tier, "gpu_allocated": gpu,
            "pull_delay_s": round((pull.get("delay_ms") or 0) / 1000),
            "cold_delay_s": sorted(round(c / 1000, 1) for c in cold),
            "warm_exec_ms": round(statistics.median(warm)) if warm else None,
            "ttft_exec_ms": round(statistics.median(ttft)) if ttft else None,
            "tok_per_s": round(statistics.median(tps), 1) if tps else None,
            "timeouts": timeouts,
        }))


if __name__ == "__main__":
    main()
