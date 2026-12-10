"""ADS-B flight tracking — folded in from flight_tracking_adsb_pipeline.

Live aircraft surveillance over ``fortress_ntxx_db``: tracking, history,
trajectory prediction, anomaly rules, border-zone watch and an LLM analyst
chat. Ported from the standalone deployment this platform used to reach by
iframing it under ``/flight/``; the proxy hop and its duplicate SQL layer in
``proxy.cjs`` are gone.

**This child is prefix-stripped.** It is mounted at ``/api/adsb`` and its own
routes carry bare ``/api/...`` paths, so ``unified_api`` rewrites
``scope["path"]`` before dispatching, exactly as it does for socialmon. Hence
the doubled segment in real URLs::

    /api/adsb/api/flights  ->  this app sees  /api/flights

Stripping rather than renaming 76 routes is deliberate: seven of its top-level
prefixes (``/api/auth``, ``/api/chat``, ``/api/chats``, ``/api/user``,
``/api/admin``, ``/api/statistics``, ``/api/health``) collide head-on with
prefixes News and Social already own. Editing them in place would mean
rewriting every call site in the ported frontend too, and would leave this
module permanently diverged from the upstream project it is still tracked
against.

**Auth stays self-contained.** It keeps its own cookie session
(``session_token``) over its own ``users`` / ``user_sessions`` tables in
``fortress_ntxx_db``, deliberately *not* the platform's JWT over ``app_users``.
Its per-user alert preferences, admin approval queue and RBAC all carry
foreign keys into those tables; re-pointing them at the platform's user store
would mean rebuilding those three features rather than porting them.

**Import must stay side-effect-free.** ``unified_api`` imports every child at
process start and the offline test suite imports it with no ``.env`` at all.
Database configuration is therefore resolved in the lifespan, not at import,
and a missing or unreachable database degrades this backend alone instead of
stopping the platform from booting.
"""
