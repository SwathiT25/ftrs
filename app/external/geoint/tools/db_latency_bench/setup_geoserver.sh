#!/bin/bash
# Publish the three spatial tables in GeoServer for BOTH back ends: workspace "bench" = ShaktiDB+ShaktiGIS (through shakti_geoserver_shim.sql), workspace "benchpg" = real PostGIS 18 (reference).
GS=${GS:-http://127.0.0.1:18080/geoserver/rest}; A="-u ${BENCH_GS_USER:-admin}:${BENCH_GS_PASSWORD:?set BENCH_GS_PASSWORD}"; H='Content-Type: application/json'
store() { # workspace store host user
  curl -s $A -XPOST -H "$H" $GS/workspaces -d "{\"workspace\":{\"name\":\"$1\"}}" -o /dev/null
  curl -s $A -XPOST -H "$H" $GS/workspaces/$1/datastores -o /dev/null -w "store $1/$2 -> %{http_code}\n" -d "{\"dataStore\":{\"name\":\"$2\",\"connectionParameters\":{\"entry\":[{\"@key\":\"dbtype\",\"\$\":\"postgis\"},{\"@key\":\"host\",\"\$\":\"$3\"},{\"@key\":\"port\",\"\$\":\"5432\"},{\"@key\":\"database\",\"\$\":\"bench\"},{\"@key\":\"schema\",\"\$\":\"public\"},{\"@key\":\"user\",\"\$\":\"$4\"},{\"@key\":\"passwd\",\"\$\":\"${BENCH_PG_PASSWORD:?set BENCH_PG_PASSWORD}\"},{\"@key\":\"Expose primary keys\",\"\$\":\"true\"},{\"@key\":\"Estimated extends\",\"\$\":\"false\"},{\"@key\":\"Loose bbox\",\"\$\":\"true\"},{\"@key\":\"preparedStatements\",\"\$\":\"false\"},{\"@key\":\"max connections\",\"\$\":\"40\"},{\"@key\":\"min connections\",\"\$\":\"5\"}]}}}"
}
layer() { # workspace store table
  local bb='"minx":72.0,"maxx":104.0,"miny":26.0,"maxy":45.0,"crs":"EPSG:4326"'
  curl -s $A -XPOST -H "$H" $GS/workspaces/$1/datastores/$2/featuretypes -o /dev/null -w "layer $1:$3 -> %{http_code}\n" \
    -d "{\"featureType\":{\"name\":\"$3\",\"nativeName\":\"$3\",\"title\":\"$3\",\"srs\":\"EPSG:4326\",\"nativeCRS\":\"EPSG:4326\",\"projectionPolicy\":\"FORCE_DECLARED\",\"enabled\":true,\"nativeBoundingBox\":{$bb},\"latLonBoundingBox\":{$bb}}}"
}
store bench shakti "${BENCH_SHAKTI_HOST:?set BENCH_SHAKTI_HOST}" shakti
store benchpg postgis "${BENCH_POSTGIS_HOST:?set BENCH_POSTGIS_HOST}" postgres
for t in change_features places imagery_tiles; do layer bench shakti $t; layer benchpg postgis $t; done
