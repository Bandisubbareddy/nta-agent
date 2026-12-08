let diagnosisModal;
let currentTicketId = null;

function severityBadge(sev) {
  return `<span class="badge badge-severity-${sev}">${escapeHtml(sev)}</span>`;
}

function statusSelectHtml(ticket) {
  const options = ["open", "investigating", "resolved"]
    .map(s => `<option value="${s}" ${s === ticket.status ? "selected" : ""}>${s}</option>`)
    .join("");
  return `<select class="form-select form-select-sm status-select" data-ticket-id="${ticket.id}">${options}</select>`;
}

async function refreshTickets() {
  const tbody = document.getElementById("tickets-table");
  if (!tbody) return; // not on tickets page

  const statusFilter = document.getElementById("status-filter")?.value || "";
  const path = statusFilter ? `/api/tickets?status=${statusFilter}` : "/api/tickets";
  const tickets = await apiGet(path);

  if (tickets.length === 0) {
    tbody.innerHTML = `<tr><td colspan="7" class="text-center text-muted py-3">No tickets</td></tr>`;
    return;
  }

  tbody.innerHTML = tickets.map(t => `
    <tr>
      <td>#${t.id}</td>
      <td>${escapeHtml(t.device_name)}</td>
      <td>${escapeHtml(t.title)}</td>
      <td>${severityBadge(t.severity)}</td>
      <td>${statusSelectHtml(t)}</td>
      <td>${new Date(t.created_at).toLocaleString()}</td>
      <td>
        <button class="btn btn-sm btn-outline-primary view-diagnosis-btn" data-ticket-id="${t.id}">
          <i class="bi bi-terminal"></i> Diagnosis
        </button>
      </td>
    </tr>`).join("");

  attachRowHandlers();
}

function attachRowHandlers() {
  document.querySelectorAll(".status-select").forEach(sel => {
    sel.addEventListener("change", async (e) => {
      const ticketId = e.target.dataset.ticketId;
      await apiPatch(`/api/tickets/${ticketId}`, { status: e.target.value });
    });
  });

  document.querySelectorAll(".view-diagnosis-btn").forEach(btn => {
    btn.addEventListener("click", async (e) => {
      currentTicketId = e.currentTarget.dataset.ticketId;
      document.getElementById("diag-ticket-id").textContent = `#${currentTicketId}`;
      document.getElementById("diag-output").textContent = "Loading…";
      diagnosisModal.show();

      const tickets = await apiGet(`/api/tickets`);
      const ticket = tickets.find(t => String(t.id) === String(currentTicketId));
      document.getElementById("diag-output").textContent =
        ticket?.diagnosis || "No diagnosis recorded yet. Click 'Re-run diagnostics' below.";
    });
  });
}

document.addEventListener("DOMContentLoaded", () => {
  const modalEl = document.getElementById("diagnosisModal");
  if (!modalEl) return;
  diagnosisModal = new bootstrap.Modal(modalEl);

  refreshTickets();
  setInterval(refreshTickets, 5000);

  document.getElementById("status-filter").addEventListener("change", refreshTickets);

  document.getElementById("rerun-diagnosis-btn").addEventListener("click", async () => {
    if (!currentTicketId) return;
    document.getElementById("diag-output").textContent = "Running diagnostics…";
    const ticket = await apiPost(`/api/tickets/${currentTicketId}/diagnose`);
    document.getElementById("diag-output").textContent = ticket.diagnosis || "(no output)";
  });
});
