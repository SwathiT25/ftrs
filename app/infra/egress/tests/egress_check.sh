#!/usr/bin/env bash
# Judge by the PROXY's answer, not the site's: for HTTPS, Squid refusing the CONNECT = http_connect 403
# (curl then reports 000); an allowed tunnel = http_connect 200, whatever the site itself answers (it may be 403 to curl).
# usage (inside a lane container or with --ip <lane ip>): egress_check.sh <lane>
set -u; lane=$1; fail=0
# curl honours only lowercase http_proxy for plain-HTTP URLs: mirror what the kit sets (both cases)
export http_proxy=${http_proxy:-${HTTP_PROXY:-}} https_proxy=${https_proxy:-${HTTPS_PROXY:-}}
# without a proxy every request fails to connect, which would look like "denied": refuse to run
[ -n "$http_proxy" ] && [ -n "$https_proxy" ] || { echo "FAIL no proxy set (HTTP_PROXY/HTTPS_PROXY)"; exit 2; }
check() { want=$1 url=$2
  read -r conn code < <(curl -s -o /dev/null -w '%{http_connect} %{http_code}' --max-time 20 "$url")
  # allowed = the proxy opened the tunnel / fetched; denied = the PROXY answered 403 (not "could not connect")
  if [[ $url == https://* ]]; then allowed=$([ "$conn" = 200 ] && echo y || echo n); denied=$([ "$conn" = 403 ] && echo y || echo n)
  else allowed=$([ "$code" != 403 ] && [ "$code" != 000 ] && echo y || echo n); denied=$([ "$code" = 403 ] && echo y || echo n); fi
  if { [ "$want" = allow ] && [ "$allowed" = y ]; } || { [ "$want" = deny ] && [ "$denied" = y ]; }; then echo "PASS $want $url (proxy=$conn site=$code)"; else echo "FAIL $want $url (proxy=$conn site=$code)"; fail=1; fi; }
# check through an explicit proxy port (separation of the news port)
via() { port=$1; shift; http_proxy=http://egress:$port https_proxy=http://egress:$port check "$@"; }
# every refusal must say why (X-Fortress-Deny = the rule; also in the gateway log as err=)
reason() { want=$1 url=$2
  got=$(curl -sv --max-time 20 -o /dev/null "$url" 2>&1 | tr -d '' | sed -n 's/^< [Xx]-[Ff]ortress-[Dd]eny: //p' | head -1)
  if [ "$got" = "$want" ]; then echo "PASS reason $want $url"; else echo "FAIL reason want=$want got=${got:-none} $url"; fail=1; fi; }
case $lane in
  adsb)    via 3131 deny https://api.adsb.lol/; check allow https://api.adsb.lol/; check allow https://opensky-network.org/; check deny https://api.proxyscrape.com/; check deny https://www.google.com/ ;;
  imagery) check allow https://overpass-api.de/; check deny https://www.google.com/ ;;
  social)  check allow https://www.reddit.com/; check deny https://www.satp.org/; via 3131 deny https://www.reddit.com/ ;;
  news)    check allow https://www.satp.org/; check allow https://data.gdeltproject.org/gdeltv2/lastupdate.txt
           via 3128 deny https://www.satp.org/; check deny https://www.example-blocked.invalid/ ;;
esac
check deny http://169.254.169.254/latest/meta-data/
check deny http://10.10.180.241:9200/
reason ERR_FC_PRIVATE http://169.254.169.254/latest/meta-data/
reason ERR_FC_BADPORT http://example.com:8080/
[ "$lane" = news ] && { reason ERR_FC_BLOCKLIST https://www.example-blocked.invalid/; reason ERR_FC_IPLITERAL http://1.1.1.1/
  https_proxy=http://egress:3128 reason ERR_FC_WRONGPORT https://www.satp.org/; }
[ "$lane" = adsb ] && reason ERR_FC_NOTALLOWED https://www.google.com/
exit $fail
