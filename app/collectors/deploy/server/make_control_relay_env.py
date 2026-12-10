"""Create secrets-landing/control-relay.env (the relay's own KeywordScout account) once. Prints no secret."""
import os
import secrets
import sys

out = sys.argv[1] if len(sys.argv) > 1 else "collectors/deploy/secrets-landing/control-relay.env"
if os.path.exists(out):
    print("exists, kept:", out)
    raise SystemExit(0)
pw = secrets.token_urlsafe(24)
with open(os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
    f.write(f"KS_RELAY_EMAIL=control-relay@fortress.local\nKS_RELAY_PASSWORD={pw}\n")
print("wrote", out)
