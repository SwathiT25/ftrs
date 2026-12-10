#!/usr/bin/env bash
# "Who can reach the internet?" for the lead: every container of this host, tested live, one table + an HTML page.
# Expected: crawlers reach the internet ONLY through the gateway and ONLY sites on their allow-list; the app (backend,
# frontend) reaches nothing; its one relay (links) forwards only a fixed list (shown). Runs on either host (or both on one
# machine): it tests the containers that exist here. Read-only: it only opens connections.
# usage: bash collectors/deploy/server/internet_proof.sh [output.html]
set -u
OUT=${1:-internet-proof.html}; rows=""; pass=0; fail=0
has() { docker ps --format '{{.Names}}' | grep -qx "$1"; }
row() {  # side container test expected(reach|blocked) result(reach|blocked) note
  local ok; [ "$4" = "$5" ] && ok=1 || ok=0; [ $ok = 1 ] && pass=$((pass+1)) || fail=$((fail+1))
  printf '  %-4s %-8s %-26s %-52s %-8s %s\n' "$([ $ok = 1 ] && echo PASS || echo FAIL)" "$1" "$2" "$3" "$(echo "$5" | tr a-z A-Z)" "$6"
  rows="$rows<tr class=\"$([ $ok = 1 ] && echo ok || echo bad)\"><td>$1</td><td><code>$2</code></td><td>$3</td><td class=\"$5\">$( [ "$5" = reach ] && echo 'reaches' || echo 'blocked')</td><td>$6</td></tr>"
}
curl_in()  { docker exec "$1" curl -s --max-time 8 -o /dev/null -w '%{http_code}' "${@:2}" 2>/dev/null; }
py_in()    { docker exec "$1" python -c "import urllib.request; urllib.request.urlopen('$2', timeout=6)" >/dev/null 2>&1; }

echo "== who can reach the internet (live, $(date '+%d/%m/%Y %H:%M'))"
# ---- crawler side ----
for c in fc-shadow-news-1 fc-shadow-adsb-1 fc-shadow-social-1; do
  has "$c" || continue
  code=$(curl_in "$c" https://www.google.com); [ "$code" = 000 ] && r=blocked || r=reach
  row crawler "$c" "direct to https://www.google.com (no gateway)" blocked "$r" "no route around the gateway"
done
if has fc-shadow-adsb-1; then
  code=$(docker exec fc-shadow-adsb-1 curl -s --max-time 20 -o /dev/null -w '%{http_connect}' -x http://egress:3128 https://opensky-network.org/ 2>/dev/null)   # 200 = the gateway opened the tunnel
  [ "$code" = 200 ] && r=reach || r=blocked
  row crawler fc-shadow-adsb-1 "via the gateway to opensky-network.org (allow-listed)" reach "$r" "its job: collect ADS-B data"
  why=$(docker exec fc-shadow-adsb-1 curl -sv --max-time 8 -o /dev/null -x http://egress:3128 https://www.google.com 2>&1 | tr -d '\r' | sed -n 's/^< [Xx]-[Ff]ortress-[Dd]eny: //p' | head -1)
  [ -n "$why" ] && r=blocked || r=reach
  row crawler fc-shadow-adsb-1 "via the gateway to www.google.com (not allow-listed)" blocked "$r" "refused by the gateway: ${why:-no reason header}"
fi
if has fc-shadow-news-1; then
  code=$(docker exec fc-shadow-news-1 curl -s --max-time 20 -o /dev/null -w '%{http_connect}' -x http://egress:3131 https://data.gdeltproject.org/gdeltv2/lastupdate.txt 2>/dev/null)
  [ "$code" = 200 ] && r=reach || r=blocked
  row crawler fc-shadow-news-1 "via the gateway to data.gdeltproject.org" reach "$r" "its job: collect news"
fi
# ---- app side ----
B=$(docker ps --format '{{.Names}}' | grep -E '(fc-shadow|fortress-app)-backend-1' | head -1)
F=$(docker ps --format '{{.Names}}' | grep -E '(fc-shadow|fortress-app)-frontend-1' | head -1)
L=$(docker ps --format '{{.Names}}' | grep -E '(fc-shadow|fortress-app)-links-1' | head -1)
if [ -n "$B" ]; then
  for u in https://www.google.com https://api.planespotters.net https://fr24api.flightradar24.com https://opensky-network.org; do
    py_in "$B" "$u" && r=reach || r=blocked
    row app "$B" "to $u" blocked "$r" "the app's code knows this site; it cannot reach it"
  done
  docker exec "$B" python -c "import socket; socket.create_connection(('links', 5432), 5)" >/dev/null 2>&1 && r=reach || r=blocked
  row app "$B" "to its database (links:5432)" reach "$r" "the only thing the app reads"
fi
if [ -n "$F" ]; then
  docker exec "$F" sh -c 'wget -q -T 6 -O /dev/null https://www.google.com' >/dev/null 2>&1 && r=reach || r=blocked
  row app "$F" "to https://www.google.com" blocked "$r" "serves pages only"
fi
LCONF=""
if [ -n "$L" ]; then
  LCONF=$(MSYS_NO_PATHCONV=1 docker exec "$L" cat /etc/nginx/nginx.conf 2>/dev/null | grep -o 'listen [0-9]*; proxy_pass [^;]*' | sed 's/listen /port /; s/; proxy_pass / -> /; s/-> [$]ui/-> frontend:80   (users -> the UI, inward)/')
  echo "  relay $L forwards ONLY:"; echo "$LCONF" | sed 's/^/    /'
fi
echo "== $pass PASS, $fail FAIL"
cat > "$OUT" <<HTML
<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Who can reach the internet</title>
<style>:root{--bg:#f6f6f3;--s:#fff;--i:#1c1e22;--i2:#545a65;--l:#e3e3de;--g:#1f7a4d;--gb:#e3f3ea;--r:#b42318;--rb:#fde7e4}
@media (prefers-color-scheme: dark){:root{--bg:#111316;--s:#1a1d22;--i:#eceef1;--i2:#b3b9c3;--l:#2b2f37;--g:#4cc38a;--gb:#173326;--r:#f2786b;--rb:#3d1c19}}
body{margin:0;font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;background:var(--bg);color:var(--i)}.w{max-width:1100px;margin:auto;padding:26px 24px}
h1{font-size:24px;margin:0 0 4px}.sub{color:var(--i2);margin:0 0 16px}.big{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin:0 0 16px}
.c{background:var(--s);border:1px solid var(--l);border-radius:12px;padding:14px 16px}.c b{font-size:16px}.tw{overflow-x:auto}
table{width:100%;border-collapse:collapse;background:var(--s);border:1px solid var(--l);border-radius:12px;font-size:14px}
th,td{text-align:left;padding:9px 10px;border-bottom:1px solid var(--l)}th{font-size:12px;color:var(--i2);text-transform:uppercase}
td.reach{color:var(--g);font-weight:700}td.blocked{color:var(--r);font-weight:700}tr.bad{outline:2px solid var(--r)}code{font-size:12.5px}
pre{background:var(--s);border:1px solid var(--l);border-radius:12px;padding:12px;overflow-x:auto}@media(max-width:700px){.big{grid-template-columns:1fr}}</style></head>
<body><div class="w"><h1>Who can reach the internet</h1><p class="sub">Tested live on $(hostname), $(date '+%d/%m/%Y %H:%M'). Result: <b>$pass PASS, $fail FAIL</b>.</p>
<div class="big"><div class="c" style="border-top:4px solid var(--g)"><b>Crawlers</b><br>reach the internet only through the gateway, and only the sites on their allow-list.</div>
<div class="c" style="border-top:4px solid var(--r)"><b>The app</b><br>reaches nothing on the internet. Its only connection out is the database (and the LAN model/search services).</div></div>
<div class="tw"><table><tr><th>Side</th><th>Container</th><th>Test</th><th>Result</th><th>Why</th></tr>$rows</table></div>
<h3>The app's only relay forwards exactly this</h3><pre>${LCONF:-not on this host}</pre></div></body></html>
HTML
echo "  page: $OUT"
[ "$fail" = 0 ]
