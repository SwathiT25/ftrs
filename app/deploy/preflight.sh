#!/usr/bin/env bash
# Read-only checks to run on the NEW server BEFORE the install (deploy/PROD_DEPLOY.md, step 2). Changes nothing, prints no secret.
#   bash deploy/preflight.sh                 # tools, disk, memory, free ports, LAN reachability
#   SKIP_NET=1 bash deploy/preflight.sh      # tools / disk / ports only (no network connects)
# Exit code = number of FAIL lines. WARN lines are things the stack can live without or that depend on what you run.
set -uo pipefail
fail=0; warn=0
ok()   { printf '  ok    %s\n' "$*"; }
bad()  { printf '  FAIL  %s\n' "$*"; fail=$((fail + 1)); }
wrn()  { printf '  warn  %s\n' "$*"; warn=$((warn + 1)); }
ver_ge() { [ "$(printf '%s\n%s\n' "$2" "$1" | sort -V | head -1)" = "$2" ]; }   # ver_ge have need

echo "== tools"
if command -v docker >/dev/null 2>&1; then
  v=$(docker version -f '{{.Server.Version}}' 2>/dev/null || true)
  if [ -z "$v" ]; then bad "docker is installed but this user cannot talk to the daemon (add the user to the docker group, log in again)"
  elif ver_ge "$v" 27.0; then ok "docker $v"; else bad "docker $v is older than 27"; fi
  c=$(docker compose version --short 2>/dev/null || true)
  if [ -z "$c" ]; then bad "docker compose plugin missing"; elif ver_ge "${c#v}" 2.30; then ok "docker compose $c"; else bad "docker compose $c is older than 2.30 (needs --build-context)"; fi
  docker buildx version >/dev/null 2>&1 && ok "docker buildx" || wrn "docker buildx not found (BuildKit is the default builder in docker 27+, usually fine)"
else bad "docker not installed"; fi
command -v python3 >/dev/null && { p=$(python3 -c 'import sys;print("%d.%d"%sys.version_info[:2])'); ver_ge "$p" 3.10 && ok "python3 $p" || bad "python3 $p is older than 3.10"; } || bad "python3 missing"
python3 -c 'import venv, ensurepip' 2>/dev/null && ok "python3 venv (the kit scheduler and GTM create virtualenvs)" || wrn "python3-venv missing: apt install python3-venv"
for t in rsync unzip curl openssl; do command -v "$t" >/dev/null && ok "$t" || wrn "$t missing (rsync / unzip are needed by deploy/siblings.sh and the hand-off zip)"; done
command -v git >/dev/null && ok "git" || bad "git missing"
if command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi -L >/dev/null 2>&1; then ok "NVIDIA GPU: $(nvidia-smi -L | head -1 | cut -d'(' -f1)"; else wrn "no NVIDIA GPU: only the EVG worker and the GPU NER image need one (the stack runs without them)"; fi

echo "== machine"
free_gb=$(df -BG --output=avail "${FORTRESS_ROOT:-$HOME}" 2>/dev/null | tail -1 | tr -dc '0-9')
[ "${free_gb:-0}" -ge 150 ] && ok "free disk ${free_gb} GB at ${FORTRESS_ROOT:-$HOME}" || wrn "free disk ${free_gb:-?} GB at ${FORTRESS_ROOT:-$HOME} (images ~20 GB, landing DB grows, plan >= 150 GB)"
mem_gb=$(awk '/MemTotal/ {printf "%d", $2/1048576}' /proc/meminfo); [ "$mem_gb" -ge 32 ] && ok "RAM ${mem_gb} GB" || wrn "RAM ${mem_gb} GB (the full stack was sized for 64 GB+)"
[ "$(sysctl -n vm.max_map_count 2>/dev/null || echo 0)" -ge 262144 ] && ok "vm.max_map_count ok for OpenSearch" || wrn "vm.max_map_count < 262144: sudo sysctl -w vm.max_map_count=262144 (and keep it in /etc/sysctl.d/)"

echo "== ports this stack publishes (should be free on a new server)"
for p in 8301 5432 15432 19200 18048 8020 8199 8091 8396 8310 3000; do
  if (ss -ltn 2>/dev/null || netstat -ltn 2>/dev/null) | awk '{print $4}' | grep -Eq "[:.]$p\$"; then wrn "port $p is already in use"; else ok "port $p free"; fi
done

if [ "${SKIP_NET:-0}" = 1 ]; then echo "== network: skipped"; else
  echo "== LAN services the stack calls (TCP connect only, 3 s; nothing is sent)"
  chk() {  # host port purpose [required]
    if timeout 3 bash -c "exec 3<>/dev/tcp/$1/$2" 2>/dev/null; then ok "$1:$2  $3"; elif [ "${4:-}" = req ]; then bad "$1:$2  $3 - unreachable"; else wrn "$1:$2  $3 - unreachable (that feature will not work)"; fi
  }
  chk 192.168.200.22 11450 "bge-m3 embeddings (indexing + search)" req
  chk 192.168.200.22 11451 "bge-reranker (chat reranking)" req
  chk 10.10.180.241 30004  "Gemma LLM (chat, summaries, translation fallback)" req
  chk 10.10.180.68 8200    "IndicTrans2 translation"
  chk 10.10.180.68 8790    "NER service"
  chk 192.168.200.23 8791  "language-ID service"
  chk 192.168.200.23 8792  "sentiment service"
  chk 192.168.200.23 8772  "factcheck reranker"
  chk 10.10.180.241 8771   "propaganda encoder"
  chk 10.10.180.241 8091   "map tile server"
  chk 10.10.180.51 445     "NAS (CIFS) for tiles and satellite imagery"
  echo "== internet (only needed for image builds: pip, npm, Docker Hub, GitHub, Hugging Face)"
  for h in registry-1.docker.io pypi.org registry.npmjs.org github.com huggingface.co; do
    timeout 5 bash -c "exec 3<>/dev/tcp/$h/443" 2>/dev/null && ok "$h:443" || wrn "$h:443 unreachable (use images.sh pull/load instead of build)"
  done
fi
echo; echo "preflight: $fail FAIL, $warn warn"; exit "$fail"
