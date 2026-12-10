# How to run Fotress SNSF (local)

Login fails with a network/proxy error when the **backend is not running**.
The most common cause: starting `uvicorn` **without activating** `backend/.venv`.

That installs nothing from `requirements.txt` into your command, so the process
crashes on import (e.g. `ModuleNotFoundError: No module named 'opentelemetry'`)
and Vite’s `/api/auth/login` proxy gets `ECONNREFUSED 127.0.0.1:8300`.

## One-time setup

```bash
# Frontend (repo root)
cd /home/narayan/projects/ntxx/Fotress_SNSF
npm install --legacy-peer-deps

# Backend
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install --no-deps -e vendor/yukta

# If vendor/yukta is missing:
# git clone https://github.com/VCoder4646/yukta.git vendor/yukta
```

Ensure `backend/.env` exists (copy from a template / ops handoff). Login uses
accounts in Postgres (`app_users`). First admin can be seeded from:

- `AUTH_BOOTSTRAP_ADMIN_USERNAME`
- `AUTH_BOOTSTRAP_ADMIN_PASSWORD`

## Every time you develop (two terminals)

### Terminal 1 — backend (required for login)

```bash
cd /home/narayan/projects/ntxx/Fotress_SNSF/backend
source .venv/bin/activate          # REQUIRED — do not skip
uvicorn unified_api:app --host 0.0.0.0 --port 8300 --reload
```

Or without activating, call the venv binary directly:

```bash
cd /home/narayan/projects/ntxx/Fotress_SNSF/backend
.venv/bin/uvicorn unified_api:app --host 0.0.0.0 --port 8300 --reload
```

**Check it actually started:**

```bash
curl -s http://127.0.0.1:8300/health
```

You should get JSON, not a connection error. In the uvicorn terminal you must
see something like `Application startup complete` — not a traceback.

### Terminal 2 — frontend

```bash
cd /home/narayan/projects/ntxx/Fotress_SNSF
npm run dev
```

Open http://localhost:3000/ and sign in.

Default API proxy target is `http://localhost:8300` (`vite.config.js`).
Override with `VITE_API_TARGET` only if the backend runs elsewhere.

## Quick health checklist when login fails

1. Is port 8300 listening?  
   `curl -s http://127.0.0.1:8300/health`
2. Did you activate `.venv`?  
   `which uvicorn` should be `.../backend/.venv/bin/uvicorn`, **not** `~/.local/bin/uvicorn`.
3. Frontend terminal showing `http proxy error: /api/auth/login` + `ECONNREFUSED`?  
   Backend is down or crashed — fix terminal 1 first.
4. Backend traceback mentioning `opentelemetry` / other missing modules?  
   You are on system Python. Activate `.venv` and restart.

## Wrong vs right

| Wrong | Right |
|---|---|
| `cd backend && uvicorn unified_api:app ...` (no venv) | `source .venv/bin/activate` then `uvicorn ...` |
| `uvicorn app.api:app ...` (social-only entry) | `uvicorn unified_api:app ...` (auth + all backends) |
| Only `npm run dev` | Frontend **and** backend both running |

## Optional helper

```bash
cd backend
./run_dev.sh
```

That script always uses `.venv` so you cannot accidentally hit system uvicorn.


# Terminal A (backend):
cd C:\Fotress_SNSF\backend
.\.venv\Scripts\Activate.ps1
uvicorn unified_api:app --host 0.0.0.0 --port 8300 --reload   # dispatcher for all 7 backends; picks up your new .env on this start

# Terminal B (frontend):
cd C:\Fotress_SNSF
npm run dev  