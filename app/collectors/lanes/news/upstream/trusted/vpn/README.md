# Country VPN proxies (taipeitimes.com via Taiwan, energymin.gov.lk via Sri Lanka)

Only these two domains are routed (see `config/vpn_proxy_routed_domains.json`). The host's own
network is NOT changed - each exit lives inside its own container and is exposed as a
localhost-only HTTP proxy (Taiwan -> 127.0.0.1:8891, Sri Lanka -> 127.0.0.1:8892).

## One-time setup (you do this - credentials never go in chat)
1. In your ExpressVPN account open the manual / OpenVPN setup page. Note the **OpenVPN username and
   password** shown there (they differ from your normal login) and download the `.ovpn` file for
   **Taiwan** and for **Sri Lanka**.
2. Save them as `vpn/taiwan.ovpn` and `vpn/srilanka.ovpn` (git-ignored).
3. Add to `.env` (git-ignored):
   ```
   EXPRESSVPN_OPENVPN_USER=your_openvpn_username
   EXPRESSVPN_OPENVPN_PASSWORD=your_openvpn_password
   ```
4. `docker compose --profile vpn up -d vpn-taiwan vpn-srilanka`
5. Check each exit really is in the right country (should print TW / LK):
   ```
   curl -s -x http://127.0.0.1:8891 https://www.cloudflare.com/cdn-cgi/trace | grep loc=
   curl -s -x http://127.0.0.1:8892 https://www.cloudflare.com/cdn-cgi/trace | grep loc=
   ```
6. Check the blocked sites open through them:
   ```
   curl -s -o /dev/null -w "%{http_code}\n" -x http://127.0.0.1:8891 https://www.taipeitimes.com/
   curl -s -o /dev/null -w "%{http_code}\n" -x http://127.0.0.1:8892 https://energymin.gov.lk/
   ```
7. Only if those work: set `"enabled": true` in `config/vpn_proxy_routed_domains.json` (no restart
   needed once the service runs the new code), then move both sites out of Cat F in
   `config/urls.json` (suggest Cat E, batch 6) so they get a real time budget.

If a site still fails through its exit, it is not an IP/country block - stop and re-diagnose.
