# Secrets at rest: SOPS + age, one key per zone

Plan 15 decision: deploy secrets are stored **encrypted** in git and decrypted only on the host that needs them, into a
tmpfs, at start. Today they are plain files on a tmpfs that someone copied by hand.

## Keys (age)

| Key | Held by | Can decrypt |
|---|---|---|
| `crawler` | the crawler-zone host (file readable by root only) | `crawler/*` only |
| `app` | the app-zone host | `app/*` only |
| `ops` (recovery) | DevOps, offline (two people) | everything; used to re-key |

A crawler host therefore **cannot** read an app-zone secret (SMTP, the app DB, the owner tokens), even with full access
to this repository. The public halves (recipients) go in `.sops.yaml`; the private halves never enter git.

## Use

```bash
# once per site: keys (private halves stay where they are made)
./sops.sh keygen crawler   # -> keys/crawler.txt (gitignored), prints the public recipient
./sops.sh keygen app
./sops.sh keygen ops       # move keys/ops.txt offline afterwards
# put the three public recipients in .sops.yaml (copy .sops.yaml.example)

./sops.sh encrypt crawler path/to/landing-pg.env      # -> crawler/landing-pg.env (encrypted, commit it)
./sops.sh decrypt crawler /run/fortress-secrets       # on the crawler host, at start: plain files, mode 600, tmpfs
```

The collectors compose already takes its secret directory from `FC_SECRETS_PATH`, so pointing it at the decrypted
tmpfs is the only change: `FC_SECRETS_PATH=/run/fortress-secrets docker compose ...`.

Rotation: change the plain value, `encrypt` again, commit. Re-key (a host key leaked): new key, `./sops.sh rekey <zone>`.
`sops.sh` uses the `sops` binary when installed, otherwise the pinned image `ghcr.io/getsops/sops:v3.9.4-alpine`.
