# Fotress SNSF — Visual Workflows & Architecture Diagrams

> **Status note (2026-10-03).** This document predates several changes. Verified differences:
> the dashboard at `/` is the S2 Grid (`/home` redirects there; every route needs a session);
> ADS-B is an in-tree app (`/adsb-data/*`, API under `/api/adsb`), and `proxy.cjs` is gone;
> Social Monitoring is an iframe over `/social-app/`; the backend composes seven apps
> (social, news, summarizer, S2, feedback, Social Monitoring, ADS-B); production nginx is
> published on **:8301**, not :8400; the Vite proxy defaults to `localhost:8302`, so set
> `VITE_API_TARGET=http://localhost:8300`; and `GET /api/news/recent` is unused and returns 502
> (its OpenSearch was removed on 2026-08-18). `CLAUDE.md` is the maintained reference; known
> frontend bugs are in `docs/FRONTEND_AUDIT_2026-10-03.md`.

**Visual reference for understanding data flow through the system.**

---

## 1. Complete System Architecture

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                                 USER BROWSER                                │
│                    (React/Vite App running on port 3000)                    │
├─────────────────────────────────────────────────────────────────────────────┤
│                                                                               │
│  ┌─────────────────┐  ┌──────────────────┐  ┌────────────────────────┐    │
│  │   Navigation    │  │   Top Bar        │  │  Module Pages          │    │
│  │  (SideNavBar)   │  │  (Profile, etc)  │  │  (Home, News, Social)  │    │
│  └─────────────────┘  └──────────────────┘  └────────────────────────┘    │
│                                │                         │                   │
│                                ├─────────────────────────┘                  │
│                                │                                             │
│  ┌─────────────────────────────┴──────────────────────────────────┐         │
│  │              ChatbotPanel.jsx (Floating Chat)                  │         │
│  │  ┌──────────────────────────────────────────────────────────┐  │         │
│  │  │  User: "Tell me about supply chain issues"              │  │         │
│  │  │  AI: "Supply chain discussions trending across..."      │  │         │
│  │  │    [citations] [C1] [C2] [C3]                          │  │         │
│  │  └──────────────────────────────────────────────────────────┘  │         │
│  │                                                                  │         │
│  │  [Send Button] [Clear] [History]                              │         │
│  └──────────────────────────────────────────────────────────────┘         │
│                                │                                             │
│                                ▼                                             │
│                  [HTTP POST /api/query or /api/chat]                        │
│                                                                               │
└────────────────────────────────────────┬────────────────────────────────────┘
                                         │
                    ┌────────────────────┴────────────────────┐
                    │                                         │
          [localhost:3000]                          [Production: Nginx :8301]
                    │                                         │
                    ▼                                         ▼
        ┌───────────────────┐                    ┌───────────────────────┐
        │ Vite Dev Server   │                    │ Nginx Reverse Proxy   │
        │ + Dev Proxy       │                    │ (Routes /api/* to     │
        │ (vite.config.js)  │                    │  backend:8300)        │
        └─────────┬─────────┘                    └──────────┬────────────┘
                  │                                         │
                  └────────────────────────┬────────────────┘
                                          │
                          [localhost:8300 or backend:8300]
                                          │
                                          ▼
        ┌─────────────────────────────────────────────────────────────┐
        │              backend/unified_api.py                         │
        │         (Single ASGI entry point)                           │
        │                                                              │
        │  ┌─────────────────────────────────────────────────────┐   │
        │  │ CORS Middleware | Logging | Exception Handling       │   │
        │  └─────────────────────────────────────────────────────┘   │
        │                         │                                    │
        │              ┌──────────┴──────────┐                        │
        │              │                     │                        │
        │         Path: /api/query      Path: /api/chat              │
        │              │                     │                        │
        │              ▼                     ▼                        │
        │    ┌──────────────────┐   ┌───────────────────┐            │
        │    │  app/api.py      │   │  news_backend/    │            │
        │    │  Social Backend  │   │  main.py + routers│            │
        │    │                  │   │  News Backend     │            │
        │    └────────┬─────────┘   └────────┬──────────┘            │
        │             │                      │                       │
        └─────────────┼──────────────────────┼───────────────────────┘
                      │                      │
        ┌─────────────▼────────┐  ┌──────────▼──────────────────┐
        │ SOCIAL PIPELINE      │  │ NEWS PIPELINE              │
        │                      │  │                            │
        │ ┌──────────────────┐ │  │ ┌────────────────────────┐ │
        │ │ orchestrator.py  │ │  │ │ rag_pipeline_updated/  │ │
        │ │                  │ │  │ │ pipeline.py            │ │
        │ │ Scout Agent:     │ │  │ │                        │ │
        │ │ ├─ Route query   │ │  │ │ ├─ Planner agent      │ │
        │ │ ├─ Retrieve      │ │  │ │ ├─ Query resolver     │ │
        │ │ └─ Dispatch tools│ │  │ │ ├─ Reasoning agent    │ │
        │ │                  │ │  │ │ └─ Sanitization       │ │
        │ │ Analyst Agent:   │ │  │ │                        │ │
        │ │ ├─ Compose answer│ │  │ │ (Uses OpenSearch +    │ │
        │ │ ├─ Build citations│ │  │ │  GDELT data)         │ │
        │ │ └─ Verify markers│ │  │ │                        │ │
        │ └────────┬─────────┘ │  │ └───────────┬────────────┘ │
        │          │           │  │             │               │
        │          ▼           │  │             ▼               │
        │ ┌──────────────────┐ │  │ ┌────────────────────────┐ │
        │ │ retrieval/       │ │  │ │ session_store.py       │ │
        │ │                  │ │  │ │ (Postgres-backed)      │ │
        │ │ ├─ vector_search │ │  │ │                        │ │
        │ │ │  (FAISS)       │ │  │ │ Stores:                │ │
        │ │ ├─ keyword_search│ │  │ │ ├─ conversation_turns │ │
        │ │ │  (Postgres FTS)│ │  │ │ └─ turn_citations      │ │
        │ │ ├─ fusion.py     │ │  │ │                        │ │
        │ │ ├─ evidence.py   │ │  │ │ Retrieves history for  │ │
        │ │ └─ rerank        │ │  │ │ multi-turn sessions    │ │
        │ └────────┬─────────┘ │  │ └────────────────────────┘ │
        │          │           │  │                            │
        │          ▼           │  │                            │
        │ ┌──────────────────┐ │  │                            │
        │ │ session_store.py │ │  │                            │
        │ │ (In-memory)      │ │  │                            │
        │ │                  │ │  │                            │
        │ │ Last 3 turns     │ │  │                            │
        │ │ sliding window   │ │  │                            │
        │ └────────┬─────────┘ │  │                            │
        │          │           │  │                            │
        └──────────┼───────────┘  └──────────────┬─────────────┘
                   │                             │
                   └──────────────┬──────────────┘
                                  │
                    ┌─────────────┴──────────────┐
                    │                            │
                    ▼                            ▼
        ┌─────────────────────┐    ┌──────────────────────┐
        │  PostgreSQL: shakti │    │ OpenSearch           │
        │  _social (10 tables)│    │ (GDELT indexed)      │
        │                     │    │                      │
        │ • facebook_posts    │    │ Real-time news       │
        │ • instagram_posts   │    │ articles indexed     │
        │ • reddit_posts      │    │                      │
        │ • x_tweets          │    │ Searches across:     │
        │ • telegram_messages │    │ • news topics        │
        │ • linkedin_posts    │    │ • article text       │
        │ • youtube_comments  │    │ • source domain      │
        │ • youtube_videos    │    │ • published date     │
        │ • pinterest_pins    │    │                      │
        │ • snapchat_snaps    │    │                      │
        │                     │    │                      │
        │ All rows have:      │    │ Plus: shaktidb_news  │
        │ • embedding vector  │    │ tables:              │
        │  (BGE-M3, 1024-dim) │    │ • articles           │
        │ • tsvector (FTS)    │    │ • conversation_turns │
        │ • GIN index (FTS)   │    │ • news_topics        │
        │ • FAISS index       │    │                      │
        │  (in data/faiss_...) │    │                      │
        └─────────────────────┘    └──────────────────────┘
                    │                            │
                    └──────────────┬─────────────┘
                                   │
                        [Data retrieval complete]
                                   │
                                   ▼
                    ┌──────────────────────────┐
                    │ Response Object          │
                    │ (JSON)                   │
                    │                          │
                    │ Social: QueryResponse    │
                    │ News: ChatResponse       │
                    │                          │
                    │ Contains:                │
                    │ • answer (text)          │
                    │ • citations (array)      │
                    │ • session_id (UUID)      │
                    │ • metadata                │
                    │ • elapsed_seconds         │
                    └──────────────┬───────────┘
                                   │
                    [HTTP 200 OK back to browser]
                                   │
                                   ▼
                    ┌──────────────────────────┐
                    │ Browser receives JSON    │
                    │ ChatbotPanel.jsx         │
                    │ • Parses response        │
                    │ • Updates UI state       │
                    │ • Renders answer text    │
                    │ • Renders citation links │
                    │ • Saves session_id       │
                    └──────────────┬───────────┘
                                   │
                                   ▼
                    ┌──────────────────────────┐
                    │ USER SEES:               │
                    │ "Supply chain trends..." │
                    │ [C1] [C2] [C3]          │
                    │ (with snippets/links)    │
                    └──────────────────────────┘
```

---

## 2. Social Media Query Flow (Detailed)

```
                    USER SUBMITS QUERY
                            │
                            ▼
        ┌───────────────────────────────────┐
        │ POST /api/query                   │
        │ {                                 │
        │   "query": "...",                 │
        │   "session_id": null or "uuid"    │
        │ }                                 │
        └────────────┬──────────────────────┘
                     │
                     ▼
        ┌───────────────────────────────────┐
        │ backend/app/api.py                │
        │ answer_query() handler            │
        └────────────┬──────────────────────┘
                     │
        ┌────────────▼──────────────────────┐
        │ Lookup/Create Session ID          │
        │                                   │
        │ session_store.py                  │
        │ (sliding window: last 3 turns)    │
        └────────────┬──────────────────────┘
                     │
                     ▼
        ┌───────────────────────────────────┐
        │ Call: orchestrator.answer_query() │
        │                                   │
        │ backend/app/agents/orchestrator   │
        └────────────┬──────────────────────┘
                     │
        ┌────────────▼──────────────────────────────────────┐
        │                                                   │
        │           STAGE 1: SCOUT AGENT                    │
        │                                                   │
        │  agents/scout.py                                  │
        │                                                   │
        │  1. Load conversation history                     │
        │     └─ Fetch last 3 turns from session_store      │
        │                                                   │
        │  2. Resolve query (handle follow-ups)             │
        │     └─ Combine user's query with conversation     │
        │                                                   │
        │  3. Generate search plan                          │
        │     └─ LLM decides: what to search for?          │
        │                                                   │
        │  4. Dispatch retrieval tools                      │
        │     ├─ Concurrent execution (tool_dispatch.py)    │
        │     ├─ Tool 1: get_facebook_posts                │
        │     ├─ Tool 2: get_x_posts                       │
        │     ├─ Tool 3: get_reddit_posts                  │
        │     ├─ Tool 4: get_linkedin_posts                │
        │     ├─ Tool 5: get_instagram_posts               │
        │     ├─ Tool 6: get_youtube_videos                │
        │     ├─ Tool 7: get_youtube_comments              │
        │     ├─ Tool 8: get_telegram_messages             │
        │     ├─ Tool 9: get_snapchat_snaps                │
        │     └─ Tool 13: get_pinterest_pins               │
        │                                                   │
        │  5. Decide routing                                │
        │     ├─ "chitchat" → simple reply (no reasoning)  │
        │     ├─ "listing" → structured results            │
        │     └─ "analysis" → pass to Analyst agent        │
        │                                                   │
        └────────────┬──────────────────────────────────────┘
                     │
          ┌──────────┴──────────────────────────────────────┐
          │                                                 │
        Route == "chitchat"                   Route == "analysis"
          │                                                 │
          ▼                                                 ▼
    ┌──────────────┐                     ┌─────────────────────────┐
    │ QUICK REPLY  │                     │  STAGE 2: RETRIEVAL     │
    │              │                     │                         │
    │ Direct answer│                     │ retrieval/pipeline.py   │
    │ (LLM call)   │                     │                         │
    │              │                     │  1. Get search results  │
    │ No citations │                     │     from each tool      │
    │              │                     │                         │
    └──────────────┘                     │  2. Embed query         │
          │                              │     (BGE-M3)            │
          │                              │                         │
          │                              │  3. FAISS search        │
          │                              │     (vector_search.py)  │
          │                              │                         │
          │                              │     Search 10 indexes:  │
          │                              │     ├─ facebook_posts   │
          │                              │     ├─ x_tweets         │
          │                              │     ├─ reddit_posts     │
          │                              │     └─ [others]         │
          │                              │                         │
          │                              │  4. PostgreSQL FTS      │
          │                              │     (keyword_search.py) │
          │                              │                         │
          │                              │     Query tsvector cols │
          │                              │     with websearch_to_  │
          │                              │     tsquery()           │
          │                              │                         │
          │                              │  5. Fusion              │
          │                              │     (fusion.py)         │
          │                              │                         │
          │                              │     Combine rankings:   │
          │                              │     • FAISS scores      │
          │                              │     • FTS ts_rank       │
          │                              │     = RRF merged result │
          │                              │                         │
          │                              │  6. Diversity filtering │
          │                              │     (evidence.py)       │
          │                              │                         │
          │                              │     ├─ Cap by platform  │
          │                              │     ├─ Cap by author    │
          │                              │     └─ Sort by recency  │
          │                              │                         │
          │                              │  7. Fetch full content  │
          │                              │     db.py reads rows    │
          │                              │                         │
          │                              │  8. Rerank              │
          │                              │     (BGE-M3 reranker)   │
          │                              │                         │
          │                              │  9. Recency blending    │
          │                              │                         │
          │                              └────────────┬────────────┘
          │                                           │
          │                    ┌──────────────────────┘
          │                    │
          │                    ▼
          │         ┌─────────────────────────────────┐
          │         │  STAGE 3: ANALYST AGENT         │
          │         │                                 │
          │         │  agents/analyst.py              │
          │         │                                 │
          │         │  1. Prepare evidence            │
          │         │     (evidence_format.py)        │
          │         │                                 │
          │         │     Format as numbered list:    │
          │         │     [1] Author: "tweet text"    │
          │         │     [2] Author: "comment text"  │
          │         │     ...                         │
          │         │                                 │
          │         │  2. Call LLM with evidence      │
          │         │     (reasoning.py)              │
          │         │                                 │
          │         │     Prompt: "Use evidence to    │
          │         │      answer: [query]"           │
          │         │                                 │
          │         │     LLM generates answer with   │
          │         │     inline citations [1][2][3] │
          │         │                                 │
          │         │  3. Extract notable quotes      │
          │         │     (analyst.py)                │
          │         │                                 │
          │         │     Pick 3-6 verbatim snippets  │
          │         │     from evidence               │
          │         │                                 │
          │         │  4. Verify citations            │
          │         │     (citation_check.py)         │
          │         │                                 │
          │         │     Markers [1], [2]... must    │
          │         │     match evidence IDs          │
          │         │     Fix or drop invalid ones    │
          │         │                                 │
          │         │  5. Assess sufficiency          │
          │         │     (analyst.py)                │
          │         │                                 │
          │         │     Return: "sufficient" /      │
          │         │              "thin" /           │
          │         │              "insufficient"     │
          │         │                                 │
          │         └────────────────┬────────────────┘
          │                          │
          │     ┌────────────────────┘
          │     │
          │     ▼
          │  ┌──────────────────────────────┐
          │  │ STAGE 4: VOLUME TREND        │
          │  │                              │
          │  │ tools/analytics_tools.py     │
          │  │                              │
          │  │ Fetch daily post counts:     │
          │  │ ├─ Query all platforms       │
          │  │ ├─ GROUP BY date             │
          │  │ └─ Calculate growth_rate_pct │
          │  │                              │
          │  │ Result:                      │
          │  │ {                            │
          │  │   "growth_rate_pct": 15.2,   │
          │  │   "daily_counts": [100, 120, │
          │  │                     135, ...]│
          │  │ }                            │
          │  └────────────────┬─────────────┘
          │                   │
          └───────┬───────────┘
                  │
                  ▼
      ┌───────────────────────────────┐
      │ BUILD RESPONSE OBJECT         │
      │                               │
      │ QueryResponse:                │
      │ {                             │
      │   "success": true,            │
      │   "session_id": "uuid",       │
      │   "answer": "...",            │
      │   "citations": [...],         │
      │   "route": "analysis",        │
      │   "evidence_sufficiency": "...",
      │   "volume_trend": {...},      │
      │   "notable_quotes": [...]     │
      │   "elapsed_seconds": 87.3     │
      │ }                             │
      └────────────┬──────────────────┘
                   │
          [Save to session_store]
                   │
                   ▼
      ┌───────────────────────────────┐
      │ RETURN to Browser             │
      │ HTTP 200 OK                   │
      │ Content-Type: application/json│
      └───────────────────────────────┘
```

---

## 3. News Media Query Flow (Simplified)

```
USER SUBMITS QUERY
        │
        ▼
POST /api/chat
{
  "query": "India border tensions latest",
  "session_id": null
}
        │
        ▼
┌────────────────────────────────┐
│ news_backend/routers/chat.py   │
│                                │
│ handle_chat() endpoint         │
└────────────┬───────────────────┘
             │
             ▼
  ┌──────────────────────┐
  │ Retrieve session ID  │
  │ or create new one    │
  │                      │
  │ session_store.py     │
  │ (Postgres table)     │
  └────────────┬─────────┘
               │
               ▼
  ┌──────────────────────────────────┐
  │ Call: run_rag_timed()            │
  │                                  │
  │ rag_pipeline_updated/pipeline.py │
  └────────────┬─────────────────────┘
               │
    ┌──────────┴──────────────────────┐
    │                                 │
    ▼                                 ▼
PLANNER          QUERY              REASONING
AGENT            RESOLVER           AGENT
│                AGENT              │
│                │                  │
▼                ▼                  ▼
Generate     OpenSearch       Synthesize
search       retrieval        answer with
queries      + GDELT          India-
for          ranking          relevance
topic                         weighting
             Returns:         
             matched          India assess:
             articles         └─ level:
             with scores         "high"/
                                  "medium"/
                                  "low"
    │                │              │
    └────────────────┴──────────────┘
                     │
                     ▼
        ┌────────────────────────┐
        │ guardrails.py:         │
        │ • Classify result      │
        │ • Sanitize answer      │
        │ • Remove harmful text  │
        └────────────┬───────────┘
                     │
                     ▼
        ┌────────────────────────┐
        │ Extract citations      │
        │ (citation_check.py)    │
        │                        │
        │ Convert [chunk_id]     │
        │ markers into CitationOut
        │ with URL + snippet     │
        └────────────┬───────────┘
                     │
                     ▼
        ┌────────────────────────┐
        │ Save turn to session   │
        │ _store.py (Postgres)   │
        │                        │
        │ Store:                 │
        │ • session_id           │
        │ • turn_id              │
        │ • role: "user"/"asst"  │
        │ • content              │
        │ • citations_json       │
        └────────────┬───────────┘
                     │
                     ▼
        ┌────────────────────────┐
        │ ChatResponse:          │
        │ {                      │
        │   "ok": true,          │
        │   "session_id": "...", │
        │   "turn_id": "...",    │
        │   "answer": "...",     │
        │   "citations": [...],  │
        │   "india_relevance": { │
        │     "level": "high",   │
        │     "weight": "85-95%" │
        │   },                   │
        │   "elapsed_ms": 2847   │
        │ }                      │
        └────────────┬───────────┘
                     │
                     ▼
        Display in ChatbotPanel
```

---

## 4. Frontend Module Routes

```
http://localhost:3000/
    │
    ├─ / ............................ Home Dashboard
    │  └─ src/pages/Home/Home.jsx
    │     ├─ Global stats
    │     ├─ 3D globe
    │     ├─ Live alerts feed
    │     └─ Investigation center
    │
    ├─ /social-media ............... Social Intelligence Chatbot
    │  └─ src/pages/SocialMedia/SocialMedia.jsx
    │     ├─ Calls POST /api/query
    │     ├─ Displays Q&A
    │     ├─ Shows citations
    │     └─ Manages sessions
    │
    ├─ /news-media ................. News Intelligence Feed
    │  └─ src/pages/NewsMedia/NewsMedia.jsx
    │     ├─ Calls POST /api/chat
    │     ├─ Shows India-relevance
    │     ├─ News timeline
    │     └─ Topic aggregation
    │
    ├─ /adsb-data .................. Live Flight Tracking
    │  └─ src/pages/AdsBData/AdsBData.jsx
    │     ├─ 3D flight visualization
    │     ├─ Border alerts
    │     └─ Aircraft telemetry
    │
    ├─ /satellite-imagery ......... Satellite Data Viewer
    │  └─ src/pages/SatelliteImagery/SatelliteImagery.jsx
    │
    ├─ /night-light-satellite ..... Night-Light Analysis
    │  └─ src/pages/NightLightSatellite/NightLightSatellite.jsx
    │
    ├─ /propaganda-detection ...... Misinformation Detection
    │  └─ src/pages/PropagandaDetection/PropagandaDetection.jsx
    │
    └─ /genai-maritime ............ Maritime Intelligence
       └─ src/pages/GenAIMaritime/GenAIMaritime.jsx
```

---

## 5. Database Schema Relationships

```
┌─────────────────────────────────────────────────────────────┐
│         shaktidb_social (Social Media Data)                 │
├─────────────────────────────────────────────────────────────┤
│                                                              │
│  ┌──────────────────┐  ┌──────────────────┐              │
│  │ facebook_posts   │  │ instagram_posts  │  [+ 8 more    │
│  │                  │  │                  │   platforms]  │
│  │ PK: id           │  │ PK: id           │               │
│  │ ├─ user_id       │  │ ├─ user_id       │               │
│  │ ├─ post_text     │  │ ├─ caption       │               │
│  │ ├─ timestamp ◄───┼──┼──┤ timestamp      │◄─ INDEXED     │
│  │ ├─ embedding ◄───┼──┼──┤ embedding      │◄─ BGE-M3     │
│  │ └─ text_search ◄─┼──┼──┤ text_search    │◄─ tsvector   │
│  │   (GIN idx)      │  │   (GIN idx)       │  + FTS index  │
│  └──────────────────┘  └──────────────────┘               │
│                                                              │
│  [Similar for: reddit_posts, x_tweets, telegram_messages   │
│               linkedin_posts, youtube_comments, youtube_   │
│               videos, pinterest_pins, snapchat_snaps]       │
│                                                              │
│  All 10 tables have:                                        │
│  • embedding (1024-dim vector, indexed by FAISS)           │
│  • tsvector + GIN index (for PostgreSQL full-text search)  │
│  • timestamp (recency filtering)                           │
│  • platform metadata (author, URL, etc.)                   │
│                                                              │
└─────────────────────────────────────────────────────────────┘
                          │
          ┌───────────────┼───────────────┐
          │               │               │
          ▼               ▼               ▼
┌──────────────────┐    [FAISS]    ┌──────────────────┐
│ PostgreSQL FTS   │    Indexes    │ Session Store    │
│                  │    (offline)  │ (In-Memory)      │
│ Build tsvector   │               │                  │
│ from text cols   │    Files:     │ Last 3 turns:    │
│                  │    • content. ├─ Turn 1: user q  │
│ Query with:      │      index    ├─ Turn 2: asst ans│
│ • websearch_to_  │    • id_map.  ├─ Turn 3: user q  │
│   tsquery()      │      json     └─ Session 1: x    │
│                  │    • [others] └─ Session 2: y    │
│ Scoring:         │               (new sessions      │
│ • ts_rank        │               created on demand) │
│ • ts_rank_cd     │                                  │
│                  │                                  │
└──────────────────┘                                  └──────────────────┘


┌─────────────────────────────────────────────────────────────┐
│         shaktidb_news (News/GDELT Data)                     │
├─────────────────────────────────────────────────────────────┤
│                                                              │
│  ┌────────────────────────────────────────────────────┐    │
│  │ articles                                           │    │
│  │ (GDELT news, indexed in OpenSearch)                │    │
│  │                                                    │    │
│  │ PK: chunk_id                                       │    │
│  │ ├─ source_url                                      │    │
│  │ ├─ sourceurl (alt field)                           │    │
│  │ ├─ heading (title)                                 │    │
│  │ ├─ chunk_text (article body/excerpt)              │    │
│  │ ├─ published_at (timestamp)                        │    │
│  │ ├─ source_domain                                   │    │
│  │ ├─ country (inferred/extracted)                    │    │
│  │ └─ metadata_json (GDELT fields)                    │    │
│  │                                                    │    │
│  │ Indexes:                                           │    │
│  │ • OpenSearch: semantic + keyword search            │    │
│  │ • published_at: range queries                      │    │
│  │ • source_domain: filtering                         │    │
│  │ • country: geopolitical routing                    │    │
│  └────────────────────────────────────────────────────┘    │
│                                                              │
│  ┌────────────────────────────────────────────────────┐    │
│  │ conversation_turns                                 │    │
│  │ (Chat history for multi-turn conversations)        │    │
│  │                                                    │    │
│  │ PK: (session_id, turn_id)                          │    │
│  │ ├─ session_id (UUID)                               │    │
│  │ ├─ turn_id (UUID)                                  │    │
│  │ ├─ role: "user" | "assistant"                      │    │
│  │ ├─ content (message text)                          │    │
│  │ ├─ citations_json (array of citation objects)      │    │
│  │ ├─ timestamp                                       │    │
│  │ └─ metadata_json (india_relevance, etc.)           │    │
│  │                                                    │    │
│  │ Indexes:                                           │    │
│  │ • session_id: conversation lookup                  │    │
│  │ • timestamp: ordering turns                        │    │
│  └────────────────────────────────────────────────────┘    │
│                                                              │
│  ┌────────────────────────────────────────────────────┐    │
│  │ news_topics                                        │    │
│  │ (Aggregated news events)                           │    │
│  │                                                    │    │
│  │ PK: topic_id                                       │    │
│  │ ├─ headline (topic title)                          │    │
│  │ ├─ snippet (summary)                               │    │
│  │ ├─ country (related country)                       │    │
│  │ ├─ published_at (first mention)                    │    │
│  │ ├─ updated_at (last update)                        │    │
│  │ └─ timeline_json (daily counts + sentiment)        │    │
│  │                                                    │    │
│  │ Indexes:                                           │    │
│  │ • country: geographic queries                      │    │
│  │ • published_at: recent topics                      │    │
│  └────────────────────────────────────────────────────┘    │
│                                                              │
│  ┌────────────────────────────────────────────────────┐    │
│  │ OpenSearch Index                                   │    │
│  │ (Real-time GDELT indexing)                         │    │
│  │                                                    │    │
│  │ Searches:                                          │    │
│  │ • Semantic search (embeddings)                     │    │
│  │ • Keyword search (full-text)                       │    │
│  │ • Hybrid search (combined)                         │    │
│  │                                                    │    │
│  │ Fields indexed:                                    │    │
│  │ • heading / body (text)                            │    │
│  │ • published_at (date range)                        │    │
│  │ • source / country (categorical)                   │    │
│  └────────────────────────────────────────────────────┘    │
│                                                              │
└─────────────────────────────────────────────────────────────┘
```

---

## 6. API Response Data Flow

```
┌──────────────────────────────────────────────┐
│ Server Response (QueryResponse or ChatResponse)
├──────────────────────────────────────────────┤
│                                              │
│ ┌─────────────────────────────────────────┐ │
│ │ "success": true                         │ │
│ └─────────────────────────────────────────┘ │
│                                              │
│ ┌─────────────────────────────────────────┐ │
│ │ "session_id": "uuid-xxx"                │ │
│ │   └─► Saved by browser (localStorage)  │ │
│ │   └─► Sent with next query              │ │
│ └─────────────────────────────────────────┘ │
│                                              │
│ ┌─────────────────────────────────────────┐ │
│ │ "answer": "Supply chain trends..."      │ │
│ │   └─► Display in ChatbotPanel            │ │
│ └─────────────────────────────────────────┘ │
│                                              │
│ ┌─────────────────────────────────────────┐ │
│ │ "citations": [                          │ │
│ │   {                                     │ │
│ │     "platform": "X/Twitter",            │ │
│ │     "author": "@logisticsexpert",       │ │
│ │     "url": "https://x.com/...",         │ │
│ │     "snippet": "Port congestion...",    │ │
│ │     "timestamp": "2026-08-10T09:30Z"    │ │
│ │   },                                    │ │
│ │   {...}                                 │ │
│ │ ]                                       │ │
│ │   └─► Render as clickable links         │ │
│ │   └─► Show in [C1] [C2] [C3] markers   │ │
│ └─────────────────────────────────────────┘ │
│                                              │
│ ┌─────────────────────────────────────────┐ │
│ │ "route": "analysis"                     │ │
│ │   └─► Indicates answer type             │ │
│ │   └─► Affects UI rendering              │ │
│ └─────────────────────────────────────────┘ │
│                                              │
│ ┌─────────────────────────────────────────┐ │
│ │ "evidence_sufficiency": "sufficient"    │ │
│ │   └─► Shows answer quality              │ │
│ │   └─► Options: sufficient/thin/insuff.  │ │
│ └─────────────────────────────────────────┘ │
│                                              │
│ ┌─────────────────────────────────────────┐ │
│ │ "volume_trend": {                       │ │
│ │   "growth_rate_pct": 15.2,              │ │
│ │   "daily_counts": [100, 120, 135...]    │ │
│ │ }                                       │ │
│ │   └─► Display as chart                  │ │
│ │   └─► Show trend analysis                │ │
│ └─────────────────────────────────────────┘ │
│                                              │
│ ┌─────────────────────────────────────────┐ │
│ │ "notable_quotes": [                     │ │
│ │   {                                     │ │
│ │     "platform": "LinkedIn",             │ │
│ │     "text": "Port congestion at LA..."  │ │
│ │   },                                    │ │
│ │   {...}                                 │ │
│ │ ]                                       │ │
│ │   └─► Highlight key evidence            │ │
│ │   └─► Verbatim from original text       │ │
│ └─────────────────────────────────────────┘ │
│                                              │
│ ┌─────────────────────────────────────────┐ │
│ │ "elapsed_seconds": 87.3                 │ │
│ │   └─► Display query latency             │ │
│ └─────────────────────────────────────────┘ │
│                                              │
│ ┌─────────────────────────────────────────┐ │
│ │ "run_stats": null                       │ │
│ │   └─► Only populated when debug=true    │ │
│ │   └─► Contains full per-stage details   │ │
│ └─────────────────────────────────────────┘ │
│                                              │
└──────────────────────────────────────────────┘
              │
              ▼
    Browser parses JSON
              │
    ┌─────────┼─────────┐
    │         │         │
    ▼         ▼         ▼
 Update   Render    Save
 state    UI      session
    │         │         │
    └─────────┼─────────┘
              │
              ▼
      User sees answer
      with citations,
      quotes, trend data
```

---

## 7. Session Management Flow

```
Session A (Social Media):
┌─────────────────────────────────────────────────┐
│ First Query (session_id=null)                   │
│                                                 │
│ Request: {query: "...", session_id: null}      │
│                                                 │
│ Server:                                         │
│ ├─ Generate new UUID: "abc-123"                │
│ ├─ Create session_store entry                  │
│ └─ Return session_id: "abc-123"                │
└───────────────────┬─────────────────────────────┘
                    │
                    ▼
┌─────────────────────────────────────────────────┐
│ Browser saves session_id to localStorage       │
│ or component state                             │
└───────────────────┬─────────────────────────────┘
                    │
                    ▼
┌─────────────────────────────────────────────────┐
│ Second Query (follow-up)                       │
│                                                 │
│ Request: {query: "More details?",              │
│           session_id: "abc-123"}               │
│                                                 │
│ Server:                                         │
│ ├─ Retrieve session "abc-123"                  │
│ ├─ Load last 3 turns from memory               │
│ ├─ Add new query as Turn 4                     │
│ ├─ If > 3 turns, drop oldest (1)               │
│ ├─ Now window: [2, 3, 4]                       │
│ └─ Return new answer with citations            │
└───────────────────┬─────────────────────────────┘
                    │
                    ▼
┌─────────────────────────────────────────────────┐
│ Third Query (another follow-up)                │
│                                                 │
│ Window slides: [2, 3, 4] → [3, 4, 5]          │
│                                                 │
│ (Turn 2 dropped, Turn 5 added)                 │
│                                                 │
│ This is sliding-window conversation memory     │
└─────────────────────────────────────────────────┘


Session B (News Media):
┌─────────────────────────────────────────────────┐
│ First Query (session_id=null)                   │
│                                                 │
│ Request: {query: "...", session_id: null}      │
│                                                 │
│ Server:                                         │
│ ├─ Generate new UUID: "xyz-456"                │
│ ├─ Create Postgres row in                      │
│ │  conversation_turns table                    │
│ ├─ Store Turn 1 (user message)                 │
│ ├─ Compute RAG answer                          │
│ └─ Store Turn 2 (assistant message) + citations│
│    with session_id: "xyz-456"                  │
└───────────────────┬─────────────────────────────┘
                    │
                    ▼
┌─────────────────────────────────────────────────┐
│ GET /api/sessions/xyz-456/history              │
│                                                 │
│ Server queries:                                 │
│ SELECT * FROM conversation_turns               │
│ WHERE session_id = "xyz-456"                   │
│ ORDER BY turn_timestamp                        │
│                                                 │
│ Returns: [Turn 1 user, Turn 2 assistant, ...]  │
│                                                 │
│ (All turns kept — no sliding window)           │
└────────────────────────────────────────────────┘


DELETE /api/sessions/{id} (Either backend):
┌─────────────────────────────────────────────────┐
│ Social: Remove from session_store (in-memory)  │
│ News: DELETE FROM conversation_turns           │
│       WHERE session_id = "{id}"                 │
│                                                 │
│ Response: 204 No Content                       │
└─────────────────────────────────────────────────┘
```

---

**End of Visual Documentation**
