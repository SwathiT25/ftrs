"""RBAC route policies for /fortress/weather/*."""
from __future__ import annotations

from geoint.sdk import PolicySpec

_WEATHER_VIEW = "fortress_sicd.weather.view"


def route_policies() -> dict[tuple[str, str], PolicySpec]:
    s = lambda perm: PolicySpec(permission=perm)  # noqa: E731
    return {
        ("GET", "/fortress/weather/status"): s(_WEATHER_VIEW),
        ("GET", "/fortress/weather/variables"): s(_WEATHER_VIEW),
        ("GET", "/fortress/weather/legend/{layer}"): s(_WEATHER_VIEW),
        ("GET", "/fortress/weather/timeline"): s(_WEATHER_VIEW),
        ("GET", "/fortress/weather/point"): s(_WEATHER_VIEW),
        ("GET", "/fortress/weather/point/series"): s(_WEATHER_VIEW),
        ("GET", "/fortress/weather/isobars/{time_str}.geojson"): s(_WEATHER_VIEW),
        ("GET", "/fortress/weather/wind/{date_str}/{hour_str}.json"): s(_WEATHER_VIEW),
        ("GET", "/fortress/weather/wind/{date_str}/{hour_str}.png"): s(_WEATHER_VIEW),
        ("GET", "/fortress/weather/tiles/{layer}/{z}/{x}/{y}.png"): s(_WEATHER_VIEW),
    }
