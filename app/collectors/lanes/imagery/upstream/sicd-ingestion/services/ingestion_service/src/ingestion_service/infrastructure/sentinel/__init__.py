"""The Sentinel-2 satellite basemap: the internet-facing part (STAC discovery) and its cache.

The source project (GeoLibre satellite_tiles) runs one machine that searches Planetary Computer,
downloads and processes the scenes. This package carries only what needs the internet: the
per-country STAC cache that tells the processor which scenes to read. The processing itself
(compositing, tone mapping, MBTiles) stays on the app side and reads this cache from the shared
folder.
"""
