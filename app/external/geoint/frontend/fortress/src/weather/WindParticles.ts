import maplibregl from 'maplibre-gl';

export interface WindFieldMeta {
  bbox: [number, number, number, number]; // [west, south, east, north]
  width: number;
  height: number;
  vmax: number;
  units: string;
  convention: string;
}

export interface WindField {
  meta: WindFieldMeta;
  u: Float32Array;
  v: Float32Array;
}

export interface Particle {
  x: number;
  y: number;
  age: number;
  maxAge: number;
  speed: number;
}

/**
 * Decodes R=u, G=v RGBA image data into float32 u and v arrays.
 * Formula: u = (R / 255) * 2 * vmax - vmax
 */
export function decodeWindTexture(imageData: ImageData, meta: WindFieldMeta): WindField {
  const { width, height, vmax } = meta;
  const u = new Float32Array(width * height);
  const v = new Float32Array(width * height);
  const data = imageData.data;
  const scale = (2.0 * vmax) / 255.0;

  for (let i = 0; i < width * height; i++) {
    const r = data[i * 4];
    const g = data[i * 4 + 1];
    u[i] = r * scale - vmax;
    v[i] = g * scale - vmax;
  }

  return { meta, u, v };
}

/**
 * Bilinear sampling of u and v at arbitrary (lon, lat) coordinates.
 * Pure function, unit tested. Returns [u, v] or null if outside bbox.
 */
export function sampleUV(field: WindField, lon: number, lat: number): [number, number] | null {
  if (!field || !field.meta || !field.meta.bbox || field.meta.bbox.length < 4) {
    return null;
  }
  const [west, south, east, north] = field.meta.bbox;
  if (lon < west || lon > east || lat < south || lat > north) {
    return null;
  }

  const { width, height } = field.meta;
  const fx = ((lon - west) / (east - west)) * (width - 1);
  // Row 0 is north (lat-linear rows, north-first)
  const fy = ((north - lat) / (north - south)) * (height - 1);

  const x0 = Math.floor(fx);
  const x1 = Math.min(x0 + 1, width - 1);
  const rx = fx - x0;

  const y0 = Math.floor(fy);
  const y1 = Math.min(y0 + 1, height - 1);
  const ry = fy - y0;

  const idx00 = y0 * width + x0;
  const idx10 = y0 * width + x1;
  const idx01 = y1 * width + x0;
  const idx11 = y1 * width + x1;

  const u0 = field.u[idx00] * (1.0 - rx) + field.u[idx10] * rx;
  const u1 = field.u[idx01] * (1.0 - rx) + field.u[idx11] * rx;
  const u = u0 * (1.0 - ry) + u1 * ry;

  const v0 = field.v[idx00] * (1.0 - rx) + field.v[idx10] * rx;
  const v1 = field.v[idx01] * (1.0 - rx) + field.v[idx11] * rx;
  const v = v0 * (1.0 - ry) + v1 * ry;

  return [u, v];
}

/**
 * Linearly interpolates two wind fields over time transition (t in [0, 1]).
 */
export function interpolateFields(fieldA: WindField, fieldB: WindField, t: number): WindField {
  const len = fieldA.u.length;
  const u = new Float32Array(len);
  const v = new Float32Array(len);
  const oneMinusT = 1.0 - t;

  for (let i = 0; i < len; i++) {
    u[i] = oneMinusT * fieldA.u[i] + t * fieldB.u[i];
    v[i] = oneMinusT * fieldA.v[i] + t * fieldB.v[i];
  }

  return { meta: fieldA.meta, u, v };
}

/**
 * MapLibre 2D Canvas Overlay for animated wind particles.
 */
/** GET with credentials, up to 3 attempts with a growing pause; a cancelled request ends at once. */
async function fetchWithRetry<T>(url: string, signal: AbortSignal, read: (r: Response) => Promise<T>): Promise<T> {
  let last: unknown = null;
  for (let attempt = 0; attempt < 3; attempt++) {
    if (signal.aborted) throw new DOMException('aborted', 'AbortError');
    try {
      const r = await fetch(url, { signal, credentials: 'same-origin' });
      if (!r.ok) throw new Error(`HTTP ${r.status} for ${url}`);
      return await read(r);
    } catch (err) {
      if (signal.aborted) throw err;
      last = err;
      await new Promise((res) => setTimeout(res, 600 * (attempt + 1)));
    }
  }
  throw last instanceof Error ? last : new Error(String(last));
}

export class WindParticleOverlay {
  private map: maplibregl.Map;
  private canvas: HTMLCanvasElement;
  private ctx: CanvasRenderingContext2D;
  private field: WindField | null = null;
  private fieldA: WindField | null = null;
  private fieldB: WindField | null = null;
  private transitionStartTime: number = 0;
  private transitionDuration: number = 250; // ms
  private particles: Particle[] = [];
  private maxParticles: number = 5000;
  private animId: number | null = null;
  private isVisible: boolean = true;
  private isColorBySpeed: boolean = false;
  private prefersReducedMotion: boolean = false;
  private dpr: number = 1.0;
  private width: number = 0;
  private height: number = 0;
  private loadRequestId: number = 0;
  private loadAbort: AbortController | null = null;

  // Listeners for cleanup
  private onMoveStartBound: () => void;
  private onMoveEndBound: () => void;
  private onResizeBound: () => void;
  private onVisibilityBound: () => void;

  constructor(map: maplibregl.Map, isColorBySpeed: boolean = false) {
    this.map = map;
    this.isColorBySpeed = isColorBySpeed;

    this.dpr = window.devicePixelRatio || 1.0;
    this.canvas = document.createElement('canvas');
    this.canvas.style.position = 'absolute';
    this.canvas.style.top = '0';
    this.canvas.style.left = '0';
    this.canvas.style.width = '100%';
    this.canvas.style.height = '100%';
    this.canvas.style.pointerEvents = 'none';
    this.canvas.style.zIndex = '5'; // Above raster, below interactive popups

    const container = map.getContainer();
    container.appendChild(this.canvas);

    const ctx = this.canvas.getContext('2d', { alpha: true });
    if (!ctx) throw new Error('Could not get 2D canvas context');
    this.ctx = ctx;

    // Calibrated particle count for a clean, elegant, non-congested meteorological flow
    const isMobile = window.innerWidth < 768;
    this.maxParticles = isMobile ? 750 : 1500;

    this.prefersReducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    this.resize();
    this.initParticles();

    this.onMoveStartBound = () => this.handleMoveStart();
    this.onMoveEndBound = () => this.handleMoveEnd();
    this.onResizeBound = () => this.resize();
    this.onVisibilityBound = () => this.handleVisibilityChange();

    map.on('movestart', this.onMoveStartBound);
    map.on('moveend', this.onMoveEndBound);
    map.on('resize', this.onResizeBound);
    document.addEventListener('visibilitychange', this.onVisibilityBound);

    this.startAnimation();
  }

  public setVisible(visible: boolean): void {
    this.isVisible = visible;
    this.canvas.style.display = visible ? 'block' : 'none';
    if (!visible) {
      this.clearCanvas();
    }
  }

  public setColorBySpeed(colorBySpeed: boolean): void {
    this.isColorBySpeed = colorBySpeed;
  }

  /**
   * Sets current wind field directly or triggers smooth time transition if field already loaded.
   */
  public setField(newField: WindField): void {
    if (this.field && this.transitionDuration > 0) {
      this.fieldA = this.field;
      this.fieldB = newField;
      this.transitionStartTime = performance.now();
    } else {
      this.field = newField;
      this.fieldA = null;
      this.fieldB = null;
    }
  }

  /**
   * Loads wind texture PNG + JSON from server and activates the field.
   * Each request is retried (the backend may be restarting or a proxy may drop one large response), and a load that has been
   * superseded by a newer one (timeline step, layer switch, destroy) ends silently instead of logging a failure.
   */
  public async loadFieldFromUrl(pngUrl: string, jsonUrl: string): Promise<void> {
    const reqId = ++this.loadRequestId;
    this.loadAbort?.abort();
    const abort = new AbortController();
    this.loadAbort = abort;
    const stale = () => abort.signal.aborted || reqId !== this.loadRequestId;
    try {
      const [meta, bitmap] = await Promise.all([
        fetchWithRetry(jsonUrl, abort.signal, async (r) => {
          const contentType = r.headers.get('content-type') || '';
          if (!contentType.includes('application/json') && !contentType.includes('text/plain')) {
            throw new Error(`Unexpected content-type "${contentType}" for wind metadata`);
          }
          return (await r.json()) as WindFieldMeta;
        }),
        fetchWithRetry(pngUrl, abort.signal, async (r) => {
          const blob = await r.blob();
          if (!blob.size) throw new Error('empty wind texture');
          return createImageBitmap(blob);
        }),
      ]);
      if (stale()) return;
      if (!meta || !meta.width || !meta.height || bitmap.width < 2 || bitmap.height < 2) {
        throw new Error('no wind data for this hour');
      }
      const offCanvas = document.createElement('canvas');
      offCanvas.width = meta.width;
      offCanvas.height = meta.height;
      const offCtx = offCanvas.getContext('2d', { willReadFrequently: true });
      if (!offCtx) return;
      offCtx.drawImage(bitmap, 0, 0, meta.width, meta.height);
      bitmap.close?.();
      const imgData = offCtx.getImageData(0, 0, meta.width, meta.height);
      this.setField(decodeWindTexture(imgData, meta));
    } catch (err) {
      if (stale()) return;
      console.warn('Failed to load wind texture:', err instanceof Error ? err.message : err);
    }
  }

  private resize(): void {
    const container = this.map.getContainer();
    this.width = container.clientWidth;
    this.height = container.clientHeight;
    this.dpr = window.devicePixelRatio || 1.0;

    this.canvas.width = this.width * this.dpr;
    this.canvas.height = this.height * this.dpr;
    this.ctx.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
  }

  private initParticles(): void {
    this.particles = [];
    for (let i = 0; i < this.maxParticles; i++) {
      this.particles.push(this.createParticle(true));
    }
  }

  private createParticle(randomAge: boolean = false): Particle {
    const maxAge = 60 + Math.floor(Math.random() * 45);
    return {
      x: Math.random() * this.width,
      y: Math.random() * this.height,
      age: randomAge ? Math.floor(Math.random() * maxAge) : 0,
      maxAge,
      speed: 0,
    };
  }

  private handleMoveStart(): void {
    this.clearCanvas();
  }

  private handleMoveEnd(): void {
    this.clearCanvas();
    this.initParticles();
  }

  private handleVisibilityChange(): void {
    if (document.hidden) {
      if (this.animId !== null) {
        cancelAnimationFrame(this.animId);
        this.animId = null;
      }
    } else {
      this.startAnimation();
    }
  }

  private clearCanvas(): void {
    this.ctx.clearRect(0, 0, this.width, this.height);
  }

  private getActiveField(): WindField | null {
    if (this.fieldA && this.fieldB) {
      const elapsed = performance.now() - this.transitionStartTime;
      const t = Math.min(elapsed / this.transitionDuration, 1.0);
      if (t >= 1.0) {
        this.field = this.fieldB;
        this.fieldA = null;
        this.fieldB = null;
        return this.field;
      }
      return interpolateFields(this.fieldA, this.fieldB, t);
    }
    return this.field;
  }

  private startAnimation(): void {
    if (this.animId !== null) return;

    let lastTime = performance.now();

    const frame = (now: number) => {
      this.animId = requestAnimationFrame(frame);

      // Cap at ~60fps (min interval ~14ms)
      const delta = now - lastTime;
      if (delta < 14) return;
      lastTime = now;

      if (!this.isVisible) return;

      const activeField = this.getActiveField();
      if (!activeField) return;

      if (this.prefersReducedMotion) {
        this.renderReducedMotionArrows(activeField);
        return;
      }

      this.stepAndDraw(activeField);
    };

    this.animId = requestAnimationFrame(frame);
  }

  private stepAndDraw(field: WindField): void {
    const ctx = this.ctx;

    // 1. Fade previous frame trails gracefully for clean, non-congested streamline motion
    ctx.globalCompositeOperation = 'destination-out';
    ctx.fillStyle = 'rgba(0, 0, 0, 0.082)';
    ctx.fillRect(0, 0, this.width, this.height);
    ctx.globalCompositeOperation = 'source-over';

    // Speed scale factor calibrated for fluid, elegant meteorological flow
    const zoom = this.map.getZoom();
    const k = 0.046 * Math.pow(1.05, Math.max(0, zoom - 3.5));

    // Color buckets for batch stroke rendering
    // 0: calm (<3 m/s), 1: moderate (3-8), 2: fresh (8-14), 3: strong (14-20), 4: gale (>20)
    const buckets: Array<{ x0: number; y0: number; x1: number; y1: number }[]> = [
      [], [], [], [], []
    ];

    const whiteBucket: Array<{ x0: number; y0: number; x1: number; y1: number }> = [];

    for (let i = 0; i < this.particles.length; i++) {
      const p = this.particles[i];

      if (p.age >= p.maxAge) {
        this.particles[i] = this.createParticle(false);
        continue;
      }

      // Unproject screen position to [lng, lat]
      const lngLat = this.map.unproject([p.x, p.y]);
      const uv = sampleUV(field, lngLat.lng, lngLat.lat);

      if (!uv) {
        this.particles[i] = this.createParticle(false);
        continue;
      }

      const [u, v] = uv;
      const speed = Math.hypot(u, v);
      p.speed = speed;

      // Advection in screen space:
      // dx = u * k, dy = -v * k (screen y goes downward, v is positive northward)
      const nx = p.x + u * k;
      const ny = p.y - v * k;

      if (nx < 0 || nx > this.width || ny < 0 || ny > this.height) {
        this.particles[i] = this.createParticle(false);
        continue;
      }

      if (this.isColorBySpeed) {
        let bIdx = 0;
        if (speed < 3.0) bIdx = 0;
        else if (speed < 8.0) bIdx = 1;
        else if (speed < 14.0) bIdx = 2;
        else if (speed < 20.0) bIdx = 3;
        else bIdx = 4;
        buckets[bIdx].push({ x0: p.x, y0: p.y, x1: nx, y1: ny });
      } else {
        whiteBucket.push({ x0: p.x, y0: p.y, x1: nx, y1: ny });
      }

      p.x = nx;
      p.y = ny;
      p.age++;
    }

    ctx.lineWidth = 1.1;
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';

    if (this.isColorBySpeed) {
      const colors = [
        'rgba(180, 215, 255, 0.65)', // Calm: soft translucent sky
        'rgba(130, 230, 180, 0.72)', // Moderate: soft emerald
        'rgba(250, 230, 120, 0.80)', // Fresh: warm yellow
        'rgba(251, 146, 60, 0.85)',  // Strong: amber orange
        'rgba(248, 113, 113, 0.90)'  // Gale: soft coral crimson
      ];

      for (let b = 0; b < buckets.length; b++) {
        const segs = buckets[b];
        if (segs.length === 0) continue;
        ctx.strokeStyle = colors[b];
        ctx.beginPath();
        for (let s = 0; s < segs.length; s++) {
          const seg = segs[s];
          ctx.moveTo(seg.x0, seg.y0);
          ctx.lineTo(seg.x1, seg.y1);
        }
        ctx.stroke();
      }
    } else {
      // Clean, elegant, non-congested white streamlines
      ctx.strokeStyle = 'rgba(235, 245, 255, 0.70)';
      ctx.beginPath();
      for (let s = 0; s < whiteBucket.length; s++) {
        const seg = whiteBucket[s];
        ctx.moveTo(seg.x0, seg.y0);
        ctx.lineTo(seg.x1, seg.y1);
      }
      ctx.stroke();
    }
  }

  /**
   * Static arrow glyphs for prefers-reduced-motion accessibility mode.
   */
  private renderReducedMotionArrows(field: WindField): void {
    const ctx = this.ctx;
    ctx.clearRect(0, 0, this.width, this.height);
    ctx.fillStyle = 'rgba(255, 255, 255, 0.85)';
    ctx.strokeStyle = 'rgba(255, 255, 255, 0.85)';
    ctx.lineWidth = 1.5;

    const step = 40; // 40px grid
    for (let y = step / 2; y < this.height; y += step) {
      for (let x = step / 2; x < this.width; x += step) {
        const lngLat = this.map.unproject([x, y]);
        const uv = sampleUV(field, lngLat.lng, lngLat.lat);
        if (!uv) continue;
        const [u, v] = uv;
        const angle = Math.atan2(-v, u); // screen space angle
        const len = Math.min(Math.hypot(u, v) * 0.8, 16);

        ctx.save();
        ctx.translate(x, y);
        ctx.rotate(angle);
        ctx.beginPath();
        ctx.moveTo(-len / 2, 0);
        ctx.lineTo(len / 2, 0);
        ctx.lineTo(len / 2 - 4, -3);
        ctx.moveTo(len / 2, 0);
        ctx.lineTo(len / 2 - 4, 3);
        ctx.stroke();
        ctx.restore();
      }
    }
  }

  public destroy(): void {
    this.loadRequestId++;
    this.loadAbort?.abort();
    if (this.animId !== null) {
      cancelAnimationFrame(this.animId);
      this.animId = null;
    }
    this.map.off('movestart', this.onMoveStartBound);
    this.map.off('moveend', this.onMoveEndBound);
    this.map.off('resize', this.onResizeBound);
    document.removeEventListener('visibilitychange', this.onVisibilityBound);

    if (this.canvas.parentElement) {
      this.canvas.parentElement.removeChild(this.canvas);
    }
  }
}
