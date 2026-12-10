import test from 'node:test';
import assert from 'node:assert/strict';
import {
  haversineKm, initialBearingDeg, greatCirclePoints, polylineLengthKm, polygonAreaKm2,
  polygonPerimeterKm, pointInPolygon, segmentsIntersect, isSelfIntersecting, centroid,
  kmToNm, fmtDist, fmtArea, fmtBearing, fmtDuration, pxClose, parseLatLon, fmtLatLon, fmtLatLonDms,
} from './geo.js';

const near = (actual, expected, pct) => assert.ok(Math.abs(actual - expected) <= Math.abs(expected) * pct, `${actual} vs ${expected}`);

test('haversine Delhi -> Mumbai is about 1,150 km', () => {
  near(haversineKm([28.6139, 77.2090], [19.0760, 72.8777]), 1150, 0.01);
  assert.equal(haversineKm([10, 10], [10, 10]), 0);
});

test('bearing sanity', () => {
  near(initialBearingDeg([0, 0], [10, 0]) + 1, 1, 10); // ~0
  assert.ok(Math.abs(initialBearingDeg([0, 0], [0, 10]) - 90) < 1e-6);
  assert.ok(Math.abs(initialBearingDeg([0, 0], [-10, 0]) - 180) < 1e-6);
  assert.ok(Math.abs(initialBearingDeg([0, 0], [0, -10]) - 270) < 1e-6);
  const d = initialBearingDeg([28.6139, 77.2090], [19.0760, 72.8777]);
  assert.ok(d > 190 && d < 220, String(d));
  assert.ok(initialBearingDeg([0, 0], [0.0001, 0]) < 360);
});

test('great circle points: endpoints, length, antimeridian continuity', () => {
  const a = [28.6139, 77.2090]; const b = [19.0760, 72.8777];
  const pts = greatCirclePoints(a, b, 16);
  assert.equal(pts.length, 17);
  assert.deepEqual(pts[0], a);
  assert.ok(Math.abs(pts[16][0] - b[0]) < 1e-6 && Math.abs(pts[16][1] - b[1]) < 1e-6);
  near(polylineLengthKm(pts), haversineKm(a, b), 0.001);
  const cross = greatCirclePoints([0, 170], [0, -170], 8);
  for (let i = 1; i < cross.length; i += 1) assert.ok(Math.abs(cross[i][1] - cross[i - 1][1]) < 10);
  assert.equal(greatCirclePoints([1, 1], [1, 1], 8).length, 2);
});

test('area of 1x1 degree box at the equator is about 12,364 km2', () => {
  const box = [[0, 0], [0, 1], [1, 1], [1, 0]];
  near(polygonAreaKm2(box), 12364, 0.01);
  near(polygonAreaKm2([...box, box[0]]), 12364, 0.01); // closed ring, same answer
  near(polygonAreaKm2([...box].reverse()), 12364, 0.01); // winding independent
  assert.equal(polygonAreaKm2([[0, 0], [1, 1]]), 0);
});

test('area: small square and country-sized polygon', () => {
  // ~10 km x 10 km near 20N
  const dLat = 10 / 111.195;
  const dLon = 10 / (111.195 * Math.cos(20.05 * Math.PI / 180));
  near(polygonAreaKm2([[20, 70], [20, 70 + dLon], [20 + dLat, 70 + dLon], [20 + dLat, 70]]), 100, 0.01);
  // 10x10 degree box at 20N: spherical band area R^2 * dLon * (sin(30)-sin(20))
  const R = 6371.0088;
  const exact = R * R * (10 * Math.PI / 180) * (Math.sin(30 * Math.PI / 180) - Math.sin(20 * Math.PI / 180));
  near(polygonAreaKm2([[20, 70], [20, 80], [30, 80], [30, 70]]), exact, 0.01);
});

test('perimeter of the 1 degree box', () => {
  near(polygonPerimeterKm([[0, 0], [0, 1], [1, 1], [1, 0]]), 4 * 111.19, 0.01);
});

test('pointInPolygon in / out / near edge / closed ring', () => {
  const sq = [[0, 0], [0, 10], [10, 10], [10, 0]];
  assert.equal(pointInPolygon([5, 5], sq), true);
  assert.equal(pointInPolygon([11, 5], sq), false);
  assert.equal(pointInPolygon([5, -0.001], sq), false);
  assert.equal(pointInPolygon([5, 9.999], sq), true);
  assert.equal(pointInPolygon([5, 5], [...sq, sq[0]]), true);
  const L = [[0, 0], [0, 10], [5, 10], [5, 5], [10, 5], [10, 0]];
  assert.equal(pointInPolygon([8, 8], L), false);
  assert.equal(pointInPolygon([8, 2], L), true);
  assert.equal(pointInPolygon([5, 5], [[0, 0], [1, 1]]), false);
});

test('self intersection: bow-tie true, square false', () => {
  assert.equal(isSelfIntersecting([[0, 0], [10, 10], [10, 0], [0, 10]]), true);
  assert.equal(isSelfIntersecting([[0, 0], [0, 10], [10, 10], [10, 0]]), false);
  assert.equal(isSelfIntersecting([[0, 0], [0, 10], [10, 10]]), false);
  assert.equal(segmentsIntersect([0, 0], [10, 10], [0, 10], [10, 0]), true);
  assert.equal(segmentsIntersect([0, 0], [0, 1], [5, 5], [5, 6]), false);
});

test('centroid of a square', () => {
  const c = centroid([[0, 0], [0, 10], [10, 10], [10, 0]]);
  assert.ok(Math.abs(c[0] - 5) < 1e-9 && Math.abs(c[1] - 5) < 1e-9);
  assert.equal(centroid([]), null);
});

test('formatters', () => {
  assert.equal(kmToNm(1.852), 1);
  assert.equal(fmtDist(23), '12.4 NM (23.0 km)');
  assert.equal(fmtDist(1150.4), '621 NM (1,150 km)');
  assert.equal(fmtArea(1234), '1,234 km² (360 NM²)');
  assert.equal(fmtBearing(47.2), '047°');
  assert.equal(fmtBearing(359.7), '000°');
  assert.equal(fmtBearing(0), '000°');
  assert.equal(fmtDuration(Math.round(420 * 1.852 * 14 / 60 * 100) / 100, 420), '14 min');
  assert.equal(fmtDuration(100, 0), '');
  assert.equal(fmtDuration(420 * 1.852 * 1.25, 420), '1 h 15 min');
});

test('pxClose drops clicks within tolerance', () => {
  assert.equal(pxClose({ x: 10, y: 10 }, { x: 12, y: 13 }, 4), true);
  assert.equal(pxClose({ x: 10, y: 10 }, { x: 15, y: 10 }, 4), false);
  assert.equal(pxClose([0, 0], { x: 0, y: 0 }), true);
});

test('parseLatLon decimal forms', () => {
  assert.deepEqual(parseLatLon('28.6139, 77.2090'), { lat: 28.6139, lon: 77.209 });
  assert.deepEqual(parseLatLon('28.6139 77.2090'), { lat: 28.6139, lon: 77.209 });
  assert.deepEqual(parseLatLon('-33.86,151.21'), { lat: -33.86, lon: 151.21 });
  assert.deepEqual(parseLatLon('28.6139N 77.2090E'), { lat: 28.6139, lon: 77.209 });
  assert.deepEqual(parseLatLon('33.86S, 70.65W'), { lat: -33.86, lon: -70.65 });
  assert.deepEqual(parseLatLon('N 28.6139 E 77.2090'), { lat: 28.6139, lon: 77.209 });
  assert.deepEqual(parseLatLon('77.2090E 28.6139N'), { lat: 28.6139, lon: 77.209 });
});

test('parseLatLon DMS forms', () => {
  const a = parseLatLon('28°36\'50"N 77°12\'32"E');
  near(a.lat, 28.613889, 1e-6); near(a.lon, 77.208889, 1e-6);
  const b = parseLatLon('28 36 50 N 77 12 32 E');
  near(b.lat, 28.613889, 1e-6); near(b.lon, 77.208889, 1e-6);
  const c = parseLatLon('28° 36′ 50″ N, 77° 12′ 32″ E');
  near(c.lat, 28.613889, 1e-6);
  const d = parseLatLon('33°52\'S 151°12\'E');
  near(d.lat, -33.866667, 1e-6); near(d.lon, 151.2, 1e-6);
  assert.ok(parseLatLon('28 36 50 77 12 32'));
});

test('parseLatLon rejects invalid input', () => {
  for (const bad of ['', 'abc', '91, 10', '10, 181', '-91 0', '28.6', '1 2 3', '28 61 00 N 77 E', '10N 20N', '-10S 20E', '10, 20, 30', null]) {
    assert.equal(parseLatLon(bad), null, String(bad));
  }
  assert.deepEqual(parseLatLon('90, 180'), { lat: 90, lon: 180 });
});

test('lat/lon formatters', () => {
  assert.equal(fmtLatLon(28.6139, 77.209), '28.61390, 77.20900');
  assert.equal(fmtLatLonDms(28.613889, 77.208889), '28°36\'50.0"N 77°12\'32.0"E');
  assert.equal(fmtLatLonDms(-33.5, -70.25), '33°30\'00.0"S 70°15\'00.0"W');
});

test('mainClusterRings drops a far outlier cell but keeps the cluster', async () => {
  const { mainClusterRings } = await import('./geo.js');
  const cell = (la, lo) => [[la, lo], [la, lo + 0.05], [la + 0.05, lo + 0.05], [la + 0.05, lo]];
  const europe = [cell(45, 26), cell(45.1, 25.9), cell(49, 2), cell(50, 9), cell(46, 22)];
  const kept = mainClusterRings([...europe, cell(48, -122.3)]);
  assert.equal(kept.length, 5);
  assert.ok(kept.every(r => r[0][1] > 0));
  assert.equal(mainClusterRings([cell(1, 1), cell(60, 100)]).length, 2);
  assert.deepEqual(mainClusterRings([]), []);
});
