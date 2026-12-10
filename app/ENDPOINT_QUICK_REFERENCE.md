# Fotress SNSF — Quick Endpoint Lookup & Folder Map

> **Status note (2026-10-03).** This document predates several changes. Verified differences:
> the dashboard at `/` is the S2 Grid (`/home` redirects there; every route needs a session);
> ADS-B is an in-tree app (`/adsb-data/*`, API under `/api/adsb`), and `proxy.cjs` is gone;
> Social Monitoring is an iframe over `/social-app/`; the backend composes seven apps
> (social, news, summarizer, S2, feedback, Social Monitoring, ADS-B); production nginx is
> published on **:8301**, not :8400; the Vite proxy defaults to `localhost:8302`, so set
> `VITE_API_TARGET=http://localhost:8300`; and `GET /api/news/recent` is unused and returns 502
> (its OpenSearch was removed on 2026-08-18). `CLAUDE.md` is the maintained reference; known
> frontend bugs are in `docs/FRONTEND_AUDIT_2026-10-03.md`.

**Use this document to quickly find where each endpoint is implemented.**

---

## 🎯 Quick Navigation

### Authentication & User Management (`backend/auth/` + `backend/news_backend/routers/`)

Every endpoint below except `/api/auth/login` needs `Authorization: Bearer <token>`.
The `/api/users` routes additionally need `role == "admin"`.

| Endpoint | HTTP Method | File | Auth |
|----------|------------|------|------|
| `/api/auth/login` | POST | `news_backend/routers/auth.py` | **public** |
| `/api/auth/me` | GET | `news_backend/routers/auth.py` | any role |
| `/api/auth/change-password` | POST | `news_backend/routers/auth.py` | any role (self) |
| `/api/users` | GET, POST | `news_backend/routers/users.py` | admin |
| `/api/users/{id}` | GET, PATCH, DELETE | `news_backend/routers/users.py` | admin |
| `/api/users/{id}/password` | POST | `news_backend/routers/users.py` | admin |

Supporting modules: `auth/security.py` (PBKDF2 + JWT), `auth/user_store.py`
(the `app_users` table in `shaktidb_news`), `auth/deps.py` (`require_user` /
`require_admin`), `auth/seed_admin.py` (`python -m auth.seed_admin`).

**Both apps' routes are guarded**, but the auth HTTP surface lives on News —
`/api/auth` and `/api/users` must stay listed in `_NEWS_PREFIXES` in
`backend/unified_api.py`, or the dispatcher sends them to the social app and
they 404.

### Social Media Endpoints (All in `backend/app/`)

| Endpoint | HTTP Method | File | Function | Line Range |
|----------|------------|------|----------|------------|
| `/health` | GET | `backend/app/api.py` | `health_check()` | Search for `@app.get("/health")` |
| `/api/query` | POST | `backend/app/api.py` | `answer_query()` | Search for `@app.post("/api/query")` |
| `/api/social/sessions/{id}/history` | GET | `backend/app/api.py` | `get_session_history()` | Search for `@app.get(.../history")` |
| `/api/social/sessions/{id}` | DELETE | `backend/app/api.py` | `delete_session()` | Search for `@app.delete(...sessions/{session_id}")` |

### News Media Endpoints (All in `backend/news_backend/routers/`)

| Endpoint | HTTP Method | File | Function | Purpose |
|----------|------------|------|----------|---------|
| `/api/chat` | POST | `chat.py` | `handle_chat()` | Main news intelligence query |
| `/api/news/recent` | GET | `news.py` | `get_recent_news()` | GDELT news feed — **unused; 502 since 2026-08-18** (hardcoded OpenSearch `10.10.180.48:9200` is gone) |
| `/api/country/coordinates` | POST | `country.py` | `get_coordinates()` | Geographic boundaries |
| `/api/sessions/{id}/history` | GET | `chat.py` | `get_session_history()` | Conversation history |
| `/api/sessions/{id}/turns/{id}/citations` | GET | `chat.py` | `get_turn_citations()` | Citation details |
| `/api/sessions/{id}` | DELETE | `chat.py` | `delete_session()` | Clear conversation |

---

## 📂 Folder Organization Quick Map

```
┌─ FRONTEND (src/)
│  ├─ Pages (src/pages/)
│  │  ├─ Home/ ......................... Dashboard landing
│  │  ├─ SocialMedia/ .................. Social RAG chatbot interface
│  │  ├─ NewsMedia/ ................... News intelligence UI
│  │  ├─ AdsBData/ .................... Flight tracking visualization
│  │  ├─ SatelliteImagery/ ............ Satellite data view
│  │  ├─ NightLightSatellite/ ........ Night-light analysis
│  │  ├─ PropagandaDetection/ ........ Misinformation detection UI
│  │  └─ GenAIMaritime/ .............. Maritime intelligence
│  │
│  ├─ Layout (src/layout/)
│  │  ├─ AppShell.jsx ................. Main app container
│  │  ├─ TopBar.jsx ................... Header with user menu
│  │  ├─ SideNavBar.jsx ............... Left navigation
│  │  ├─ ChatbotPanel.jsx ............ 🔑 AI Chat Interface
│  │  ├─ RightMenu.jsx ............... Right sidebar
│  │  └─ NewsMediaNotifications.jsx .. Alert notifications
│  │
│  └─ Data (src/data/)
│     ├─ modules.js .................. Module configuration
│     ├─ world-countries.json ........ Country boundaries
│     └─ world-land.json ............ Land boundaries
│
├─ BACKEND (backend/)
│  │
│  ├─ Social Media RAG (backend/app/)  🔑 Main chatbot backend
│  │  ├─ api.py ...................... 🔑 /api/query endpoint handler
│  │  ├─ config.py ................... Configuration & env vars
│  │  ├─ session_store.py ............ Conversation memory management
│  │  │
│  │  ├─ agents/
│  │  │  ├─ orchestrator.py ......... 🔑 Main coordinator (Scout→Analyst)
│  │  │  ├─ scout.py ............... Query routing & retrieval planning
│  │  │  ├─ analyst.py ............ Evidence-based answer synthesis
│  │  │  ├─ direct_answer.py ...... Listing/chitchat responses
│  │  │  ├─ citation_check.py .... Citation marker validation
│  │  │  └─ schemas.py ........... Data models (Pydantic)
│  │  │
│  │  ├─ retrieval/
│  │  │  ├─ pipeline.py ........... 🔑 Retrieval orchestration
│  │  │  ├─ vector_search.py ..... FAISS semantic search
│  │  │  ├─ keyword_search.py .... PostgreSQL full-text search
│  │  │  ├─ fusion.py ............ Reciprocal Rank Fusion
│  │  │  ├─ evidence.py ......... Content fetch & reranking
│  │  │  ├─ embedding_client.py . BGE-M3 embedding calls
│  │  │  └─ db.py .............. PostgreSQL connection pool
│  │  │
│  │  ├─ tools/
│  │  │  ├─ platform_tools.py ... 13 platform search wrappers
│  │  │  └─ analytics_tools.py .. Volume trend & growth calculations
│  │  │
│  │  ├─ ingestion/
│  │  │  ├─ embed_ingest.py .... Embedding generation worker
│  │  │  └─ build_faiss_index.py Build FAISS indexes from embeddings
│  │  │
│  │  └─ migrations/ ............ SQL schema changes
│  │
│  ├─ News Media RAG (backend/news_backend/)  🔑 News intelligence backend
│  │  ├─ main.py ................. 🔑 FastAPI app initialization
│  │  │
│  │  ├─ routers/
│  │  │  ├─ chat.py ........... 🔑 /api/chat endpoint + /api/sessions/*
│  │  │  ├─ news.py .......... /api/news/recent endpoint
│  │  │  └─ country.py ....... /api/country/coordinates endpoint
│  │  │
│  │  ├─ schemas/
│  │  │  └─ chat.py .......... Request/response data models
│  │  │
│  │  ├─ services/
│  │  │  ├─ session_store.py . Postgres conversation history storage
│  │  │  ├─ pipeline_service.py Yukta RAG pipeline holder
│  │  │  ├─ news_service.py .. GDELT/OpenSearch integration
│  │  │  └─ logging_setup.py . Log configuration
│  │  │
│  │  └─ migrations/
│  │     └─ news_history.sql . Database schema for conversations
│  │
│  ├─ Yukta Agent Framework (backend/rag_pipeline_updated/)
│  │  ├─ pipeline.py ............. Main RAG orchestration
│  │  ├─ planner.py ............. Query planning agent
│  │  ├─ query_resolver.py ...... Evidence retrieval agent
│  │  ├─ reasoning.py ........... Answer synthesis
│  │  ├─ guardrails.py ......... Input sanitization & contracts
│  │  ├─ contracts.py ......... India-relevance weighting logic
│  │  ├─ india_router.py ...... Geopolitical routing
│  │  └─ prompts/ ............ Agent prompt templates
│  │
│  ├─ 🔑 unified_api.py ........... MAIN ENTRY POINT
│  │                             (Composes both backends, path-based routing)
│  │
│  ├─ requirements.txt ........... Backend dependencies
│  ├─ Dockerfile ................ Container image definition
│  │
│  └─ tests/ .................... Automated tests
│     ├─ test_api_shapes.py ..... Endpoint contract tests
│     ├─ test_guardrails.py .... Sanitization tests
│     └─ [more tests]
│
├─ INFRASTRUCTURE
│  ├─ docker-compose.yml ........ Production deployment stack
│  ├─ nginx.conf ............... Frontend nginx (container :80, host :8301)
│  └─ Dockerfile.frontend ... Frontend container image
│
└─ CONFIGURATION
   ├─ vite.config.js ......... Frontend build + dev proxy setup
   ├─ package.json .......... Frontend dependencies
   └─ backend/.env ........ Backend secrets & config

```

---

## 🔍 Where to Edit for Different Tasks

### Adding a New Endpoint

1. **Social Media Path:**
   - Edit: `backend/app/api.py`
   - Add `@app.post()` or `@app.get()` decorator
   - Reference: `backend/app/agents/orchestrator.py` for logic

2. **News Path:**
   - Edit: `backend/news_backend/routers/[name].py` (new or existing)
   - Mount router in: `backend/news_backend/main.py`
   - Reference: `backend/rag_pipeline_updated/pipeline.py` for logic

### Modifying Query Processing

1. **Scout Agent (routing):**
   - File: `backend/app/agents/scout.py`
   - Change: Query classification, tool selection

2. **Analyst Agent (synthesis):**
   - File: `backend/app/agents/analyst.py`
   - Change: Evidence reasoning, answer composition

3. **News RAG Pipeline:**
   - File: `backend/rag_pipeline_updated/pipeline.py`
   - Reference: `backend/rag_pipeline_updated/planner.py` and `query_resolver.py`

### Updating Retrieval Strategy

1. **Vector Search:**
   - File: `backend/app/retrieval/vector_search.py`
   - Index location: `backend/app/data/faiss_index/`

2. **Keyword Search:**
   - File: `backend/app/retrieval/keyword_search.py`
   - Database: PostgreSQL `shaktidb_social` (tsvector columns)

3. **Reranking:**
   - File: `backend/app/retrieval/evidence.py`
   - BGE-M3 client: `backend/app/retrieval/embedding_client.py`

### Adding UI Features

1. **New Module/Page:**
   - Create: `src/pages/[ModuleName]/`
   - Add route in: `src/router.jsx`
   - Reference: `src/pages/SocialMedia/SocialMedia.jsx`

2. **Shared Component:**
   - Create: `src/components/ui/[ComponentName].jsx`
   - Use in: `src/layout/` components

3. **Chat Interface Updates:**
   - File: `src/layout/ChatbotPanel.jsx`
   - Calls: `/api/query` (social) or `/api/chat` (news)

---

## 🗄️ Database Location Map

### Social Media Database: `shaktidb_social`

**Platform Tables (in PostgreSQL):**
```
┌─ facebook_posts (vector + tsvector indexed)
├─ instagram_posts
├─ reddit_posts
├─ x_tweets
├─ telegram_messages
├─ linkedin_posts
├─ youtube_comments
├─ youtube_videos
├─ pinterest_pins
└─ snapchat_snaps
```

**Access:**
- Read queries: `backend/app/retrieval/db.py`
- Schema definition: `backend/app/models/platforms.py`
- Ingestion: `backend/app/ingestion/embed_ingest.py`

### News Database: `shaktidb_news`

**Tables:**
```
┌─ articles (GDELT news)
├─ conversation_turns (chat history)
└─ news_topics (aggregated events)
```

**Access:**
- Session store: `backend/news_backend/services/session_store.py`
- Schema setup: `backend/news_backend/migrations/news_history.sql`

### Vector Index: `backend/app/data/faiss_index/`

- `content.index` - Binary FAISS index
- `id_map.json` - ID mapping
- Rebuild: Run `backend/app/ingestion/build_faiss_index.py`

---

## 🚀 Development Workflow

### Starting the Stack

```bash
# Terminal 1: Frontend
cd Fotress_SNSF
npm install
npm run dev                # Starts Vite on :3000 (set VITE_API_TARGET first; proxy.cjs no longer exists)

# Terminal 2: Backend (Social + News)
cd backend
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install --no-deps -e vendor/yukta
python -m uvicorn unified_api:app --host 0.0.0.0 --port 8300

# Terminal 3: Check health
curl http://localhost:8300/health
curl http://localhost:3000/api/health  # via proxy
```

### Testing an Endpoint

```bash
# Social query
curl -X POST http://localhost:8300/api/query \
  -H "Content-Type: application/json" \
  -d '{"query":"Hello","session_id":null}'

# News query
curl -X POST http://localhost:8300/api/chat \
  -H "Content-Type: application/json" \
  -d '{"query":"India news","session_id":null}'

# Interactive API docs
open http://localhost:8300/docs
```

---

## 📊 Request Flow Diagram (Cheat Sheet)

```
┌─────────────────────────────────────────────────────────────────┐
│ USER TYPES QUERY IN ChatbotPanel.jsx                            │
└───────────────────────┬─────────────────────────────────────────┘
                        │
                        ▼
        ┌───────────────────────────────────┐
        │ Vite Dev Proxy (localhost:3000)   │
        │ OR Production Nginx (8400)        │
        └────────────┬──────────────────────┘
                     │
                     ▼
        ┌───────────────────────────────────┐
        │ unified_api.py                    │
        │ (Router by path)                  │
        └────┬───────────────────────┬──────┘
             │                       │
    /api/query         /api/chat or /api/chat
             │                       │
             ▼                       ▼
  ┌─────────────────┐     ┌──────────────────────┐
  │ app/api.py      │     │ news_backend/        │
  │ Social Backend  │     │ main.py + routers/   │
  │                 │     │ News Backend         │
  │ ↓               │     │                      │
  │ orchestrator    │     │ ↓                    │
  │ (Scout→Analyst) │     │ pipeline (Yukta)     │
  │                 │     │                      │
  │ ↓               │     │ ↓                    │
  │ retrieval/      │     │ rag_pipeline_updated/│
  │ (FAISS+FTS)     │     │ (planner, resolver)  │
  │                 │     │                      │
  │ ↓               │     │ ↓                    │
  │ session_store   │     │ session_store        │
  │ (in-memory)     │     │ (Postgres)           │
  └─────────────────┘     └──────────────────────┘
             │                       │
             └───────────┬───────────┘
                         │
                         ▼
        ┌─────────────────────────────┐
        │ Response to Browser         │
        │ (QueryResponse or ChatResp) │
        └─────────────────────────────┘
                         │
                         ▼
        ┌─────────────────────────────┐
        │ Display in ChatbotPanel.jsx │
        │ (Parse citations, show Q&A) │
        └─────────────────────────────┘
```

---

## 🔑 Key Files (Start Here!)

**For Understanding the System:**
1. `backend/unified_api.py` - Entry point and routing logic
2. `backend/ARCHITECTURE.md` - Deep dive into social backend design
3. `backend/app/agents/orchestrator.py` - How queries flow through agents
4. `src/layout/ChatbotPanel.jsx` - Frontend UI for chatbot

**For Adding Features:**
1. Social endpoints: Modify `backend/app/api.py`
2. News endpoints: Modify `backend/news_backend/routers/`
3. Frontend UI: Modify `src/pages/` or `src/layout/`
4. Logic changes: Modify `backend/app/agents/` or `backend/rag_pipeline_updated/`

**For Debugging:**
1. Check logs: Terminal where backend is running
2. API schema: `http://localhost:8300/docs` (Swagger UI)
3. Raw endpoints: Use curl or Postman
4. Frontend issues: Browser DevTools (F12)

---

## Environment Variables Quick Reference

**Frontend** (vite.config.js or .env):
```
VITE_API_TARGET=http://localhost:8300   # required: vite.config.js defaults to :8302, a different project on IS4T-X6-G
```

**Backend** (backend/.env):
```
DATABASE_URL=postgresql://user:pass@host:5432/shaktidb_social
NEWS_DATABASE_URL=postgresql://user:pass@host:5432/shaktidb_news
LLM_API_KEY=sk-...
LLM_BASE_URL=https://api.openai.com/v1
EMBEDDING_BASE_URL=https://api.together.ai/v1
API_DEBUG=false
```

---

**Last Updated:** 2026-08-10  
**Version:** 1.0
