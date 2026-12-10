"""nightlight (engine): VIIRS DNB night-light products as a catalog the map can show and any place can be measured against. Customer-neutral.

The ingestion container finds / downloads / processes the nights and delivers one unit per night; this engine validates it, keeps the catalog and serves the picture,
the footprint and zonal statistics (rasterio only, windowed: the 21600 x 37200 grid is never loaded). Fortress `nightlight` adds places, rules and alerts.
"""
