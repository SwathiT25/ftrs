"""Analyst feedback backend.

Owns ``/api/feedback``. The analyst survey still uses ``app_feedback``. The
customer workflow (modules, batches, observations, reports) uses the tables
in ``migrations/customer_feedback.sql``, in the same news database, and stores
``app_users.id`` from the bearer token. ``backend/auth/`` is reused unchanged.
"""
