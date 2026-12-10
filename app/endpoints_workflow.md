# OSINT & ADS-B System Endpoint Workflow Architecture

> **Status note (2026-10-03).** This document predates several changes. Verified differences:
> the dashboard at `/` is the S2 Grid (`/home` redirects there; every route needs a session);
> ADS-B is an in-tree app (`/adsb-data/*`, API under `/api/adsb`), and `proxy.cjs` is gone;
> Social Monitoring is an iframe over `/social-app/`; the backend composes seven apps
> (social, news, summarizer, S2, feedback, Social Monitoring, ADS-B); production nginx is
> published on **:8301**, not :8400; the Vite proxy defaults to `localhost:8302`, so set
> `VITE_API_TARGET=http://localhost:8300`; and `GET /api/news/recent` is unused and returns 502
> (its OpenSearch was removed on 2026-08-18). `CLAUDE.md` is the maintained reference; known
> frontend bugs are in `docs/FRONTEND_AUDIT_2026-10-03.md`.

## 1. System Architecture & Component Interactions

```mermaid
flowchart TD
    subgraph Browser ["User Browser Client"]
        UI["Main OSINT React App (Port 3000)"]
        ADS_IFRAME["ADS-B Tracking View (Iframe)"]
        GRID_IFRAME["Global Events S2 Grid View (Iframe)"]
    end

    subgraph LocalProxy ["Local Node Proxy (proxy.cjs @ Port 9171)"]
        ROUTER["API Router & Auth Bypass"]
        DB_POOL["PostgreSQL Connection Pool"]
        MOCK_NEWS["Local News JSON Data"]
        STATIC_PROXY["HttpProxy (Static Assets Forwarder)"]
    end

    subgraph RemoteInfra ["Remote Server Infrastructure"]
        PG_DB[("PostgreSQL Database\n10.10.180.241:5433\nfortress_ntxx_db")]
        REMOTE_ADS["ADS-B App Frontend\nhttp://10.10.180.241:9051"]
        REMOTE_GRID["S2 Grid App\nhttp://10.10.180.241:8130"]
    end

    UI -- "1. Fetches /api/* via Vite Proxy" --> LOCALPROXY
    ADS_IFRAME -- "2. Loads static assets & /api/*" --> LOCALPROXY
    GRID_IFRAME -- "3. Embeds directly" --> REMOTE_GRID

    ROUTER -- "Queries SQL Data" --> DB_POOL
    DB_POOL -- "TCP Port 5433" --> PG_DB
    STATIC_PROXY -- "Proxies Static HTML/JS" --> REMOTE_ADS
    ROUTER -- "Reads news.json" --> MOCK_NEWS
```

---

## 2. Complete Endpoint Routing Contract

All `/api/*` endpoints are unified through `proxy.cjs` running on `http://localhost:9171`.

### A. Authentication & Session Control (Bypassed / Mocked)
| Method | Endpoint | Description | Response Source |
|---|---|---|---|
| `GET` | `/api/auth/me` | Returns mock active admin user session | Local Proxy (`proxy.cjs`) |
| `POST` | `/api/auth/login` | Returns mock bearer token | Local Proxy (`proxy.cjs`) |
| `POST` | `/api/auth/logout` | Clears local session state | Local Proxy (`proxy.cjs`) |

### B. Live Flight Telemetry & History
| Method | Endpoint | Description | Response Source |
|---|---|---|---|
| `GET` | `/api/flights` | Live aircraft positional telemetry | PostgreSQL `tactical_flights` |
| `GET` | `/api/flights/history` | Historical flight track records | PostgreSQL `tactical_flight_history` |
| `GET` | `/api/flights/history/range` | Available date range bounds | PostgreSQL `tactical_flight_history` |
| `GET` | `/api/flights/history/search` | Aircraft search by hex/callsign/registration | PostgreSQL `tactical_flight_history` |
| `GET` | `/api/flights/{hex}/telemetry` | Time-series telemetry for a specific aircraft | PostgreSQL `tactical_flight_history` |
| `GET` | `/api/flights/{hex}/events` | Historical events for a specific aircraft | PostgreSQL `tactical_flight_history` |
| `GET` | `/api/flights/{hex}/position` | Current position for a specific aircraft | PostgreSQL `tactical_flights` |
| `GET` | `/api/flights/path?hex={hex}` | Flight trajectory coordinate array | PostgreSQL `tactical_flight_history` |
| `GET` | `/api/flights/border-zones` | Flights currently within border buffer zones | PostgreSQL `tactical_flights` |

### C. Alerts & Anomaly Intelligence
| Method | Endpoint | Description | Response Source |
|---|---|---|---|
| `GET` | `/api/alerts` | Live anomaly alerts feed | PostgreSQL `flight_anomalies` |
| `GET` | `/api/anomalies` | Filtered list of flight anomalies | PostgreSQL `flight_anomalies` |
| `GET` | `/api/anomalies/{hex}` | Anomalies specific to an ICAO hex code | PostgreSQL `flight_anomalies` |
| `GET` | `/api/border-events` | Spatial border zone crossing events | PostgreSQL `border_zone_events` |

### D. System Statistics & Navigation
| Method | Endpoint | Description | Response Source |
|---|---|---|---|
| `GET` | `/api/statistics` | Aggregate flight, anomaly, and history counts | PostgreSQL (Multi-table count) |
| `GET` | `/api/stats` | System KPI summary metrics | PostgreSQL (Multi-table count) |
| `GET` | `/api/statistics/countries` | Country breakdown of active aircraft | PostgreSQL `tactical_flights` |
| `GET` | `/api/airports` | Bounding-box filtered airport coordinates | PostgreSQL `master_airport_locations` |

### E. AI Engine Assistant & Chat Pipeline
| Method | Endpoint | Description | Response Source |
|---|---|---|---|
| `POST` | `/api/chat` | Main AI Intelligence chatbot pipeline | Local Proxy + Live SQL counts |
| `POST` | `/api/query` | Alternative AI query pipeline | Local Proxy + Live SQL counts |
| `GET` | `/api/chats` | Lists past conversation sessions | PostgreSQL `chat_sessions` |
| `POST` | `/api/chats/*` | Submits message in an active conversation thread | Local Proxy + Live SQL counts |

### F. OSINT News Feed
| Method | Endpoint | Description | Response Source |
|---|---|---|---|
| `GET` | `/api/news/recent` | Recent news topics and headlines | OpenSearch `gdelt-chunks` (hardcoded `10.10.180.48:9200`) — **unused; 502 since 2026-08-18** |

---

## 3. Database Table Mapping

| Table Name | Primary Record Type | Record Count |
|---|---|---|
| `tactical_flights` | Current live position state per aircraft | ~11,000+ active rows |
| `tactical_flight_history` | High-frequency historical position logs | ~386M+ rows |
| `flight_anomalies` | Flagged Squawk, altitude, or trajectory anomalies | ~33M+ rows |
| `border_zone_events` | Boundary entry/exit spatial alerts | Active events |
| `master_airport_locations` | Global airport coordinates and metadata | ~70,000+ airports |

---

## 4. UI Layout & View Switching Workflow

1. **ADS-B Data Page (`/adsb-data`)**:
   - Embedded iframe pointing to `http://localhost:9171/`
   - Static assets proxied to `http://10.10.180.241:9051/`
   - All API calls (`/api/*`) handled locally by `proxy.cjs` to bypass authentication and serve PostgreSQL data.

2. **Global Events S2 Grid**:
   - Toggled via the bottom action button in `InvestigationCenter.jsx`.
   - Embeds `http://10.10.180.241:8130/` inside the center viewport container.
   - Automatically hides both the left sidebar (**NEWS FEED**) and right sidebar (**NEWS AI ANALYST**) to provide maximum screen real estate.
   - Button dynamically changes to **"switch into home page"** to restore the 2D Map / 3D Globe view and restore the sidebars.
