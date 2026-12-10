# Social Monitoring Dashboard

## Overview

This project contains the backend and frontend for the Social Monitoring Dashboard.

The dashboard provides monitoring, configuration, operational logging, pipeline monitoring and analytics for multiple social media platforms.

### Current Platforms

- YouTube, LinkedIn, Snapchat - Complete (reference implementations: dashboard, configuration management, statistics, logging and dedicated pipeline run monitoring implemented.)
- Instagram, Facebook, Telegram, WhatsApp, Reddit, Pinterest - Complete (same architecture as above, plus authentication and email/in-app alerting.)
- X/Twitter - Not yet integrated; scraper code only, under `social_media/twitter/`.

The dashboard requires logging in (see [Authentication](#authentication) below) and can email pipeline-failure alerts (see [Alerts & Notifications](#alerts--notifications) below).

---

# Project Structure

```
Social_Monitoring/
│
├── backend/
│   ├── routers/
│   ├── services/
│   ├── models/
│   ├── utils/
│   ├── requirements.txt
│   └── main.py
│
├── frontend/
│   ├── src/
│   ├── package.json
│   └── ...
│
├── social_media/
│   ├── youtube/
│   ├── linkedin/
│   └── ...
│
└── README.md
```

---

# Prerequisites

## Python

Install:

- Python **3.14.x**

Verify installation:

```bash
python --version
```

Expected output:

```
Python 3.14.x
```

---

## Node.js

The frontend requires Node.js.

Download and install the latest LTS version from:

https://nodejs.org/

Verify installation:

```bash
node -v
npm -v
```

---

# Backend Setup

## 1. Create Virtual Environment

From the project root:

```bash
python -m venv venv
```

---

## 2. Activate Virtual Environment

### Windows

```bash
venv\Scripts\activate
```

### Linux / Mac

```bash
source venv/bin/activate
```

---

## 3. Install Backend Dependencies

Navigate to the backend folder:

```bash
cd backend
```

Install all dependencies:

```bash
pip install -r requirements.txt
```

---

## 4. Configure Environment

Create the required `.env` file inside the backend folder (`backend/.env` — this is the only `.env` the backend reads).

Configure the following:

- **Database**: `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT`, `DB_NAME`, according to your local/server environment.
- **Authentication**: `JWT_SECRET_KEY` (any long random string), `BOOTSTRAP_ADMIN_EMAIL` / `BOOTSTRAP_ADMIN_PASSWORD` (creates the first admin user the first time the app starts against an empty `users` table), `AUTH_ENFORCED=true`.
- **Alerts** (optional): `ALERT_EMAIL_ENABLED`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `ALERT_FROM_EMAIL`. See [Alerts & Notifications](#alerts--notifications) below.

See [Authentication](#authentication) below for first-login details.

---

## 5. Run Backend

From the backend folder:

```bash
uvicorn main:app --reload
```

The API will be available at:

```
http://127.0.0.1:8000
```

Swagger documentation:

```
http://127.0.0.1:8000/docs
```

---

# Frontend Setup

Open another terminal.

Navigate to:

```bash
cd frontend
```

Install packages:

```bash
npm install
```

Run the development server:

```bash
npm run dev
```

The frontend URL will be displayed in the terminal (typically):

```
http://localhost:5173
```

---

# Authentication

The dashboard requires logging in. On first startup against an empty `users` table, the backend automatically creates one admin account using `BOOTSTRAP_ADMIN_EMAIL` / `BOOTSTRAP_ADMIN_PASSWORD` from `backend/.env`. Log in with those credentials, then use **Settings → Users** (admin only) to add further accounts.

`AUTH_ENFORCED=false` in `backend/.env` disables the login requirement entirely for local development — never set this in a server/production environment.

---

# Alerts & Notifications

The dashboard can email an alert whenever a pipeline run fails, and shows the same failures in the in-app notification bell regardless of email being configured.

To enable email alerts, set in `backend/.env`:

```
ALERT_EMAIL_ENABLED=true
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USER=you@gmail.com
SMTP_PASSWORD=your-app-password
ALERT_FROM_EMAIL=you@gmail.com
```

**Gmail requires an app password**, not your normal account password — generate one at https://myaccount.google.com/apppasswords (needs 2-Step Verification enabled first). Using the regular account password fails with a `534 Application-specific password required` SMTP error.

Manage recipients under **Settings → Alerts** (admin only). Alerts are polled and deduplicated automatically — the same failure is never emailed twice.

---

# Development Workflow

The backend and frontend should be run in separate terminals.

### Terminal 1

```
cd backend

venv\Scripts\activate

uvicorn main:app --reload
```

### Terminal 2

```
cd frontend

npm run dev
```

---

# Configuration Files

Platform configuration files are located inside:

```
social_media/
```

Example:

```
social_media/
    youtube/
        config/
            youtube_keywords.json
            youtube_channels.json

    linkedin/
        config/
            keywords.json
            linkedin_sources.json
```

The dashboard configuration pages update these JSON files.

---

# Important Note About the social_media Folder

The current `social_media` folder included in this repository is **only a local development copy**.

It is provided so developers can:

- test the dashboard locally
- verify configuration changes
- verify keyword/channel/source management
- verify log parsing
- test frontend/backend integration

**Changes made through the UI only modify this local copy.**

They **DO NOT** update the production files running on the server.

This is intentional.

---

# Current Development Architecture

Current workflow:

```
Dashboard UI
        │
        ▼
Backend API
        │
        ▼
Local social_media configuration
```

Production scraper code currently runs independently on the server.

---

# Future Deployment

Once all supported platform pipelines have been fully migrated, tested and stabilised locally, the deployment process will be automated.

The planned approach is:

- CI/CD pipeline
- Automatic build and validation
- Deployment to the Docker containers running on the production server
- Synchronisation of configuration changes without requiring manual file copies

This will remove the need for manually updating configuration files on the server.

---

# Current Status

### Completed

- YouTube, LinkedIn, Snapchat, Instagram, Facebook, Telegram, WhatsApp, Reddit, Pinterest dashboards
- Unified backend architecture (shared configuration, statistics, and logging services per platform)
- Dedicated per-platform pipeline run monitoring, all on one shared PostgreSQL database
- Authentication (JWT-based login, admin/user roles, route-level protection across every platform)
- Email + in-app pipeline-failure alerting
- Validated forms (react-hook-form + zod) across every platform's keyword/hashtag/profile/channel/source pages

### Pending

- X/Twitter dashboard integration
- CI/CD deployment pipeline
- Docker-based production deployment

---

# Notes

- Always use Python **3.14** for local development.
- Install backend dependencies using `backend/requirements.txt`.
- Install frontend dependencies using `npm install`.
- Keep the backend and frontend running in separate terminals.
- The `social_media` folder is for local development only and is **not** connected to the production server.
- The backend only reads `backend/.env` — not a `.env` in the project root. The frontend only reads `frontend/.env`.
- The dashboard requires logging in; see [Authentication](#authentication).