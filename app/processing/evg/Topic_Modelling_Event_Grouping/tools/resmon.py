"""Resource monitor: every 15 s writes store/resmon_status.json (latest) and appends logs/resmon.csv.
Machine: RAM available, load, GPU memory/util, disk free.  Gemma (sglang): running/queued requests, KV token usage, gen throughput, /v1/models latency.
Flags other jobs should obey:  ram_low (<2.5 GB avail), gpu_full (<1.5 GB free), disk_low (<20 GB), gemma_pressure (queue>2 or running>=GEMMA_SOFT_CAP).
gemma_may_scale = True only while the server has clear headroom (queue==0, running < soft cap, latency normal)."""
import json, time, os, re, subprocess, urllib.request, pathlib, shutil
ROOT = pathlib.Path(__file__).resolve().parents[1]
GEMMA = os.environ.get("GEMMA_BASE", "http://10.10.180.241:30004")
GEMMA_SOFT_CAP = 28          # of max_running_requests=40: keep >=12 slots for other users of the shared server
STATUS, CSV = ROOT / "store/resmon_status.json", ROOT / "logs/resmon.csv"


def sh(cmd):
    return subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=20).stdout


def snap():
    mem = {l.split(":")[0]: int(l.split()[1]) for l in open("/proc/meminfo")}
    g = sh("nvidia-smi --query-gpu=memory.used,memory.total,utilization.gpu --format=csv,noheader,nounits").strip().split(",")
    disk = shutil.disk_usage("/home")
    s = {"t": time.strftime("%H:%M:%S"), "ram_avail_gb": round(mem["MemAvailable"] / 1048576, 1), "swap_used_gb": round((mem["SwapTotal"] - mem["SwapFree"]) / 1048576, 1),
         "load1": round(os.getloadavg()[0], 1), "gpu_used_gb": round(int(g[0]) / 1024, 1), "gpu_total_gb": round(int(g[1]) / 1024, 1), "gpu_util": int(g[2]),
         "disk_free_gb": round(disk.free / 1e9, 1)}
    t0 = time.time()
    try:
        urllib.request.urlopen(GEMMA + "/v1/models", timeout=10).read(); s["gemma_ping_ms"] = round((time.time() - t0) * 1000)
        m = urllib.request.urlopen(GEMMA + "/metrics", timeout=10).read().decode()
        def val(name):
            r = re.search(r"^sglang:" + name + r"\{[^}]*\} ([0-9.eE+-]+)", m, re.M); return float(r.group(1)) if r else None
        s.update(gemma_running=val("num_running_reqs"), gemma_queue=val("num_queue_reqs"), gemma_kv_use=val("token_usage"), gemma_tok_s=round(val("gen_throughput") or 0))
        s["gemma_up"] = True
    except Exception as e:  # noqa: BLE001
        s.update(gemma_up=False, gemma_err=str(e)[:80])
    s["flags"] = {"ram_low": s["ram_avail_gb"] < 2.5, "gpu_full": s["gpu_total_gb"] - s["gpu_used_gb"] < 1.5, "disk_low": s["disk_free_gb"] < 20,
                  "gemma_pressure": (not s["gemma_up"]) or (s.get("gemma_queue") or 0) > 2 or (s.get("gemma_running") or 0) >= GEMMA_SOFT_CAP or s.get("gemma_ping_ms", 0) > 1500}
    s["gemma_may_scale"] = bool(s["gemma_up"] and (s.get("gemma_queue") or 0) == 0 and (s.get("gemma_running") or 0) < GEMMA_SOFT_CAP - 4 and s.get("gemma_ping_ms", 9e9) < 500)
    return s


if __name__ == "__main__":
    CSV.parent.mkdir(exist_ok=True)
    new = not CSV.exists()
    while True:
        try:
            s = snap()
            STATUS.write_text(json.dumps(s))
            with open(CSV, "a") as f:
                if new:
                    f.write("t,ram_avail_gb,load1,gpu_used_gb,gpu_util,disk_free_gb,gemma_running,gemma_queue,gemma_kv_use,gemma_tok_s,gemma_ping_ms,flags\n"); new = False
                f.write(",".join(str(s.get(k, "")) for k in ("t", "ram_avail_gb", "load1", "gpu_used_gb", "gpu_util", "disk_free_gb", "gemma_running", "gemma_queue", "gemma_kv_use", "gemma_tok_s", "gemma_ping_ms")) + "," + "|".join(k for k, v in s["flags"].items() if v) + "\n")
        except Exception as e:  # noqa: BLE001
            print("monitor error", e, flush=True)
        time.sleep(15)
