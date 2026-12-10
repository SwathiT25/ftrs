import { ADSB_API_BASE, adsbAuthHeaders } from '../apiBase'
/**
 * api.js — Frontend API client
 *
 * Fixed endpoint paths to match backend route ordering:
 *   /api/flights/history/range  (must exist before /{hex_code})
 *   /api/flights/history        (query-param based for time-travel)
 *   /api/flights/path           (query-param based, returns full history rows)
 *   /api/flights                (live fleet)
 *   /api/predictions            (trajectory predictions)
 *   /api/chats                  (chat session persistence)
 */

export const API_BASE = ADSB_API_BASE;

// `credentials: 'same-origin'` stays alongside the bearer header: identity
// normally comes from the platform session (adsbAuthHeaders), but the backend
// still accepts its own session_token cookie as a fallback, so a direct login
// through /api/adsb/api/auth/login keeps working.
async function fetchJSON(url, options = {}) {
  const res = await fetch(url, {
    credentials: 'same-origin',
    ...options,
    headers: {
      ...adsbAuthHeaders(),
      ...options.headers,
    }
  });
  if (!res.ok) {
    let errDetail = res.statusText;
    try {
      const errJSON = await res.json();
      if (errJSON && errJSON.detail) {
        errDetail = errJSON.detail;
      }
    } catch (e) {
      // not JSON or no detail
    }
    throw new Error(errDetail);
  }
  return res.json();
}

export const api = {
  auth: {
    register(email, password, fullName, phoneNumber) {
      return fetchJSON(`${API_BASE}/auth/register`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email, password, full_name: fullName, phone_number: phoneNumber }),
      });
    },
    login(email, password) {
      return fetchJSON(`${API_BASE}/auth/login`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email, password }),
      });
    },
    logout() {
      return fetchJSON(`${API_BASE}/auth/logout`, {
        method: 'POST',
      });
    },
    me() {
      return fetchJSON(`${API_BASE}/auth/me`);
    },
    changePassword(oldPassword, newPassword) {
      return fetchJSON(`${API_BASE}/auth/change-password`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ old_password: oldPassword, new_password: newPassword }),
      });
    },
    forgotPassword(email, newPassword) {
      return fetchJSON(`${API_BASE}/auth/forgot-password`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email, new_password: newPassword }),
      });
    },
  },

  admin: {
    getUsers() {
      return fetchJSON(`${API_BASE}/admin/users`);
    },
    approveUser(userId) {
      return fetchJSON(`${API_BASE}/admin/users/approve`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ user_id: userId }),
      });
    },
    addUser(email, password, fullName, phoneNumber, role = 'user', isApproved = false) {
      return fetchJSON(`${API_BASE}/admin/users/add`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          email,
          password,
          full_name: fullName,
          phone_number: phoneNumber,
          role,
          is_approved: isApproved,
        }),
      });
    },
    deleteUser(userId) {
      return fetchJSON(`${API_BASE}/admin/users/${userId}`, {
        method: 'DELETE',
      });
    },
    updateUser(userId, data) {
      return fetchJSON(`${API_BASE}/admin/users/${userId}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(data),
      });
    },
    changeRole(userId, role) {
      return fetchJSON(`${API_BASE}/admin/users/change-role`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ user_id: userId, role }),
      });
    },
    deactivateUser(userId, reason = null) {
      return fetchJSON(`${API_BASE}/admin/users/deactivate`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ user_id: userId, reason }),
      });
    },
    reactivateUser(userId) {
      return fetchJSON(`${API_BASE}/admin/users/reactivate`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ user_id: userId }),
      });
    },
    getRolePermissions() {
      return fetchJSON(`${API_BASE}/admin/roles/permissions`);
    },
    saveRolePermissions(role, allowedMenus) {
      return fetchJSON(`${API_BASE}/admin/roles/permissions`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ role, allowed_menus: allowedMenus }),
      });
    },
    getChangeRequests() {
      return fetchJSON(`${API_BASE}/admin/requests`);
    },
    approveChangeRequest(requestId) {
      return fetchJSON(`${API_BASE}/admin/requests/approve`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ request_id: requestId }),
      });
    },
    rejectChangeRequest(requestId) {
      return fetchJSON(`${API_BASE}/admin/requests/reject`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ request_id: requestId }),
      });
    },
    getResetRequests() {
      return fetchJSON(`${API_BASE}/admin/reset-requests`);
    },
    approveResetRequest(requestId) {
      return fetchJSON(`${API_BASE}/admin/reset-requests/approve`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ request_id: requestId }),
      });
    },
    rejectResetRequest(requestId) {
      return fetchJSON(`${API_BASE}/admin/reset-requests/reject`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ request_id: requestId }),
      });
    },
    getAlertUsers() {
      return fetchJSON(`${API_BASE}/admin/alert-users`);
    },
    approveUserPreferences(userId) {
      return fetchJSON(`${API_BASE}/admin/alert-users/approve-preferences`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ user_id: userId }),
      });
    },
    approveUserChannel(userId, channel, action = null) {
      return fetchJSON(`${API_BASE}/admin/alert-users/approve-channel`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ user_id: userId, channel, action }),
      });
    },
    getAllAlertHistory(filters = {}) {
      const params = new URLSearchParams();
      if (filters.status) params.append('status', filters.status);
      if (filters.startDate) params.append('start_date', filters.startDate);
      if (filters.endDate) params.append('end_date', filters.endDate);
      const query = params.toString() ? `?${params.toString()}` : '';
      return fetchJSON(`${API_BASE}/admin/alert-history${query}`);
    },
  },

  user: {
    updateProfile(data) {
      return fetchJSON(`${API_BASE}/user/profile`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(data),
      });
    },
    submitChangeRequest(requestType, requestedData) {
      return fetchJSON(`${API_BASE}/user/requests`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ request_type: requestType, requested_data: requestedData }),
      });
    },
    getChangeRequests() {
      return fetchJSON(`${API_BASE}/user/requests`);
    },
    getAlertPreferences() {
      return fetchJSON(`${API_BASE}/user/alert-preferences`);
    },
    updateAlertPreferences(selectedAlerts) {
      return fetchJSON(`${API_BASE}/user/alert-preferences`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ selected_alerts: selectedAlerts }),
      });
    },
    requestChannelChange(channel, action) {
      return fetchJSON(`${API_BASE}/user/request-channel-change`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ channel, action }),
      });
    },
    getAlertHistory(filters = {}) {
      const params = new URLSearchParams();
      if (filters.status) params.append('status', filters.status);
      if (filters.startDate) params.append('start_date', filters.startDate);
      if (filters.endDate) params.append('end_date', filters.endDate);
      const query = params.toString() ? `?${params.toString()}` : '';
      return fetchJSON(`${API_BASE}/user/alert-history${query}`);
    },
  },
  notifications: {
    getHistory(filters = {}) {
      const params = new URLSearchParams();
      if (filters.severity) params.append('severity', filters.severity);
      if (filters.startDate) params.append('start_date', filters.startDate);
      if (filters.endDate) params.append('end_date', filters.endDate);
      if (filters.limit) params.append('limit', filters.limit);
      const query = params.toString() ? `?${params.toString()}` : '';
      return fetchJSON(`${API_BASE}/notifications/history${query}`);
    },
  },

  flights: {
    /** All live aircraft (updated in last 10 min). Returns full column set. */
    getLive() {
      return fetchJSON(`${API_BASE}/flights`);
    },

    /**
     * Historical snapshot within a time window (for time-travel mode).
     * @param {string} windowStart - ISO timestamp
     * @param {string} windowEnd   - ISO timestamp
     */
    getHistorical(windowStart, windowEnd) {
      const p = new URLSearchParams({
        window_start: windowStart,
        window_end:   windowEnd,
      });
      return fetchJSON(`${API_BASE}/flights/history?${p}`);
    },

    /**
     * Min/max timestamp of stored history (for TimeBar amber highlight).
     * Returns { min: ISOString|null, max: ISOString|null }
     */
    getHistoryRange() {
      return fetchJSON(`${API_BASE}/flights/history/range`);
    },

    /**
     * Last 120 history rows for a specific hex (newest-first).
     * Used by: polyline path, AnomaliesTab, HistoryTab.
     * @param {string} hex - ICAO hex code
     */
    getPath(hex, date = null) {
      const url = date 
        ? `${API_BASE}/flights/path?hex=${encodeURIComponent(hex)}&date=${encodeURIComponent(date)}`
        : `${API_BASE}/flights/path?hex=${encodeURIComponent(hex)}`;
      return fetchJSON(url);
    },
    getEvents(hex, date = null, startDate = null, endDate = null) {
      const url = `${API_BASE}/flights/${encodeURIComponent(hex)}/events`;
      const p = new URLSearchParams();
      if (startDate && endDate) {
        p.set('start_date', startDate);
        p.set('end_date', endDate);
        return fetchJSON(`${url}?${p}`);
      }
      if (date) p.set('date', date);
      return fetchJSON(p.toString() ? `${url}?${p}` : url);
    },
    searchHistory(q = '', startDate = null, endDate = null, limit = 500) {
      const p = new URLSearchParams();
      if (q) p.set('q', q);
      if (startDate) p.set('start_date', startDate);
      if (endDate) p.set('end_date', endDate);
      if (limit) p.set('limit', String(limit));
      return fetchJSON(`${API_BASE}/flights/history/search?${p.toString()}`);
    },
    /** Dates (YYYY-MM-DD) on which this aircraft has recorded history. */
    getActiveDates(hex) {
      return fetchJSON(`${API_BASE}/flights/${encodeURIComponent(hex)}/active-dates`);
    },
    getTelemetry(hex, date = null, limit = 120, startDate = null, endDate = null) {
      const p = new URLSearchParams({ limit: String(limit) });
      if (startDate && endDate) {
        p.set('start_date', startDate);
        p.set('end_date', endDate);
      } else if (date) {
        p.set('date', date);
      }
      return fetchJSON(`${API_BASE}/flights/${encodeURIComponent(hex)}/telemetry?${p}`);
    },
    /** High-frequency position update for selected flight. */
    getPosition(hex) {
      return fetchJSON(`${API_BASE}/flights/${encodeURIComponent(hex)}/position`);
    },
  },

  predictions: {
    /** Trajectory predictions for a specific hex. */
    getForHex(hex) {
      return fetchJSON(`${API_BASE}/predictions?hex=${encodeURIComponent(hex)}`);
    },
  },

  anomalies: {
    /** Alerts the caller can see in [since, until] (dates, yyyy-mm-dd; empty = no limit), one per aircraft + type, no 100-row cap. */
    async count(since = '', until = '') {
      const p = new URLSearchParams();
      if (since) p.set('since', since);
      if (until) p.set('until', until);
      const r = await fetchJSON(`${API_BASE}/anomalies/count?${p}`);
      return r?.count ?? 0;
    },
    /** Global anomaly list with optional severity filter, hours lookback, and limit. */
    getAll(severity = null, hours = 24, limit = 500) {
      const p = new URLSearchParams({ hours: String(hours), limit: String(limit) });
      if (severity) p.set('severity', severity);
      return fetchJSON(`${API_BASE}/anomalies?${p}`);
    },
    /** All anomalies for a specific aircraft, optionally filtered to a UTC date or date range. */
    getForHex(hex, date = null, startDate = null, endDate = null) {
      const url = `${API_BASE}/anomalies/${encodeURIComponent(hex)}`;
      const p = new URLSearchParams();
      if (startDate && endDate) {
        p.set('start_date', startDate);
        p.set('end_date', endDate);
        return fetchJSON(`${url}?${p}`);
      }
      if (date) p.set('date', date);
      return fetchJSON(p.toString() ? `${url}?${p}` : url);
    },
  },

  airports: {
    // The server takes at most 500 points per request (MAX_BATCH_AIRPORT_POINTS); larger sets go in chunks, in order.
    async batchNearest(points) {
      const CHUNK = 500;
      const results = [];
      for (let i = 0; i < points.length; i += CHUNK) {
        const part = await fetchJSON(`${API_BASE}/airports/batch-nearest`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ points: points.slice(i, i + CHUNK) }),
        });
        results.push(...(Array.isArray(part) ? part : []));
      }
      return results;
    },
  },

  chats: {
    list(userId = null) {
      const q = userId ? `?user_id=${encodeURIComponent(userId)}` : '';
      return fetchJSON(`${API_BASE}/chats${q}`);
    },
    getAll(userId = null) {
      return this.list(userId);
    },
    get(id) {
      return fetchJSON(`${API_BASE}/chats/${id}`);
    },
    getById(id) {
      return this.get(id);
    },
    save({ title, messages, session_id, user_id }) {
      return fetchJSON(`${API_BASE}/chats`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title, messages, session_id, user_id }),
      });
    },
    saveSession(data) {
      return this.save(data);
    },
    delete(id) {
      return fetchJSON(`${API_BASE}/chats/${id}`, { method: 'DELETE' });
    },
  },


  // AREA tool: ZIP of the polygon (GeoJSON) and every listed aircraft with all its metadata (CSV, Excel, GeoJSON)
  areaExport: {
    async zip(body) {
      const res = await fetch(`${API_BASE}/area-export`, {
        method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', ...adsbAuthHeaders() }, body: JSON.stringify(body),
      });
      if (!res.ok) {
        let detail = res.statusText;
        try { const j = await res.json(); if (j?.detail) detail = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail); } catch { /* not JSON */ }
        throw new Error(detail);
      }
      const name = /filename="([^"]+)"/.exec(res.headers.get('Content-Disposition') || '')?.[1] || 'area_export.zip';
      return { blob: await res.blob(), name };
    },
  },
  // User areas (circles / polygons drawn or imported, with their own alert settings) and per-user AIR-001 airports
  userAreas: {
    list(all = false) {
      return fetchJSON(`${API_BASE}/user-areas${all ? '?all=true' : ''}`);
    },
    create(body) {
      return fetchJSON(`${API_BASE}/user-areas`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    },
    update(id, body) {
      return fetchJSON(`${API_BASE}/user-areas/${id}`, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    },
    remove(id) {
      return fetchJSON(`${API_BASE}/user-areas/${id}`, { method: 'DELETE' });
    },
    previewImport(filename, contentB64, tz) {
      return fetchJSON(`${API_BASE}/user-areas/import/preview`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ filename, content_b64: contentB64, tz: tz || 'IST' }),
      });
    },
    importFile(filename, contentB64, settings, only, schedule, tz) {
      return fetchJSON(`${API_BASE}/user-areas/import`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ filename, content_b64: contentB64, settings, only, schedule: schedule || null, tz: tz || 'IST' }),
      });
    },
    // Excel report of one geofence: every observation inside it while it was effective, a summary per aircraft, and their anomalies
    async report(id) {
      const res = await fetch(`${API_BASE}/user-areas/${id}/report`, { credentials: 'same-origin', headers: { ...adsbAuthHeaders() } });
      if (!res.ok) {
        let detail = res.statusText;
        try { const j = await res.json(); if (j?.detail) detail = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail); } catch { /* not JSON */ }
        throw new Error(detail);
      }
      const name = /filename="([^"]+)"/.exec(res.headers.get('Content-Disposition') || '')?.[1] || 'geofence_report.xlsx';
      return { blob: await res.blob(), name };
    },
    async downloadTemplate(format) {
      const res = await fetch(`${API_BASE}/user-areas/template?format=${encodeURIComponent(format)}`, { credentials: 'same-origin', headers: { ...adsbAuthHeaders() } });
      if (!res.ok) throw new Error('Could not download the template');
      const url = URL.createObjectURL(await res.blob());
      const a = document.createElement('a');
      a.href = url; a.download = `areas_template.${format}`;
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    },
  },
  // A user's own version of each core rule (the admin's rule is never touched)
  ruleOverrides: {
    list() {
      return fetchJSON(`${API_BASE}/rule-overrides`);
    },
    set(code, body) {
      return fetchJSON(`${API_BASE}/rule-overrides/${encodeURIComponent(code)}`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    },
    reset(code, field) {
      return fetchJSON(`${API_BASE}/rule-overrides/${encodeURIComponent(code)}${field ? `?field=${encodeURIComponent(field)}` : ''}`, { method: 'DELETE' });
    },
    countries() {
      return fetchJSON(`${API_BASE}/rule-overrides-countries`);
    },
    admin() {
      return fetchJSON(`${API_BASE}/rule-overrides-admin`);
    },
    adminClear(userId, code) {
      return fetchJSON(`${API_BASE}/rule-overrides-admin/${userId}/${encodeURIComponent(code)}`, { method: 'DELETE' });
    },
  },
  air001: {
    mine() {
      return fetchJSON(`${API_BASE}/air001/my-airports`);
    },
    update(body) {
      return fetchJSON(`${API_BASE}/air001/my-airports`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    },
    importCodes(body) {
      return fetchJSON(`${API_BASE}/air001/my-airports/import`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    },
    searchAirports(q) {
      return fetchJSON(`${API_BASE}/airports/search?q=${encodeURIComponent(q)}`);
    },
  },

  rules: {
    getAll() {
      return fetchJSON(`${API_BASE}/rules`);
    },
    update(ruleCode, ruleData) {
      return fetchJSON(`${API_BASE}/rules/${encodeURIComponent(ruleCode)}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(ruleData),
      });
    },
    addGeofence(geofence) {
      return fetchJSON(`${API_BASE}/geofences`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(geofence),
      });
    },
    deleteGeofence(geofenceId) {
      return fetchJSON(`${API_BASE}/geofences/${encodeURIComponent(geofenceId)}`, { method: 'DELETE' });
    },
    getCustom() {
      return fetchJSON(`${API_BASE}/rules/custom`);
    },
    createCustom(ruleData) {
      return fetchJSON(`${API_BASE}/rules/custom`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(ruleData),
      });
    },
    updateCustom(id, ruleData) {
      return fetchJSON(`${API_BASE}/rules/custom/${id}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(ruleData),
      });
    },
    deleteCustom(id) {
      return fetchJSON(`${API_BASE}/rules/custom/${id}`, { method: 'DELETE' });
    },
    updateThreshold(ruleCode, params) {
      return fetchJSON(`${API_BASE}/rules/${ruleCode}/thresholds`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ parameters: params }),
      });
    },
    resetSingle(ruleCode) {
      return fetchJSON(`${API_BASE}/rules/reset/${encodeURIComponent(ruleCode)}`, { method: 'POST' });
    },
    resetAll() {
      return fetchJSON(`${API_BASE}/rules/reset`, { method: 'POST' });
    },
    reset(ruleCode = null) {
      return ruleCode ? this.resetSingle(ruleCode) : this.resetAll();
    }
  },

  stats: {
    get() {
      return fetchJSON(`${API_BASE}/stats`);
    },
  },

  statistics: {
    /** Comprehensive statistics for the Statistics Dashboard.
     *  @param {number} hours - history window in hours (default 24)
     */
    get(hours = 24) {
      return fetchJSON(`${API_BASE}/statistics?hours=${hours}`);
    },
    getCountries() {
      return fetchJSON(`${API_BASE}/statistics/countries`);
    },
    getFilteredFlights(params = {}) {
      const q = new URLSearchParams();
      Object.entries(params).forEach(([k, v]) => {
        if (v !== undefined && v !== null && v !== '') {
          q.set(k, v);
        }
      });
      return fetchJSON(`${API_BASE}/statistics/filtered-flights?${q.toString()}`);
    },
    /** Every matching record as a CSV or multi-part ZIP: scope = 'flights' | 'observations'. Returns {blob, filename}. */
    async exportFilteredFlights(params = {}, scope = 'flights') {
      const q = new URLSearchParams({ scope });
      Object.entries(params).forEach(([k, v]) => {
        if (v !== undefined && v !== null && v !== '' && k !== 'offset') q.set(k, v);
      });
      const res = await fetch(`${API_BASE}/statistics/filtered-flights/export?${q.toString()}`, { credentials: 'same-origin', headers: { ...adsbAuthHeaders() } });
      if (!res.ok) throw new Error(`Export failed (${res.status})`);
      const m = /filename="([^"]+)"/.exec(res.headers.get('Content-Disposition') || '');
      const ct = res.headers.get('Content-Type') || '';
      const fallbackExt = ct.includes('zip') ? 'zip' : 'csv';
      return { blob: await res.blob(), filename: m ? m[1] : `flights_${scope}.${fallbackExt}` };
    },
    getIngestionDay(date) {
      return fetchJSON(`${API_BASE}/statistics/ingestion-day?date=${encodeURIComponent(date)}`);
    },
    getIngestionHealth() {
      return fetchJSON(`${API_BASE}/statistics/ingestion-health`);
    },
  },

  health: {
    get() {
      return fetchJSON(`${API_BASE}/health`);
    },
  },

  alerts: {
    getRecipients() {
      return fetchJSON(`${API_BASE}/alert-recipients`);
    },
    addRecipient(name, email, phone) {
      return fetchJSON(`${API_BASE}/alert-recipients`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name, email, phone })
      });
    },
    deleteRecipient(id) {
      return fetchJSON(`${API_BASE}/alert-recipients/${id}`, { method: 'DELETE' });
    },
    getHistory() {
      return fetchJSON(`${API_BASE}/alert-history`);
    },
    getSettings() {
      return fetchJSON(`${API_BASE}/alert-settings`);
    },
    saveSettings(settings) {
      return fetchJSON(`${API_BASE}/alert-settings`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(settings)
      });
    }
  },
  pol: {
    getProfile(hex) {
      return fetchJSON(`${API_BASE}/pol/profile?hex=${encodeURIComponent(hex)}`);
    }
  },
  borderZones: {
    getFlights(zone = null) {
      const p = new URLSearchParams();
      if (zone) p.set('zone', zone);
      return fetchJSON(`${API_BASE}/flights/border-zones?${p}`);
    },
    getEvents(status = null, hex = null) {
      const p = new URLSearchParams();
      if (status) p.set('status', status);
      if (hex) p.set('hex', hex);
      return fetchJSON(`${API_BASE}/border-events?${p}`);
    },
    getEventDetail(id) {
      return fetchJSON(`${API_BASE}/border-events/${id}`);
    },
    updateEventStatus(id, payload) {
      return fetchJSON(`${API_BASE}/border-events/${id}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
    }
  },
  alertRecipients: {
    getAll() {
      return fetchJSON(`${API_BASE}/alert-recipients`);
    },
    add(payload) {
      return fetchJSON(`${API_BASE}/alert-recipients`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
    },
    delete(id) {
      return fetchJSON(`${API_BASE}/alert-recipients/${id}`, { method: 'DELETE' });
    }
  },
  border: {
    getDates() {
      return fetchJSON(`${API_BASE}/border/dates`);
    },
    getIncidents(queryParams) {
      const q = queryParams ? `?${queryParams}` : '';
      return fetchJSON(`${API_BASE}/border/incidents${q}`);
    }
  },
  vip: {
    getFlights() {
      return fetchJSON(`${API_BASE}/vip/flights`);
    }
  }
};
