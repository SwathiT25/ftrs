#!/bin/bash
# Resource guard for queued jobs. usage: source tools/guard.sh; wait_ok gpu <min_free_gb> | wait_ok gemma | wait_ok cpu
# Blocks (checks every 30 s) while store/resmon_status.json says the machine is stressed; never kills anything.
ST=/home/sherya/Sharan/Topic_Modelling_Event_Grouping/store/resmon_status.json
wait_ok() {
  local kind=$1 need=${2:-0}
  while true; do
    read -r bad <<<"$(python3 - "$kind" "$need" <<'PY'
import json,sys,subprocess
kind,need=sys.argv[1],float(sys.argv[2])
try: d=json.load(open("/home/sherya/Sharan/Topic_Modelling_Event_Grouping/store/resmon_status.json")); f=d.get("flags",{})
except Exception: print("nostatus"); sys.exit()
why=[]
if f.get("ram_low") or d.get("ram_avail_gb",99)<6: why.append("ram_low")
if f.get("disk_low"): why.append("disk_low")
if d.get("load1",0)>20: why.append("load")
if kind=="gemma" and f.get("gemma_pressure"): why.append("gemma_pressure")
if kind=="gpu":
    free=d.get("gpu_total_gb",32)-d.get("gpu_used_gb",0)
    if f.get("gpu_full") or free<need: why.append(f"gpu_free_{free:.0f}GB")
print(",".join(why) if why else "ok")
PY
)"
    [ "$bad" = "ok" ] && return 0
    echo "[guard $(date +%H:%M)] waiting: $bad"; sleep 30
  done
}
