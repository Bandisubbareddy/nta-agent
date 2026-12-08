// Shared fetch helper
async function apiGet(path) {
  const res = await fetch(path);
  if (!res.ok) throw new Error(`GET ${path} failed: ${res.status}`);
  return res.json();
}

async function apiPost(path, body) {
  const res = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) throw new Error(`POST ${path} failed: ${res.status}`);
  return res.json();
}

async function apiPatch(path, body) {
  const res = await fetch(path, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`PATCH ${path} failed: ${res.status}`);
  return res.json();
}

function escapeHtml(str) {
  const div = document.createElement("div");
  div.textContent = str ?? "";
  return div.innerHTML;
}

// ── Dashboard page only ─────────────────────────────────────────
async function refreshSummary() {
  const el = document.getElementById("stat-open");
  if (!el) return; // not on dashboard page
  const summary = await apiGet("/api/tickets/summary");
  document.getElementById("stat-open").textContent = summary.open;
  document.getElementById("stat-investigating").textContent = summary.investigating;
  document.getElementById("stat-resolved").textContent = summary.resolved;
  document.getElementById("stat-total").textContent = summary.total;
}

async function refreshAlerts() {
  const tbody = document.getElementById("alerts-table");
  if (!tbody) return;
  const alerts = await apiGet("/api/alerts");
  if (alerts.length === 0) {
    tbody.innerHTML = `<tr><td colspan="5" class="text-center text-muted py-3">No alerts yet</td></tr>`;
    return;
  }
  tbody.innerHTML = alerts.slice(0, 25).map(a => `
    <tr>
      <td>${new Date(a.created_at).toLocaleString()}</td>
      <td>${escapeHtml(a.device_name)}</td>
      <td>${escapeHtml(a.interface)}</td>
      <td><span class="badge badge-severity-critical">${escapeHtml(a.alert_type)}</span></td>
      <td><span class="badge text-bg-light border">${escapeHtml(a.source)}</span></td>
    </tr>`).join("");
}

async function loadGrafanaEmbed() {
  const container = document.getElementById("grafana-container");
  if (!container) return;
  const cfg = await apiGet("/api/config");
  if (cfg.grafana_dashboard_url) {
    container.innerHTML = `<iframe src="${cfg.grafana_dashboard_url}"></iframe>`;
  }
}

function startDashboardPolling() {
  refreshSummary();
  refreshAlerts();
  loadGrafanaEmbed();
  setInterval(refreshSummary, 5000);
  setInterval(refreshAlerts, 5000);
}

document.addEventListener("DOMContentLoaded", startDashboardPolling);
