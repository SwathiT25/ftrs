### Luna (Volta) — 2026-10-05 10:11:30

# User-deferred frontend audit items

These are intentionally deferred, not active unfinished authorized work. No
production/runtime acceptance follows from existing source/broker approvals.

## H6 — Social Monitoring integration

- Decision, 2026-10-05: user said **"leave it for now"** about actual source.
- Why/dependency: compatible standalone frontend source has not been provided/
  found; real opaque-origin integration/isolation cannot be established from a
  dummy fixture. Stop source discovery/requests and harness-startup work.
- Current safe behavior: keep production integration disabled; retain reviewed
  parent-capability/server-broker correctness without claiming real-app proof.
- Revisit: `src/pages/SocialMonitor/SocialMonitor.jsx`, `bridge.js`,
  `backend/socialmon_backend/broker.py`. On explicit resume, obtain an identified
  frontend revision and verify its compatibility with parent-memory capability,
  per-frame MessageChannel, strict API scope, opaque iframe/CSP and logout/
  unmount/TTL revocation; no platform/upstream JWT sent to the frame. Enable
  only after main/user review and separately authorized runtime/deployment work.

## AH1 — Trusted geometry and runtime breach producer

- Decision, 2026-10-05: user said **"again leave it for now. those which I am
  saying to leave document it so that ww can revisit"**.
- Why/dependency: no approved provenance geometry artifact; an unpinned remote
  dataset or bounding-box fallback does not establish verified airspace.
- Current safe behavior: no verified-geometry/runtime-breach production claim;
  do not implement the producer or edit the ingestor under this deferral.
  UI nationality/emergency corrections remain authorized to Chandrasekhar;
  this deferral does NOT exclude them. Unknown nationality stays unknown;
  callsign/operator/India-bound guesses are not authoritative nationality.
- Revisit: `backend/adsb_backend/ingestor/ingest_shakti.py`,
  `ingestor/country_lookup.py`, `backend/adsb_backend/main_v3.py`,
  `src/pages/AdsBData/app/lib/flightUtils.js`,
  `components/DetailPanel/tabs/AnomaliesTab.jsx`, `OverviewTab.jsx`,
  `components/Sidebar/BorderWatchPanel.jsx` (frontend paths relative to
  `src/pages/AdsBData/app/`). First approve artifact publisher/revision/checksum,
  license, CRS, extent and disputed-boundary policy. Then approve writer contract
  for trusted provenance fields, same-aircraft identity, ordered aware timestamps
  and authoritative nationality exclusions; prove failure/unknown handling
  before claiming runtime alerts. Separate ingestor/runtime authorization needed.

## Daily Digest — Ownership/semantics

- Decision: prior explicit user deferral, retained on 2026-10-05; not reopened
  by the renewed COMPLETE request. No new ownership decision inferred.
- Why/dependency: user choice of global/per-user ownership and edit authority
  remains deferred. H5 taxonomy-preservation fixes are separate and implemented.
- Current safe behavior: preserve existing global ownership, scheduler/storage
  semantics and UI; no global/last-editor redesign or ownership migration.
- Revisit: `src/pages/Summarizer/DailyDigest.jsx`,
  `backend/summarizer_backend/routers/digest.py`, `services/digest_store.py`,
  `services/scheduler.py`, `schemas/digest.py`, `migrations/digest_schema.sql`
  (backend paths relative to `backend/summarizer_backend/`). On explicit resume,
  agree owner/access/edit policy, compatibility and rollout criteria before
  changing API/storage/scheduler/UI; preserve saved filters on taxonomy failure.
  No applied migration, data cleanup, email or deployment without separate approval.
