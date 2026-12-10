# News lane (172.30.0.12, + botasaurus .15, cloakbrowser .16): OPEN-WEB policy

GDELT hands us every article URL it lists (thousands of domains a day), and trusted-site discovery follows
search results, so a domain allow-list cannot work for this lane. The policy instead is:
- **its own gateway port, 3131** (kit profile `open-web`). Only the news lane may use it and the news lane may use
  nothing else, so news rules never reach the strict lanes (enforced in squid.conf, tested);
- ports 80/443 only, HTTP(S) via Squid (CONNECT only to 443);
- **denied**: private, loopback, link-local and CGNAT ranges, cloud metadata (169.254.169.254), every internal
  subnet (10/8, 172.16/12, 192.168/16), IP-literal URLs, and the operator blocklist `news-deny.txt`;
- **limits** (set above today's real use, so the lane works as now): the lane shares 125 MB/s (delay pool), no response
  above 50 MB, at most 4,096 connections per source (GDELT runs 1,024 workers plus keep-alive; 1,500 refused its start-up burst); tuned from the T1 data;
- **allowed**: any other public host; every request logged to `access.log` and to its own `news-access.log` (Loki);
- the scrapers keep their own per-domain limits and circuit breakers;
- reviewed weekly: top hosts, new hosts, errors, blocked requests (Grafana "egress" panel); blocklist updated from it.

Tested 01/12/2026 (tests/egress_check.sh): news allowed on 3131, refused on 3128, blocklisted domain refused;
social/adsb refused on 3131; internal and metadata addresses refused.

## Condition of the approval: nothing is lost silently

The lead approved on 01/12/2026 on one condition: no article may be missed because of these rules without it being
visible, with the reason, and retried where that makes sense. How that is met:

| What | Where |
|---|---|
| Every refusal names the rule that refused it | Squid `deny_info` -> `ERR_FC_*` in the gateway log (`err=`) and in the reply header `X-Fortress-Deny` |
| The URL that was refused, with the reason | crawler results log (GDELT `logs/gdelt_daily_scrape_<label>.jsonl`: `error = "egress_denied: ERR_FC_*"`) and the run's `Failure breakdown` line (`egress_denied:ERR_FC_*` counts) |
| Capacity refusals (`ERR_FC_MAXCONN`) | retried by the crawler in the same run, like a timeout |
| Policy refusals (blocklist, internal address, IP literal, port) | not retried blindly; the URL is never written as scraped, so it stays pending and the next run fetches it once the host is unblocked |
| A refusal never closes a site | gateway refusals do not count toward the scraper's per-domain circuit breaker |
| Size cap | the scraper's own cap (12 MB) is below the gateway's (50 MB), so the gateway cap never cuts an article today |
| Daily review | `tools/denial_report.py` (per lane: refusals by reason, class, follow-up, top hosts); the weekly review lists every policy refusal |

| Reason | Class | What happens |
|---|---|---|
| ERR_FC_MAXCONN | capacity | retried in the same run |
| ERR_FC_BLOCKLIST, ERR_FC_PRIVATE, ERR_FC_IPLITERAL, ERR_FC_BADPORT, ERR_FC_NOTALLOWED, ERR_TOO_BIG | policy | stays pending, reviewed, unblock or confirm |
| ERR_FC_WRONGPORT | config | lane bug, fix |
| ERR_DNS_FAIL, ERR_CONNECT_FAIL, ERR_READ_TIMEOUT | site | the crawler's normal retry |

Tested 01/12/2026: every refusal above reached the crawler with its reason (aiohttp `ClientHttpProxyError.headers`)
and the log; `tests/egress_check.sh` asserts the reasons (news 11/11, adsb 10/10).

Documented exception to the allow-list rule (plan 15 §5 / doc 16). Approved by the lead (verbal, relayed by the
project owner) on 01/12/2026, with the condition above. Written sign-off: ____ (lead), date: ____.
