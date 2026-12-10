"""Shared authentication primitives for both FastAPI apps.

The social app (``app/api.py``) and the news app (``news_backend/main.py``)
are separate FastAPI instances composed by ``unified_api.py``, but they share
one user store and one token format. A FastAPI dependency is just a callable,
so a single copy in ``auth.deps`` serves both rather than each app growing its
own.

Accounts live in the ``app_users`` table in the news database (``NEWS_PG_*``);
see ``news_backend/migrations/app_users.sql``.
"""
