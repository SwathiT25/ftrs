#!/usr/bin/env python3
"""ADS-B chatbot latency benchmark.

Sends a fixed set of 20 representative questions to the deployed ADS-B chat
endpoint (one at a time) and records time-to-first-token, total time, answer
length and errors per question, as JSON lines. Aircraft placeholders are filled
from the live API at start, so questions refer to real aircraft.

Usage:
  ADSB_BENCH_USER=... ADSB_BENCH_PASS=... \
    python3 scripts/adsb_chat_bench.py --base http://localhost:8301 --out results.jsonl

Each question is one real LLM-backed request; the full run takes several minutes.
"""
import argparse
import json
import os
import sys
import time
import urllib.request

QUESTIONS = [
    ("live_count", "How many aircraft are live right now?"),
    ("military_count", "How many military aircraft are currently tracked?"),
    ("fleet_summary", "Give me a summary of the current live fleet by category."),
    ("status_hex", "What is the status of {live_hex}?"),
    ("status_callsign", "Where is flight {live_callsign} now?"),
    ("history_hex", "Show the history of {hist_hex} over the last 24 hours."),
    ("anomalies_recent", "Which aircraft had anomalies in the last 6 hours?"),
    ("anomalies_hex", "List recorded anomalies for {anom_hex}."),
    ("pol_hex", "What is the pattern of life for {live_hex}?"),
    ("prediction_hex", "What is the predicted path of {live_hex}?"),
    ("emergency_now", "Are any aircraft squawking emergency codes right now?"),
    ("countries_now", "Which countries have the most aircraft in the air now?"),
    ("border_today", "Were there any border zone events today?"),
    ("unique_yesterday", "How many unique aircraft were seen yesterday?"),
    ("airports_24h", "Which airports had the most departures in the last 24 hours?"),
    ("registration", "Tell me about the aircraft with registration {registration}."),
    ("compare_days", "Compare military activity today versus yesterday."),
    ("foreign_military", "Are there any foreign military aircraft near the Indian border?"),
    ("hex_today", "What happened with {anom_hex} today?"),
    ("chitchat", "Hello, what can you do?"),
]


def _req(base, path, token=None, body=None, timeout=60):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    data = json.dumps(body).encode() if body is not None else None
    return urllib.request.urlopen(urllib.request.Request(base + path, data=data, headers=headers), timeout=timeout)


def _json(base, path, token):
    with _req(base, path, token) as r:
        return json.load(r)


def pick_entities(base, token):
    flights = _json(base, "/api/adsb/api/flights", token)
    rows = flights if isinstance(flights, list) else flights.get("flights", [])
    live = next((f for f in rows if (f.get("callsign") or "").strip() and f.get("hex")), rows[0] if rows else {})
    reg = next((f.get("registration") for f in rows if (f.get("registration") or "").startswith("VT")), None) \
        or next((f.get("registration") for f in rows if f.get("registration")), "VT-ABC")
    try:
        anomalies = _json(base, "/api/adsb/api/anomalies?hours=24", token)
        arows = anomalies if isinstance(anomalies, list) else anomalies.get("anomalies", [])
    except Exception:
        arows = []
    anom_hex = next((a.get("hex") for a in arows if a.get("hex")), live.get("hex"))
    return {
        "live_hex": live.get("hex", "800000"),
        "live_callsign": (live.get("callsign") or "AIC101").strip(),
        "hist_hex": anom_hex or live.get("hex", "800000"),
        "anom_hex": anom_hex or live.get("hex", "800000"),
        "registration": reg,
    }


def ask(base, token, question, timeout):
    t0 = time.time()
    first = None
    chars = 0
    error = None
    try:
        with _req(base, "/api/adsb/api/chat", token, {"message": question, "history": []}, timeout) as r:
            for raw in r:
                line = raw.decode(errors="replace").strip()
                if not line.startswith("data: "):
                    continue
                data = line[6:]
                if data == "[DONE]":
                    break
                try:
                    chunk = json.loads(data)
                except ValueError:
                    continue
                if chunk.get("error"):
                    error = str(chunk["error"])[:200]
                    break
                text = (chunk.get("choices") or [{}])[0].get("delta", {}).get("content") or ""
                if text and first is None:
                    first = time.time() - t0
                chars += len(text)
    except Exception as exc:  # timeouts, HTTP errors
        error = f"{type(exc).__name__}: {exc}"[:200]
    return {"ttft_s": round(first, 2) if first is not None else None,
            "total_s": round(time.time() - t0, 2), "answer_chars": chars, "error": error}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://localhost:8301")
    ap.add_argument("--out", required=True)
    ap.add_argument("--timeout", type=int, default=240)
    ap.add_argument("--only", help="comma-separated question ids")
    args = ap.parse_args()
    user, password = os.environ.get("ADSB_BENCH_USER"), os.environ.get("ADSB_BENCH_PASS")
    if not user or not password:
        sys.exit("set ADSB_BENCH_USER and ADSB_BENCH_PASS")
    with _req(args.base, "/api/auth/login", body={"username": user, "password": password}) as r:
        token = json.load(r)["access_token"]
    entities = pick_entities(args.base, token)
    only = set(args.only.split(",")) if args.only else None
    with open(args.out, "w") as out:
        out.write(json.dumps({"entities": entities, "started": time.strftime("%Y-%m-%dT%H:%M:%S%z")}) + "\n")
        for qid, template in QUESTIONS:
            if only and qid not in only:
                continue
            question = template.format(**entities)
            result = {"id": qid, "question": question, **ask(args.base, token, question, args.timeout)}
            out.write(json.dumps(result) + "\n")
            out.flush()
            print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
