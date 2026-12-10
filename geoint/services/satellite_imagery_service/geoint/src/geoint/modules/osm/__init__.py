"""osm (engine): OSM basemap tiles, geocode proxy, update status, applying a diff. Customer-neutral.

STATUS: the owner-side contract for the update status `ingestion_service.osm_sync` delivers. Serving tiles/geocoding stays with the
existing OSM Live Server containers (shared infrastructure) for now. Fortress `osm` adds change events inside watched places.
"""
