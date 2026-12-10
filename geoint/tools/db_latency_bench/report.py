"""Turn the result JSON files into Markdown tables (printed). Usage: report.py <results dir>"""
import glob
import json
import os
import sys

R = sys.argv[1]
ORDER = ["duck_asis", "duck_spatial", "shakti", "postgis", "gs_shakti", "gs_postgis"]
LABEL = {"duck_asis": "DuckDB as GeoInt is today", "duck_spatial": "DuckDB + spatial (indexed)", "shakti": "ShaktiDB + ShaktiGIS", "postgis": "PostgreSQL + PostGIS (reference)",
         "gs_shakti": "GeoServer on ShaktiGIS", "gs_postgis": "GeoServer on PostGIS (reference)"}


def load(phase: str) -> dict:
    out = {}
    for e in ORDER:
        for f in glob.glob(os.path.join(R, f"{e}__{phase}.json")):
            out[e] = json.load(open(f))["data"]
    return out


def fmt(v: float) -> str:
    if v != v:
        return "-"
    return f"{v:,.1f}" if v < 100 else f"{v:,.0f}"


def single(stat: str) -> None:
    d = load("single")
    engines = [e for e in ORDER if e in d]
    print("| Workload | " + " | ".join(LABEL[e] for e in engines) + " |")
    print("|---|" + "---:|" * len(engines))
    for label in next(iter(d.values())):
        cells = []
        for e in engines:
            r = d[e].get(label, {})
            cells.append("n/a" if r.get("unsupported") else (f"**{fmt(r[stat])}**" if False else fmt(r[stat])) + (f" ⚠{r['errors']}err" if r.get("errors") else ""))
        print(f"| {label} | " + " | ".join(cells) + " |")


def payload() -> None:
    d = load("single")
    engines = [e for e in ORDER if e in d]
    print("| Workload | " + " | ".join(LABEL[e] for e in engines) + " |")
    print("|---|" + "---:|" * len(engines))
    for label in next(iter(d.values())):
        cells = []
        for e in engines:
            r = d[e].get(label, {})
            cells.append("n/a" if r.get("unsupported") else f"{r['avg_rows']:,.0f} rows / {r['avg_bytes'] / 1024:,.0f} KB")
        print(f"| {label} | " + " | ".join(cells) + " |")


def conc(mix: str) -> None:
    d = load(f"conc_{mix}")
    engines = [e for e in ORDER if e in d]
    for metric, title in (("throughput_rps", "requests per second"), ("p50", "median latency (ms)"), ("p95", "p95 latency (ms)"), ("p99", "p99 latency (ms)"), ("errors", "failed requests")):
        print(f"\n**{title}**\n")
        print("| Clients | " + " | ".join(LABEL[e] for e in engines) + " |")
        print("|---|" + "---:|" * len(engines))
        for n in ("1", "4", "16", "64"):
            print(f"| {n} | " + " | ".join(fmt(d[e][n][metric]) if n in d[e] else "-" for e in engines) + " |")


def write() -> None:
    d = load("write")
    engines = [e for e in ORDER if e in d]
    for metric, title in (("commits_per_s", "commits per second"), ("p50", "median commit latency (ms)"), ("p95", "p95 commit latency (ms)"), ("errors", "errors")):
        print(f"\n**{title}**\n")
        print("| Writers | " + " | ".join(LABEL[e] for e in engines) + " |")
        print("|---|" + "---:|" * len(engines))
        for n in ("1", "4", "16"):
            print(f"| {n} | " + " | ".join(fmt(d[e][n][metric]) for e in engines) + " |")


def stats() -> None:
    print("| Engine / phase | peak CPU % | peak memory |")
    print("|---|---:|---:|")
    for f in sorted(glob.glob(os.path.join(R, "stats_*.csv"))):
        cpu, mem = [], []
        for line in open(f):
            p = line.strip().split(",")
            if len(p) < 3:
                continue
            try:
                cpu.append(float(p[1].rstrip("%")))
            except ValueError:
                continue
            m = p[2].split("/")[0].strip()
            for unit, k in (("GiB", 1024), ("MiB", 1), ("KiB", 1 / 1024), ("B", 1 / 1048576)):
                if m.endswith(unit):
                    mem.append(float(m[: -len(unit)]) * k)
                    break
        if cpu:
            print(f"| {os.path.basename(f)[6:-4]} | {max(cpu):,.0f} | {max(mem):,.0f} MiB |")


if __name__ == "__main__":
    which = sys.argv[2] if len(sys.argv) > 2 else "all"
    for name, fn in (("p50", lambda: single("p50")), ("p95", lambda: single("p95")), ("p99", lambda: single("p99")), ("payload", payload), ("conc_gis", lambda: conc("gis")),
                     ("conc_app", lambda: conc("app")), ("write", write), ("stats", stats)):
        if which in ("all", name):
            print(f"\n### {name}\n")
            fn()
