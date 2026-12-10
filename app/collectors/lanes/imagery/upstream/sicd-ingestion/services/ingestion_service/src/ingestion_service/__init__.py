"""ingestion_service: every scraper/ingestor of GeoInt and Fortress, as its own service (own image, own failure domain).

It owns no business tables: only a run ledger. Data is handed to the owning package through its internal ingest endpoint
(see infrastructure/delivery). Layout follows the SNSF revamp services: platform, api, runner (the kit), workers, infrastructure.
"""
__version__ = "0.1.0"
