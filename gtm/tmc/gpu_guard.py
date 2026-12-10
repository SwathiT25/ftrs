"""Guard for any GPU/CPU-heavy job on this SHARED server (an LLM service holds ~80 GB of the GPU and keeps it busy; the owner's overriding
concern is that the server must not overshoot, hang or go down). Same limits as TM_V2_Approach/benchmark/throughput_probe.py:
  * pre-flight refusal when the server is already tight;
  * hard cap on this process's GPU memory (torch per-process fraction), so an over-allocation raises OOM inside THIS process only;
  * a watchdog thread that kills the process (os._exit) when free GPU memory, host memory, GPU temperature, load or own RSS cross a limit;
  * nice 19 and few CPU threads.
"""

import os
import subprocess
import threading
import time

GIB = 2 ** 30
LIMITS = dict(gpu_cap_gib=5.5, gpu_free_preflight_gib=7.0, gpu_free_abort_gib=1.5, gpu_temp_preflight_c=88, gpu_temp_abort_c=90,
              host_avail_preflight_gib=20.0, host_avail_abort_gib=12.0, rss_abort_gib=12.0, load1_abort=40.0, cpu_threads=4)


def gpu_state():
    try:
        o = subprocess.run(["nvidia-smi", "--query-gpu=memory.free,memory.used,memory.total,temperature.gpu,utilization.gpu", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=10).stdout.strip().split(",")
        return dict(free_mib=float(o[0]), used_mib=float(o[1]), total_mib=float(o[2]), temp_c=float(o[3]), util=float(o[4]))
    except Exception:  # noqa: BLE001
        return None


def host_state():
    mem = {l.split(":")[0]: int(l.split()[1]) for l in open("/proc/meminfo").read().splitlines() if ":" in l}
    rss = int([l for l in open("/proc/self/status") if l.startswith("VmRSS")][0].split()[1])
    return dict(avail_gib=mem["MemAvailable"] * 1024 / GIB, load1=os.getloadavg()[0], rss_gib=rss * 1024 / GIB)


def trips(gpu, host, preflight, limits=LIMITS, need_gpu=True):
    t = []
    if gpu and need_gpu:
        free = gpu["free_mib"] / 1024
        if preflight and free < limits["gpu_free_preflight_gib"]:
            t.append(f"GPU free {free:.1f} GiB < {limits['gpu_free_preflight_gib']} GiB")
        if not preflight and free < limits["gpu_free_abort_gib"]:
            t.append(f"GPU free {free:.2f} GiB < {limits['gpu_free_abort_gib']} GiB")
        lim = limits["gpu_temp_preflight_c"] if preflight else limits["gpu_temp_abort_c"]
        if gpu["temp_c"] >= lim:
            t.append(f"GPU temperature {gpu['temp_c']} C >= {lim} C")
    lim = limits["host_avail_preflight_gib"] if preflight else limits["host_avail_abort_gib"]
    if host["avail_gib"] < lim:
        t.append(f"host MemAvailable {host['avail_gib']:.1f} GiB < {lim} GiB")
    if not preflight and host["load1"] > limits["load1_abort"]:
        t.append(f"load1 {host['load1']:.1f} > {limits['load1_abort']}")
    if not preflight and host["rss_gib"] > limits["rss_abort_gib"]:
        t.append(f"RSS {host['rss_gib']:.1f} GiB > {limits['rss_abort_gib']} GiB")
    return t


def start_watchdog(need_gpu=True, log=None):
    stop = threading.Event()

    def run():
        while not stop.is_set():
            bad = trips(gpu_state(), host_state(), preflight=False, need_gpu=need_gpu)
            if bad:
                if log is not None:
                    log.append(("ABORT", bad))
                print("GPU GUARD WATCHDOG ABORT:", bad, flush=True)
                os._exit(3)
            time.sleep(1)

    threading.Thread(target=run, daemon=True).start()
    return stop


def guard_device(device):
    """prepare THIS process for a heavy encode on `device`. cuda: pre-flight (raises if the server is tight), nice 19, memory cap, watchdog.
    cpu: nice 19 and a thread cap only. -> (device actually used, stop-event or None)"""
    import torch
    os.nice(19)
    torch.set_num_threads(LIMITS["cpu_threads"])
    if device != "cuda":
        return "cpu", start_watchdog(need_gpu=False)
    pre = trips(gpu_state(), host_state(), preflight=True)
    if pre or not torch.cuda.is_available():
        raise RuntimeError(f"GPU pre-flight refused: {pre or 'cuda unavailable'}")
    total = torch.cuda.get_device_properties(0).total_memory
    torch.cuda.set_per_process_memory_fraction(min(0.95, LIMITS["gpu_cap_gib"] * GIB / total), 0)
    return "cuda", start_watchdog(need_gpu=True)


def cool_down(max_wait_s=1800, pause_at=None, resume_at=None, poll_s=5, log=None, sleep=time.sleep, state=gpu_state):
    """cooperative throttle, called BETWEEN chunks of a GPU job: the shared GPU is kept hot by another service (85-89 C), so a job that only reacts
    to the watchdog gets killed at 90 C. Pause when the temperature reaches the pre-flight limit (88 C) and resume once it is 2 C lower. No limit of
    the guard is changed: the pre-flight refusal and the 90 C watchdog abort still apply. Raises if the GPU does not cool down within max_wait_s.
    -> seconds spent waiting"""
    pause_at = LIMITS["gpu_temp_preflight_c"] if pause_at is None else pause_at
    resume_at = pause_at - 2 if resume_at is None else resume_at
    g = state()
    if g is None or g["temp_c"] < pause_at:
        return 0.0
    t0 = time.time()
    while True:
        waited = time.time() - t0
        if log is not None:
            log.info("GPU at %.0f C (pause limit %d C): pausing the encode until it falls to %d C (%.0f s waited)", g["temp_c"], pause_at, resume_at, waited)
        if waited > max_wait_s:
            raise RuntimeError(f"GPU did not cool down below {resume_at} C within {max_wait_s} s (last reading {g['temp_c']} C)")
        sleep(poll_s)
        g = state()
        if g is None or g["temp_c"] <= resume_at:
            return time.time() - t0
