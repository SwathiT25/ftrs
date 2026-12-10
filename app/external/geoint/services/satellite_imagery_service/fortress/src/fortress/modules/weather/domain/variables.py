"""Canonical weather variables, units, display ranges, and RGBA color ramps."""
from __future__ import annotations

from typing import Any

WEATHER_VARIABLES: tuple[dict[str, Any], ...] = (
    {"id": "temperature_2m", "name": "Temperature (2m)", "short": "Temperature", "unit": "°C", "display_range": [-20, 45], "log": False},
    {"id": "precipitation", "name": "Precipitation", "short": "Precipitation", "unit": "mm/h", "display_range": [0, 30], "log": False},
    {"id": "wind_speed_10m", "name": "Wind Speed (10m)", "short": "Wind Speed", "unit": "km/h", "display_range": [0, 35], "log": False},
    {"id": "cloud_cover", "name": "Cloud Cover", "short": "Cloud Cover", "unit": "%", "display_range": [0, 100], "log": False},
    {"id": "relative_humidity_2m", "name": "Relative Humidity", "short": "Humidity", "unit": "%", "display_range": [0, 100], "log": False},
    {"id": "snow_depth", "name": "Snow Depth", "short": "Snow Depth", "unit": "cm", "display_range": [0, 500], "log": False},
)

VALID_VARIABLE_IDS: frozenset[str] = frozenset(v["id"] for v in WEATHER_VARIABLES)
VALID_PROFILES: frozenset[str] = frozenset(("global",))

COLOR_RAMPS: dict[str, list[tuple[float, tuple[int, int, int, int]]]] = {
    "temperature_2m": [
        (-20, (144, 133, 205, 220)), (-15, (150, 208, 216, 220)), (-5, (103, 180, 187, 220)),
        (0, (92, 139, 191, 220)), (5, (81, 140, 64, 220)), (15, (170, 161, 14, 220)),
        (25, (242, 150, 6, 220)), (35, (191, 66, 18, 220)), (45, (138, 42, 10, 220)),
    ],
    "relative_humidity_2m": [
        (0, (135, 80, 30, 195)), (35, (195, 160, 65, 200)), (65, (85, 190, 115, 205)),
        (85, (35, 140, 210, 220)), (100, (25, 60, 180, 230)),
    ],
    "precipitation": [
        (0.0, (120, 200, 255, 0)), (0.5, (90, 180, 255, 175)), (1.5, (45, 130, 240, 205)),
        (3.0, (40, 195, 80, 220)), (7.0, (245, 220, 35, 235)), (15.0, (245, 125, 25, 245)),
        (30.0, (230, 35, 35, 250)),
    ],
    "wind_speed_10m": [
        (0, (115, 135, 175, 160)), (8, (65, 155, 205, 180)), (15, (50, 180, 165, 195)),
        (22, (65, 195, 95, 210)), (28, (215, 215, 45, 215)), (35, (245, 155, 35, 225)),
    ],
    "cloud_cover": [
        (0, (255, 255, 255, 0)), (15, (255, 255, 255, 0)), (25, (245, 248, 252, 45)),
        (40, (248, 250, 253, 95)), (60, (250, 252, 255, 150)), (75, (252, 254, 255, 195)),
        (90, (254, 255, 255, 225)), (100, (255, 255, 255, 248)),
    ],
    "snow_depth": [
        (0, (255, 255, 255, 0)), (10, (190, 230, 255, 160)),
        (100, (110, 185, 250, 215)), (500, (150, 110, 240, 245)),
    ],
}


def variable_meta(layer: str) -> dict[str, Any]:
    for v in WEATHER_VARIABLES:
        if v["id"] == layer:
            return dict(v)
    return dict(WEATHER_VARIABLES[0])
