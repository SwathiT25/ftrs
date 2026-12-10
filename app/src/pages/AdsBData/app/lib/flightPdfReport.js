import { jsPDF } from 'jspdf';

/**
 * Format a UTC timestamp or date string cleanly.
 */
function cleanTs(ts) {
  if (!ts) return '—';
  return String(ts).replace('T', ' ').slice(0, 19);
}

/**
 * Format geographic coordinates cleanly: 35.5124° N, 139.8456° E
 */
function fmtCoord(lat, lon, precision = 4) {
  if (lat == null || lon == null || isNaN(Number(lat)) || isNaN(Number(lon))) return '—';
  const latNum = Number(lat);
  const lonNum = Number(lon);
  const latStr = `${Math.abs(latNum).toFixed(precision)}° ${latNum >= 0 ? 'N' : 'S'}`;
  const lonStr = `${Math.abs(lonNum).toFixed(precision)}° ${lonNum >= 0 ? 'E' : 'W'}`;
  return `${latStr}, ${lonStr}`;
}

/**
 * Resolve geographical location or airspace sector name.
 */
function resolveLocationName(flight = {}, points = []) {
  if (flight.current_airspace && flight.current_airspace !== 'Unknown' && flight.current_airspace !== '----') {
    return flight.current_airspace;
  }
  const ptAirspace = points.find(p => p.current_airspace && p.current_airspace !== 'Unknown' && p.current_airspace !== '----')?.current_airspace;
  if (ptAirspace) return ptAirspace;

  if (flight.origin_country && flight.destination_country) {
    if (flight.origin_country === flight.destination_country) return `${flight.origin_country} Airspace`;
    return `${flight.origin_country} → ${flight.destination_country}`;
  }
  if (flight.reg_country && flight.reg_country !== 'Unknown') {
    return `${flight.reg_country} Operational Sector`;
  }

  const p = points[0];
  if (p && p.lat != null && p.lon != null) {
    const lat = Number(p.lat), lon = Number(p.lon);
    if (lat >= 23 && lat <= 37 && lon >= 60 && lon <= 78) return 'Pakistan / Regional Airspace';
    if (lat >= 8 && lat <= 37 && lon >= 68 && lon <= 97) return 'India / South Asian Airspace';
    if (lat >= 30 && lat <= 46 && lon >= 128 && lon <= 146) return 'Japan / Kanto-Pacific Sector';
    if (lat >= 18 && lat <= 54 && lon >= 73 && lon <= 135) return 'China / East Asian Airspace';
    if (lat >= 20 && lat <= 32 && lon >= 45 && lon <= 65) return 'Arabian Gulf / Middle East Sector';
    if (lat >= 35 && lat <= 71 && lon >= -10 && lon <= 40) return 'European Airspace';
    if (lat >= 24 && lat <= 50 && lon >= -125 && lon <= -66) return 'North American Airspace';
    return `${lat >= 0 ? lat.toFixed(1) + '°N' : Math.abs(lat).toFixed(1) + '°S'}, ${lon >= 0 ? lon.toFixed(1) + '°E' : Math.abs(lon).toFixed(1) + '°W'} Sector`;
  }
  return 'Tactical Surveillance Airspace';
}

/**
 * Resolve origin and destination route / place details.
 */
function resolveRouteInfo(flight = {}, points = []) {
  const orig = flight.origin_airport_name || flight.origin_airport || flight.origin_airport_icao || flight.origin;
  const dest = flight.destination_airport_name || flight.destination_airport || flight.destination_airport_icao || flight.destination;
  const origClean = orig && orig !== '----' && orig !== 'Unknown' && orig !== 'NONE' ? String(orig).trim() : null;
  const destClean = dest && dest !== '----' && dest !== 'Unknown' && dest !== 'NONE' ? String(dest).trim() : null;

  if (origClean && destClean) {
    return { routeStr: `${origClean} → ${destClean}`, startPlace: origClean, endPlace: destClean };
  }
  if (origClean) {
    return { routeStr: `${origClean} → En Route`, startPlace: origClean, endPlace: flight.destination_country || 'En Route' };
  }
  if (destClean) {
    return { routeStr: `En Route → ${destClean}`, startPlace: flight.origin_country || 'En Route', endPlace: destClean };
  }
  if (flight.origin_country && flight.destination_country) {
    return { 
      routeStr: `${flight.origin_country} → ${flight.destination_country}`, 
      startPlace: `${flight.origin_country} Airspace`, 
      endPlace: `${flight.destination_country} Airspace` 
    };
  }
  if (flight.corridor) {
    return { routeStr: flight.corridor, startPlace: 'Corridor Entry', endPlace: 'Corridor Exit' };
  }
  return { 
    routeStr: 'Tactical Mission / Patrol Sortie', 
    startPlace: 'Initial Track Fix', 
    endPlace: 'Last Recorded Fix' 
  };
}

/**
 * Calculate straight-line displacement in NM and km.
 */
function calcDisplacement(p1, p2) {
  if (!p1 || !p2 || p1.lat == null || p2.lat == null || isNaN(Number(p1.lat)) || isNaN(Number(p2.lat))) {
    return { nm: 0, km: 0 };
  }
  const R_km = 6371;
  const dLat = (Number(p2.lat) - Number(p1.lat)) * Math.PI / 180;
  const dLon = (Number(p2.lon) - Number(p1.lon)) * Math.PI / 180;
  const a = Math.sin(dLat / 2) ** 2 +
            Math.cos(Number(p1.lat) * Math.PI / 180) * Math.cos(Number(p2.lat) * Math.PI / 180) *
            Math.sin(dLon / 2) ** 2;
  const c = 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
  const km = Math.round(R_km * c);
  const nm = Math.round(km * 0.539957);
  return { nm, km };
}

/**
 * Generate and download an Individual Aircraft Flight Dossier PDF.
 * @param {Object} flight Aircraft metadata object (hex, callsign, registration, type, operator, etc.)
 * @param {Array} telemetry Array of coordinate fixes [{ timestamp, lat, lon, alt_geom, alt_baro, ground_speed, heading, squawk, current_airspace }]
 * @param {Array} anomalies Array of detected anomalies [{ anomaly_type, severity_level, description, detected_at }]
 */
export function downloadFlightDossierPdf(flight = {}, telemetry = [], anomalies = []) {
  const doc = new jsPDF({ unit: 'pt', format: 'a4', orientation: 'portrait' });
  const pageWidth = doc.internal.pageSize.getWidth();
  const pageHeight = doc.internal.pageSize.getHeight();
  const margin = 36;
  const contentWidth = pageWidth - (margin * 2);

  const callsign = flight.callsign || 'UNKNOWN';
  const hex = (flight.hex || 'UNKNOWN').toUpperCase();

  // ─── 1. Header & Title Bar ──────────────────────────────────────────
  doc.setFillColor(15, 23, 42); // slate-900
  doc.rect(0, 0, pageWidth, 52, 'F');

  // Accent line
  doc.setFillColor(37, 99, 235); // blue-600
  doc.rect(0, 52, pageWidth, 3.5, 'F');

  doc.setFont('helvetica', 'bold');
  doc.setFontSize(14);
  doc.setTextColor(255, 255, 255);
  doc.text('FORTRESS ADSB FLIGHT TRACKING REPORT', margin, 24);

  doc.setFont('helvetica', 'normal');
  doc.setFontSize(8.5);
  doc.setTextColor(148, 163, 184); // slate-400
  doc.text('TACTICAL FLIGHT DOSSIER & TRACK INTELLIGENCE', margin, 40);

  const genDateStr = new Date().toISOString().replace('T', ' ').slice(0, 19) + ' UTC';
  doc.text(`REPORT ID: AGY-${hex}-${callsign}`, pageWidth - margin, 24, { align: 'right' });
  doc.text(`GENERATED: ${genDateStr}`, pageWidth - margin, 40, { align: 'right' });

  // ─── 2. Aircraft Profile Metadata Card ──────────────────────────────
  let y = 66;
  const cardHeight = 104;
  doc.setFillColor(248, 250, 252);
  doc.setDrawColor(203, 213, 225);
  doc.roundedRect(margin, y, contentWidth, cardHeight, 4, 4, 'FD');

  // Header band for card
  doc.setFillColor(241, 245, 249);
  doc.roundedRect(margin, y, contentWidth, 20, 4, 4, 'F');
  doc.rect(margin, y + 10, contentWidth, 10, 'F');
  doc.setFont('helvetica', 'bold');
  doc.setFontSize(8.5);
  doc.setTextColor(30, 41, 59);
  doc.text('AIRFRAME & OPERATOR IDENTIFICATION', margin + 10, y + 14);

  const col1X = margin + 12;
  const col2X = margin + 175;
  const col3X = margin + 355;
  let textY = y + 32;

  function renderField(label, val, x, yPos, maxW = 155, isBold = false, isMono = false) {
    doc.setFont('helvetica', 'normal');
    doc.setFontSize(7);
    doc.setTextColor(100, 116, 139);
    doc.text(label.toUpperCase(), x, yPos);
    
    doc.setFont(isMono ? 'courier' : 'helvetica', isBold ? 'bold' : 'normal');
    doc.setFontSize(8.5);
    doc.setTextColor(15, 23, 42);
    let str = String(val || '—');
    while (doc.getTextWidth(str) > maxW && str.length > 5) {
      str = str.slice(0, -4) + '...';
    }
    doc.text(str, x, yPos + 10);
  }

  // Row 1
  renderField('Callsign', callsign, col1X, textY, 140, true, true);
  renderField('Tail Registration', flight.registration, col2X, textY, 155, true, true);
  renderField('ICAO 24-Bit Hex', hex, col3X, textY, 145, true, true);

  // Row 2
  textY += 24;
  renderField('Aircraft Model / Type', flight.aircraft_model || flight.aircraft_type || flight.model, col1X, textY, 150);
  renderField('Operating Entity / Unit', flight.operator || flight.registered_owner, col2X, textY, 165);
  renderField('Airframe Category', flight.aircraft_category || flight.category, col3X, textY, 150);

  // Row 3
  textY += 24;
  renderField('Country of Registry', flight.reg_country || flight.country, col1X, textY, 145);
  const routeStr = (flight.origin_airport || flight.origin) && (flight.destination_airport || flight.destination)
    ? `${flight.origin_airport || flight.origin} -> ${flight.destination_airport || flight.destination}`
    : (flight.current_airspace ? `Airspace: ${flight.current_airspace}` : 'Tactical Surveillance Area');
  renderField('Route / Airspace', routeStr, col2X, textY, 165);
  renderField('Corridor', flight.corridor || flight.current_airspace || 'Regional Routing', col3X, textY, 150);

  y += cardHeight + 10;

  // ─── 3. Sortie Metrics Bar ──────────────────────────────────────────
  const points = Array.isArray(telemetry) ? telemetry : [];
  let maxAlt = 0;
  let minAlt = 999999;
  let maxSpd = 0;
  const squawks = new Set();

  points.forEach(p => {
    const alt = p.alt_geom || parseInt(p.alt_baro, 10) || 0;
    if (alt > maxAlt) maxAlt = alt;
    if (alt > 0 && alt < minAlt) minAlt = alt;
    const spd = p.ground_speed || 0;
    if (spd > maxSpd) maxSpd = spd;
    if (p.squawk) squawks.add(p.squawk);
  });
  if (minAlt === 999999) minAlt = 0;

  const firstTs = points[0]?.timestamp ? String(points[0].timestamp).slice(11, 19) : '—';
  const lastTs = points[points.length - 1]?.timestamp ? String(points[points.length - 1].timestamp).slice(11, 19) : '—';

  const metrics = [
    { label: 'TRACK POINTS', val: `${points.length} Fixes` },
    { label: 'FIRST / LAST FIX', val: `${firstTs} - ${lastTs}Z` },
    { label: 'PEAK ALTITUDE', val: `${maxAlt.toLocaleString()} ft` },
    { label: 'MAX SPEED', val: `${Math.round(maxSpd)} kts` },
    { label: 'SQUAWK CODES', val: Array.from(squawks).join(', ') || 'None' },
  ];

  const metricBoxHeight = 36;
  const metricWidth = contentWidth / metrics.length;
  metrics.forEach((m, idx) => {
    const mX = margin + (idx * metricWidth);
    doc.setFillColor(idx % 2 === 0 ? 241 : 248, idx % 2 === 0 ? 245 : 250, idx % 2 === 0 ? 249 : 252);
    doc.setDrawColor(226, 232, 240);
    doc.roundedRect(mX, y, metricWidth - 4, metricBoxHeight, 3, 3, 'FD');

    doc.setFont('helvetica', 'bold');
    doc.setFontSize(6.5);
    doc.setTextColor(100, 116, 139);
    doc.text(m.label, mX + (metricWidth - 4) / 2, y + 12, { align: 'center' });

    doc.setFont('helvetica', 'bold');
    doc.setFontSize(8.5);
    doc.setTextColor(30, 41, 59);
    doc.text(m.val, mX + (metricWidth - 4) / 2, y + 25, { align: 'center' });
  });

  y += metricBoxHeight + 12;

  // ─── 4. Visual Charts Section (Dual: Altitude Profile & 2D Track) ────
  const chartBoxHeight = 176;
  const chartWidth = (contentWidth - 10) / 2;

  // 1. Altitude & Speed Profile Chart
  const chart1X = margin;
  doc.setFillColor(255, 255, 255);
  doc.setDrawColor(203, 213, 225);
  doc.roundedRect(chart1X, y, chartWidth, chartBoxHeight, 4, 4, 'FD');

  doc.setFont('helvetica', 'bold');
  doc.setFontSize(8);
  doc.setTextColor(30, 41, 59);
  doc.text('ALTITUDE & SPEED PROFILE', chart1X + 10, y + 14);

  doc.setFont('helvetica', 'normal');
  doc.setFontSize(6.5);
  doc.setTextColor(37, 99, 235);
  doc.text('— Alt (ft)', chart1X + chartWidth - 85, y + 14);
  doc.setTextColor(217, 119, 6);
  doc.text('— Speed (kts)', chart1X + chartWidth - 42, y + 14);

  const plotX = chart1X + 30;
  const plotY = y + 24;
  const plotW = chartWidth - 40;
  const plotH = chartBoxHeight - 44;

  doc.setDrawColor(241, 245, 249);
  for (let g = 0; g <= 4; g++) {
    const gy = plotY + (g * (plotH / 4));
    doc.line(plotX, gy, plotX + plotW, gy);
    const altLabel = Math.round(40000 - (g * 10000)) / 1000 + 'k';
    doc.setFont('helvetica', 'normal');
    doc.setFontSize(6);
    doc.setTextColor(148, 163, 184);
    doc.text(altLabel, plotX - 3, gy + 2, { align: 'right' });
  }

  if (points.length > 1) {
    doc.setDrawColor(37, 99, 235);
    doc.setLineWidth(1.4);
    for (let i = 0; i < points.length - 1; i++) {
      const p1 = points[i];
      const p2 = points[i + 1];
      const alt1 = p1.alt_geom || parseInt(p1.alt_baro, 10) || 0;
      const alt2 = p2.alt_geom || parseInt(p2.alt_baro, 10) || 0;

      const x1 = plotX + (i / (points.length - 1)) * plotW;
      const x2 = plotX + ((i + 1) / (points.length - 1)) * plotW;
      const y1 = plotY + plotH - (Math.min(alt1, 40000) / 40000) * plotH;
      const y2 = plotY + plotH - (Math.min(alt2, 40000) / 40000) * plotH;
      doc.line(x1, y1, x2, y2);
    }

    doc.setDrawColor(217, 119, 6);
    doc.setLineWidth(1.0);
    for (let i = 0; i < points.length - 1; i++) {
      const p1 = points[i];
      const p2 = points[i + 1];
      const spd1 = p1.ground_speed || 0;
      const spd2 = p2.ground_speed || 0;

      const x1 = plotX + (i / (points.length - 1)) * plotW;
      const x2 = plotX + ((i + 1) / (points.length - 1)) * plotW;
      const y1 = plotY + plotH - (Math.min(spd1, 600) / 600) * plotH;
      const y2 = plotY + plotH - (Math.min(spd2, 600) / 600) * plotH;
      doc.line(x1, y1, x2, y2);
    }
  }

  doc.setFont('helvetica', 'normal');
  doc.setFontSize(6.5);
  doc.setTextColor(148, 163, 184);
  doc.text(firstTs, plotX, plotY + plotH + 11);
  doc.text(lastTs, plotX + plotW, plotY + plotH + 11, { align: 'right' });

  // 2. 2D Route Track Map Projection
  const chart2X = chart1X + chartWidth + 10;
  doc.setFillColor(255, 255, 255);
  doc.setDrawColor(203, 213, 225);
  doc.roundedRect(chart2X, y, chartWidth, chartBoxHeight, 4, 4, 'FD');

  // Title
  doc.setFont('helvetica', 'bold');
  doc.setFontSize(8);
  doc.setTextColor(30, 41, 59);
  doc.text('2D ROUTE TRAJECTORY', chart2X + 8, y + 13);

  // Legend
  const legX1 = chart2X + chartWidth - 76;
  doc.setFillColor(16, 185, 129);
  doc.circle(legX1, y + 10.5, 2.5, 'F');
  doc.setFont('helvetica', 'bold');
  doc.setFontSize(6.5);
  doc.setTextColor(16, 185, 129);
  doc.text('Start', legX1 + 5, y + 12.5);

  const legX2 = chart2X + chartWidth - 36;
  doc.setFillColor(239, 68, 68);
  doc.circle(legX2, y + 10.5, 2.5, 'F');
  doc.setTextColor(239, 68, 68);
  doc.text('End', legX2 + 5, y + 12.5);

  // Context: Resolved location & route details
  const locName = resolveLocationName(flight, points);
  const routeInfo = resolveRouteInfo(flight, points);
  const pStart = points[0] || (flight.lat != null ? { lat: flight.lat, lon: flight.lon, timestamp: flight.timestamp } : {});
  const pEnd = points[points.length - 1] || pStart;
  const disp = calcDisplacement(pStart, pEnd);

  // Sub-header pill: Location / Route
  doc.setFillColor(241, 245, 249);
  doc.roundedRect(chart2X + 6, y + 16, chartWidth - 12, 12, 2, 2, 'F');
  doc.setFont('helvetica', 'bold');
  doc.setFontSize(5.5);
  doc.setTextColor(71, 85, 105);
  doc.text('ROUTE / LOC:', chart2X + 10, y + 24.5);
  doc.setFont('helvetica', 'normal');
  doc.setTextColor(15, 23, 42);
  let routeLocText = `${routeInfo.routeStr} · ${locName}`;
  while (doc.getTextWidth(routeLocText) > chartWidth - 68 && routeLocText.length > 10) {
    routeLocText = routeLocText.slice(0, -4) + '...';
  }
  doc.text(routeLocText, chart2X + 54, y + 24.5);

  // Map Drawing Area
  const mapX = chart2X + 8;
  const mapY = y + 31;
  const mapW = chartWidth - 16;
  const mapH = 78;

  let minLat = 90, maxLat = -90, minLon = 180, maxLon = -180;
  points.forEach(p => {
    if (p.lat != null && !isNaN(Number(p.lat))) {
      const latVal = Number(p.lat);
      if (latVal < minLat) minLat = latVal;
      if (latVal > maxLat) maxLat = latVal;
    }
    if (p.lon != null && !isNaN(Number(p.lon))) {
      const lonVal = Number(p.lon);
      if (lonVal < minLon) minLon = lonVal;
      if (lonVal > maxLon) maxLon = lonVal;
    }
  });

  if (minLat === 90 || maxLat === -90) {
    minLat = (pStart.lat != null ? Number(pStart.lat) : 0) - 0.5;
    maxLat = (pStart.lat != null ? Number(pStart.lat) : 0) + 0.5;
    minLon = (pStart.lon != null ? Number(pStart.lon) : 0) - 0.5;
    maxLon = (pStart.lon != null ? Number(pStart.lon) : 0) + 0.5;
  }

  const latPad = (maxLat - minLat) * 0.12 || 0.3;
  const lonPad = (maxLon - minLon) * 0.12 || 0.3;
  minLat -= latPad; maxLat += latPad;
  minLon -= lonPad; maxLon += lonPad;

  // Map Outer Box & Background
  doc.setFillColor(255, 255, 255);
  doc.setDrawColor(226, 232, 240);
  doc.rect(mapX, mapY, mapW, mapH, 'FD');

  // Subtle Map Grid
  doc.setDrawColor(241, 245, 249);
  for (let g = 1; g <= 3; g++) {
    const gx = mapX + (g * (mapW / 4));
    doc.line(gx, mapY, gx, mapY + mapH);
    const gy = mapY + (g * (mapH / 4));
    doc.line(mapX, gy, mapX + mapW, gy);
  }

  // North Indicator
  doc.setFont('helvetica', 'bold');
  doc.setFontSize(6);
  doc.setTextColor(148, 163, 184);
  doc.text('▲ N', mapX + mapW - 14, mapY + 8);

  // Corner bounding coordinates
  doc.setFont('courier', 'normal');
  doc.setFontSize(5.5);
  doc.setTextColor(148, 163, 184);
  doc.text(`${maxLat.toFixed(2)}°N, ${minLon.toFixed(2)}°E`, mapX + 3, mapY + 7);
  doc.text(`${minLat.toFixed(2)}°N, ${maxLon.toFixed(2)}°E`, mapX + mapW - 3, mapY + mapH - 2, { align: 'right' });

  // Draw Path & Start/End Markers
  if (points.length > 1) {
    doc.setDrawColor(2, 132, 199);
    doc.setLineWidth(1.6);
    for (let i = 0; i < points.length - 1; i++) {
      const p1 = points[i];
      const p2 = points[i + 1];
      if (p1.lat == null || p2.lat == null || p1.lon == null || p2.lon == null) continue;

      const x1 = mapX + ((Number(p1.lon) - minLon) / (maxLon - minLon)) * mapW;
      const x2 = mapX + ((Number(p2.lon) - minLon) / (maxLon - minLon)) * mapW;
      const y1 = mapY + mapH - ((Number(p1.lat) - minLat) / (maxLat - minLat)) * mapH;
      const y2 = mapY + mapH - ((Number(p2.lat) - minLat) / (maxLat - minLat)) * mapH;
      doc.line(x1, y1, x2, y2);
    }

    if (pStart.lat != null && pStart.lon != null) {
      const sX = mapX + ((Number(pStart.lon) - minLon) / (maxLon - minLon)) * mapW;
      const sY = mapY + mapH - ((Number(pStart.lat) - minLat) / (maxLat - minLat)) * mapH;
      doc.setFillColor(16, 185, 129);
      doc.circle(sX, sY, 3.5, 'F');
      doc.setFillColor(255, 255, 255);
      doc.circle(sX, sY, 1.5, 'F');
      doc.setFont('helvetica', 'bold');
      doc.setFontSize(5.5);
      doc.setTextColor(5, 150, 105);
      doc.text('START', sX + 5, sY - 2);
    }

    if (pEnd.lat != null && pEnd.lon != null) {
      const eX = mapX + ((Number(pEnd.lon) - minLon) / (maxLon - minLon)) * mapW;
      const eY = mapY + mapH - ((Number(pEnd.lat) - minLat) / (maxLat - minLat)) * mapH;
      doc.setFillColor(239, 68, 68);
      doc.circle(eX, eY, 3.5, 'F');
      doc.setFillColor(255, 255, 255);
      doc.circle(eX, eY, 1.5, 'F');
      doc.setFont('helvetica', 'bold');
      doc.setFontSize(5.5);
      doc.setTextColor(220, 38, 38);
      doc.text('END', eX + 5, eY - 2);
    }
  } else if (pStart.lat != null && pStart.lon != null) {
    const sX = mapX + mapW / 2;
    const sY = mapY + mapH / 2;
    doc.setFillColor(16, 185, 129);
    doc.circle(sX, sY, 4, 'F');
    doc.setFont('helvetica', 'bold');
    doc.setFontSize(6);
    doc.setTextColor(5, 150, 105);
    doc.text('SINGLE FIX POSITION', sX + 6, sY + 2);
  }

  // ── Bottom Detailed Information Strip (Coordinates & Waypoints) ──
  const stripY = y + 115;
  const stripH = 55;
  doc.setFillColor(248, 250, 252);
  doc.setDrawColor(203, 213, 225);
  doc.roundedRect(chart2X + 6, stripY, chartWidth - 12, stripH, 3, 3, 'FD');

  // Row 1: Starting Coordinate & Departure Place
  doc.setFillColor(16, 185, 129);
  doc.circle(chart2X + 13, stripY + 11, 2.5, 'F');
  doc.setFont('helvetica', 'bold');
  doc.setFontSize(6.5);
  doc.setTextColor(5, 150, 105);
  doc.text('START:', chart2X + 19, stripY + 13);

  doc.setFont('courier', 'bold');
  doc.setFontSize(7);
  doc.setTextColor(15, 23, 42);
  doc.text(fmtCoord(pStart.lat, pStart.lon), chart2X + 49, stripY + 13);

  doc.setFont('helvetica', 'normal');
  doc.setFontSize(6);
  doc.setTextColor(100, 116, 139);
  let placeText = String(routeInfo.startPlace || 'En Route');
  let startMeta = `(${firstTs}Z · ${placeText})`;
  while (doc.getTextWidth(startMeta) > 95 && placeText.length > 3) {
    placeText = placeText.slice(0, -1);
    startMeta = `(${firstTs}Z · ${placeText}...)`;
  }
  doc.text(startMeta, chart2X + chartWidth - 12, stripY + 13, { align: 'right' });

  // Row 2: Ending Coordinate & Arrival Place
  doc.setFillColor(239, 68, 68);
  doc.circle(chart2X + 13, stripY + 24, 2.5, 'F');
  doc.setFont('helvetica', 'bold');
  doc.setFontSize(6.5);
  doc.setTextColor(220, 38, 38);
  doc.text('END:', chart2X + 19, stripY + 26);

  doc.setFont('courier', 'bold');
  doc.setFontSize(7);
  doc.setTextColor(15, 23, 42);
  doc.text(fmtCoord(pEnd.lat, pEnd.lon), chart2X + 49, stripY + 26);

  doc.setFont('helvetica', 'normal');
  doc.setFontSize(6);
  doc.setTextColor(100, 116, 139);
  let endPlaceText = String(routeInfo.endPlace || 'En Route');
  let endMeta = `(${lastTs}Z · ${endPlaceText})`;
  while (doc.getTextWidth(endMeta) > 95 && endPlaceText.length > 3) {
    endPlaceText = endPlaceText.slice(0, -1);
    endMeta = `(${lastTs}Z · ${endPlaceText}...)`;
  }
  doc.text(endMeta, chart2X + chartWidth - 12, stripY + 26, { align: 'right' });

  // Divider Line
  doc.setDrawColor(226, 232, 240);
  doc.line(chart2X + 10, stripY + 34, chart2X + chartWidth - 16, stripY + 34);

  // Row 3: Displacement, Total Distance & Airspace Sector
  doc.setFont('helvetica', 'bold');
  doc.setFontSize(6);
  doc.setTextColor(71, 85, 105);
  const dispText = `DISPLACEMENT: ${disp.nm} NM (${disp.km} km)  |  AIRSPACE: ${locName}`;
  doc.text(dispText.length > 55 ? dispText.slice(0, 52) + '...' : dispText, chart2X + 10, stripY + 44);

  // Row 4: Route Corridor detail
  doc.setFont('helvetica', 'normal');
  doc.setFontSize(5.5);
  doc.setTextColor(100, 116, 139);
  const corridorText = `ROUTE CORRIDOR: ${routeInfo.routeStr}`;
  doc.text(corridorText.length > 60 ? corridorText.slice(0, 57) + '...' : corridorText, chart2X + 10, stripY + 51);

  y += chartBoxHeight + 14;

  // ─── 5. Table Section Header ────────────────────────────────────────
  doc.setFont('helvetica', 'bold');
  doc.setFontSize(9.5);
  doc.setTextColor(15, 23, 42);
  doc.text('TELEMETRY TRACK & CHRONOLOGICAL FIX LOG', margin, y);

  doc.setFont('helvetica', 'normal');
  doc.setFontSize(7.5);
  doc.setTextColor(100, 116, 139);
  doc.text(`Displaying sampled mission fixes (Total recorded fixes: ${points.length})`, margin + 265, y);

  y += 8;

  // Table Column Definitions (Sum = 523pt = contentWidth)
  const colDefs = [
    { name: '#', width: 22, align: 'center' },
    { name: 'UTC TIMESTAMP', width: 104, align: 'left' },
    { name: 'LATITUDE', width: 62, align: 'right' },
    { name: 'LONGITUDE', width: 62, align: 'right' },
    { name: 'ALT (FT)', width: 55, align: 'right' },
    { name: 'SPD (KTS)', width: 52, align: 'right' },
    { name: 'HDG', width: 38, align: 'right' },
    { name: 'SQUAWK', width: 50, align: 'center' },
    { name: 'AIRSPACE / EVENT', width: 78, align: 'left' },
  ];

  function drawTableHeader(curY) {
    doc.setFillColor(15, 23, 42);
    doc.rect(margin, curY, contentWidth, 16, 'F');
    doc.setFont('helvetica', 'bold');
    doc.setFontSize(7);
    doc.setTextColor(255, 255, 255);

    let curX = margin;
    colDefs.forEach(col => {
      const txtX = col.align === 'right' ? curX + col.width - 4 : col.align === 'center' ? curX + col.width / 2 : curX + 4;
      doc.text(col.name, txtX, curY + 11, { align: col.align });
      curX += col.width;
    });
    return curY + 16;
  }

  y = drawTableHeader(y);

  // Sample up to 60 evenly spaced rows
  const step = Math.max(1, Math.floor(points.length / 60));
  const sampleRows = [];
  for (let i = 0; i < points.length; i += step) {
    sampleRows.push({ idx: i + 1, data: points[i] });
  }

  sampleRows.forEach((item, rIdx) => {
    if (y + 13.5 > pageHeight - 38) {
      doc.addPage();
      doc.setFillColor(15, 23, 42);
      doc.rect(0, 0, pageWidth, 24, 'F');
      doc.setFont('helvetica', 'bold');
      doc.setFontSize(8.5);
      doc.setTextColor(255, 255, 255);
      doc.text(`FORTRESS ADSB FLIGHT TRACKING REPORT — ${callsign} (${hex})`, margin, 16);
      doc.text('PAGE ' + doc.internal.getNumberOfPages(), pageWidth - margin, 16, { align: 'right' });

      y = 36;
      y = drawTableHeader(y);
    }

    const p = item.data;
    const isEven = rIdx % 2 === 0;
    doc.setFillColor(isEven ? 255 : 248, isEven ? 255 : 250, isEven ? 255 : 252);
    doc.rect(margin, y, contentWidth, 13.5, 'F');

    doc.setDrawColor(241, 245, 249);
    doc.line(margin, y + 13.5, margin + contentWidth, y + 13.5);

    doc.setFont('courier', 'normal');
    doc.setFontSize(7.5);
    doc.setTextColor(30, 41, 59);

    const altVal = p.alt_geom != null ? p.alt_geom : (parseInt(p.alt_baro, 10) || 0);
    const spdVal = p.ground_speed != null ? Math.round(p.ground_speed) : '—';
    const squawkVal = p.squawk || '—';
    const eventNote = p.squawk === null ? 'IFF Lost / Cut' : p.current_airspace || p.info_event || 'Normal Track';

    const vals = [
      String(item.idx),
      cleanTs(p.timestamp || p.time),
      p.lat != null ? Number(p.lat).toFixed(4) : '—',
      p.lon != null ? Number(p.lon).toFixed(4) : '—',
      altVal > 0 ? altVal.toLocaleString() : 'GND',
      String(spdVal),
      p.heading != null ? `${p.heading}°` : '—',
      squawkVal,
      eventNote,
    ];

    let curX = margin;
    vals.forEach((v, cIdx) => {
      const col = colDefs[cIdx];
      const txtX = col.align === 'right' ? curX + col.width - 4 : col.align === 'center' ? curX + col.width / 2 : curX + 4;
      if (cIdx === 7 && squawkVal === '—') {
        doc.setTextColor(239, 68, 68);
      } else if (cIdx === 8 && String(eventNote).toLowerCase().includes('lost')) {
        doc.setTextColor(239, 68, 68);
      } else {
        doc.setTextColor(30, 41, 59);
      }
      doc.text(v, txtX, y + 9.5, { align: col.align });
      curX += col.width;
    });

    y += 13.5;
  });

  // ─── 6. Tactical Anomaly Details (Added if anomalies exist) ──────────
  if (anomalies && anomalies.length > 0) {
    if (y + 60 > pageHeight - 38) {
      doc.addPage();
      y = 36;
    } else {
      y += 16;
    }

    doc.setFont('helvetica', 'bold');
    doc.setFontSize(9.5);
    doc.setTextColor(220, 38, 38);
    doc.text(`TACTICAL ANOMALY & SECURITY ALERT LOG (${anomalies.length} ALERTS RECORDED)`, margin, y);
    y += 10;

    const anomCols = [
      { name: '#', width: 22, align: 'center' },
      { name: 'SEVERITY', width: 60, align: 'center' },
      { name: 'ANOMALY TYPE', width: 110, align: 'left' },
      { name: 'DESCRIPTION / REASON', width: 241, align: 'left' },
      { name: 'DETECTED AT', width: 90, align: 'right' },
    ];

    function drawSingleAnomHeader(curY) {
      doc.setFillColor(30, 41, 59);
      doc.rect(margin, curY, contentWidth, 16, 'F');
      doc.setFont('helvetica', 'bold');
      doc.setFontSize(7);
      doc.setTextColor(255, 255, 255);

      let curX = margin;
      anomCols.forEach(col => {
        const txtX = col.align === 'right' ? curX + col.width - 4 : col.align === 'center' ? curX + col.width / 2 : curX + 4;
        doc.text(col.name, txtX, curY + 11, { align: col.align });
        curX += col.width;
      });
      return curY + 16;
    }

    y = drawSingleAnomHeader(y);

    anomalies.forEach((a, aIdx) => {
      const descLines = doc.splitTextToSize(a.description || a.reason || 'Alert trigger condition met', 233);
      const rowH = Math.max(16, 9 + (descLines.length * 9));

      if (y + rowH > pageHeight - 38) {
        doc.addPage();
        y = 36;
        y = drawSingleAnomHeader(y);
      }

      const isEven = aIdx % 2 === 0;
      doc.setFillColor(isEven ? 255 : 254, isEven ? 245 : 242, isEven ? 245 : 242);
      doc.rect(margin, y, contentWidth, rowH, 'F');

      doc.setDrawColor(241, 245, 249);
      doc.line(margin, y + rowH, margin + contentWidth, y + rowH);

      const sev = (a.severity_level || a.severity || 'medium').toUpperCase();
      const sevColor = sev.includes('CRIT') ? [220, 38, 38] : sev.includes('HIGH') ? [234, 88, 12] : [217, 119, 6];

      let curX = margin;

      // Col 0: #
      doc.setFont('courier', 'normal');
      doc.setFontSize(7.5);
      doc.setTextColor(30, 41, 59);
      doc.text(String(aIdx + 1), curX + anomCols[0].width / 2, y + 11, { align: 'center' });
      curX += anomCols[0].width;

      // Col 1: Severity
      doc.setFont('helvetica', 'bold');
      doc.setTextColor(sevColor[0], sevColor[1], sevColor[2]);
      doc.text(sev, curX + anomCols[1].width / 2, y + 11, { align: 'center' });
      curX += anomCols[1].width;

      // Col 2: Type
      doc.setFont('helvetica', 'normal');
      doc.setTextColor(30, 41, 59);
      doc.text((a.anomaly_type || a.rule_triggered || 'Anomaly').replace(/_/g, ' '), curX + 4, y + 11);
      curX += anomCols[2].width;

      // Col 3: Description / Reason
      doc.setFont('helvetica', 'normal');
      doc.setFontSize(7);
      doc.setTextColor(51, 65, 85);
      descLines.forEach((l, lIdx) => {
        doc.text(l, curX + 4, y + 9 + (lIdx * 9));
      });
      curX += anomCols[3].width;

      // Col 4: Detected At
      doc.setFont('courier', 'normal');
      doc.setFontSize(7);
      doc.setTextColor(100, 116, 139);
      doc.text(cleanTs(a.detected_at).slice(0, 16), curX + anomCols[4].width - 4, y + 11, { align: 'right' });

      y += rowH;
    });
  }

  // Add Footers
  const totalPages = doc.internal.getNumberOfPages();
  for (let i = 1; i <= totalPages; i++) {
    doc.setPage(i);
    doc.setDrawColor(203, 213, 225);
    doc.line(margin, pageHeight - 26, pageWidth - margin, pageHeight - 26);

    doc.setFont('helvetica', 'normal');
    doc.setFontSize(7);
    doc.setTextColor(148, 163, 184);
    doc.text('CONFIDENTIAL // FORTRESS OPERATIONAL AIR DEFENSE SURVEILLANCE', margin, pageHeight - 15);
    doc.text(`PAGE ${i} OF ${totalPages}`, pageWidth - margin, pageHeight - 15, { align: 'right' });
  }

  const safeCallsign = String(callsign || 'FLIGHT').replace(/[/\\?%*:|"<>]/g, '_');
  const safeHex = String(hex || 'UNKNOWN').replace(/[/\\?%*:|"<>]/g, '_');
  doc.save(`Fortress_Report_${safeCallsign}_${safeHex}.pdf`);
}

/**
 * Generate and download a Combined Multi-Aircraft Fleet Report PDF from accumulated table rows.
 * @param {Array} flights Array of flight summary objects
 * @param {String} reportTitle Optional custom report title
 * @param {Array} anomalies Array of detected anomalies across the fleet [{ hex, callsign, anomaly_type, severity_level, description, detected_at }]
 */
export async function downloadCombinedReportPdf(flights = [], reportTitle = 'ACCUMULATED AIRSPACE SURVEILLANCE', anomalies = [], fleetStats = null, onProgress = null) {
  const doc = new jsPDF({ unit: 'pt', format: 'a4', orientation: 'portrait' });
  const pageWidth = doc.internal.pageSize.getWidth();
  const pageHeight = doc.internal.pageSize.getHeight();
  const margin = 36;
  const contentWidth = pageWidth - (margin * 2);

  // Header & Title Bar
  doc.setFillColor(15, 23, 42);
  doc.rect(0, 0, pageWidth, 52, 'F');
  doc.setFillColor(16, 185, 129); // emerald-500
  doc.rect(0, 52, pageWidth, 3.5, 'F');

  doc.setFont('helvetica', 'bold');
  doc.setFontSize(14);
  doc.setTextColor(255, 255, 255);
  doc.text('FORTRESS ADSB FLIGHT TRACKING REPORT', margin, 24);

  doc.setFont('helvetica', 'normal');
  doc.setFontSize(8.5);
  doc.setTextColor(148, 163, 184);
  doc.text(`COMBINED REPORT — ${reportTitle.toUpperCase()}`, margin, 40);

  const genDateStr = new Date().toISOString().replace('T', ' ').slice(0, 19) + ' UTC';
  doc.text(`REPORT ID: COMB-FLEET-${Date.now().toString().slice(-6)}`, pageWidth - margin, 24, { align: 'right' });
  doc.text(`GENERATED: ${genDateStr}`, pageWidth - margin, 40, { align: 'right' });

  let y = 72;

  // Executive KPI Cards
  doc.setFont('helvetica', 'bold');
  doc.setFontSize(10);
  doc.setTextColor(15, 23, 42);
  doc.text('EXECUTIVE OPERATIONAL SURVEILLANCE SUMMARY', margin, y);
  y += 10;

  const countries = new Set(flights.map(f => f.reg_country).filter(Boolean));
  const milCount = flights.filter(f => (f.aircraft_category || '').toLowerCase().includes('mil') || (f.aircraft_type || '').toLowerCase().includes('mil')).length;
  const totalFleetTargetCount = fleetStats?.total_rows ?? fleetStats?.total_count ?? flights.length;
  const totalObsCount = fleetStats?.total_observations ?? 0;

  const kpis = fleetStats && totalFleetTargetCount > flights.length ? [
    { label: 'TOTAL FLEET TARGETS', val: `${totalFleetTargetCount.toLocaleString()} Airframes` },
    { label: 'MONITORED COUNTRIES', val: `${countries.size} States` },
    { label: 'TOTAL OBSERVATIONS', val: `${totalObsCount.toLocaleString()} Fixes` },
    { label: 'ANOMALIES / ALERTS', val: `${anomalies.length.toLocaleString()} Detected` },
  ] : [
    { label: 'ACCUMULATED AIRCRAFT', val: `${flights.length.toLocaleString()} Targets` },
    { label: 'MONITORED COUNTRIES', val: `${countries.size} States` },
    { label: 'MILITARY / SPECIAL OPS', val: `${milCount} Airframes` },
    { label: 'ANOMALIES / ALERTS', val: `${anomalies.length} Detected` },
  ];

  const kpiWidth = contentWidth / kpis.length;
  kpis.forEach((k, idx) => {
    const kX = margin + (idx * kpiWidth);
    doc.setFillColor(idx % 2 === 0 ? 241 : 248, idx % 2 === 0 ? 245 : 250, idx % 2 === 0 ? 249 : 252);
    doc.setDrawColor(226, 232, 240);
    doc.roundedRect(kX, y, kpiWidth - 4, 38, 3, 3, 'FD');

    doc.setFont('helvetica', 'bold');
    doc.setFontSize(6.5);
    doc.setTextColor(100, 116, 139);
    doc.text(k.label, kX + (kpiWidth - 4) / 2, y + 13, { align: 'center' });

    doc.setFont('helvetica', 'bold');
    doc.setFontSize(9);
    doc.setTextColor(30, 41, 59);
    doc.text(k.val, kX + (kpiWidth - 4) / 2, y + 27, { align: 'center' });
  });

  y += 50;

  // Consolidated Fleet Table
  doc.setFont('helvetica', 'bold');
  doc.setFontSize(9.5);
  doc.setTextColor(15, 23, 42);
  const tableTitle = fleetStats && totalFleetTargetCount > flights.length
    ? `TARGET ROSTER (TOP ${flights.length.toLocaleString()} PRIORITY AIRFRAMES OF ${totalFleetTargetCount.toLocaleString()} FLEET RECORDS)`
    : 'ACCUMULATED TARGET ROSTER & OPERATIONAL STATUS';
  doc.text(tableTitle, margin, y);
  y += 10;

  const combCols = [
    { name: '#', width: 20, align: 'center' },
    { name: 'CALLSIGN', width: 60, align: 'left' },
    { name: 'HEX', width: 50, align: 'left' },
    { name: 'REGISTRATION', width: 65, align: 'left' },
    { name: 'TYPE / CATEGORY', width: 95, align: 'left' },
    { name: 'REG STATE', width: 60, align: 'left' },
    { name: 'ALT / SPEED', width: 75, align: 'right' },
    { name: 'FIXES', width: 45, align: 'right' },
    { name: 'ACTION', width: 53, align: 'center' },
  ];

  function drawCombHeader(curY) {
    doc.setFillColor(15, 23, 42);
    doc.rect(margin, curY, contentWidth, 18, 'F');
    doc.setFont('helvetica', 'bold');
    doc.setFontSize(7);
    doc.setTextColor(255, 255, 255);

    let curX = margin;
    combCols.forEach(col => {
      const txtX = col.align === 'right' ? curX + col.width - 4 : col.align === 'center' ? curX + col.width / 2 : curX + 4;
      doc.text(col.name, txtX, curY + 12, { align: col.align });
      curX += col.width;
    });
    return curY + 18;
  }

  y = drawCombHeader(y);

  const totalFlights = flights.length;
  for (let rIdx = 0; rIdx < totalFlights; rIdx++) {
    if (rIdx > 0 && rIdx % 1000 === 0) {
      if (onProgress) {
        onProgress(Math.round((rIdx / totalFlights) * 85));
      }
      await new Promise(r => setTimeout(r, 0));
    }

    const f = flights[rIdx];
    if (y + 19 > pageHeight - 40) {
      doc.addPage();
      y = 36;
      y = drawCombHeader(y);
    }

    const isEven = rIdx % 2 === 0;
    doc.setFillColor(isEven ? 255 : 248, isEven ? 255 : 250, isEven ? 255 : 252);
    doc.rect(margin, y, contentWidth, 19, 'F');

    doc.setDrawColor(241, 245, 249);
    doc.line(margin, y + 19, margin + contentWidth, y + 19);

    doc.setFont('courier', 'normal');
    doc.setFontSize(7.5);
    doc.setTextColor(30, 41, 59);

    const altVal = f.alt_ft || f.last_alt || (parseInt(f.alt_baro, 10) || 0);
    const spdVal = f.ground_speed_kts || f.last_speed || f.speed || 0;
    const altSpd = `${altVal ? altVal.toLocaleString() + 'ft' : '—'} / ${spdVal ? Math.round(spdVal) + 'k' : '—'}`;
    const vals = [
      String(rIdx + 1),
      f.callsign || '—',
      (f.hex || '—').toUpperCase(),
      f.registration || '—',
      `${f.aircraft_type || '—'}`,
      f.reg_country || '—',
      altSpd,
      String(f.obs_count || f.records_count || '—'),
      'DOSSIER >',
    ];

    let curX = margin;
    vals.forEach((v, cIdx) => {
      const col = combCols[cIdx];
      const txtX = col.align === 'right' ? curX + col.width - 4 : col.align === 'center' ? curX + col.width / 2 : curX + 4;
      if (cIdx === 8) {
        doc.setTextColor(37, 99, 235);
        doc.setFont('helvetica', 'bold');
      } else {
        doc.setTextColor(30, 41, 59);
        doc.setFont('courier', 'normal');
      }
      doc.text(v, txtX, y + 12.5, { align: col.align });
      curX += col.width;
    });

    y += 19;
  }

  // ─── 7. Detected Anomalies & Alerts Table (Only if anomalies exist) ───
  if (anomalies && anomalies.length > 0) {
    if (y + 60 > pageHeight - 40) {
      doc.addPage();
      y = 36;
    } else {
      y += 18;
    }

    doc.setFont('helvetica', 'bold');
    doc.setFontSize(9.5);
    doc.setTextColor(220, 38, 38);
    doc.text(`TACTICAL ANOMALY & SECURITY ALERT LOG (${anomalies.length} ALERTS RECORDED)`, margin, y);
    y += 10;

    const anomCols = [
      { name: '#', width: 20, align: 'center' },
      { name: 'CALLSIGN', width: 60, align: 'left' },
      { name: 'HEX', width: 50, align: 'left' },
      { name: 'SEVERITY', width: 55, align: 'center' },
      { name: 'ANOMALY TYPE', width: 95, align: 'left' },
      { name: 'DESCRIPTION / REASON', width: 170, align: 'left' },
      { name: 'DETECTED AT', width: 73, align: 'right' },
    ];

    function drawAnomHeader(curY) {
      doc.setFillColor(30, 41, 59);
      doc.rect(margin, curY, contentWidth, 18, 'F');
      doc.setFont('helvetica', 'bold');
      doc.setFontSize(7);
      doc.setTextColor(255, 255, 255);

      let curX = margin;
      anomCols.forEach(col => {
        const txtX = col.align === 'right' ? curX + col.width - 4 : col.align === 'center' ? curX + col.width / 2 : curX + 4;
        doc.text(col.name, txtX, curY + 12, { align: col.align });
        curX += col.width;
      });
      return curY + 18;
    }

    y = drawAnomHeader(y);

    anomalies.forEach((a, aIdx) => {
      const descLines = doc.splitTextToSize(a.description || a.reason || 'Alert condition met', 162);
      const rowH = Math.max(18, 10 + (descLines.length * 9));

      if (y + rowH > pageHeight - 40) {
        doc.addPage();
        y = 36;
        y = drawAnomHeader(y);
      }

      const isEven = aIdx % 2 === 0;
      doc.setFillColor(isEven ? 255 : 254, isEven ? 245 : 242, isEven ? 245 : 242);
      doc.rect(margin, y, contentWidth, rowH, 'F');

      doc.setDrawColor(241, 245, 249);
      doc.line(margin, y + rowH, margin + contentWidth, y + rowH);

      const sev = (a.severity_level || a.severity || 'medium').toUpperCase();
      const sevColor = sev.includes('CRIT') ? [220, 38, 38] : sev.includes('HIGH') ? [234, 88, 12] : [217, 119, 6];

      let curX = margin;

      // Col 0: #
      doc.setFont('courier', 'normal');
      doc.setFontSize(7.5);
      doc.setTextColor(30, 41, 59);
      doc.text(String(aIdx + 1), curX + anomCols[0].width / 2, y + 12, { align: 'center' });
      curX += anomCols[0].width;

      // Col 1: Callsign
      doc.setFont('helvetica', 'bold');
      doc.setTextColor(15, 23, 42);
      doc.text(a.callsign || '—', curX + 4, y + 12);
      curX += anomCols[1].width;

      // Col 2: Hex
      doc.setFont('courier', 'bold');
      doc.setTextColor(71, 85, 105);
      doc.text((a.hex || '—').toUpperCase(), curX + 4, y + 12);
      curX += anomCols[2].width;

      // Col 3: Severity
      doc.setFont('helvetica', 'bold');
      doc.setTextColor(sevColor[0], sevColor[1], sevColor[2]);
      doc.text(sev, curX + anomCols[3].width / 2, y + 12, { align: 'center' });
      curX += anomCols[3].width;

      // Col 4: Type
      doc.setFont('helvetica', 'normal');
      doc.setTextColor(30, 41, 59);
      doc.text((a.anomaly_type || a.rule_triggered || 'Anomaly').replace(/_/g, ' '), curX + 4, y + 12);
      curX += anomCols[4].width;

      // Col 5: Reason
      doc.setFont('helvetica', 'normal');
      doc.setFontSize(7);
      doc.setTextColor(51, 65, 85);
      descLines.forEach((l, lIdx) => {
        doc.text(l, curX + 4, y + 10 + (lIdx * 9));
      });
      curX += anomCols[5].width;

      // Col 6: Detected At
      doc.setFont('courier', 'normal');
      doc.setFontSize(7);
      doc.setTextColor(100, 116, 139);
      doc.text(cleanTs(a.detected_at).slice(0, 16), curX + anomCols[6].width - 4, y + 12, { align: 'right' });

      y += rowH;
    });
  }

  // Add Footers
  const totalPages = doc.internal.getNumberOfPages();
  for (let i = 1; i <= totalPages; i++) {
    doc.setPage(i);
    doc.setDrawColor(203, 213, 225);
    doc.line(margin, pageHeight - 26, pageWidth - margin, pageHeight - 26);

    doc.setFont('helvetica', 'normal');
    doc.setFontSize(7);
    doc.setTextColor(148, 163, 184);
    doc.text('CONFIDENTIAL // FORTRESS OPERATIONAL AIR DEFENSE SURVEILLANCE', margin, pageHeight - 15);
    doc.text(`PAGE ${i} OF ${totalPages}`, pageWidth - margin, pageHeight - 15, { align: 'right' });
  }

  const dateTag = new Date().toISOString().slice(0, 10);
  doc.save(`Fortress_Combined_Surveillance_Report_${dateTag}.pdf`);
}

/**
 * Generate and download an Observations Log Report PDF from telemetry observation fixes.
 * @param {Array} observations Array of observation objects [{ timestamp, hex, callsign, lat, lon, alt_baro, ground_speed, heading, squawk, reg_country }]
 * @param {String} reportTitle Optional custom report title
 * @param {Array} anomalies Array of detected anomalies
 */
export async function downloadObservationsReportPdf(observations = [], reportTitle = 'OBSERVATIONS & TELEMETRY LOG', anomalies = [], onProgress = null, fleetStats = null) {
  const doc = new jsPDF({ unit: 'pt', format: 'a4', orientation: 'portrait' });
  const pageWidth = doc.internal.pageSize.getWidth();
  const pageHeight = doc.internal.pageSize.getHeight();
  const margin = 36;
  const contentWidth = pageWidth - (margin * 2);

  // Header & Title Bar
  doc.setFillColor(15, 23, 42);
  doc.rect(0, 0, pageWidth, 52, 'F');
  doc.setFillColor(59, 130, 246); // blue-500
  doc.rect(0, 52, pageWidth, 3.5, 'F');

  doc.setFont('helvetica', 'bold');
  doc.setFontSize(14);
  doc.setTextColor(255, 255, 255);
  doc.text('FORTRESS ADSB FLIGHT TRACKING REPORT', margin, 24);

  doc.setFont('helvetica', 'normal');
  doc.setFontSize(8.5);
  doc.setTextColor(148, 163, 184);
  doc.text(`COMBINED OBSERVATIONS LOG — ${reportTitle.toUpperCase()}`, margin, 40);

  const genDateStr = new Date().toISOString().replace('T', ' ').slice(0, 19) + ' UTC';
  doc.text(`REPORT ID: OBS-FLEET-${Date.now().toString().slice(-6)}`, pageWidth - margin, 24, { align: 'right' });
  doc.text(`GENERATED: ${genDateStr}`, pageWidth - margin, 40, { align: 'right' });

  let y = 72;

  // KPI Summary
  doc.setFont('helvetica', 'bold');
  doc.setFontSize(10);
  doc.setTextColor(15, 23, 42);
  doc.text('OBSERVATIONS INTELLIGENCE SUMMARY', margin, y);
  y += 10;

  const hexes = new Set(observations.map(o => o.hex).filter(Boolean));
  let maxAlt = 0;
  observations.forEach(o => {
    const a = parseInt(o.alt_baro || o.alt_geom || 0, 10);
    if (a > maxAlt) maxAlt = a;
  });

  const totalObsCount = fleetStats?.total_observations ?? observations.length;
  const totalHexes = fleetStats?.total_count ?? fleetStats?.total_rows ?? hexes.size;

  const kpis = fleetStats && totalObsCount > observations.length ? [
    { label: 'ACCUMULATED FIXES', val: `${totalObsCount.toLocaleString()} Observations` },
    { label: 'TRACKED AIRFRAMES', val: `${totalHexes.toLocaleString()} Targets` },
    { label: 'TELEMETRY SAMPLE', val: `${observations.length.toLocaleString()} Priority Fixes` },
    { label: 'ANOMALIES / ALERTS', val: `${anomalies.length.toLocaleString()} Detected` },
  ] : [
    { label: 'ACCUMULATED FIXES', val: `${observations.length.toLocaleString()} Observations` },
    { label: 'TRACKED AIRFRAMES', val: `${hexes.size.toLocaleString()} Unique Hexes` },
    { label: 'PEAK ALTITUDE', val: `${maxAlt ? maxAlt.toLocaleString() + ' ft' : '—'}` },
    { label: 'ANOMALIES / ALERTS', val: `${anomalies.length} Detected` },
  ];

  const kpiWidth = contentWidth / kpis.length;
  kpis.forEach((k, idx) => {
    const kX = margin + (idx * kpiWidth);
    doc.setFillColor(idx % 2 === 0 ? 241 : 248, idx % 2 === 0 ? 245 : 250, idx % 2 === 0 ? 249 : 252);
    doc.setDrawColor(226, 232, 240);
    doc.roundedRect(kX, y, kpiWidth - 4, 38, 3, 3, 'FD');

    doc.setFont('helvetica', 'bold');
    doc.setFontSize(6.5);
    doc.setTextColor(100, 116, 139);
    doc.text(k.label, kX + (kpiWidth - 4) / 2, y + 13, { align: 'center' });

    doc.setFont('helvetica', 'bold');
    doc.setFontSize(9);
    doc.setTextColor(30, 41, 59);
    doc.text(k.val, kX + (kpiWidth - 4) / 2, y + 27, { align: 'center' });
  });

  y += 50;

  // Observations Table
  doc.setFont('helvetica', 'bold');
  doc.setFontSize(9.5);
  doc.setTextColor(15, 23, 42);
  const obsTableTitle = fleetStats && totalObsCount > observations.length
    ? `TELEMETRY FIXES & SENSOR OBSERVATION LOG (TOP ${observations.length.toLocaleString()} SAMPLE OF ${totalObsCount.toLocaleString()} FIXES)`
    : 'TELEMETRY FIXES & SENSOR OBSERVATION LOG';
  doc.text(obsTableTitle, margin, y);
  y += 10;

  const obsCols = [
    { name: '#', width: 20, align: 'center' },
    { name: 'UTC TIMESTAMP', width: 90, align: 'left' },
    { name: 'CALLSIGN', width: 55, align: 'left' },
    { name: 'HEX', width: 45, align: 'left' },
    { name: 'COORDINATES (LAT, LON)', width: 95, align: 'left' },
    { name: 'ALT (FT)', width: 55, align: 'right' },
    { name: 'SPD (KTS)', width: 48, align: 'right' },
    { name: 'HDG', width: 35, align: 'right' },
    { name: 'SQUAWK', width: 40, align: 'center' },
    { name: 'REG STATE', width: 40, align: 'left' },
  ];

  function drawObsHeader(curY) {
    doc.setFillColor(15, 23, 42);
    doc.rect(margin, curY, contentWidth, 16, 'F');
    doc.setFont('helvetica', 'bold');
    doc.setFontSize(7);
    doc.setTextColor(255, 255, 255);

    let curX = margin;
    obsCols.forEach(col => {
      const txtX = col.align === 'right' ? curX + col.width - 4 : col.align === 'center' ? curX + col.width / 2 : curX + 4;
      doc.text(col.name, txtX, curY + 11, { align: col.align });
      curX += col.width;
    });
    return curY + 16;
  }

  y = drawObsHeader(y);

  // Render all observation rows
  const totalObs = observations.length;
  for (let rIdx = 0; rIdx < totalObs; rIdx++) {
    if (rIdx > 0 && rIdx % 1000 === 0) {
      if (onProgress) {
        onProgress(Math.round((rIdx / totalObs) * 85));
      }
      await new Promise(r => setTimeout(r, 0));
    }

    if (y + 14 > pageHeight - 40) {
      doc.addPage();
      y = 36;
      y = drawObsHeader(y);
    }

    const o = observations[rIdx];
    const isEven = rIdx % 2 === 0;
    doc.setFillColor(isEven ? 255 : 248, isEven ? 255 : 250, isEven ? 255 : 252);
    doc.rect(margin, y, contentWidth, 14, 'F');

    doc.setDrawColor(241, 245, 249);
    doc.line(margin, y + 14, margin + contentWidth, y + 14);

    doc.setFont('courier', 'normal');
    doc.setFontSize(7);
    doc.setTextColor(30, 41, 59);

    const latStr = o.lat != null && !isNaN(o.lat) ? Number(o.lat).toFixed(3) : '—';
    const lonStr = o.lon != null && !isNaN(o.lon) ? Number(o.lon).toFixed(3) : '—';
    const coords = `${latStr}, ${lonStr}`;
    const alt = parseInt(o.alt_baro || o.alt_geom || 0, 10);
    const spd = o.ground_speed != null ? Math.round(o.ground_speed) : '—';

    const vals = [
      String(rIdx + 1),
      cleanTs(o.timestamp).slice(0, 19),
      o.callsign || '—',
      (o.hex || '—').toUpperCase(),
      coords,
      alt > 0 ? alt.toLocaleString() : 'GND',
      String(spd),
      o.heading != null ? `${o.heading}°` : '—',
      o.squawk || '—',
      o.reg_country || '—',
    ];

    let curX = margin;
    vals.forEach((v, cIdx) => {
      const col = obsCols[cIdx];
      const txtX = col.align === 'right' ? curX + col.width - 4 : col.align === 'center' ? curX + col.width / 2 : curX + 4;
      if (cIdx === 8 && v === '—') {
        doc.setTextColor(239, 68, 68);
      } else {
        doc.setTextColor(30, 41, 59);
      }
      doc.text(v, txtX, y + 10, { align: col.align });
      curX += col.width;
    });

    y += 14;
  }

  // Anomaly section in observations report (if anomalies exist)
  if (anomalies && anomalies.length > 0) {
    if (y + 60 > pageHeight - 40) {
      doc.addPage();
      y = 36;
    } else {
      y += 18;
    }

    doc.setFont('helvetica', 'bold');
    doc.setFontSize(9.5);
    doc.setTextColor(220, 38, 38);
    doc.text(`TACTICAL ANOMALY & SECURITY ALERT LOG (${anomalies.length} ALERTS RECORDED)`, margin, y);
    y += 10;

    const anomCols = [
      { name: '#', width: 20, align: 'center' },
      { name: 'CALLSIGN', width: 60, align: 'left' },
      { name: 'HEX', width: 50, align: 'left' },
      { name: 'SEVERITY', width: 55, align: 'center' },
      { name: 'ANOMALY TYPE', width: 95, align: 'left' },
      { name: 'DESCRIPTION / REASON', width: 170, align: 'left' },
      { name: 'DETECTED AT', width: 73, align: 'right' },
    ];

    function drawObsAnomHeader(curY) {
      doc.setFillColor(30, 41, 59);
      doc.rect(margin, curY, contentWidth, 18, 'F');
      doc.setFont('helvetica', 'bold');
      doc.setFontSize(7);
      doc.setTextColor(255, 255, 255);

      let curX = margin;
      anomCols.forEach(col => {
        const txtX = col.align === 'right' ? curX + col.width - 4 : col.align === 'center' ? curX + col.width / 2 : curX + 4;
        doc.text(col.name, txtX, curY + 12, { align: col.align });
        curX += col.width;
      });
      return curY + 18;
    }

    y = drawObsAnomHeader(y);

    anomalies.forEach((a, aIdx) => {
      const descLines = doc.splitTextToSize(a.description || a.reason || 'Alert condition met', 162);
      const rowH = Math.max(18, 10 + (descLines.length * 9));

      if (y + rowH > pageHeight - 40) {
        doc.addPage();
        y = 36;
        y = drawObsAnomHeader(y);
      }

      const isEven = aIdx % 2 === 0;
      doc.setFillColor(isEven ? 255 : 254, isEven ? 245 : 242, isEven ? 245 : 242);
      doc.rect(margin, y, contentWidth, rowH, 'F');

      doc.setDrawColor(241, 245, 249);
      doc.line(margin, y + rowH, margin + contentWidth, y + rowH);

      const sev = (a.severity_level || a.severity || 'medium').toUpperCase();
      const sevColor = sev.includes('CRIT') ? [220, 38, 38] : sev.includes('HIGH') ? [234, 88, 12] : [217, 119, 6];

      let curX = margin;

      doc.setFont('courier', 'normal');
      doc.setFontSize(7.5);
      doc.setTextColor(30, 41, 59);
      doc.text(String(aIdx + 1), curX + anomCols[0].width / 2, y + 12, { align: 'center' });
      curX += anomCols[0].width;

      doc.setFont('helvetica', 'bold');
      doc.setTextColor(15, 23, 42);
      doc.text(a.callsign || '—', curX + 4, y + 12);
      curX += anomCols[1].width;

      doc.setFont('courier', 'bold');
      doc.setTextColor(71, 85, 105);
      doc.text((a.hex || '—').toUpperCase(), curX + 4, y + 12);
      curX += anomCols[2].width;

      doc.setFont('helvetica', 'bold');
      doc.setTextColor(sevColor[0], sevColor[1], sevColor[2]);
      doc.text(sev, curX + anomCols[3].width / 2, y + 12, { align: 'center' });
      curX += anomCols[3].width;

      doc.setFont('helvetica', 'normal');
      doc.setTextColor(30, 41, 59);
      doc.text((a.anomaly_type || a.rule_triggered || 'Anomaly').replace(/_/g, ' '), curX + 4, y + 12);
      curX += anomCols[4].width;

      doc.setFont('helvetica', 'normal');
      doc.setFontSize(7);
      doc.setTextColor(51, 65, 85);
      descLines.forEach((l, lIdx) => {
        doc.text(l, curX + 4, y + 10 + (lIdx * 9));
      });
      curX += anomCols[5].width;

      doc.setFont('courier', 'normal');
      doc.setFontSize(7);
      doc.setTextColor(100, 116, 139);
      doc.text(cleanTs(a.detected_at).slice(0, 16), curX + anomCols[6].width - 4, y + 12, { align: 'right' });

      y += rowH;
    });
  }

  // Add Footers
  const totalPages = doc.internal.getNumberOfPages();
  for (let i = 1; i <= totalPages; i++) {
    if (i % 250 === 0) {
      if (onProgress) {
        onProgress(85 + Math.round((i / totalPages) * 15));
      }
      await new Promise(r => setTimeout(r, 0));
    }
    doc.setPage(i);
    doc.setDrawColor(203, 213, 225);
    doc.line(margin, pageHeight - 26, pageWidth - margin, pageHeight - 26);

    doc.setFont('helvetica', 'normal');
    doc.setFontSize(7);
    doc.setTextColor(148, 163, 184);
    doc.text('CONFIDENTIAL // FORTRESS OPERATIONAL AIR DEFENSE SURVEILLANCE', margin, pageHeight - 15);
    doc.text(`PAGE ${i} OF ${totalPages}`, pageWidth - margin, pageHeight - 15, { align: 'right' });
  }

  const dateTag = new Date().toISOString().slice(0, 10);
  doc.save(`Fortress_Observations_Report_${dateTag}.pdf`);
}
