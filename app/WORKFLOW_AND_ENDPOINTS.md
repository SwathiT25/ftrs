# Fotress SNSF — Complete Workflow & Endpoints Architecture

> **Status note (2026-10-03).** This document predates several changes. Verified differences:
> the dashboard at `/` is the S2 Grid (`/home` redirects there; every route needs a session);
> ADS-B is an in-tree app (`/adsb-data/*`, API under `/api/adsb`), and `proxy.cjs` is gone;
> Social Monitoring is an iframe over `/social-app/`; the backend composes seven apps
> (social, news, summarizer, S2, feedback, Social Monitoring, ADS-B); production nginx is
> published on **:8301**, not :8400; the Vite proxy defaults to `localhost:8302`, so set
> `VITE_API_TARGET=http://localhost:8300`; and `GET /api/news/recent` is unused and returns 502
> (its OpenSearch was removed on 2026-08-18). `CLAUDE.md` is the maintained reference; known
> frontend bugs are in `docs/FRONTEND_AUDIT_2026-10-03.md`.

**Document Version:** 1.0  
**Last Updated:** 2026-08-10

---

## 📋 Table of Contents

1. [System Architecture](#system-architecture)
2. [Complete Data Flow Workflow](#complete-data-flow-workflow)
3. [Frontend Module Structure](#frontend-module-structure)
4. [Backend API Endpoints](#backend-api-endpoints)
5. [Folder Location Map](#folder-location-map)
6. [Database Schema Mapping](#database-schema-mapping)
7. [Request/Response Examples](#requestresponse-examples)

---

## System Architecture

```
┌─────────────────────────────────────────────────────────────────┐
│                    USER BROWSER                                 │
│  React/Vite Frontend (Port 3000)                                │
│  ├─ Home Dashboard                                              │
│  ├─ Social Media Chatbot                                        │
│  ├─ News Media Intelligence                                     │
│  ├─ ADS-B Flight Tracking                                       │
│  ├─ Satellite Imagery                                           │
│  ├─ Night Light Analysis                                        │
│  ├─ Propaganda Detection                                        │
│  └─ Maritime Intelligence                                       │
└────────────────────┬────────────────────────────────────────────┘
                     │ HTTP Requests
                     │ /api/* endpoints
                     ▼
        ┌────────────────────────────┐
        │   Vite Dev Proxy (3000)    │
        │   Production Nginx (8301)  │
        └────────────┬───────────────┘
                     │
      ┌──────────────┴──────────────┐
      │                             │
      ▼                             ▼
┌─────────────────┐        ┌──────────────────┐
│ Social Backend  │        │  News Backend    │
│ Port: 8300      │        │  Port: 8300      │
│ (FastAPI)       │        │  (FastAPI)       │
│ /api/query      │        │ /api/chat        │
│ /health         │        │ /api/news/*      │
│ /api/social/*   │        │ /api/sessions/*  │
└────────┬────────┘        └────────┬─────────┘
         │                         │
         └─────────────┬───────────┘
                       │
        ┌──────────────┴──────────────┐
        │   PostgreSQL Database       │
        │   (shaktidb_social &        │
        │    shaktidb_news)           │
        └────────────────────────────┘
```

---

## Complete Data Flow Workflow

### 1️⃣ User Submits Query (Social Media Path)

```
User Types Message in ChatBot Panel
        │
        ▼
Browser sends: POST /api/query
        │ Headers: Content-Type: application/json
        │ Body: {
        │   "query": "Tell me about election fraud claims",
        │   "session_id": "uuid-or-null"
        │ }
        ▼
Vite Dev Proxy (localhost:3000) → Unified API (localhost:8300)
        │
        ▼
backend/app/api.py → POST /api/query Handler
        │
        ├─ Lookup or create Session ID (session_store.py)
        │
        ├─ Call: orchestrator.answer_query(query, session_id, debug=False)
        │
        ├─ SCOUT AGENT (agents/scout.py)
        │  ├─ Resolve conversation history (last 3 turns)
        │  ├─ Route query: "chitchat" / "listing" / "analysis"
        │  └─ Dispatch retrieval tools (13 platform-specific searches)
        │
        ├─ Retrieve Stage (retrieval/pipeline.py)
        │  ├─ FAISS vector search (data/faiss_index/)
        │  ├─ PostgreSQL full-text search (tsvector + GIN index)
        │  ├─ Reciprocal Rank Fusion
        │  ├─ Diversity filtering (platform/author caps)
        │  ├─ BGE-M3 reranking
        │  └─ Recency blending
        │
        ├─ Route Decision:
        │  │
        │  ├─ If "chitchat" → Direct answer, no LLM reasoning
        │  │
        │  ├─ If "listing" → Return structured listing of results
        │  │
        │  └─ If "analysis" → Call ANALYST AGENT
        │     ├─ agents/analyst.py
        │     ├─ Compose evidence-bounded answer
        │     ├─ Build numbered citations [1], [2], [3]...
        │     ├─ Extract notable quotes
        │     └─ Verify citation markers match evidence
        │
        ├─ Compute Volume Trend
        │  └─ tools/analytics_tools.py → daily post counts + growth_rate_pct
        │
        ▼
Return QueryResponse (200 OK)
{
  "success": true,
  "session_id": "uuid-xxx",
  "answer": "...",
  "citations": [{ "platform": "X/Twitter", "url": "...", ... }],
  "route": "analysis",
  "evidence_sufficiency": "sufficient",
  "volume_trend": { "growth_rate_pct": 15.2, "daily_counts": [...] },
  "elapsed_seconds": 93.8
}
        │
        ▼
Browser displays answer in ChatBot Panel
Save session_id for subsequent turns
```

---

### 2️⃣ User Queries News Intelligence (News Path)

```
User clicks "News Media" module or searches in News panel
        │
        ▼
Browser sends: POST /api/chat
        │ Body: {
        │   "query": "Latest India-related geopolitical events",
        │   "session_id": null (or existing)
        │ }
        ▼
backend/news_backend/main.py → Unified ASGI Router
        │
        ├─ Routes by path: /api/chat → news_backend/routers/chat.py
        │
        ├─ Call: run_rag_timed() ← Yukta Agent Pipeline
        │  ├─ Planner Agent: generate search queries
        │  ├─ Query Resolver Agent: fetch & rank results from OpenSearch
        │  ├─ Reasoning Agent: synthesize answer with India-relevance weighting
        │  └─ Sanitization: guardrails/classify & sanitize_answer
        │
        ├─ Store Turn in Database
        │  └─ news_backend/services/session_store.py
        │     → shaktidb_news.conversation_turns
        │
        ▼
Return ChatResponse (200 OK)
{
  "ok": true,
  "session_id": "uuid-yyy",
  "turn_id": "turn-zzz",
  "answer": "...",
  "citations": [{ "id": "C1", "url": "...", "title": "..." }],
  "india_relevance": { "level": "high", "weight_guidance": "80-100%" }
}
        │
        ▼
Browser displays answer with citations
```

---

### 3️⃣ User Accesses Session History

```
POST /api/social/sessions/{session_id}/history
        │ or
        │
GET /api/sessions/{session_id}/history (news)
        │
        ▼
Fetch from session_store
        │ Social: backend/app/session_store.py (in-memory sliding window)
        │ News:   backend/news_backend/services/session_store.py (Postgres)
        │
        ▼
Return array of turns (user + assistant messages)
[
  { "turn_id": "...", "role": "user", "content": "..." },
  { "turn_id": "...", "role": "assistant", "content": "...", "citations": [...] },
  ...
]
```

---

## Frontend Module Structure

### Route to Component Mapping

| Module | Route | Folder | Main Component | Purpose |
|---|---|---|---|---|
| **Home** | `/` | `src/pages/Home/` | `Home.jsx` | Global dashboard, 3D globe, live stats |
| **Social Media** | `/social-media` | `src/pages/SocialMedia/` | `SocialMedia.jsx` | Agentic RAG chatbot (Facebook, Instagram, Reddit, X, etc.) |
| **News Media** | `/news-media` | `src/pages/NewsMedia/` | `NewsMedia.jsx` | GDELT-backed intelligence with India routing |
| **ADS-B Tracking** | `/adsb-data` | `src/pages/AdsBData/` | `AdsBData.jsx` | Live aircraft tracking, border alerts |
| **Satellite Imagery** | `/satellite-imagery` | `src/pages/SatelliteImagery/` | `SatelliteImagery.jsx` | Satellite visualization |
| **Night Light Analysis** | `/night-light-satellite` | `src/pages/NightLightSatellite/` | `NightLightSatellite.jsx` | Night-light activity analysis |
| **Propaganda Detection** | `/propaganda-detection` | `src/pages/PropagandaDetection/` | `PropagandaDetection.jsx` | Misinformation detection |
| **Maritime Intelligence** | `/genai-maritime` | `src/pages/GenAIMaritime/` | `GenAIMaritime.jsx` | Maritime vessel tracking |

### Layout Components (Shared)

| Component | File | Purpose |
|---|---|---|
| App Shell | `src/layout/AppShell.jsx` | Main app container, theme provider |
| Top Bar | `src/layout/TopBar.jsx` | Title, user menu, notifications |
| Left Sidebar | `src/layout/SideNavBar.jsx` | Module navigation |
| Right Menu | `src/layout/RightMenu.jsx` | Search, filters |
| Chat Panel | `src/layout/ChatbotPanel.jsx` | AI chatbot interface (floating) |
| News Notifications | `src/layout/NewsMediaNotifications.jsx` | Alert feed |
| System Alerts | `src/layout/SystemAlerts.jsx` | Error/warning toasts |

---

## Backend API Endpoints

### Base URLs

- **Dev:** `http://localhost:8300` (backend direct)  
- **Dev (via frontend proxy):** `http://localhost:3000/api/*`  
- **Production (Docker):** `http://backend:8300` (Docker Compose)  
- **Production (Client):** `http://<host>:8301/api/*` (via nginx)

---

### 🔵 SOCIAL MEDIA ENDPOINTS

**Source:** `backend/app/api.py`  
**Database:** `shaktidb_social` (10 platform tables)

#### Health Check
```http
GET /health
```
**Response (200)**
```json
{
  "status": "ok",
  "postgres_configured": true,
  "llm_configured": true,
  "fast_model_distinct": false,
  "retrieval_batch_mode": false
}
```
**Folder:** `backend/app/`

---

#### Query Endpoint (Main Chatbot)
```http
POST /api/query
Content-Type: application/json

{
  "query": "What are trending claims about [topic]?",
  "session_id": "uuid-or-null",
  "debug": false
}
```

**Response (200 - Success)**
```json
{
  "success": true,
  "session_id": "7fb30e9f-2c9f-4b54-9639-c712172004e8",
  "answer": "Here are the key claims...",
  "citations": [
    {
      "platform": "X/Twitter",
      "author": "@username",
      "url": "https://x.com/...",
      "snippet": "...",
      "timestamp": "2026-08-09T14:30:00Z"
    }
  ],
  "route": "analysis",
  "needs_analysis": true,
  "evidence_sufficiency": "sufficient",
  "volume_trend": {
    "growth_rate_pct": 12.5,
    "daily_counts": [100, 120, 135, 155, ...]
  },
  "notable_quotes": [...],
  "elapsed_seconds": 93.8
}
```

**Response (200 - Error)**
```json
{
  "success": false,
  "session_id": "uuid-xxx",
  "stage": "scout",
  "error": "I couldn't process that question right now.",
  "error_id": "err-123456"
}
```

**Folder:** `backend/app/api.py`  
**Internal Flow:**
- `backend/app/agents/orchestrator.py` → main coordinator
- `backend/app/agents/scout.py` → routing & retrieval
- `backend/app/agents/analyst.py` → evidence synthesis
- `backend/app/retrieval/` → FAISS + Postgres FTS + rerank

---

#### Session History
```http
GET /api/social/sessions/{session_id}/history
```

**Response (200)**
```json
{
  "session_id": "uuid-xxx",
  "turns": [
    {
      "turn_id": "turn-1",
      "role": "user",
      "content": "Initial query"
    },
    {
      "turn_id": "turn-2",
      "role": "assistant",
      "content": "Answer...",
      "citations": [...]
    }
  ]
}
```

**Folder:** `backend/app/session_store.py`

---

#### Delete Session
```http
DELETE /api/social/sessions/{session_id}
```

**Response (204)** - No content  
**Folder:** `backend/app/session_store.py`

---

### 🟡 NEWS MEDIA ENDPOINTS

**Source:** `backend/news_backend/routers/`  
**Database:** `shaktidb_news`, OpenSearch backend

#### Main Chat (GDELT Intelligence)
```http
POST /api/chat
Content-Type: application/json

{
  "query": "What's happening in India's border regions?",
  "session_id": "uuid-or-null"
}
```

**Response (200)**
```json
{
  "ok": true,
  "session_id": "session-uuid",
  "turn_id": "turn-uuid",
  "answer": "According to recent GDELT data...",
  "citations": [
    {
      "id": "C1",
      "url": "https://news.source.com/article",
      "title": "Headline",
      "snippet": "Article excerpt..."
    }
  ],
  "india_relevance": {
    "level": "high",
    "weight_guidance": "80-100%"
  },
  "elapsed_ms": 2500
}
```

**Folder:** `backend/news_backend/routers/chat.py`  
**Pipeline:** `backend/rag_pipeline_updated/` (Yukta agents)

---

#### Recent News Feed

> Unused by any client and returning 502 since 2026-08-18: it queries `gdelt-chunks` on a hardcoded
> `http://10.10.180.48:9200` whose OpenSearch container was removed. Candidate for removal.

```http
GET /api/news/recent?limit=20&country=India
```

**Response (200)**
```json
{
  "count": 20,
  "topics": [
    {
      "id": "topic-1",
      "headline": "...",
      "snippet": "...",
      "url": "...",
      "source": "BBC",
      "country": "India",
      "published_at": "2026-08-10T10:00:00Z",
      "timeline": [
        {
          "date": "2026-08-10",
          "count": 245,
          "sentiment": "neutral"
        }
      ]
    }
  ]
}
```

**Query Params:**
- `limit` (1-50, default: 20)
- `country` (optional, e.g., "India")

**Folder:** `backend/news_backend/routers/news.py`

---

#### Country Coordinates
```http
POST /api/country/coordinates
Content-Type: application/json

{
  "country_name": "India"
}
```

**Response (200)**
```json
{
  "country": "India",
  "latitude": 20.5937,
  "longitude": 78.9629,
  "bounds": {
    "north": 35.5,
    "south": 8.4,
    "east": 97.25,
    "west": 68.7
  }
}
```

**Folder:** `backend/news_backend/routers/country.py`

---

#### Session History (News)
```http
GET /api/sessions/{session_id}/history
```

**Response (200)**
```json
{
  "session_id": "uuid-xxx",
  "turns": [
    {
      "turn_id": "turn-1",
      "role": "user",
      "content": "Query...",
      "timestamp": "2026-08-10T10:00:00Z"
    },
    {
      "turn_id": "turn-2",
      "role": "assistant",
      "content": "Answer...",
      "citations": [...]
    }
  ]
}
```

**Folder:** `backend/news_backend/routers/chat.py`  
**Store:** `backend/news_backend/services/session_store.py`

---

#### Turn Citations (News)
```http
GET /api/sessions/{session_id}/turns/{turn_id}/citations
```

**Response (200)**
```json
{
  "citations": [
    {
      "id": "C1",
      "url": "...",
      "title": "...",
      "snippet": "..."
    }
  ]
}
```

**Folder:** `backend/news_backend/routers/chat.py`

---

#### Delete News Session
```http
DELETE /api/sessions/{session_id}
```

**Response (204)** - No content  
**Folder:** `backend/news_backend/routers/chat.py`

---

## Folder Location Map

### Frontend Structure

```
src/
├── main.jsx                          App entry point
├── router.jsx                        Route configuration
├── App.jsx                           App component
├── App.css                           Global styles
│
├── pages/                            Module-specific pages
│   ├── Home/
│   │   └── Home.jsx
│   ├── SocialMedia/
│   │   └── SocialMedia.jsx
│   ├── NewsMedia/
│   │   └── NewsMedia.jsx
│   ├── AdsBData/
│   │   └── AdsBData.jsx
│   ├── SatelliteImagery/
│   │   └── SatelliteImagery.jsx
│   ├── NightLightSatellite/
│   │   └── NightLightSatellite.jsx
│   ├── PropagandaDetection/
│   │   └── PropagandaDetection.jsx
│   └── GenAIMaritime/
│       └── GenAIMaritime.jsx
│
├── layout/                           Shared layout components
│   ├── AppShell.jsx                 Main shell
│   ├── TopBar.jsx                   Header
│   ├── SideNavBar.jsx               Navigation
│   ├── RightMenu.jsx                Right panel
│   ├── ChatbotPanel.jsx             AI chat interface
│   ├── NewsMediaNotifications.jsx   News alerts
│   └── SystemAlerts.jsx             System notifications
│
├── components/
│   └── ui/                          Reusable UI primitives
│
└── data/
    ├── modules.js                   Module configuration
    ├── world-countries.json         Country boundaries
    └── world-land.json              Land boundaries
```

**Key File:** `src/router.jsx` - Contains all route definitions

---

### Backend Structure

```
backend/
│
├── app/                             SOCIAL MEDIA RAG Pipeline
│   ├── api.py                       POST /api/query endpoint
│   ├── config.py                    Configuration & env vars
│   ├── session_store.py             Conversation memory (in-memory)
│   ├── tracing.py                   Observability (Phoenix)
│   │
│   ├── agents/
│   │   ├── orchestrator.py          Main coordinator
│   │   ├── scout.py                 Routing & retrieval dispatch
│   │   ├── analyst.py               Evidence synthesis
│   │   ├── direct_answer.py         Listing/chitchat responses
│   │   ├── schemas.py               Pydantic models
│   │   ├── json_utils.py            JSON validation
│   │   └── citation_check.py        Citation marker verification
│   │
│   ├── retrieval/
│   │   ├── pipeline.py              Main retrieval orchestration
│   │   ├── vector_search.py         FAISS search
│   │   ├── keyword_search.py        PostgreSQL FTS
│   │   ├── fusion.py                Reciprocal Rank Fusion
│   │   ├── evidence.py              Content fetch & rerank
│   │   ├── embedding_client.py      BGE-M3 embeddings
│   │   ├── tsquery.py               Full-text query builder
│   │   └── db.py                    Postgres pooled connection
│   │
│   ├── tools/
│   │   ├── platform_tools.py        13 platform search wrappers
│   │   └── analytics_tools.py       Volume trend calculations
│   │
│   ├── ingestion/
│   │   ├── embed_ingest.py          Embedding worker
│   │   └── build_faiss_index.py     FAISS index builder
│   │
│   ├── models/
│   │   └── platforms.py             Platform schema definitions
│   │
│   └── migrations/                  SQL migrations
│
├── news_backend/                    NEWS MEDIA RAG Pipeline
│   ├── main.py                      FastAPI app + middleware
│   ├── requirements.txt             News backend dependencies
│   │
│   ├── routers/
│   │   ├── chat.py                  POST /api/chat (main endpoint)
│   │   ├── news.py                  GET /api/news/recent
│   │   └── country.py               POST /api/country/coordinates
│   │
│   ├── schemas/
│   │   └── chat.py                  Request/response models
│   │
│   ├── services/
│   │   ├── session_store.py         Postgres conversation store
│   │   ├── pipeline_service.py      RAG pipeline holder
│   │   ├── news_service.py          GDELT/OpenSearch wrapper
│   │   ├── logging_setup.py         Log configuration
│   │   ├── debug_logging.py         Debug mode setup
│   │   └── yukta_bootstrap.py       Agent framework init
│   │
│   └── migrations/
│       └── news_history.sql         Conversation history schema
│
├── rag_pipeline_updated/            RAG Agent Pipeline (Yukta)
│   ├── pipeline.py                  Main RAG flow
│   ├── planner.py                   Query planning agent
│   ├── query_resolver.py            Evidence retrieval agent
│   ├── reasoning.py                 Answer synthesis
│   ├── guardrails.py                Input sanitization
│   ├── contracts.py                 India-relevance weighting
│   ├── conversation.py              Conversation state
│   ├── memory_selector.py           Context selection
│   ├── memory_capsule.py            State capsule
│   │
│   ├── prompts/                     Agent prompt templates
│   ├── routers/                     Specialized routing logic
│   └── india_router.py              India-relevance routing
│
├── vendor/
│   └── yukta/                       Yukta agent framework (git clone)
│
├── unified_api.py                   MAIN ENTRY POINT (composes both apps)
├── requirements.txt                 Backend dependencies
├── Dockerfile                       Container image
│
└── tests/
    ├── test_api_shapes.py           Endpoint contract tests
    ├── test_guardrails.py           Sanitization tests
    ├── test_tracing.py              Observability tests
    ├── test_news_store.py           Session store tests
    └── [other tests]
```

---

## Database Schema Mapping

### Social Media Database: `shaktidb_social`

**Tables (10 platforms):**

| Table Name | Platform | Columns | Embedding | FTS Index | Query Tools |
|---|---|---|---|---|---|
| `facebook_posts` | Facebook | user_id, post_text, timestamp, ... | ✓ (1024-dim BGE-M3) | ✓ (tsvector) | `get_facebook_posts` |
| `instagram_posts` | Instagram | user_id, caption, timestamp, ... | ✓ | ✓ | `get_instagram_posts` |
| `reddit_posts` | Reddit | subreddit, title, body, timestamp, ... | ✓ | ✓ | `get_reddit_posts` |
| `x_tweets` | X/Twitter | author, text, timestamp, ... | ✓ | ✓ | `get_x_posts` |
| `telegram_messages` | Telegram | channel, message, timestamp, ... | ✓ | ✓ | `get_telegram_messages` |
| `linkedin_posts` | LinkedIn | author, content, timestamp, ... | ✓ | ✓ | `get_linkedin_posts` |
| `youtube_comments` | YouTube | video_id, comment_text, timestamp, ... | ✓ | ✓ | `get_youtube_comments` |
| `youtube_videos` | YouTube | video_id, title, description, ... | ✓ | ✓ | `get_youtube_videos` |
| `pinterest_pins` | Pinterest | pin_id, description, timestamp, ... | ✓ | ✓ | `get_pinterest_pins` |
| `snapchat_snaps` | Snapchat | user_id, caption, timestamp, ... | ✓ | ✓ | `get_snapchat_snaps` |

**Key Indexes:**
- `GIN idx_[table]_text_search` - Full-text search on tsvector column
- Per-platform FAISS indexes built from embeddings

---

### News Database: `shaktidb_news`

**Tables:**

| Table Name | Purpose | Columns | Query Use |
|---|---|---|---|
| `articles` | GDELT news articles | source_url, heading, chunk_text, published_at, source_domain, ... | Evidence fetch |
| `conversation_turns` | Chat history | session_id, turn_id, role, content, citations_json, ... | Session recovery |
| `news_topics` | Aggregated news events | topic_id, headline, snippet, country, timeline, ... | Recent topics feed |

**OpenSearch Integration:**
- Real-time indexing of GDELT news
- Semantic + keyword search hybrid

---

### Supporting Infrastructure

**Connection Pool:** `backend/app/retrieval/db.py`
- Postgres pooled connection (psycopg2)
- Read-only credentials

**Session Stores:**
- Social: In-memory sliding window (last 3 turns)
- News: Postgres `conversation_turns` table

---

## Request/Response Examples

### Example 1: Social Media Query (Full Flow)

**Request:**
```bash
curl -X POST http://localhost:8300/api/query \
  -H "Content-Type: application/json" \
  -d '{
    "query": "What are people saying about supply chain disruptions?",
    "session_id": null,
    "debug": false
  }'
```

**Response:**
```json
{
  "success": true,
  "session_id": "a7f4c8d2-91e6-4b2a-9c1f-5e8d2b6a3f9c",
  "answer": "Supply chain discussions are trending across social media with growing concern about logistics delays. Recent posts emphasize port congestion and shipping delays impacting manufacturing sectors. The sentiment remains cautious with industry experts noting recovery challenges.",
  "citations": [
    {
      "platform": "LinkedIn",
      "author": "@SupplyChainCEO",
      "url": "https://linkedin.com/feed/update/urn:li:...",
      "snippet": "Port congestion at LA has hit 6-month highs...",
      "timestamp": "2026-08-10T09:30:00Z"
    },
    {
      "platform": "X/Twitter",
      "author": "@LogisticsTimes",
      "url": "https://x.com/LogisticsTimes/status/...",
      "snippet": "Shipping delays now averaging 3 weeks beyond normal...",
      "timestamp": "2026-08-10T08:15:00Z"
    }
  ],
  "route": "analysis",
  "needs_analysis": true,
  "evidence_sufficiency": "sufficient",
  "notable_quotes": [
    {
      "platform": "LinkedIn",
      "text": "Port congestion at LA has hit 6-month highs..."
    }
  ],
  "volume_trend": {
    "growth_rate_pct": 23.5,
    "daily_counts": [120, 135, 145, 168, 195, 212, 245]
  },
  "elapsed_seconds": 87.3,
  "run_stats": null
}
```

---

### Example 2: News Media Query

**Request:**
```bash
curl -X POST http://localhost:8300/api/chat \
  -H "Content-Type: application/json" \
  -d '{
    "query": "Latest developments in India-China border tensions",
    "session_id": null
  }'
```

**Response:**
```json
{
  "ok": true,
  "session_id": "b3e1f4a9-8d2c-4a7f-b2e5-1c9a3d7e2f6b",
  "turn_id": "turn-1",
  "answer": "According to recent GDELT reporting, there have been increased military deployments along the India-China border with reports focusing on tactical exercises in disputed regions. India-relevance assessment indicates this is highly relevant with border security implications. Key news sources emphasize diplomatic tensions and military posturing.",
  "citations": [
    {
      "id": "C1",
      "url": "https://indianexpress.com/article/...",
      "title": "India-China military exercises escalate",
      "snippet": "Indian military conducts large-scale exercises along LAC..."
    },
    {
      "id": "C2",
      "url": "https://reuters.com/world/india/...",
      "title": "China deployed additional troops",
      "snippet": "Chinese military sources indicate reinforcements..."
    }
  ],
  "india_relevance": {
    "level": "high",
    "weight_guidance": "85-95%"
  },
  "elapsed_ms": 2847
}
```

---

### Example 3: Session History Retrieval

**Request:**
```bash
curl -X GET "http://localhost:8300/api/social/sessions/a7f4c8d2-91e6-4b2a-9c1f-5e8d2b6a3f9c/history"
```

**Response:**
```json
{
  "session_id": "a7f4c8d2-91e6-4b2a-9c1f-5e8d2b6a3f9c",
  "turns": [
    {
      "turn_id": "turn-1",
      "role": "user",
      "content": "What are people saying about supply chain disruptions?"
    },
    {
      "turn_id": "turn-2",
      "role": "assistant",
      "content": "Supply chain discussions are trending...",
      "citations": [...]
    },
    {
      "turn_id": "turn-3",
      "role": "user",
      "content": "Any specific sectors affected?"
    },
    {
      "turn_id": "turn-4",
      "role": "assistant",
      "content": "Manufacturing, automotive, and semiconductor sectors...",
      "citations": [...]
    }
  ]
}
```

---

## Key Architecture Decisions

### Why Two Backends?

1. **Social Media Backend** (`backend/app/`)
   - Custom RAG pipeline built in-house
   - FAISS-based vector search with Postgres FTS fusion
   - Per-stage agent orchestration (Scout → Analyst)
   - Low-latency retrieval over high-volume social corpus

2. **News Backend** (`backend/news_backend/`)
   - Yukta agent framework for complex reasoning
   - OpenSearch backend for real-time GDELT integration
   - India-relevance weighting for geopolitical context
   - Longer reasoning chains for synthesis

### Unified API Entry Point

**File:** `backend/unified_api.py`
- Single ASGI app composing both backends
- Path-based routing: `/api/query` → social, `/api/chat` → news
- Shared middleware (CORS, logging)
- Merged OpenAPI schema at `/docs`

---

## Common Workflow Paths

### Path 1: Quick Answer (Social Media)
```
User Query
  ↓
Scout: "chitchat" route decision
  ↓
Direct answer (no LLM)
  ↓
Return in <2 seconds
```

### Path 2: Detailed Analysis (Social Media)
```
User Query
  ↓
Scout: "analysis" route decision
  ↓
Retrieve evidence (FAISS + FTS + rerank)
  ↓
Analyst agent: compose answer
  ↓
Citation verification
  ↓
Return in 60-90 seconds
```

### Path 3: Geopolitical Intelligence (News)
```
User Query
  ↓
Planner agent: generate search terms
  ↓
Query Resolver: OpenSearch retrieval
  ↓
Reasoning agent: India-weighted synthesis
  ↓
Guardrails: sanitize answer
  ↓
Return in 2-5 seconds
```

---

## Troubleshooting Guide

| Issue | Likely Cause | Check Location |
|---|---|---|
| Endpoint not found (404) | Wrong path or backend down | `backend/unified_api.py` route definitions |
| Slow query (>2 min) | FAISS index stale or Postgres blocked | `data/faiss_index/` + `backend/app/retrieval/db.py` |
| Missing citations | Citation marker mismatch | `backend/app/agents/citation_check.py` |
| No session recovery | Session store cleared | `backend/app/session_store.py` (social) or `backend/news_backend/services/session_store.py` (news) |
| Wrong India relevance | Routing logic issue | `backend/rag_pipeline_updated/india_router.py` |

---

## File Cross-Reference

| Concept | Main File | Supporting Files |
|---|---|---|
| User Message Input | `src/layout/ChatbotPanel.jsx` | `src/App.jsx`, `vite.config.js` (proxy) |
| API Request | `frontend proxy` → `backend/unified_api.py` | `vite.config.js` (dev), `nginx.conf` (production) |
| Social Query Processing | `backend/app/api.py` | `backend/app/agents/orchestrator.py` |
| News Query Processing | `backend/news_backend/routers/chat.py` | `backend/rag_pipeline_updated/pipeline.py` |
| Retrieval | `backend/app/retrieval/pipeline.py` | `backend/app/retrieval/{vector_search, keyword_search, evidence}.py` |
| Session Storage | `backend/app/session_store.py` (social) | `backend/news_backend/services/session_store.py` (news) |
| Frontend Display | `src/pages/SocialMedia/SocialMedia.jsx` | `src/layout/ChatbotPanel.jsx` |

---

## Environment Configuration

### Frontend (.env or vite.config.js)
```javascript
VITE_API_TARGET=http://localhost:8300  // Backend URL — set it: the vite.config.js default is :8302
```

### Backend (backend/.env)
```bash
# Database
DATABASE_URL=postgresql://user:pass@localhost:5432/shaktidb_social
NEWS_DATABASE_URL=postgresql://user:pass@localhost:5432/shaktidb_news

# LLM
LLM_API_KEY=your-api-key
LLM_BASE_URL=https://api.openai.com/v1
LLM_MODEL=gpt-4o

# Embedding
EMBEDDING_BASE_URL=https://api.together.ai/v1
EMBEDDING_MODEL=BAAI/bge-m3

# Debug
API_DEBUG=false  # Set true to get run_stats in responses
```

---

**End of Document**  
For detailed implementation notes, see `backend/ARCHITECTURE.md`
