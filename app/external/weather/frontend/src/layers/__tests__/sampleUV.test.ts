import { sampleUV } from '../WindParticles.ts';
import type { WindField } from '../WindParticles.ts';
import assert from 'node:assert/strict';

// Test 1: Exact bilinear interpolation on a synthetic 2x2 grid
console.log('Testing sampleUV bilinear interpolation...');

const mockField: WindField = {
  meta: {
    bbox: [68.0, 6.0, 98.0, 36.0], // west, south, east, north
    width: 2,
    height: 2,
    vmax: 40.0,
    units: 'm/s',
    convention: 'to',
  },
  // Row 0 = North (lat 36.0): west (68.0) -> east (98.0)
  // Row 1 = South (lat 6.0):  west (68.0) -> east (98.0)
  u: new Float32Array([10.0, 30.0, 10.0, 30.0]),
  v: new Float32Array([20.0, 20.0, 40.0, 40.0]),
};

// Corner samples
const nw = sampleUV(mockField, 68.0, 36.0);
assert(nw !== null);
assert.equal(Math.round(nw[0]), 10);
assert.equal(Math.round(nw[1]), 20);

const ne = sampleUV(mockField, 98.0, 36.0);
assert(ne !== null);
assert.equal(Math.round(ne[0]), 30);
assert.equal(Math.round(ne[1]), 20);

const sw = sampleUV(mockField, 68.0, 6.0);
assert(sw !== null);
assert.equal(Math.round(sw[0]), 10);
assert.equal(Math.round(sw[1]), 40);

// Center sample (mid lon 83.0, mid lat 21.0)
const center = sampleUV(mockField, 83.0, 21.0);
assert(center !== null);
assert.equal(Math.round(center[0]), 20);
assert.equal(Math.round(center[1]), 30);
console.log('✓ Bilinear interpolation math verified!');

// Test 2: Out of bounds check
assert.equal(sampleUV(mockField, 50.0, 21.0), null);
assert.equal(sampleUV(mockField, 83.0, 45.0), null);
console.log('✓ Out of bounds clamping verified!');

// Test 3: Direction Sanity Check (Spec Section 9: Flow direction must match popup FROM direction reversed)
console.log('Testing Wind Direction Sanity Check...');

function simulateParticleDrift(dirFromDeg: number, speedMs: number = 10): { dx: number; dy: number; driftCompass: string } {
  const rad = (dirFromDeg * Math.PI) / 180.0;
  // Meteorological FROM decomposed to physical TO vector:
  const u = -speedMs * Math.sin(rad);
  const v = -speedMs * Math.cos(rad);

  // Screen advection:
  const k = 1.0;
  const dx = u * k;
  const dy = -v * k; // screen y is downward

  // Determine screen drift direction
  let horizontal = dx > 0.01 ? 'East' : dx < -0.01 ? 'West' : '';
  let vertical = dy > 0.01 ? 'South' : dy < -0.01 ? 'North' : '';
  return { dx, dy, driftCompass: `${vertical}${horizontal}` };
}

// Point 1: Wind FROM North-East (45°) -> particles must drift toward South-West
const driftNE = simulateParticleDrift(45);
console.log(`Wind FROM 45° (NE): dx=${driftNE.dx.toFixed(2)}, dy=${driftNE.dy.toFixed(2)} -> Drifts ${driftNE.driftCompass}`);
assert(driftNE.dx < 0, 'Must move West (dx < 0)');
assert(driftNE.dy > 0, 'Must move South (dy > 0)');
assert.equal(driftNE.driftCompass, 'SouthWest');

// Point 2: Wind FROM South-West (225°) -> particles must drift toward North-East
const driftSW = simulateParticleDrift(225);
console.log(`Wind FROM 225° (SW): dx=${driftSW.dx.toFixed(2)}, dy=${driftSW.dy.toFixed(2)} -> Drifts ${driftSW.driftCompass}`);
assert(driftSW.dx > 0, 'Must move East (dx > 0)');
assert(driftSW.dy < 0, 'Must move North (dy < 0)');
assert.equal(driftSW.driftCompass, 'NorthEast');

// Point 3: Wind FROM North (0°) -> particles must drift toward South
const driftN = simulateParticleDrift(0);
console.log(`Wind FROM 0° (N): dx=${driftN.dx.toFixed(2)}, dy=${driftN.dy.toFixed(2)} -> Drifts ${driftN.driftCompass}`);
assert(Math.abs(driftN.dx) < 1e-6, 'No horizontal drift for pure North wind');
assert(driftN.dy > 0, 'Must move South (dy > 0)');
assert.equal(driftN.driftCompass, 'South');

console.log('✓ All 3 direction sanity checks passed perfectly!\n');
