/* Fotress_SICD-style Globe Space, Starfield, Comets & Atmospheric Halo
 * Ported from Fotress_SICD/frontend/geoint/packages/plugins/src/plugins/maplibre-effects.ts */
(function () {
  "use strict";

  const SETTINGS = {
    haloColor: "#4d9fe6",
    haloExtent: 2.8,
    haloOpacity: 1,
    spaceColor: "#0c1b33",
  };

  const STAR_AREA_PER_STAR = 900;
  const STARFIELD_LNG_PERIOD_DEGREES = 360;
  const STARFIELD_LAT_PERIOD_DEGREES = 180;
  const HALO_SAMPLE_COUNT = 16;
  const SPACE_EDGE_DARKEN = 0.33;

  const HALO_STOP_SHAPE = [
    [0.0, 1.0, 0.7],
    [0.03, 0.6, 0.32],
    [0.08, 0.35, 0.0],
    [0.18, 0.15, -0.2],
    [0.35, 0.06, -0.4],
    [0.6, 0.02, -0.55],
    [1.0, 0.0, -0.7],
  ];

  function parseHex(hex, fallback) {
    const v = String(hex || "").trim().replace(/^#/, "");
    const exp = v.length === 3 ? v.split("").map((c) => c + c).join("") : v;
    if (!/^[0-9a-fA-F]{6}$/.test(exp)) return fallback;
    return {
      r: parseInt(exp.slice(0, 2), 16),
      g: parseInt(exp.slice(2, 4), 16),
      b: parseInt(exp.slice(4, 6), 16),
    };
  }

  function shadeRgb({ r, g, b }, shade) {
    const target = shade >= 0 ? 255 : 0;
    const t = Math.min(1, Math.abs(shade));
    return {
      r: Math.round(r + (target - r) * t),
      g: Math.round(g + (target - g) * t),
      b: Math.round(b + (target - b) * t),
    };
  }

  const rgba = ({ r, g, b }, a) => `rgba(${r}, ${g}, ${b}, ${a})`;

  function isGlobeProjection(map) {
    try {
      const p = map.getProjection && map.getProjection();
      return Boolean(p && p.type === "globe");
    } catch (_) {
      return false;
    }
  }

  function getGlobeCircle(map) {
    const center = map.getCenter();
    const lngRad = (center.lng * Math.PI) / 180;
    const latRad = (center.lat * Math.PI) / 180;
    const pts = [];

    for (let i = 0; i < HALO_SAMPLE_COUNT; i++) {
      const bearing = (i / HALO_SAMPLE_COUNT) * Math.PI * 2;
      const angularDistance = Math.PI / 2;
      const sampleLat = Math.asin(
        Math.sin(latRad) * Math.cos(angularDistance) +
          Math.cos(latRad) * Math.sin(angularDistance) * Math.cos(bearing),
      );
      const sampleLng =
        lngRad +
        Math.atan2(
          Math.sin(bearing) * Math.sin(angularDistance) * Math.cos(latRad),
          Math.cos(angularDistance) - Math.sin(latRad) * Math.sin(sampleLat),
        );
      const p = map.project([(sampleLng * 180) / Math.PI, (sampleLat * 180) / Math.PI]);
      if (Number.isFinite(p.x) && Number.isFinite(p.y)) pts.push(p);
    }

    if (pts.length < 3) {
      const pc = map.project(center);
      const pe = map.project([center.lng + 90, 0]);
      return { x: pc.x, y: pc.y, radius: Math.max(Math.hypot(pc.x - pe.x, pc.y - pe.y), 1) };
    }

    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    for (const pt of pts) {
      if (pt.x < minX) minX = pt.x;
      if (pt.x > maxX) maxX = pt.x;
      if (pt.y < minY) minY = pt.y;
      if (pt.y > maxY) maxY = pt.y;
    }
    return { x: (minX + maxX) / 2, y: (minY + maxY) / 2, radius: Math.max(maxX - minX, maxY - minY) / 2 };
  }

  class GlobeAtmosphere {
    constructor(map) {
      this.map = map;
      this.mapCanvas = map.getCanvas();
      this.mapRoot = this.mapCanvas.closest(".maplibregl-map");
      this.controlContainer = this.mapRoot?.querySelector(".maplibregl-control-container") || null;

      this.spaceCanvas = this.createCanvas(0);
      this.starsCanvas = this.createCanvas(1);
      this.cometCanvas = this.createCanvas(2);
      this.haloCanvas = this.createCanvas(3);

      this.spaceCtx = this.spaceCanvas.getContext("2d");
      this.starsCtx = this.starsCanvas.getContext("2d");
      this.cometCtx = this.cometCanvas.getContext("2d");
      this.haloCtx = this.haloCanvas.getContext("2d");

      const container = map.getCanvasContainer();
      container.appendChild(this.spaceCanvas);
      container.appendChild(this.starsCanvas);
      container.appendChild(this.cometCanvas);
      container.appendChild(this.haloCanvas);

      this.mapRoot?.classList.add("nl-effects-map");
      container.style.isolation = "isolate";
      this.mapCanvas.style.zIndex = "4";
      if (this.controlContainer) this.controlContainer.style.zIndex = "50";

      this.width = 0;
      this.height = 0;
      this.dpr = 1;
      this.starfield = null;
      this.starfieldOriginLng = 0;
      this.starfieldOriginLat = 0;
      this.starsDirty = true;
      this.spaceGradient = null;
      this.comets = [];
      this.rafId = null;

      this.onResize = this.onResize.bind(this);
      this.onMapChange = this.onMapChange.bind(this);
      this.onVisibility = this.onVisibility.bind(this);
      this.tick = this.tick.bind(this);

      map.on("resize", this.onResize);
      map.on("move", this.onMapChange);
      map.on("projectiontransition", this.onMapChange);
      document.addEventListener("visibilitychange", this.onVisibility);

      this.onResize();
      this.start();
    }

    createCanvas(z) {
      const c = document.createElement("canvas");
      c.className = "nl-effects-canvas";
      c.style.cssText = `position:absolute;top:0;left:0;pointer-events:none;z-index:${z};`;
      return c;
    }

    onVisibility() {
      if (document.hidden) this.stop();
      else this.start();
    }

    onMapChange() {
      this.starsDirty = true;
      if (!document.hidden) this.start();
    }

    onResize() {
      this.width = this.mapCanvas.clientWidth;
      this.height = this.mapCanvas.clientHeight;
      this.dpr = window.devicePixelRatio || 1;
      for (const ctx of [this.spaceCtx, this.starsCtx, this.cometCtx, this.haloCtx]) {
        const c = ctx.canvas;
        c.style.width = `${this.width}px`;
        c.style.height = `${this.height}px`;
        c.width = Math.round(this.width * this.dpr);
        c.height = Math.round(this.height * this.dpr);
        ctx.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
      }
      this.starfield = null;
      this.spaceGradient = null;
      this.starsDirty = true;
    }

    start() {
      if (this.rafId !== null) return;
      this.rafId = window.requestAnimationFrame(this.tick);
    }

    stop() {
      if (this.rafId === null) return;
      window.cancelAnimationFrame(this.rafId);
      this.rafId = null;
    }

    ensureStarfield() {
      if (this.starfield || this.width <= 0 || this.height <= 0) return;
      const center = this.map.getCenter();
      this.starfieldOriginLng = center.lng;
      this.starfieldOriginLat = center.lat;

      const c = document.createElement("canvas");
      c.width = Math.round(this.width * this.dpr);
      c.height = Math.round(this.height * this.dpr);
      const ctx = c.getContext("2d");
      ctx.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);

      const count = Math.round((this.width * this.height) / STAR_AREA_PER_STAR);
      for (let i = 0; i < count; i++) {
        const size = Math.random() * 1.3 + 0.2;
        const alpha = Math.random() * 0.6 + 0.15;
        const x = Math.random() * this.width;
        const y = Math.random() * this.height;
        let color = `rgba(255, 255, 255, ${alpha})`;
        if (Math.random() > 0.8) {
          color = Math.random() > 0.5 ? `hsla(220, 30%, 85%, ${alpha})` : `hsla(40, 30%, 85%, ${alpha})`;
        }
        ctx.fillStyle = color;
        ctx.beginPath();
        ctx.arc(x, y, size, 0, Math.PI * 2);
        ctx.fill();
        if (size > 1.1) {
          ctx.fillStyle = `rgba(200, 220, 255, ${0.12 * alpha})`;
          ctx.beginPath();
          ctx.arc(x, y, size * 3, 0, Math.PI * 2);
          ctx.fill();
        }
      }
      this.starfield = c;
    }

    drawSpace() {
      const ctx = this.spaceCtx;
      if (!this.spaceGradient) {
        const g = ctx.createRadialGradient(
          this.width / 2, this.height / 2, 0,
          this.width / 2, this.height / 2, Math.max(this.width, this.height) * 0.75,
        );
        const space = parseHex(SETTINGS.spaceColor, { r: 12, g: 27, b: 51 });
        g.addColorStop(0, rgba(space, 1));
        g.addColorStop(1, rgba(shadeRgb(space, -SPACE_EDGE_DARKEN), 1));
        this.spaceGradient = g;
      }
      ctx.fillStyle = this.spaceGradient;
      ctx.fillRect(0, 0, this.width, this.height);
    }

    drawStars() {
      if (this.width <= 0 || this.height <= 0) return;
      this.ensureStarfield();
      if (!this.starfield) return;
      const center = this.map.getCenter();
      const ox = ((center.lng - this.starfieldOriginLng) / STARFIELD_LNG_PERIOD_DEGREES) * this.width;
      const oy = ((center.lat - this.starfieldOriginLat) / STARFIELD_LAT_PERIOD_DEGREES) * this.height;
      const wx = ((ox % this.width) + this.width) % this.width;
      const wy = ((oy % this.height) + this.height) % this.height;
      const ctx = this.starsCtx;
      ctx.clearRect(0, 0, this.width, this.height);
      ctx.drawImage(this.starfield, wx, wy, this.width, this.height);
      ctx.drawImage(this.starfield, wx - this.width, wy, this.width, this.height);
      ctx.drawImage(this.starfield, wx, wy - this.height, this.width, this.height);
      ctx.drawImage(this.starfield, wx - this.width, wy - this.height, this.width, this.height);
    }

    drawComets() {
      if (this.comets.length === 0 && Math.random() < 0.005) {
        this.comets.push({
          x: Math.random() * this.width,
          y: Math.random() * this.height,
          len: Math.random() * 200 + 150,
          speed: Math.random() * 8 + 6,
          angle: Math.random() * Math.PI * 2,
          life: 0,
          maxLife: Math.random() * 40 + 80,
        });
      }
      const ctx = this.cometCtx;
      const keep = [];
      for (const c of this.comets) {
        c.life += 1;
        c.x += Math.cos(c.angle) * c.speed;
        c.y += Math.sin(c.angle) * c.speed;
        const alpha = 1 - c.life / c.maxLife;
        if (c.life >= c.maxLife || c.x < -c.len || c.x > this.width + c.len || c.y < -c.len || c.y > this.height + c.len) continue;
        keep.push(c);
        const tx = c.x - Math.cos(c.angle) * c.len;
        const ty = c.y - Math.sin(c.angle) * c.len;
        const g = ctx.createLinearGradient(tx, ty, c.x, c.y);
        g.addColorStop(0, "rgba(255, 255, 255, 0)");
        g.addColorStop(1, `rgba(255, 255, 255, ${alpha})`);
        ctx.strokeStyle = g;
        ctx.lineWidth = 1.5;
        ctx.beginPath();
        ctx.moveTo(tx, ty);
        ctx.lineTo(c.x, c.y);
        ctx.stroke();
        ctx.fillStyle = `rgba(200, 220, 255, ${0.5 * alpha})`;
        ctx.beginPath();
        ctx.arc(c.x, c.y, 2, 0, Math.PI * 2);
        ctx.fill();
      }
      this.comets = keep;
    }

    drawHalo(disc) {
      if (disc.radius < 5) return;
      const ctx = this.haloCtx;
      const base = parseHex(SETTINGS.haloColor, { r: 77, g: 159, b: 230 });
      const outer = disc.radius * SETTINGS.haloExtent;
      ctx.save();
      const g = ctx.createRadialGradient(disc.x, disc.y, disc.radius, disc.x, disc.y, outer);
      for (const [stop, alpha, shade] of HALO_STOP_SHAPE) {
        g.addColorStop(stop, rgba(shadeRgb(base, shade), alpha * SETTINGS.haloOpacity));
      }
      ctx.globalCompositeOperation = "screen";
      ctx.fillStyle = g;
      ctx.beginPath();
      ctx.arc(disc.x, disc.y, outer, 0, Math.PI * 2);
      ctx.fill();
      ctx.restore();
    }

    tick() {
      this.rafId = null;
      this.spaceCtx.clearRect(0, 0, this.width, this.height);
      this.cometCtx.clearRect(0, 0, this.width, this.height);
      this.haloCtx.clearRect(0, 0, this.width, this.height);

      if (!isGlobeProjection(this.map)) {
        this.starsCtx.clearRect(0, 0, this.width, this.height);
        return;
      }

      this.drawSpace();
      if (this.starsDirty) {
        this.drawStars();
        this.starsDirty = false;
      }
      this.drawComets();
      this.drawHalo(getGlobeCircle(this.map));
      this.start();
    }
  }

  const wait = setInterval(() => {
    const m = window.worldMapState && window.worldMapState.map && window.worldMapState.map._m;
    if (m && !m.__nlAtmosphere) {
      clearInterval(wait);
      m.__nlAtmosphere = new GlobeAtmosphere(m);
    }
  }, 200);
})();
