const BASE = process.env.REACT_APP_API_URL || '';

const NOT_JSON = 'The server sent a web page instead of data. The backend is probably an older version or not running — restart it (python app.py) and refresh the browser.';

// ── Page-scoped requests ────────────────────────────────────────────────────
// Every read (GET) and every long-running action (poll / test / check / discover …)
// started by a page is registered here. When the user leaves that page App calls
// cancelPageRequests(), which aborts them -- so nothing keeps running (or later
// writes into a page that is no longer on screen) after you switch tabs.
// Writes (create / update / delete / send mail) are never aborted half-way.
// Pass { keep: true } for app-level data that must survive a tab change.
const pending = new Set();
const LONG_RUNNING = /\/(poll|test|command|check|capture|discover|simulate|overview)(\/|\?|$)/;

export function cancelPageRequests() {
  pending.forEach((c) => c.abort());
  pending.clear();
}

// ── Authentication ──────────────────────────────────────────────────────────
// The backend (auth.py) wants "Authorization: Bearer <token>" on every /api/* call
// except login / health / the emailed ack link. The token lives in sessionStorage so
// it survives a page refresh but not closing the browser.
const TOKEN_KEY = 'nta_token';
let _token = '';
try { _token = sessionStorage.getItem(TOKEN_KEY) || ''; } catch { /* storage blocked */ }

export function setToken(t) {
  _token = t || '';
  try { _token ? sessionStorage.setItem(TOKEN_KEY, _token) : sessionStorage.removeItem(TOKEN_KEY); } catch { /* ignore */ }
}
export function clearToken() { setToken(''); }
export const hasToken = () => !!_token;

function authHeaders(extra) {
  return { ...(_token ? { Authorization: `Bearer ${_token}` } : {}), ...extra };
}

// A 401 on anything except the login call means the token is missing/expired: drop it and
// tell AuthGate to show the sign-in screen (it listens for this event).
function handleUnauthorized(path) {
  if (path.startsWith('/api/auth/login')) return;
  if (!_token) return;            // never signed in (e.g. the first /auth/me probe): AuthGate handles it
  clearToken();
  window.dispatchEvent(new Event('nta-auth-expired'));
}

/** fetch() + the auth header + 401 handling. Use this for anything that bypasses api(). */
export async function authFetch(path, opts = {}) {
  const res = await fetch(`${BASE}${path}`, { ...opts, headers: authHeaders(opts.headers) });
  if (res.status === 401) handleUnauthorized(path);
  return res;
}

async function api(path, opts = {}) {
  const { keep, ...fetchOpts } = opts;
  const method = (fetchOpts.method || 'GET').toUpperCase();
  const cancellable = !keep && (method === 'GET' || LONG_RUNNING.test(path));
  const ctrl = cancellable ? new AbortController() : null;
  if (ctrl) pending.add(ctrl);

  try {
    const res = await fetch(`${BASE}${path}`, {
      ...fetchOpts,
      headers: authHeaders({ 'Content-Type': 'application/json', ...fetchOpts.headers }),
      signal: ctrl ? ctrl.signal : fetchOpts.signal,
    });
    if (res.status === 401) handleUnauthorized(path);
    const isJson = (res.headers.get('content-type') || '').includes('json');
    if (!res.ok) {
      const err = isJson ? await res.json().catch(() => ({})) : {};
      throw new Error(err.error || (isJson ? res.statusText : NOT_JSON) || 'API error');
    }
    if (!isJson) throw new Error(NOT_JSON);
    return await res.json();
  } catch (e) {
    // The page was left on purpose: stay silent. Never resolving means no error
    // toast and no state update for a screen that is gone.
    if (e && e.name === 'AbortError') return new Promise(() => {});
    throw e;
  } finally {
    if (ctrl) pending.delete(ctrl);
  }
}

// ── Auth / accounts / audit ─────────────────────────────────────────────────
export const login          = (username, password) => api('/api/auth/login', { method: 'POST', body: JSON.stringify({ username, password }), keep: true });
export const getMe          = () => api('/api/auth/me', { keep: true });
export const getSseTicket   = () => api('/api/auth/sse-ticket', { method: 'POST', keep: true });
export const changePassword = (current, next) => api('/api/auth/change-password', { method: 'POST', body: JSON.stringify({ current, new: next }) });
export const listAuthUsers  = () => api('/api/auth/users');
export const createAuthUser = (data) => api('/api/auth/users', { method: 'POST', body: JSON.stringify(data) });
export const updateAuthUser = (id, data) => api(`/api/auth/users/${id}`, { method: 'PATCH', body: JSON.stringify(data) });
export const deleteAuthUser = (id) => api(`/api/auth/users/${id}`, { method: 'DELETE' });
export const getAudit       = (limit = 200) => api(`/api/audit?limit=${encodeURIComponent(limit)}`);

// ── OSPF configuration (routes/ospf.py) ─────────────────────────────────────
export const getOspfStatus  = (id) => api(`/api/ospf/${id}/status`);
export const previewOspf    = (id, config, force = false) => api(`/api/ospf/${id}/preview`, { method: 'POST', body: JSON.stringify({ config, force }) });
export const applyOspf      = (id, config, hash, force = false, user = '') => api(`/api/ospf/${id}/apply`, { method: 'POST', body: JSON.stringify({ config, hash, force, user, confirm: true }) });
export const rollbackOspf   = (id, auditId) => api(`/api/ospf/${id}/rollback`, { method: 'POST', body: JSON.stringify({ audit_id: auditId, confirm: true }) });
export const getOspfAudit   = (id) => api(`/api/ospf/audit${id ? `?device_id=${encodeURIComponent(id)}` : ''}`);

// ── Per-ticket metrics ─────────────────────────────────────
export const getTicketMetrics = (id) => api(`/api/tickets/${id}/metrics`, { keep: true });

export const getDevices   = () => api('/api/devices', { keep: true });
export const getDevice    = (id) => api(`/api/devices/${id}`);
export const getDeviceOverview = (id, refresh = false) => api(`/api/devices/${id}/overview${refresh ? '?refresh=1' : ''}`);
export const getFleetMetrics   = () => api('/api/devices/metrics');
export const addDevice    = (data) => api('/api/devices', { method: 'POST', body: JSON.stringify(data) });
export const updateDevice = (id, data) => api(`/api/devices/${id}`, { method: 'PUT', body: JSON.stringify(data) });
export const deleteDevice = (id) => api(`/api/devices/${id}`, { method: 'DELETE' });
export const testDevice   = (id) => api(`/api/devices/${id}/test`, { method: 'POST' });
export const pollDevice   = (id) => api(`/api/devices/${id}/poll`, { method: 'POST' });
export const runCommand   = (id, command) => api(`/api/devices/${id}/command`, { method: 'POST', body: JSON.stringify({ command }) });

export const getAlerts    = () => api('/api/alerts', { keep: true });
export const createAlert  = (data) => api('/api/alerts', { method: 'POST', body: JSON.stringify(data) });
export const resolveAlert = (id) => api(`/api/alerts/${id}/resolve`, { method: 'PATCH' });
export const updateAlert  = (id, status) => api(`/api/alerts/${id}/status`, { method: 'PATCH', body: JSON.stringify({ status }) });

export const getTickets   = (includeResolved = false) => api(includeResolved ? '/api/tickets?include_resolved=1' : '/api/tickets', { keep: true });
export const getTicket    = (id) => api(`/api/tickets/${id}`);
export const resolveTicket = (id) => api(`/api/tickets/${id}/resolve`, { method: 'PATCH' });
export const updateTicket = (id, data) => api(`/api/tickets/${id}`, { method: 'PATCH', body: JSON.stringify(data) });
export const getTicketForAlert = (alertId) => api(`/api/tickets/for-alert/${alertId}`);
export const dedupeTickets = () => api('/api/tickets/dedupe', { method: 'POST' });
export const getUsers    = () => api('/api/users');
export const getRoles    = () => api('/api/users/roles');
export const addUser     = (data) => api('/api/users', { method: 'POST', body: JSON.stringify(data) });
export const deleteUser  = (id) => api(`/api/users/${id}`, { method: 'DELETE' });
export const updateUser  = (id, data) => api(`/api/users/${id}`, { method: 'PATCH', body: JSON.stringify(data) });
export const testUserSms = (id) => api(`/api/users/${id}/test-sms`, { method: 'POST' });

export const applyFix     = (deviceId, commands) =>
  api('/api/diagnostics/apply-fix', { method: 'POST', body: JSON.stringify({ deviceId, commands }) });

export const getHealth    = () => api('/api/health');

export const getTopology       = () => api('/api/topology/');
export const triggerTopologyDiscovery = () => api('/api/topology/discover', { method: 'POST' });
export const addTopologyLink    = (data) => api('/api/topology/links', { method: 'POST', body: JSON.stringify(data) });
export const deleteTopologyLink = (id) => api(`/api/topology/links/${id}`, { method: 'DELETE' });

export const getIncidents = () => api('/api/incidents/');
export const getIncident  = (id) => api(`/api/incidents/${id}`);

export const getCompliance       = () => api('/api/compliance/');
export const getDeviceCompliance = (id) => api(`/api/compliance/${id}`);
export const getBaseline         = (id) => api(`/api/compliance/${id}/baseline`);
export const captureBaseline     = (id) => api(`/api/compliance/${id}/capture`, { method: 'POST' });
export const checkComplianceNow  = (id) => api(`/api/compliance/${id}/check`, { method: 'POST' });
export const deleteBaseline      = (id) => api(`/api/compliance/${id}/baseline`, { method: 'DELETE' });

export const getRules     = () => api('/api/rules/');
export const updateRule   = (id, threshold) => api(`/api/rules/${id}`, { method: 'PATCH', body: JSON.stringify({ threshold }) });

/**
 * Stream diagnostic SSE for an alert.
 * onEvent(parsedEvent) called for each SSE message.
 * Returns abort controller.
 */
export function streamDiagnostic(alertId, onEvent) {
  const ctrl = new AbortController();
  const url = `${BASE}/api/diagnostics/run-stream/${alertId}`;

  fetch(url, { method: 'POST', signal: ctrl.signal, headers: authHeaders({ 'Content-Type': 'application/json' }) })
    .then(async (res) => {
      if (res.status === 401) handleUnauthorized('/stream');
      if (!res.ok) throw new Error(`Diagnostic stream error: ${res.statusText}`);
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split('\n');
        buffer = lines.pop();
        for (const line of lines) {
          if (line.startsWith('data: ')) {
            try {
              onEvent(JSON.parse(line.slice(6)));
            } catch { /* ignore malformed */ }
          }
        }
      }
    })
    .catch((err) => {
      if (err.name !== 'AbortError') {
        onEvent({ type: 'error', message: err.message });
      }
    });

  return ctrl;
}

/**
 * Stream chat SSE for a diagnostic session.
 */
export function streamChat(sessionId, message, onEvent) {
  const ctrl = new AbortController();
  const url = `${BASE}/api/diagnostics/${sessionId}/chat`;

  fetch(url, {
    method: 'POST',
    signal: ctrl.signal,
    headers: authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify({ message }),
  })
    .then(async (res) => {
      if (res.status === 401) handleUnauthorized('/stream');
      if (!res.ok) throw new Error(`Chat stream error: ${res.statusText}`);
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split('\n');
        buffer = lines.pop();
        for (const line of lines) {
          if (line.startsWith('data: ')) {
            try {
              onEvent(JSON.parse(line.slice(6)));
            } catch { /* ignore */ }
          }
        }
      }
    })
    .catch((err) => {
      if (err.name !== 'AbortError') {
        onEvent({ type: 'error', message: err.message });
      }
    });

  return ctrl;
}

// ── Settings tab ─────────────────────────────────────────────────────────
export const getSettings    = () => api('/api/settings');
export const updateSettings = (data) => api('/api/settings', { method: 'PATCH', body: JSON.stringify(data) });
export const getNotificationStatus = () => api('/api/notifications/status');
export const sendTestNotification  = () => api('/api/notifications/test', { method: 'POST', body: JSON.stringify({}) });

// ── Optical / OTDR ──
export const getOptical      = () => api('/api/optical/');
export const pollOptical     = () => api('/api/optical/poll', { method: 'POST' });
export const addOtdrResult   = (data) => api('/api/optical/otdr', { method: 'POST', body: JSON.stringify(data) });
export const deleteOtdrResult = (id) => api(`/api/optical/otdr/${id}`, { method: 'DELETE' });
export const diagnoseOptical = (deviceId, iface) => api(`/api/optical/${deviceId}/diagnose?iface=${encodeURIComponent(iface)}`);
export const simulateOptical = (data) => api('/api/optical/simulate', { method: 'POST', body: JSON.stringify(data) });

// ── Ownership / routing / escalation ──
export const getOwnership     = () => api('/api/ownership/');
export const saveOwnership    = (data) => api('/api/ownership/', { method: 'PUT', body: JSON.stringify(data) });
export const previewRouting   = (data) => api('/api/ownership/preview', { method: 'POST', body: JSON.stringify(data) });
export const sendRoutingTest  = (data) => api('/api/ownership/test', { method: 'POST', body: JSON.stringify(data) });
export const getRoutingLog    = () => api('/api/ownership/routing');
export const ackTicket        = (id) => api(`/api/ownership/tickets/${id}/ack`, { method: 'POST', body: JSON.stringify({ by: 'dashboard' }) });
export const getOwners          = () => api('/api/ownership/owners');
export const getOwnerReview     = (id) => api(`/api/ownership/review/${id}`);
export const emailOwnerReview   = (id) => api(`/api/ownership/review/${id}/email`, { method: 'POST' });
export const sendTicketMail     = (id) => api(`/api/ownership/tickets/${id}/send`, { method: 'POST' });
export const sendPendingMail    = (ownerId) => api(`/api/ownership/review/${ownerId}/send-pending`, { method: 'POST' });
export const assignUnassigned   = () => api('/api/tickets/assign-unassigned', { method: 'POST' });
