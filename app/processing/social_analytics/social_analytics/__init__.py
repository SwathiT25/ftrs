"""
Self-contained Social Media Analytics & Risk Profiling Pipeline for Fortress SNSF.

Runs directly against PostgreSQL via ``socialmon_backend.database.engine`` with
zero dependencies on external repositories or DuckDB/parquet files.

Stages:
  1. ``post_enrichment``    – Sentiment/tone, readability, engagement & virality -> ``post_enrichment``
  2. ``comment_enrichment`` – YouTube comment sentiment & daily audience rollup -> ``comment_enrichment``, ``audience_metrics_daily``
  3. ``metrics_calculator`` – Real stats_v2 trend/growth/accel/momentum/burst/alert metrics -> ``metrics_daily``, ``alert_candidates``, ``burst_episodes``
  4. ``cross_platform``     – Shared URL, story & semantic event linking -> ``cross_platform_*``
  5. ``entity_rollup``      – Entity summary & verified-preserving rollup -> ``entity_tracking_summary``, ``entity_aggregate_rollup``
  6. ``risk_profiling``     – Deterministic UN Rabat threat scoring & surge velocity -> ``entity_risk_profiles``
"""
