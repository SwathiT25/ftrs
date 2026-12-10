
### p50

| Workload | DuckDB as GeoInt is today | DuckDB + spatial (indexed) | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS (reference) | GeoServer on ShaktiGIS | GeoServer on PostGIS (reference) |
|---|---:|---:|---:|---:|---:|---:|
| W1 review layer: small run (1-5 polygons) | 4.0 | 2.8 | 0.3 | 0.4 | 22.7 | 16.2 |
| W1 review layer: medium run (6-50) | 3.0 | 2.1 | 0.3 | 0.3 | 23.1 | 17.4 |
| W1 review layer: large run (>50) | 12.6 | 2.9 | 2.2 | 1.7 | 49.2 | 39.4 |
| W2 map view: ~4 km window | 1,642 | 7.0 | 49.7 | 8.8 | 186 | 116 |
| W2 map view: ~40 km window | 1,493 | 34.0 | 233 | 41.6 | 629 | 434 |
| W2 map view: ~400 km window | 340 | 44.9 | 388 | 88.0 | 1,714 | 689 |
| W3 click: which place contains this point | 16.9 | 0.6 | 0.2 | 0.2 | 21.6 | 18.3 |
| W3b nearest places within 0.25 deg | 24.5 | 5.9 | 11.0 | 0.3 | n/a | n/a |
| W4 which picture tiles cover this window (~40 km) | 4.1 | 155 | 15.5 | 2.3 | 25.8 | 16.2 |
| W5a changed area per place (aggregate, all polygons) | 4.0 | 7.1 | 39.3 | 33.5 | n/a | n/a |
| W5b top places by changed area, last 90 days | 3.6 | 2.6 | 1.9 | 2.0 | n/a | n/a |
| W5c spatial join: polygons inside 5 places | 1,152 | 805 | 14.1 | 2.5 | n/a | n/a |
| W6 scan history of a place (3-table join) | 4.3 | 10.4 | 6.1 | 5.7 | n/a | n/a |
| WMS server-side map picture (768x512 PNG, ~40 km) | n/a | n/a | n/a | n/a | 241 | 91.9 |

### p95

| Workload | DuckDB as GeoInt is today | DuckDB + spatial (indexed) | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS (reference) | GeoServer on ShaktiGIS | GeoServer on PostGIS (reference) |
|---|---:|---:|---:|---:|---:|---:|
| W1 review layer: small run (1-5 polygons) | 8.1 | 6.2 | 0.6 | 0.8 | 27.7 | 17.7 |
| W1 review layer: medium run (6-50) | 7.4 | 6.1 | 1.5 | 0.7 | 38.4 | 27.1 |
| W1 review layer: large run (>50) | 46.6 | 7.6 | 10.8 | 8.7 | 159 | 146 |
| W2 map view: ~4 km window | 1,778 | 88.9 | 755 | 117 | 1,471 | 929 |
| W2 map view: ~40 km window | 1,704 | 165 | 1,403 | 221 | 3,294 | 1,808 |
| W2 map view: ~400 km window | 788 | 56.3 | 651 | 241 | 3,788 | 1,119 |
| W3 click: which place contains this point | 50.0 | 0.8 | 0.8 | 0.3 | 31.3 | 22.7 |
| W3b nearest places within 0.25 deg | 62.5 | 10.4 | 12.4 | 0.7 | n/a | n/a |
| W4 which picture tiles cover this window (~40 km) | 8.8 | 296 | 40.4 | 5.1 | 42.4 | 19.3 |
| W5a changed area per place (aggregate, all polygons) | 8.1 | 8.8 | 52.7 | 40.5 | n/a | n/a |
| W5b top places by changed area, last 90 days | 6.9 | 5.5 | 2.0 | 2.3 | n/a | n/a |
| W5c spatial join: polygons inside 5 places | 1,295 | 915 | 173 | 5.3 | n/a | n/a |
| W6 scan history of a place (3-table join) | 17.6 | 18.6 | 7.3 | 12.1 | n/a | n/a |
| WMS server-side map picture (768x512 PNG, ~40 km) | n/a | n/a | n/a | n/a | 1,623 | 387 |

### p99

| Workload | DuckDB as GeoInt is today | DuckDB + spatial (indexed) | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS (reference) | GeoServer on ShaktiGIS | GeoServer on PostGIS (reference) |
|---|---:|---:|---:|---:|---:|---:|
| W1 review layer: small run (1-5 polygons) | 9.2 | 8.2 | 0.9 | 2.6 | 29.8 | 18.8 |
| W1 review layer: medium run (6-50) | 10.6 | 7.5 | 2.4 | 1.4 | 48.0 | 33.6 |
| W1 review layer: large run (>50) | 158 | 20.4 | 33.9 | 24.8 | 344 | 300 |
| W2 map view: ~4 km window | 1,832 | 99.1 | 813 | 129 | 1,555 | 1,038 |
| W2 map view: ~40 km window | 1,722 | 262 | 1,626 | 322 | 3,590 | 2,124 |
| W2 map view: ~400 km window | 1,726 | 58.1 | 1,009 | 295 | 3,879 | 1,180 |
| W3 click: which place contains this point | 60.2 | 0.9 | 0.9 | 0.5 | 36.5 | 24.0 |
| W3b nearest places within 0.25 deg | 65.9 | 13.1 | 34.1 | 1.8 | n/a | n/a |
| W4 which picture tiles cover this window (~40 km) | 12.3 | 395 | 62.4 | 6.7 | 51.7 | 20.5 |
| W5a changed area per place (aggregate, all polygons) | 10.1 | 9.3 | 56.1 | 41.4 | n/a | n/a |
| W5b top places by changed area, last 90 days | 8.1 | 8.1 | 2.3 | 2.7 | n/a | n/a |
| W5c spatial join: polygons inside 5 places | 1,296 | 935 | 234 | 9.0 | n/a | n/a |
| W6 scan history of a place (3-table join) | 21.8 | 20.2 | 10.8 | 19.2 | n/a | n/a |
| WMS server-side map picture (768x512 PNG, ~40 km) | n/a | n/a | n/a | n/a | 1,721 | 445 |

### payload

| Workload | DuckDB as GeoInt is today | DuckDB + spatial (indexed) | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS (reference) | GeoServer on ShaktiGIS | GeoServer on PostGIS (reference) |
|---|---:|---:|---:|---:|---:|---:|
| W1 review layer: small run (1-5 polygons) | 2 rows / 2 KB | 2 rows / 2 KB | 2 rows / 2 KB | 2 rows / 2 KB | 2 rows / 2 KB | 2 rows / 2 KB |
| W1 review layer: medium run (6-50) | 15 rows / 20 KB | 15 rows / 18 KB | 15 rows / 18 KB | 15 rows / 14 KB | 15 rows / 13 KB | 15 rows / 13 KB |
| W1 review layer: large run (>50) | 144 rows / 281 KB | 144 rows / 250 KB | 144 rows / 250 KB | 144 rows / 225 KB | 144 rows / 189 KB | 144 rows / 189 KB |
| W2 map view: ~4 km window | 415 rows / 2,347 KB | 415 rows / 2,347 KB | 415 rows / 2,347 KB | 415 rows / 2,276 KB | 417 rows / 2,030 KB | 418 rows / 2,030 KB |
| W2 map view: ~40 km window | 3,043 rows / 4,901 KB | 3,043 rows / 4,901 KB | 3,043 rows / 6,135 KB | 3,043 rows / 6,251 KB | 3,043 rows / 5,534 KB | 3,043 rows / 5,360 KB |
| W2 map view: ~400 km window | 4,899 rows / 4,915 KB | 4,899 rows / 4,915 KB | 4,899 rows / 7,462 KB | 4,899 rows / 12,141 KB | 4,899 rows / 10,132 KB | 4,899 rows / 6,100 KB |
| W3 click: which place contains this point | 1 rows / 0 KB | 1 rows / 0 KB | 1 rows / 0 KB | 1 rows / 0 KB | 1 rows / 1 KB | 1 rows / 1 KB |
| W3b nearest places within 0.25 deg | 9 rows / 1 KB | 9 rows / 1 KB | 9 rows / 1 KB | 9 rows / 1 KB | n/a | n/a |
| W4 which picture tiles cover this window (~40 km) | 918 rows / 0 KB | 918 rows / 0 KB | 918 rows / 0 KB | 918 rows / 0 KB | 918 rows / 1 KB | 918 rows / 1 KB |
| W5a changed area per place (aggregate, all polygons) | 20 rows / 1 KB | 20 rows / 1 KB | 20 rows / 1 KB | 20 rows / 1 KB | n/a | n/a |
| W5b top places by changed area, last 90 days | 20 rows / 1 KB | 20 rows / 1 KB | 20 rows / 1 KB | 20 rows / 1 KB | n/a | n/a |
| W5c spatial join: polygons inside 5 places | 2 rows / 0 KB | 2 rows / 0 KB | 2 rows / 0 KB | 2 rows / 0 KB | n/a | n/a |
| W6 scan history of a place (3-table join) | 1 rows / 0 KB | 1 rows / 0 KB | 1 rows / 0 KB | 1 rows / 0 KB | n/a | n/a |
| WMS server-side map picture (768x512 PNG, ~40 km) | n/a | n/a | n/a | n/a | 1 rows / 84 KB | 1 rows / 84 KB |

### conc_gis


**requests per second**

| Clients | DuckDB as GeoInt is today | DuckDB + spatial (indexed) | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS (reference) | GeoServer on ShaktiGIS | GeoServer on PostGIS (reference) |
|---|---:|---:|---:|---:|---:|---:|
| 1 | 2.2 | 70.0 | 10.4 | 66.8 | 3.4 | 5.6 |
| 4 | 6.8 | 182 | 43.2 | 219 | 13.5 | 22.9 |
| 16 | 9.9 | 198 | 62.6 | 238 | 21.2 | 20.9 |
| 64 | 6.1 | 146 | 45.7 | 169 | 18.8 | 17.8 |

**median latency (ms)**

| Clients | DuckDB as GeoInt is today | DuckDB + spatial (indexed) | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS (reference) | GeoServer on ShaktiGIS | GeoServer on PostGIS (reference) |
|---|---:|---:|---:|---:|---:|---:|
| 1 | 23.1 | 2.9 | 1.1 | 0.7 | 25.6 | 23.4 |
| 4 | 24.7 | 4.7 | 1.0 | 1.0 | 28.3 | 25.3 |
| 16 | 78.8 | 46.4 | 2.5 | 28.4 | 99.0 | 51.0 |
| 64 | 2,122 | 292 | 86.3 | 188 | 1,902 | 1,743 |

**p95 latency (ms)**

| Clients | DuckDB as GeoInt is today | DuckDB + spatial (indexed) | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS (reference) | GeoServer on ShaktiGIS | GeoServer on PostGIS (reference) |
|---|---:|---:|---:|---:|---:|---:|
| 1 | 1,717 | 79.3 | 708 | 99.4 | 1,469 | 1,104 |
| 4 | 1,779 | 112 | 628 | 109 | 1,339 | 823 |
| 16 | 6,411 | 258 | 1,615 | 262 | 3,562 | 4,189 |
| 64 | 28,409 | 828 | 7,814 | 914 | 7,147 | 8,814 |

**p99 latency (ms)**

| Clients | DuckDB as GeoInt is today | DuckDB + spatial (indexed) | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS (reference) | GeoServer on ShaktiGIS | GeoServer on PostGIS (reference) |
|---|---:|---:|---:|---:|---:|---:|
| 1 | 1,895 | 156 | 1,413 | 209 | 3,285 | 1,739 |
| 4 | 1,848 | 231 | 1,485 | 220 | 3,236 | 1,811 |
| 16 | 7,977 | 425 | 3,436 | 476 | 8,283 | 8,569 |
| 64 | 31,235 | 1,319 | 15,060 | 2,331 | 13,764 | 15,426 |

**failed requests**

| Clients | DuckDB as GeoInt is today | DuckDB + spatial (indexed) | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS (reference) | GeoServer on ShaktiGIS | GeoServer on PostGIS (reference) |
|---|---:|---:|---:|---:|---:|---:|
| 1 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| 4 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| 16 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| 64 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |

### conc_app


**requests per second**

| Clients | DuckDB as GeoInt is today | DuckDB + spatial (indexed) | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS (reference) |
|---|---:|---:|---:|---:|
| 1 | 3.3 | 94.4 | 23.0 | 92.7 |
| 4 | 13.4 | 216 | 56.6 | 286 |
| 16 | 14.6 | 270 | 89.2 | 293 |
| 64 | 12.6 | 239 | 58.4 | 212 |

**median latency (ms)**

| Clients | DuckDB as GeoInt is today | DuckDB + spatial (indexed) | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS (reference) |
|---|---:|---:|---:|---:|
| 1 | 9.7 | 3.5 | 2.9 | 2.3 |
| 4 | 11.3 | 6.2 | 3.3 | 3.1 |
| 16 | 50.5 | 28.0 | 7.1 | 22.2 |
| 64 | 1,502 | 182 | 93.2 | 155 |

**p95 latency (ms)**

| Clients | DuckDB as GeoInt is today | DuckDB + spatial (indexed) | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS (reference) |
|---|---:|---:|---:|---:|
| 1 | 1,649 | 56.5 | 286 | 57.1 |
| 4 | 1,648 | 88.8 | 503 | 75.1 |
| 16 | 5,282 | 203 | 1,036 | 212 |
| 64 | 17,482 | 553 | 5,524 | 737 |

**p99 latency (ms)**

| Clients | DuckDB as GeoInt is today | DuckDB + spatial (indexed) | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS (reference) |
|---|---:|---:|---:|---:|
| 1 | 1,872 | 143 | 875 | 172 |
| 4 | 1,860 | 203 | 1,446 | 184 |
| 16 | 6,689 | 408 | 2,644 | 474 |
| 64 | 21,641 | 867 | 15,699 | 1,904 |

**failed requests**

| Clients | DuckDB as GeoInt is today | DuckDB + spatial (indexed) | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS (reference) |
|---|---:|---:|---:|---:|
| 1 | 0.0 | 0.0 | 0.0 | 0.0 |
| 4 | 0.0 | 0.0 | 0.0 | 0.0 |
| 16 | 0.0 | 0.0 | 0.0 | 0.0 |
| 64 | 0.0 | 0.0 | 0.0 | 0.0 |

### write


**commits per second**

| Writers | DuckDB as GeoInt is today | DuckDB + spatial (indexed) | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS (reference) |
|---|---:|---:|---:|---:|
| 1 | 76.6 | 83.6 | 341 | 355 |
| 4 | 106 | 115 | 164 | 711 |
| 16 | 110 | 115 | 722 | 2,276 |

**median commit latency (ms)**

| Writers | DuckDB as GeoInt is today | DuckDB + spatial (indexed) | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS (reference) |
|---|---:|---:|---:|---:|
| 1 | 12.7 | 12.0 | 2.9 | 2.7 |
| 4 | 35.6 | 34.0 | 23.9 | 5.6 |
| 16 | 127 | 129 | 20.8 | 6.6 |

**p95 commit latency (ms)**

| Writers | DuckDB as GeoInt is today | DuckDB + spatial (indexed) | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS (reference) |
|---|---:|---:|---:|---:|
| 1 | 18.0 | 12.6 | 3.3 | 3.2 |
| 4 | 73.0 | 50.3 | 50.7 | 6.3 |
| 16 | 415 | 364 | 47.0 | 9.7 |

**errors**

| Writers | DuckDB as GeoInt is today | DuckDB + spatial (indexed) | ShaktiDB + ShaktiGIS | PostgreSQL + PostGIS (reference) |
|---|---:|---:|---:|---:|
| 1 | 0.0 | 0.0 | 0.0 | 0.0 |
| 4 | 0.0 | 0.0 | 0.0 | 0.0 |
| 16 | 0.0 | 0.0 | 0.0 | 0.0 |

### stats

| Engine / phase | peak CPU % | peak memory |
|---|---:|---:|
| duck_asis_check | 171 | 420 MiB |
| duck_asis_concmixapp | 820 | 2,464 MiB |
| duck_asis_concmixgis | 840 | 2,699 MiB |
| duck_asis_single | 149 | 615 MiB |
| duck_asis_write | 68 | 109 MiB |
| duck_spatial_concmixapp | 611 | 4,847 MiB |
| duck_spatial_concmixgis | 520 | 4,732 MiB |
| duck_spatial_single | 130 | 497 MiB |
| duck_spatial_write | 63 | 69 MiB |
| gs_postgis_check | 138 | 1,761 MiB |
| gs_postgis_concmixgis | 523 | 2,338 MiB |
| gs_postgis_single | 144 | 2,222 MiB |
| gs_shakti_check | 122 | 1,706 MiB |
| gs_shakti_concmixgis | 417 | 2,292 MiB |
| gs_shakti_single | 229 | 2,108 MiB |
| postgis_check | 40 | 165 MiB |
| postgis_concmixapp | 670 | 982 MiB |
| postgis_concmixgis | 584 | 965 MiB |
| postgis_explain | 8 | 402 MiB |
| postgis_single | 195 | 349 MiB |
| postgis_write | 84 | 108 MiB |
| shakti_check | 101 | 309 MiB |
| shakti_concmixapp | 828 | 2,643 MiB |
| shakti_concmixgis | 812 | 2,504 MiB |
| shakti_explain | 13 | 775 MiB |
| shakti_single | 112 | 483 MiB |
| shakti_write | 7 | 96 MiB |
