#!/usr/bin/env bash
# Read-only OpenSearch account for the app's chats (News / Social / SATP) on the V.2 app-os (fc-preproc-app-os-1).
# Idempotent. Creates role `app_read` (read + search on full-articles*, satp*, social-posts* only) and user `app_reader`.
# The password is generated once into secrets-landing/app-os-reader.env (gitignored) and copied into backend/.env as
# RAG_OPENSEARCH_USER / RAG_OPENSEARCH_PASSWORD. No value is printed. Run from the repo root on the crawler host.
#   bash collectors/deploy/server/app_os_reader.sh            # then: recreate links (LINKS has 9200=app-os:9200) + backend
set -euo pipefail
C="${APP_OS_CONTAINER:-fc-preproc-app-os-1}"
SEC=collectors/deploy/secrets-landing
ENVF=backend/.env
[ -f "$SEC/app-os.env" ] || { echo "missing $SEC/app-os.env (admin password)"; exit 1; }
[ -f "$ENVF" ] || { echo "missing $ENVF"; exit 1; }
if [ ! -f "$SEC/app-os-reader.env" ]; then
  umask 077
  printf 'OPENSEARCH_USER=app_reader\nOPENSEARCH_PASSWORD=%s\n' "$(python3 -c 'import secrets;print("Ar1!"+secrets.token_urlsafe(24))')" > "$SEC/app-os-reader.env"
fi
ADMIN_PW=$(sed -n 's/^OPENSEARCH_INITIAL_ADMIN_PASSWORD=//p' "$SEC/app-os.env" | tr -d '"'"'")
READER_PW=$(sed -n 's/^OPENSEARCH_PASSWORD=//p' "$SEC/app-os-reader.env")
api() {  # method path body ; credentials passed through the environment, never on a command line
  A="$ADMIN_PW" docker exec -i -e A "$C" sh -c "curl -sk -o /dev/null -w '%{http_code}' -u \"admin:\$A\" -X $1 -H 'Content-Type: application/json' --data-binary @- https://localhost:9200$2" <<<"$3"; }
role='{"cluster_permissions":["cluster_composite_ops_ro"],"index_permissions":[{"index_patterns":["full-articles*","satp*","social-posts*"],"allowed_actions":["read","search","get","indices:admin/mappings/get","indices:admin/resolve/index"]}]}'
user=$(RP="$READER_PW" python3 -c 'import json,os;print(json.dumps({"password":os.environ["RP"]}))')
echo "role app_read: $(api PUT /_plugins/_security/api/roles/app_read "$role")"
echo "user app_reader: $(api PUT /_plugins/_security/api/internalusers/app_reader "$user")"
echo "mapping app_read -> app_reader: $(api PUT /_plugins/_security/api/rolesmapping/app_read '{"users":["app_reader"]}')"
RP="$READER_PW" python3 - "$ENVF" <<'EOF'
import os,re,sys
p,pw=sys.argv[1],os.environ["RP"]
want={"RAG_OPENSEARCH_URL":"https://links:9200","RAG_OPENSEARCH_VERIFY_TLS":"false","RAG_OPENSEARCH_USER":"app_reader",
      "RAG_OPENSEARCH_PASSWORD":pw,"RAG_OPENSEARCH_INDEX":"full-articles","RAG_INDEX_GRAIN":"article"}
lines=open(p).read().splitlines(); seen=set()
for i,l in enumerate(lines):
    m=re.match(r"\s*([A-Z_]+)=",l)
    if m and m.group(1) in want: lines[i]=f"{m.group(1)}={want[m.group(1)]}"; seen.add(m.group(1))
lines+= [f"{k}={v}" for k,v in want.items() if k not in seen]
open(p,"w").write("\n".join(lines)+"\n"); print("backend/.env: set", ", ".join(want))
EOF
