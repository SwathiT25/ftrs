# Frontend — Social Monitoring Dashboard

React + TypeScript + Vite dashboard for the Social Monitoring platform.

## Prerequisites

- Node.js 20+
- The [backend API](../backend/README.md) running (default `http://localhost:8000`)

## Setup

```bash
cd frontend
npm install
cp .env.example .env
```

`VITE_API_BASE_URL` in `.env` should point at your running backend (defaults to `http://localhost:8000`, matching the backend's default local port).

## Run

```bash
npm run dev
```

Opens at http://localhost:5173. Log in with the bootstrap admin credentials set in the backend's `.env` (see [backend/README.md](../backend/README.md)).

## Other scripts

```bash
npm run build     # type-check and build for production (output: dist/)
npm run lint       # run ESLint
npm run preview    # preview the production build locally
```
