"""The Sentinel-2 basemap must keep drawing past the last real zoom (14): the stretched tile, never the blank OSM base."""
from fortress.modules.satellite_basemap.api import routes


def _style():
    return {
        "sources": {"src_nepal": {"type": "raster", "url": "x"}, "osm-light-base": {"type": "raster", "tiles": ["https://tile.openstreetmap.org/{z}/{x}/{y}.png"]}},
        "layers": [{"id": "layer_nepal", "type": "raster", "source": "src_nepal", "minzoom": 0, "maxzoom": 14}, {"id": "osm-light-base", "type": "raster", "source": "osm-light-base"}],
    }


def test_layers_stay_visible_past_the_native_zoom(monkeypatch):
    monkeypatch.delenv("FORTRESS_SATELLITE_VIEW_MAX_ZOOM", raising=False)
    s = _style()
    routes._allow_overzoom(s)
    assert s["layers"][0]["maxzoom"] == 20
    assert s["sources"]["src_nepal"]["maxzoom"] == 14
    assert "maxzoom" not in s["sources"]["osm-light-base"]          # the OSM base keeps its own settings


def test_view_zoom_is_configurable_and_never_below_native(monkeypatch):
    monkeypatch.setenv("FORTRESS_SATELLITE_VIEW_MAX_ZOOM", "17")
    s = _style(); routes._allow_overzoom(s)
    assert s["layers"][0]["maxzoom"] == 17
    monkeypatch.setenv("FORTRESS_SATELLITE_VIEW_MAX_ZOOM", "3")
    assert routes._view_max_zoom() == 14
