"""Social media monitoring backend (was Social-Media/backend).

Pipeline/keyword/channel/log/statistics administration for ten platforms, over
its own SQLAlchemy database (DB_* in backend/.env) -- entirely separate from the
social RAG backend in ``backend/app/``, which only reads posts for retrieval.

Mounted under ``/api/socialmon``. Its routers declare bare ``/api/auth`` and
``/api/users`` prefixes, which collide head-on with this platform's own auth
surface in ``backend/auth/``, so ``unified_api`` strips the ``/api/socialmon``
prefix from the request path before forwarding rather than re-registering any
route here. A request to ``/api/socialmon/api/platforms/reddit/overview`` reaches
this app as ``/api/platforms/reddit/overview``.

The imports were rewritten from top-level (``from routers.system import ...``) to
package-absolute (``from socialmon_backend.routers.system import ...``) so the
tree imports as a package inside the unified process instead of needing its own
directory on sys.path.
"""
