import { test } from "node:test";
import assert from "node:assert/strict";
import { formatRoundHourLabel, legendGradientFromStops, WEATHER_LAYERS, weatherLayerMeta, weatherTileUrl } from "./weatherState";

test("weather overlay state uses global profile and dynamic legend gradients", () => {
  assert.equal(WEATHER_LAYERS.length, 6);
  assert.equal(weatherLayerMeta("snow_depth")?.unit, "cm");
  assert.equal(
    weatherTileUrl("temperature_2m"),
    "/fortress/weather/tiles/temperature_2m/{z}/{x}/{y}.png?time=current&profile=global&model=gfs",
  );
  assert.equal(
    weatherTileUrl("precipitation", "2026-11-29T21:00"),
    "/fortress/weather/tiles/precipitation/{z}/{x}/{y}.png?time=2026-11-29T21&profile=global&model=gfs",
  );
  assert.equal(weatherLayerMeta(null), null);
  assert.equal(weatherLayerMeta("wind_speed_10m")?.maxLabel, "35 km/h");
  assert.equal(weatherLayerMeta("temperature_2m")?.minLabel, "-20°C");

  const grad = legendGradientFromStops([
    [0, [0, 0, 255, 255]],
    [100, [255, 0, 0, 255]],
  ]);
  assert.equal(grad, "linear-gradient(90deg, rgba(0,0,255,1.00) 0%, rgba(255,0,0,1.00) 100%)");

  const rounded = formatRoundHourLabel("2026-11-29T22:00");
  assert.ok(rounded.includes(":00"), `Expected whole hour :00, got ${rounded}`);
  assert.ok(!rounded.includes(":30"), `Unexpected :30 in ${rounded}`);
});
