import React, { useMemo, useState, useEffect } from 'react';
import { applyFix } from '../utils/api';
import MetricsChart from './MetricsChart';
import { toast } from './Toast';

// One issue = one TICKET. Alerts are internal plumbing (they raise the ticket and
// drive the AI diagnosis) and are never listed on their own. Repeats (same device
// + same problem) collapse into a single row so the queue only shows work to do.

const SEV_ORDER = { P1: 0, P2: 1, P3: 2, P4: 3 };
const STATUS = {
  new:           { label: 'To do' },
  investigating: { label: 'In progress' },
  diagnosed:     { label: 'Ready to resolve' },
  resolved:      { label: 'Done' },
};
const GROUPS = ['new', 'investigating', 'diagnosed'];

// Backend timestamps are naive UTC ("2026-11-09T10:22:00"); without a zone the
// browser reads them as LOCAL time, which made new issues look hours old.
export const parseTs = (ts) => {
  if (!ts) return NaN;
  const str = String(ts);
  return new Date(/[zZ]$|[+-]\d\d:?\d\d$/.test(str) ? str : `${str}Z`).getTime();
};

// What the backend needs to close an issue completely (ticket + all its alerts).
export const resolveItem = (inc) => ({
  ticket_id: inc.ticket?.id || null,
  alert_ids: [inc.alert, ...inc.related, ...inc.dupes.flatMap(d => [d.alert, ...d.related])]
    .filter(Boolean).map(a => a.id),
});
export const resolveItemsFor = (inc) => [
  resolveItem(inc),
  ...inc.dupes.map(d => ({ ticket_id: d.ticket?.id || null, alert_ids: [] })),
].filter(i => i.ticket_id || i.alert_ids.length);

export function buildIncidents(tickets, alerts) {
  // Alerts are only looked up to power Diagnose and the status pill —
  // they never create rows of their own.
  const byId = Object.fromEntries(alerts.map(a => [a.id, a]));

  const fromTickets = tickets.map(t => {
    const alert = byId[t.alert_id] || null;

    let status = 'new';
    if (t.status === 'resolved') status = 'resolved';
    else if (alert?.status === 'diagnosing') status = 'investigating';
    else if (t.rca_summary || alert?.status === 'rca') status = 'diagnosed';

    return {
      key: `t-${t.id}`, ref: t.id, ticket: t, alert, related: [], dupes: [], status,
      title: t.title || `${t.device_name} — ${alert?.type || 'Issue'}`,
      device: t.device_name, severity: t.severity,
      type: alert?.type || '', description: t.description || alert?.description || '',
      createdAt: t.created_at, resolvedAt: t.resolved_at, confidence: t.ai_confidence || 0,
    };
  });

  const sorted = [...fromTickets].sort((x, y) => {
    if ((x.status === 'resolved') !== (y.status === 'resolved')) return x.status === 'resolved' ? 1 : -1;
    const s = (SEV_ORDER[x.severity] ?? 9) - (SEV_ORDER[y.severity] ?? 9);
    return s || parseTs(y.createdAt) - parseTs(x.createdAt);
  });

  // Collapse repeats: same device + same problem, still open -> one row.
  const seen = new Map();
  return sorted.filter(i => {
    if (i.status === 'resolved') return true;
    const k = `${i.device}|${i.type || i.title}`;
    const first = seen.get(k);
    if (first) { first.dupes.push(i); return false; }
    seen.set(k, i);
    return true;
  });
}

function ago(ts) {
  const s = Math.max(0, (Date.now() - parseTs(ts)) / 1000);
  if (isNaN(s)) return '';
  if (s < 60) return 'just now';
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}

function fmtDuration(ms) {
  if (!isFinite(ms) || ms <= 0) return '—';
  const m = Math.round(ms / 60000);
  if (m < 60) return `${m}m`;
  const h = Math.floor(m / 60);
  return h < 24 ? `${h}h ${m % 60}m` : `${Math.floor(h / 24)}d ${h % 24}h`;
}

const Sev = ({ sev }) => <span className={`sev sev-${sev}`}><i />{sev}</span>;
const Pill = ({ status }) => <span className={`pill pill-${status}`}>{STATUS[status].label}</span>;

function Detail({ inc, onDiagnose, onResolve, onAck }) {
  const [applyState, setApplyState] = useState(null);
  useEffect(() => setApplyState(null), [inc.key]);
  const t = inc.ticket;
  const resolved = inc.status === 'resolved';
  const canDiagnose = !!inc.alert && !resolved && inc.status !== 'investigating';

  const handleApply = async () => {
    if (!t?.fix_applied || !t.device_id) return;
    setApplyState('applying');
    try {
      const skip = ['show ', 'ping ', 'traceroute ', '!', '#', '---'];
      const commands = t.fix_applied.split('\n')
        .map(l => l.replace(/\s*#\s*ERROR\s*$/, '').trim())
        .filter(l => l && !skip.some(p => l.toLowerCase().startsWith(p)));
      const r = await applyFix(t.device_id, commands);
      if (!r.success) throw new Error(r.error || 'Apply failed');
      setApplyState('done');
      toast(`Fix applied on ${t.device_name}`, 'success');
    } catch (e) {
      setApplyState('error');
      toast(`Apply failed: ${e.message}`, 'error');
    }
  };

  const exportRca = () => {
    const text = [
      `Issue ${inc.ref}`, `Device: ${inc.device}`, `Severity: ${inc.severity}`,
      `Status: ${STATUS[inc.status].label}`, `Created: ${inc.createdAt}`,
      `Resolved: ${t?.resolved_at || 'Open'}`, '', 'ROOT CAUSE', t?.rca_summary || 'Pending',
      '', `AI confidence: ${inc.confidence}%`, '', 'FIX', t?.fix_applied || 'None',
      '', 'FULL DIAGNOSTIC', t?.raw_diag || '',
    ].join('\n');
    const url = URL.createObjectURL(new Blob([text], { type: 'text/plain' }));
    const a = document.createElement('a');
    a.href = url; a.download = `${inc.ref}-rca.txt`; a.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="inc-detail">
      <div className="inc-detail-head">
        <div style={{ minWidth: 0 }}>
          <div className="inc-ref mono">{inc.ref}</div>
          <h2>{inc.title}</h2>
          <div className="inc-props">
            <Sev sev={inc.severity} />
            <Pill status={inc.status} />
            <span className="mono">{inc.device}</span>
            {inc.type && <span>{inc.type}</span>}
            <span>Opened {ago(inc.createdAt)}</span>
            {t?.acknowledged_at && <span className="badge-ack">✓ Acknowledged {ago(t.acknowledged_at)}</span>}
            {inc.dupes.length > 0 && <span className="badge-repeat">Seen {inc.dupes.length + 1}×</span>}
          </div>
        </div>
        <div className="inc-actions">
          {t && <button className="btn" onClick={exportRca}>Export</button>}
          {t && !resolved && !t.acknowledged_at && <button className="btn" onClick={() => onAck(t.id)}>Acknowledge</button>}
          {!resolved && (
            <button className={`btn ${inc.status === 'diagnosed' ? '' : 'btn-primary'}`}
              disabled={!canDiagnose} onClick={() => onDiagnose(inc.alert)}>
              {inc.status === 'investigating' ? 'Diagnosing…' : t?.rca_summary ? 'Re-diagnose' : 'Diagnose with AI'}
            </button>
          )}
          {!resolved && (
            <button className={`btn ${inc.status === 'diagnosed' ? 'btn-primary' : ''}`}
              onClick={() => onResolve([inc])}>Mark done</button>
          )}
        </div>
      </div>

      <div className="inc-detail-body">
        <section>
          <h4>What happened</h4>
          <p>{inc.description || 'No description.'}</p>
        </section>

        <section>
          <h4>Root cause {inc.confidence > 0 && <span className="muted">· {inc.confidence}% confidence</span>}</h4>
          {t?.rca_summary
            ? <p>{t.rca_summary}</p>
            : <p className="muted">Not diagnosed yet. Run the AI diagnosis to find the cause and a suggested fix.</p>}
        </section>

        {t?.fix_applied && (
          <section>
            <h4>Fix</h4>
            <pre className="code">{t.fix_applied}</pre>
            {!resolved && (
              <div style={{ marginTop: 10, display: 'flex', gap: 10, alignItems: 'center' }}>
                <button className="btn" disabled={applyState === 'applying' || applyState === 'done'} onClick={handleApply}>
                  {applyState === 'applying' ? 'Applying…' : applyState === 'done' ? 'Applied' : applyState === 'error' ? 'Retry apply' : 'Apply fix to device'}
                </button>
                <span className="muted">Runs over SSH on {t.device_name}</span>
              </div>
            )}
          </section>
        )}

        {t && (
          <section>
            <h4>Before / after</h4>
            <MetricsChart ticketId={t.id} iface={t.iface || ''} />
          </section>
        )}
      </div>
    </div>
  );
}

export default function IncidentsPanel({ tickets, alerts, onDiagnose, onResolve, onClear, onAck, focusTicketId, dataReady, onFocusHandled }) {
  const [view, setView] = useState('active');
  const [sev, setSev] = useState('all');
  const [q, setQ] = useState('');
  const [selKey, setSelKey] = useState(null);
  const [flashKey, setFlashKey] = useState(null);

  const all = useMemo(() => buildIncidents(tickets, alerts), [tickets, alerts]);
  const active = all.filter(i => i.status !== 'resolved');
  const resolved = all.filter(i => i.status === 'resolved');
  const ready = active.filter(i => i.status === 'diagnosed');

  const stats = useMemo(() => {
    const today = new Date(); today.setHours(0, 0, 0, 0);
    const doneToday = resolved.filter(i => parseTs(i.resolvedAt) >= today.getTime());
    const times = resolved.map(i => parseTs(i.resolvedAt) - parseTs(i.createdAt)).filter(n => n > 0);
    return {
      open: active.length,
      p1: active.filter(i => i.severity === 'P1').length,
      doneToday: doneToday.length,
      avg: times.length ? fmtDuration(times.reduce((a, b) => a + b, 0) / times.length) : '—',
    };
  }, [active, resolved]);

  // Deep link (?ticket=TKT-1234 from the email): switch to the right list,
  // select that ticket, scroll it into view and flash it.
  useEffect(() => {
    if (!focusTicketId || !dataReady) return;
    const inc = all.find(i => i.ref === focusTicketId || i.dupes.some(d => d.ref === focusTicketId));
    if (!inc) { onFocusHandled(false); return; }
    setView(inc.status === 'resolved' ? 'resolved' : 'active');
    setSev('all'); setQ('');
    setSelKey(inc.key);
    setFlashKey(inc.key);
    onFocusHandled(true);
    // not cleaned up on purpose: onFocusHandled clears the link param, which re-runs
    // this effect, and the scroll/flash timers must still fire.
    setTimeout(() => document.getElementById(`inc-${inc.key}`)?.scrollIntoView({ block: 'center', behavior: 'smooth' }), 120);
    setTimeout(() => setFlashKey(null), 4500);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focusTicketId, dataReady, all.length]);

  const rows = (view === 'active' ? active : view === 'resolved' ? resolved : all)
    .filter(i => sev === 'all' || i.severity === sev)
    .filter(i => !q || `${i.title} ${i.device} ${i.type} ${i.ref}`.toLowerCase().includes(q.toLowerCase()));

  const selected = rows.find(i => i.key === selKey) || rows[0] || null;

  const Row = ({ i }) => (
    <button id={`inc-${i.key}`} className={`inc-row ${selected?.key === i.key ? 'on' : ''} ${flashKey === i.key ? 'flash' : ''}`} onClick={() => setSelKey(i.key)}>
      <div className="inc-row-top">
        <Sev sev={i.severity} />
        <span className="inc-row-title">{i.title}</span>
        {i.dupes.length > 0 && <span className="badge-repeat">{i.dupes.length + 1}×</span>}
      </div>
      <div className="inc-row-sub">
        <span className="mono">{i.ref}</span>
        {view !== 'active' && <Pill status={i.status} />}
        <span style={{ marginLeft: 'auto' }}>{ago(i.createdAt)}</span>
      </div>
    </button>
  );

  return (
    <div className="inc-root">
      <div className="stat-strip">
        <div className="stat"><b>{stats.open}</b><span>Open</span></div>
        <div className="stat"><b style={{ color: stats.p1 ? 'var(--red)' : undefined }}>{stats.p1}</b><span>Critical (P1)</span></div>
        <div className="stat"><b>{stats.doneToday}</b><span>Done today</span></div>
        <div className="stat"><b>{stats.avg}</b><span>Avg time to fix</span></div>
      </div>

      <div className="inc-toolbar">
        <div className="seg">
          {[['active', 'To do', active.length], ['resolved', 'Done', resolved.length], ['all', 'All', all.length]].map(([id, label, n]) => (
            <button key={id} className={view === id ? 'on' : ''} onClick={() => setView(id)}>
              {label} <span>{n}</span>
            </button>
          ))}
        </div>
        <select className="field" value={sev} onChange={e => setSev(e.target.value)}>
          <option value="all">All severities</option>
          {['P1', 'P2', 'P3', 'P4'].map(s => <option key={s}>{s}</option>)}
        </select>
        <input className="field" style={{ flex: 1, maxWidth: 260 }} placeholder="Search"
          value={q} onChange={e => setQ(e.target.value)} />
        <div style={{ flex: 1 }} />
        {ready.length > 0 && (
          <button className="btn btn-primary" onClick={() => onResolve(ready)}>
            Mark {ready.length} ready as done
          </button>
        )}
        {resolved.length > 0 && (
          <button className="btn" onClick={() => onClear('resolved')}>Clear done</button>
        )}
        <button className="btn" title="Remove every issue and start with an empty list"
          onClick={() => { if (window.confirm('Remove ALL issues (open and done) and start fresh? Real problems will be re-detected on the next check.')) onClear('all'); }}>
          Start fresh
        </button>
      </div>

      <div className="inc-body">
        <div className="inc-list">
          {rows.length === 0 ? (
            <div className="empty">{view === 'active' ? 'All clear — nothing to do.' : 'Nothing here.'}</div>
          ) : view === 'active' ? (
            GROUPS.map(g => {
              const items = rows.filter(i => i.status === g);
              return items.length === 0 ? null : (
                <div key={g}>
                  <div className="inc-group">{STATUS[g].label} <span>{items.length}</span></div>
                  {items.map(i => <Row key={i.key} i={i} />)}
                </div>
              );
            })
          ) : rows.map(i => <Row key={i.key} i={i} />)}
        </div>
        {selected
          ? <Detail inc={selected} onDiagnose={onDiagnose} onResolve={onResolve} onAck={onAck} />
          : <div className="inc-detail empty">Select an issue</div>}
      </div>
    </div>
  );
}
