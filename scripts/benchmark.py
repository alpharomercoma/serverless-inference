#!/usr/bin/env python3
"""Benchmark the deployed RunPod serverless endpoint.

Per request this records: RunPod delayTime (queue wait + worker spin-up) and
executionTime (handler runtime), the handler's own generation time and token
counts, and client wall time. Phases:

  cold  3 rounds: wait for scale to zero, send one request, measure resume
  warm  5 rounds each of short/64 and short/256 tokens, 3 rounds of long/64
  ttft  5 rounds of 1-token generations (time-to-first-token proxy:
        executionTime of a 1-token job is prefill plus one decode step)
  conc  4 simultaneous requests at workersMax=1 (serialize on one worker),
        then 4 simultaneous from zero at workersMax=3 (parallel spin-up),
        then workersMax is restored to 1

Usage:
  python3 scripts/benchmark.py [--phases cold,warm,ttft,conc] [--out FILE.jsonl]

Stdlib only. Reads .env from the repo root. Greedy decoding (temperature 0)
so repeated rounds generate identical text.
"""

import argparse
import concurrent.futures
import json
import os
import statistics
import sys
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REST = "https://rest.runpod.io/v1"
RUN = "https://api.runpod.ai/v2"

SHORT_PROMPT = "List the numbers from 1 to 200 separated by commas."
LONG_PROMPT = (
    "Summarize the following passage in detail. " +
    "The quick brown fox jumps over the lazy dog. " * 60
)


def load_env():
    env = {}
    with open(os.path.join(ROOT, ".env")) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            v = v.split(" #")[0].strip().strip('"').strip("'")
            env[k] = v
    return env


ENV = load_env()
KEY = ENV["RUNPOD_API_KEY"]
NAME = ENV["ENDPOINT_NAME"]


def http(method, url, body=None, timeout=90):
    req = urllib.request.Request(url, method=method)
    req.add_header("Authorization", f"Bearer {KEY}")
    req.add_header("Content-Type", "application/json")
    data = json.dumps(body).encode() if body is not None else None
    with urllib.request.urlopen(req, data=data, timeout=timeout) as r:
        return json.loads(r.read())


def endpoint_id():
    eps = http("GET", f"{REST}/endpoints")
    eps = eps.get("endpoints", eps) if isinstance(eps, dict) else eps
    for ep in eps:
        if ep["name"] == NAME:
            return ep["id"]
    sys.exit(f"no endpoint named {NAME}")


EID = endpoint_id()


def health():
    return http("GET", f"{RUN}/{EID}/health")["workers"]


def active_workers():
    # idle/ready count FlashBoot-cached workers that persist unbilled after
    # scale-down, so "scaled down" means no running or initializing workers.
    w = health()
    return w["running"] + w["initializing"]


def wait_zero(max_wait=300):
    t0 = time.monotonic()
    while time.monotonic() - t0 < max_wait:
        if active_workers() == 0:
            time.sleep(5)
            return time.monotonic() - t0
        time.sleep(10)
    print(f"# WARN: workers still active after {max_wait}s: {health()}", flush=True)
    return None


def infer(prompt, max_new_tokens, tag):
    payload = {"input": {"prompt": prompt, "max_new_tokens": max_new_tokens,
                         "temperature": 0}}
    t0 = time.monotonic()
    r = http("POST", f"{RUN}/{EID}/runsync", payload, timeout=600)
    while r.get("status") in ("IN_QUEUE", "IN_PROGRESS"):
        time.sleep(3)
        r = http("GET", f"{RUN}/{EID}/status/{r['id']}", timeout=60)
    wall = time.monotonic() - t0
    out = r.get("output") or {}
    row = {
        "tag": tag,
        "status": r.get("status"),
        "delay_ms": r.get("delayTime"),
        "exec_ms": r.get("executionTime"),
        "gen_s": out.get("latency_s"),
        "in_tok": out.get("input_tokens"),
        "out_tok": out.get("output_tokens"),
        "wall_s": round(wall, 2),
        "worker": r.get("workerId"),
        "prompt_chars": len(prompt),
        "max_new_tokens": max_new_tokens,
    }
    print(json.dumps(row), flush=True)
    return row


def set_workers_max(n):
    http("POST", f"{REST}/endpoints/{EID}/update", {"workersMax": n})


def phase_cold(rows):
    for i in range(3):
        waited = wait_zero()
        if waited is None:
            print(f"# cold round {i+1} skipped: no scale-down", flush=True)
            continue
        print(f"# cold round {i+1}: scaled to zero after {waited:.0f}s wait", flush=True)
        rows.append(infer(SHORT_PROMPT, 64, f"cold-{i+1}"))


def phase_warm(rows):
    rows.append(infer(SHORT_PROMPT, 8, "prime"))
    for i in range(5):
        rows.append(infer(SHORT_PROMPT, 64, f"warm-short64-{i+1}"))
    for i in range(5):
        rows.append(infer(SHORT_PROMPT, 256, f"warm-short256-{i+1}"))
    for i in range(3):
        rows.append(infer(LONG_PROMPT, 64, f"warm-long64-{i+1}"))


def phase_ttft(rows):
    for i in range(5):
        rows.append(infer(SHORT_PROMPT, 1, f"ttft-{i+1}"))


def phase_conc(rows):
    # A: 4 simultaneous on one warm worker (workersMax=1): requests serialize.
    rows.append(infer(SHORT_PROMPT, 8, "conc-prime"))
    t0 = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(infer, SHORT_PROMPT, 64, f"conc1x4-{i+1}") for i in range(4)]
        rows.extend(f.result() for f in futs)
    print(f"# conc workersMax=1 batch wall: {time.monotonic()-t0:.1f}s", flush=True)

    # B: 4 simultaneous from zero at workersMax=3: parallel spin-up.
    set_workers_max(3)
    try:
        waited = wait_zero()
        if waited is None:
            print("# conc workersMax=3 leg skipped: no scale-down", flush=True)
            return
        print(f"# scaled to zero after {waited:.0f}s; workersMax=3", flush=True)
        t0 = time.monotonic()
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
            futs = [ex.submit(infer, SHORT_PROMPT, 64, f"conc3x4-{i+1}") for i in range(4)]
            rows.extend(f.result() for f in futs)
        print(f"# conc workersMax=3 batch wall: {time.monotonic()-t0:.1f}s", flush=True)
    finally:
        set_workers_max(1)
        print("# workersMax restored to 1", flush=True)


def summarize(rows):
    def agg(tags):
        sel = [r for r in rows if r["tag"].startswith(tags) and r["status"] == "COMPLETED"]
        if not sel:
            return None
        d = [r["delay_ms"] for r in sel]
        e = [r["exec_ms"] for r in sel]
        tps = [r["out_tok"] / r["gen_s"] for r in sel if r.get("gen_s")]
        return {
            "n": len(sel),
            "delay_ms_median": round(statistics.median(d)),
            "delay_ms_min": min(d), "delay_ms_max": max(d),
            "exec_ms_median": round(statistics.median(e)),
            "tok_per_s_median": round(statistics.median(tps), 1) if tps else None,
        }
    for group in ("cold", "warm-short64", "warm-short256", "warm-long64",
                  "ttft", "conc1x4", "conc3x4"):
        print(f"## {group}: {json.dumps(agg(group))}", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--phases", default="cold,warm,ttft,conc")
    ap.add_argument("--out", default=os.path.join(ROOT, "bench_results.jsonl"))
    args = ap.parse_args()

    rows = []

    class Recorder(list):
        def append(self, row):  # persist each row as it lands so a crash loses nothing
            super().append(row)
            with open(args.out, "a") as f:
                f.write(json.dumps(row) + "\n")

        def extend(self, it):
            for r in it:
                self.append(r)

    rows = Recorder()
    open(args.out, "w").close()
    phases = args.phases.split(",")
    t0 = time.monotonic()
    for name in phases:
        print(f"# phase: {name}", flush=True)
        {"cold": phase_cold, "warm": phase_warm,
         "ttft": phase_ttft, "conc": phase_conc}[name](rows)

    print(f"# done in {time.monotonic()-t0:.0f}s, {len(rows)} rows -> {args.out}", flush=True)
    summarize(rows)


if __name__ == "__main__":
    main()
