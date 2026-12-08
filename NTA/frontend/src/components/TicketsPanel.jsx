import React, { useState, useEffect } from 'react';
import { X, Pencil, Repeat2 } from 'lucide-react';
import { resolveTicket, applyFix, updateTicket, getUsers, getSettings, dedupeTickets, assignUnassigned } from '../utils/api';
import MetricsChart from './MetricsChart';
import { categorize, CATEGORIES, CATEGORY_ORDER } from '../utils/categories';
import { toast } from './Toast';
import { copyText } from '../utils/clipboard';
import { useAuth } from '../utils/authContext';

const SEV_COLORS = {
  P1: { bg: 'rgba(239,68,68,0.2)',   text: 'var(--red2)' },
  P2: { bg: 'rgba(245,158,11,0.2)',  text: 'var(--amber2)' },
  P3: { bg: 'rgba(16,185,129,0.15)', text: 'var(--green2)' },
  P4: { bg: 'rgba(139,92,246,0.15)', text: 'var(--purple2)' },
};

const STATUS_COLORS = {
  open:        { bg: 'rgba(139,92,246,0.15)', text: 'var(--purple)' },
  'in-progress':{ bg: 'rgba(var(--accent-rgb),0.15)',  text: 'var(--cyan)' },
  resolved:    { bg: 'rgba(16,185,129,0.15)', text: 'var(--green)' },
};


const SEVERITY_LABELS = { P1: 'P1 — Critical', P2: 'P2 — High', P3: 'P3 — Medium', P4: 'P4 — Low' };
const STATUS_LABELS = { open: 'Open', 'in-progress': 'In progress', resolved: 'Resolved' };

const fieldInput = {
  width: '100%', boxSizing: 'border-box', padding: '9px 11px', fontSize: 13.5,
  background: 'var(--navy2)', border: '1px solid var(--border2)', borderRadius: 8,
  color: 'var(--text1)', fontFamily: 'var(--font-sans)', outline: 'none', lineHeight: 1.5,
};

function EditTicketModal({ ticket, onClose, onSaved }) {
  const initial = {
    title: ticket.title || '',
    severity: ticket.severity || 'P3',
    status: ticket.status === 'investigating' ? 'in-progress' : (ticket.status || 'open'),
    assigned_to: ticket.assigned_to || '',
    description: ticket.description || '',
    notes: ticket.notes || '',
  };
  const [form, setForm] = useState(initial);
  const [people, setPeople] = useState([]);
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);

  useEffect(() => { getUsers().then(setPeople).catch(() => {}); }, []);

  const set = (k) => (e) => { setForm(f => ({ ...f, [k]: e.target.value })); setError(''); };
  const changed = Object.keys(initial).filter(k => form[k].trim() !== initial[k].trim());
  const dirty = changed.length > 0;

  const save = async () => {
    if (!form.title.trim()) return setError('Title cannot be empty');
    if (!dirty) return onClose();
    setSaving(true);
    try {
      const patch = {};
      changed.forEach(k => { patch[k] = form[k].trim(); });
      const updated = await updateTicket(ticket.id, patch);
      toast(`${ticket.id} updated`, 'success');
      onSaved(updated);
      onClose();
    } catch (e) {
      setError(e.message || 'Could not save changes');
    } finally {
      setSaving(false);
    }
  };

  const onKey = (e) => {
    if (e.key === 'Escape') onClose();
    if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') save();
  };

  const label = (text, node, extra) => (
    <label style={{ display: 'block' }}>
      <span style={{ display: 'flex', justifyContent: 'space-between', fontSize: 12, fontWeight: 600, color: 'var(--text2)', marginBottom: 6 }}>
        <span>{text}</span>{extra}
      </span>
      {node}
    </label>
  );

  return (
    <div onClick={onClose} onKeyDown={onKey} style={{
      position: 'fixed', inset: 0, background: 'rgba(0,0,0,0.72)', backdropFilter: 'blur(2px)',
      display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 1100, padding: 16,
    }}>
      <div onClick={e => e.stopPropagation()} role="dialog" aria-modal="true" aria-label={`Edit ${ticket.id}`} style={{
        background: 'var(--navy3)', border: '1px solid var(--border2)', borderRadius: 14,
        width: 560, maxWidth: '100%', maxHeight: '90vh', display: 'flex', flexDirection: 'column',
        boxShadow: 'var(--shadow-soft)', animation: 'fadeIn 0.2s ease',
      }}>
        <div style={{ padding: '16px 22px', borderBottom: '1px solid var(--border)', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <div>
            <div style={{ fontSize: 15, fontWeight: 650, color: 'var(--text1)' }}>Edit ticket</div>
            <div className="mono" style={{ fontSize: 12, color: 'var(--cyan)', marginTop: 2 }}>{ticket.id} · {ticket.device_name}</div>
          </div>
          <button onClick={onClose} aria-label="Close" style={{ background: 'none', border: 'none', color: 'var(--text3)', display: 'grid', placeItems: 'center' }}><X size={18} /></button>
        </div>

        <div style={{ padding: '18px 22px', overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: 16 }}>
          {label('Title', <input autoFocus value={form.title} onChange={set('title')} maxLength={255} style={fieldInput} />,
            <span style={{ fontWeight: 400, color: 'var(--text3)' }}>{form.title.length}/255</span>)}

          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 14 }}>
            {label('Severity',
              <select value={form.severity} onChange={set('severity')} style={fieldInput}>
                {Object.entries(SEVERITY_LABELS).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
              </select>)}
            {label('Status',
              <select value={form.status} onChange={set('status')} style={fieldInput}>
                {Object.entries(STATUS_LABELS).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
              </select>)}
          </div>
          {ticket.status === 'resolved' && form.status !== 'resolved' && (
            <div style={{ fontSize: 12.5, color: 'var(--amber2)', marginTop: -6 }}>
              Saving will reopen this ticket and put its issue back on the Issues page.
            </div>
          )}
          {ticket.status !== 'resolved' && form.status === 'resolved' && (
            <div style={{ fontSize: 12.5, color: 'var(--amber2)', marginTop: -6 }}>
              Saving will resolve this ticket and its issue, the same as the Resolve button.
            </div>
          )}

          {label('Assigned to',
            <>
              <input list="ticket-assignees" value={form.assigned_to} onChange={set('assigned_to')} maxLength={120}
                placeholder="Pick a user or type a name" style={fieldInput} />
              <datalist id="ticket-assignees">
                {people.map(u => <option key={u.id} value={u.username}>{u.role}</option>)}
              </datalist>
            </>)}

          {label('Issue description',
            <textarea value={form.description} onChange={set('description')} rows={3} maxLength={4000}
              style={{ ...fieldInput, resize: 'vertical' }} />)}

          {label('Engineer notes',
            <textarea value={form.notes} onChange={set('notes')} rows={3} maxLength={4000}
              placeholder="What you checked, who you called, next steps…"
              style={{ ...fieldInput, resize: 'vertical' }} />,
            <span style={{ fontWeight: 400, color: 'var(--text3)' }}>Ctrl+Enter to save</span>)}

          {error && <div role="alert" style={{ fontSize: 13, color: 'var(--red2)' }}>{error}</div>}
        </div>

        <div style={{ padding: '14px 22px', borderTop: '1px solid var(--border)', display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
          <span style={{ fontSize: 12, color: 'var(--text3)' }}>
            {dirty ? `${changed.length} unsaved change${changed.length > 1 ? 's' : ''}` : 'No changes'}
          </span>
          <div style={{ display: 'flex', gap: 8 }}>
            <button onClick={onClose} style={{
              padding: '8px 16px', borderRadius: 8, fontSize: 13, fontWeight: 500,
              background: 'transparent', border: '1px solid var(--border2)', color: 'var(--text2)',
            }}>Cancel</button>
            <button onClick={save} disabled={saving || !dirty} style={{
              padding: '8px 18px', borderRadius: 8, fontSize: 13, fontWeight: 600,
              background: 'var(--cyan)', border: '1px solid var(--cyan)', color: '#fff',
            }}>{saving ? 'Saving…' : 'Save changes'}</button>
          </div>
        </div>
      </div>
    </div>
  );
}

function TypeChip({ ticket }) {
  const name = categorize(ticket);
  const C = CATEGORIES[name];
  return (
    <span style={{
      display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 12, fontWeight: 600,
      padding: '2px 9px', borderRadius: 6, color: C.color,
      background: `color-mix(in srgb, ${C.color} 13%, transparent)`,
    }}><C.icon size={12} />{name}</span>
  );
}

function RepeatBadges({ ticket }) {
  const n = ticket.occurrences || 1;
  const r = ticket.reopen_count || 0;
  const grouped = ticket.alert_count || 0;
  if (n <= 1 && !r && grouped <= 1) return null;
  const tag = (text, title) => (
    <span title={title} style={{
      display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 11, fontWeight: 600,
      padding: '1px 7px', borderRadius: 10, background: 'rgba(245,165,36,0.14)', color: 'var(--amber2)',
    }}><Repeat2 size={11} />{text}</span>
  );
  return (
    <span style={{ display: 'inline-flex', gap: 6, marginLeft: 8, verticalAlign: 'middle' }}>
      {grouped > 1 && tag(`${grouped} alarms`, `${grouped} related alarms (for example several shut-down interfaces) are grouped into this one ticket`)}
      {n > 1 && tag(`×${n}`, `This issue was raised ${n} times — grouped into this one ticket instead of ${n} tickets`)}
      {r > 0 && tag(`Reopened ${r}×`, 'Resolved, then the same issue came back')}
    </span>
  );
}

function TicketModal({ ticket, onClose, onDiagnose, onEdit }) {
  const [applyState, setApplyState] = useState(null); // null | 'applying' | 'success' | 'error'

  const handleApply = async () => {
    if (!ticket.fix_applied || !ticket.device_id) return;
    setApplyState('applying');
    try {
      // Parse commands — split on newlines, filter blanks and show commands
      const SHOW_PREFIXES = ['show ', 'ping ', 'traceroute ', '!', '#', '---'];
      const commands = ticket.fix_applied
        .split('\n')
        .map(l => l.replace(/\s*#\s*ERROR\s*$/, '').trim())
        .filter(l => l && !SHOW_PREFIXES.some(p => l.toLowerCase().startsWith(p)));

      const result = await applyFix(ticket.device_id, commands);
      if (result.success) {
        setApplyState('success');
        toast(`Fix applied on ${ticket.device_name}`, 'success');
      } else {
        throw new Error(result.error || 'Apply failed');
      }
    } catch (e) {
      setApplyState('error');
      toast(`Apply failed: ${e.message}`, 'error');
    }
  };
  const download = () => {
    const text = `NetFault Monitor — Ticket Report\n${'='.repeat(50)}\n\n` +
      `Ticket:   ${ticket.id}\n` +
      `Device:   ${ticket.device_name}\n` +
      `Type:     ${categorize(ticket)}\n` +
      `Severity: ${ticket.severity}\n` +
      `Status:   ${ticket.status}\n` +
      `Created:  ${ticket.created_at}\n` +
      `Resolved: ${ticket.resolved_at || 'Open'}\n\n` +
      `ROOT CAUSE ANALYSIS\n${'-'.repeat(30)}\n${ticket.rca_summary || 'Pending'}\n\n` +
      `FIX APPLIED\n${'-'.repeat(30)}\n${ticket.fix_applied || 'None'}\n\n` +
      `FULL DIAGNOSTIC\n${'-'.repeat(30)}\n${ticket.raw_diag || ''}`;

    const blob = new Blob([text], { type: 'text/plain' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url; a.download = `${ticket.id}-rca.txt`;
    a.click(); URL.revokeObjectURL(url);
  };

  return (
    <div style={{
      position: 'fixed', inset: 0, background: 'rgba(0,0,0,0.8)',
      display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 1000,
    }}>
      <div style={{
        background: 'var(--navy3)', border: '1px solid var(--border)', borderRadius: 12,
        width: 640, maxHeight: '80vh', display: 'flex', flexDirection: 'column',
        animation: 'fadeIn 0.2s ease',
      }}>
        <div style={{ padding: '16px 20px', borderBottom: '1px solid var(--border)', display: 'flex', justifyContent: 'space-between' }}>
          <div>
            <div style={{ fontSize: 14, fontWeight: 600, color: 'var(--text1)' }}>{ticket.id}<RepeatBadges ticket={ticket} /></div>
            <div style={{ fontSize: 13, color: 'var(--text2)', marginTop: 2 }}>{ticket.title}</div>
          </div>
          <div style={{ display: 'flex', gap: 8, alignItems: 'flex-start' }}>
            {onEdit && (
              <button onClick={() => onEdit(ticket)} style={{
                display: 'inline-flex', alignItems: 'center', gap: 6,
                background: 'rgba(var(--accent-rgb),0.12)', border: '1px solid rgba(var(--accent-rgb),0.35)',
                color: 'var(--cyan)', borderRadius: 6, padding: '5px 12px', fontSize: 12,
              }}><Pencil size={12} /> Edit</button>
            )}
            <button onClick={download} style={{
              background: 'rgba(16,185,129,0.1)', border: '1px solid rgba(16,185,129,0.3)',
              color: 'var(--green)', borderRadius: 6, padding: '5px 12px',
              cursor: 'pointer', fontSize: 12, fontFamily: 'var(--font-sans)',
            }}>Export RCA</button>
            <button onClick={onClose} style={{
              background: 'none', border: 'none', color: 'var(--text3)',
              cursor: 'pointer', display: 'grid', placeItems: 'center',
            }}><X size={18} /></button>
          </div>
        </div>
        <div style={{ flex: 1, overflowY: 'auto', padding: '16px 20px' }}>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12, marginBottom: 16 }}>
            {[
              { label: 'Device', value: ticket.device_name },
              { label: 'Severity', value: ticket.severity },
              { label: 'Status', value: ticket.status },
              { label: 'Issue type', value: categorize(ticket) },
              { label: 'Created', value: new Date(ticket.created_at).toLocaleString() },
              { label: 'Resolved', value: ticket.resolved_at ? new Date(ticket.resolved_at).toLocaleString() : 'Open' },
              { label: 'Assigned to', value: ticket.assigned_to || 'Unassigned' },
              { label: 'Last seen', value: ticket.last_seen_at ? new Date(ticket.last_seen_at).toLocaleString() : '—' },
            ].map(f => (
              <div key={f.label} style={{ background: 'var(--navy2)', borderRadius: 6, padding: '8px 12px' }}>
                <div style={{ fontSize: 11, color: 'var(--text3)', marginBottom: 3, textTransform: 'uppercase' }}>{f.label}</div>
                <div style={{ fontSize: 13, color: 'var(--text1)' }}>{f.value}</div>
              </div>
            ))}
          </div>

          {ticket.description && (
            <div style={{ marginBottom: 12 }}>
              <div style={{ fontSize: 12, fontWeight: 700, color: 'var(--purple)', marginBottom: 6, textTransform: 'uppercase' }}>
                Issue
              </div>
              <div style={{ background: 'var(--navy2)', borderRadius: 8, padding: '10px 12px', fontSize: 13, color: 'var(--text1)', lineHeight: 1.6 }}>
                {ticket.description}
              </div>
            </div>
          )}

          {(ticket.alerts || []).length > 1 && (
            <div style={{ marginBottom: 12 }}>
              <div style={{ fontSize: 12, fontWeight: 700, color: 'var(--amber)', marginBottom: 6, textTransform: 'uppercase' }}>
                Alarms in this ticket ({ticket.alerts.length})
              </div>
              <div style={{ border: '1px solid var(--border)', borderRadius: 8 }}>
                {ticket.alerts.map((a, i) => (
                  <div key={a.id} style={{ display: 'flex', gap: 10, padding: '7px 12px', fontSize: 12,
                    borderTop: i ? '1px solid var(--border)' : 'none', color: 'var(--text1)', opacity: a.status === 'resolved' ? 0.55 : 1 }}>
                    <b style={{ flexShrink: 0 }}>{a.type}</b>
                    <span style={{ color: 'var(--text2)', flex: 1 }}>
                      {a.device_name}{a.interface ? ` · ${a.interface}` : ''} — {a.description}
                    </span>
                    {a.status === 'resolved' && <span style={{ color: 'var(--green)', flexShrink: 0 }}>resolved</span>}
                  </div>
                ))}
              </div>
            </div>
          )}

          {ticket.notes && (
            <div style={{ marginBottom: 12 }}>
              <div style={{ fontSize: 12, fontWeight: 700, color: 'var(--cyan)', marginBottom: 6, textTransform: 'uppercase' }}>Engineer notes</div>
              <div style={{ background: 'var(--navy2)', borderRadius: 8, padding: '10px 12px', fontSize: 13, color: 'var(--text1)', lineHeight: 1.6, whiteSpace: 'pre-wrap' }}>
                {ticket.notes}
              </div>
            </div>
          )}

          {!ticket.rca_summary && (
            <div style={{
              marginBottom: 12, display: 'flex', alignItems: 'center', justifyContent: 'space-between',
              background: 'rgba(139,92,246,0.08)', border: '1px solid rgba(139,92,246,0.25)',
              borderRadius: 8, padding: '10px 12px',
            }}>
              <span style={{ fontSize: 13, color: 'var(--text2)' }}>
                No diagnosis yet — run the AI agent to find the root cause.
              </span>
              {onDiagnose && (
                <button onClick={() => onDiagnose(ticket)} style={{
                  padding: '6px 14px', borderRadius: 6, cursor: 'pointer', fontSize: 13, fontWeight: 700,
                  fontFamily: 'var(--font-sans)', background: 'rgba(var(--accent-rgb),0.15)',
                  border: '1px solid rgba(var(--accent-rgb),0.35)', color: 'var(--cyan)', whiteSpace: 'nowrap',
                }}>▶ Diagnose</button>
              )}
            </div>
          )}

          {ticket.rca_summary && (
            <div style={{ marginBottom: 12 }}>
              <div style={{ fontSize: 12, fontWeight: 700, color: 'var(--amber)', marginBottom: 6, textTransform: 'uppercase' }}>Root Cause</div>
              <div style={{ background: 'var(--navy2)', borderRadius: 8, padding: '10px 12px', fontSize: 13, color: 'var(--text1)', lineHeight: 1.6 }}>
                {ticket.rca_summary}
              </div>
            </div>
          )}

          {ticket.fix_applied && (
            <div style={{ marginBottom: 12 }}>
              <div style={{ fontSize: 12, fontWeight: 700, color: 'var(--green)', marginBottom: 6, textTransform: 'uppercase', display: 'flex', alignItems: 'center' }}>
                Fix Applied
                <button type="button" className="btn sm ghost" style={{ marginLeft: 'auto' }}
                  onClick={async () => { (await copyText(ticket.fix_applied)) ? toast('Commands copied', 'success') : toast('Copy blocked — select the text and press Ctrl+C', 'error'); }}>Copy</button>
              </div>
              <pre style={{
                background: 'var(--navy)', borderRadius: 8, padding: '10px 12px',
                fontSize: 12, color: 'var(--text1)', fontFamily: 'var(--font-mono)',
                whiteSpace: 'pre-wrap', overflow: 'auto',
              }}>{ticket.fix_applied}</pre>

              {/* Apply button — lets user re-apply or apply if auto-remediation failed */}
              <div style={{ marginTop: 10, display: 'flex', alignItems: 'center', gap: 10 }}>
                {applyState === 'success' ? (
                  <div style={{
                    display: 'flex', alignItems: 'center', gap: 6,
                    background: 'rgba(16,185,129,0.12)', border: '1px solid rgba(16,185,129,0.3)',
                    borderRadius: 6, padding: '7px 14px', fontSize: 12, color: 'var(--green)',
                  }}>
                    Fix applied — interface is now UP
                  </div>
                ) : applyState === 'error' ? (
                  <div style={{ display: 'flex', gap: 10, alignItems: 'center' }}>
                    <div style={{
                      background: 'rgba(239,68,68,0.1)', border: '1px solid rgba(239,68,68,0.3)',
                      borderRadius: 6, padding: '7px 14px', fontSize: 12, color: 'var(--red)',
                    }}>
                      Apply failed — check SSH credentials
                    </div>
                    <button onClick={handleApply} style={{
                      background: 'rgba(var(--accent-rgb),0.1)', border: '1px solid rgba(var(--accent-rgb),0.3)',
                      color: 'var(--cyan)', borderRadius: 6, padding: '7px 14px',
                      cursor: 'pointer', fontSize: 12, fontWeight: 600,
                    }}>Retry</button>
                  </div>
                ) : (
                  <button
                    onClick={handleApply}
                    disabled={applyState === 'applying'}
                    style={{
                      display: 'flex', alignItems: 'center', gap: 7,
                      padding: '7px 16px', borderRadius: 6, border: '1px solid rgba(var(--accent-rgb),0.35)',
                      cursor: applyState === 'applying' ? 'not-allowed' : 'pointer',
                      fontSize: 13, fontWeight: 700,
                      background: applyState === 'applying' ? 'rgba(var(--accent-rgb),0.08)' : 'rgba(var(--accent-rgb),0.15)',
                      color: 'var(--cyan)',
                      opacity: applyState === 'applying' ? 0.7 : 1,
                      transition: 'all 0.15s',
                    }}
                    onMouseOver={e => { if (!applyState) e.currentTarget.style.background = 'rgba(var(--accent-rgb),0.25)'; }}
                    onMouseOut={e => { if (!applyState) e.currentTarget.style.background = 'rgba(var(--accent-rgb),0.15)'; }}
                  >
                    {applyState === 'applying' ? '⏳ Applying fix…' : '▶ Apply Fix to Device'}
                  </button>
                )}
                {!applyState && (
                  <span style={{ fontSize: 11, color: 'var(--text3)' }}>
                    Applies via SSH on {ticket.device_name}
                  </span>
                )}
              </div>
            </div>
          )}

          {/* ── Before / After Metrics Chart ── */}
          <div style={{ marginBottom: 12 }}>
            <MetricsChart
              ticketId={ticket.id}
              iface={ticket.iface || ''}
            />
          </div>

        </div>
      </div>
    </div>
  );
}

export default function TicketsPanel({ tickets, alerts = [], onRefresh, onResolve, onDiagnose }) {
  const [filterStatus, setFilterStatus] = useState('all');
  const [filterType, setFilterType] = useState('all');
  const [selectedTicket, setSelectedTicket] = useState(null);
  const [editing, setEditing] = useState(null);

  // Open on the status filter chosen in Settings -> Tickets.
  useEffect(() => {
    getSettings().then(s => { if (s.default_ticket_view && s.default_ticket_view !== 'resolved') setFilterStatus(s.default_ticket_view); }).catch(() => {});
  }, []);

  const handleSaved = (updated) => {
    setSelectedTicket(sel => (sel && sel.id === updated.id ? updated : sel));
    if (onRefresh) onRefresh();
  };

  const filtered = tickets.filter(t =>
    t.status !== 'resolved' &&                       // resolved tickets are not shown
    (filterStatus === 'all' || t.status === filterStatus) &&
    (filterType === 'all' || categorize(t) === filterType)
  );

  // Open tickets that describe the same issue (same fingerprint) = duplicates
  const dupCount = (() => {
    const seen = {};
    let n = 0;
    tickets.filter(t => t.status !== 'resolved' && t.fingerprint).forEach(t => {
      if (seen[t.fingerprint]) n += 1; else seen[t.fingerprint] = true;
    });
    return n;
  })();
  const { user: authUser } = useAuth();
  const isAdmin = authUser?.role === 'admin';        // merge / bulk-assign act on every team's tickets
  const [merging, setMerging] = useState(false);
  const handleMerge = async () => {
    setMerging(true);
    try {
      const r = await dedupeTickets();
      toast(r.merged ? `Merged ${r.merged} duplicate ticket${r.merged > 1 ? 's' : ''}` : 'No duplicates found', 'success');
      if (onRefresh) onRefresh();
    } catch (e) { toast(e.message, 'error'); }
    finally { setMerging(false); }
  };

  const unassignedCount = tickets.filter(t => t.status !== 'resolved' && !(t.assigned_to || '').trim()).length;
  const [assigning, setAssigning] = useState(false);
  const handleAssignAll = async () => {
    setAssigning(true);
    try {
      const r = await assignUnassigned();
      toast(r.assigned ? `Assigned ${r.assigned} ticket${r.assigned > 1 ? 's' : ''} (no email sent)` : 'Nobody could be assigned — add people with a role on the Ownership tab', r.assigned ? 'success' : 'error');
      if (onRefresh) onRefresh();
    } catch (e) { toast(e.message, 'error'); }
    finally { setAssigning(false); }
  };

  const handleDiagnose = (ticket) => {
    const alert = alerts.find(a => a.id === ticket.alert_id);
    if (!alert) {
      toast('Could not find the underlying alert for this ticket — it may already be resolved.', 'error');
      return;
    }
    if (onDiagnose) onDiagnose(alert);
    setSelectedTicket(null);
  };

  const handleResolve = async (ticket) => {
    try {
      await resolveTicket(ticket.id);
      toast(`Ticket ${ticket.id} resolved`, 'success');
      if (onRefresh) onRefresh();
    } catch (e) {
      // Backend unavailable — resolve locally
      if (onResolve) {
        onResolve(ticket.id);
        toast(`Ticket ${ticket.id} resolved`, 'success');
      } else {
        toast(e.message, 'error');
      }
    }
  };

  return (
    <div style={{ height: '100%', minHeight: 0, display: 'flex', flexDirection: 'column' }}>
      {/* Stats */}
      <div style={{ display: 'flex', gap: 12, padding: '12px 16px', borderBottom: '1px solid var(--border)' }}>
        {[
          { label: 'Total open', value: tickets.length, color: 'var(--text2)' },
          { label: 'Open', value: tickets.filter(t => t.status === 'open').length, color: 'var(--purple)' },
          { label: 'In Progress', value: tickets.filter(t => t.status === 'in-progress').length, color: 'var(--cyan)' },
        ].map(s => (
          <div key={s.label} style={{
            background: 'var(--navy3)', border: '1px solid var(--border)', borderRadius: 8,
            padding: '8px 14px', flex: 1, textAlign: 'center',
          }}>
            <div style={{ fontSize: 20, fontWeight: 700, color: s.color }}>{s.value}</div>
            <div style={{ fontSize: 11, color: 'var(--text2)', marginTop: 2 }}>{s.label}</div>
          </div>
        ))}
      </div>

      {/* Filter */}
      <div style={{ display: 'flex', gap: 6, padding: '10px 16px', borderBottom: '1px solid var(--border)' }}>
        {['all', 'open', 'in-progress'].map(s => (
          <button key={s} onClick={() => setFilterStatus(s)} style={{
            padding: '4px 12px', borderRadius: 5, cursor: 'pointer', fontSize: 12,
            fontFamily: 'var(--font-sans)', fontWeight: 600, border: 'none',
            background: filterStatus === s ? 'rgba(var(--accent-rgb),0.15)' : 'transparent',
            color: filterStatus === s ? 'var(--cyan)' : 'var(--text3)', textTransform: 'capitalize',
          }}>{s}</button>
        ))}
      <div style={{ flex: 1 }} />
        <select value={filterType} onChange={e => setFilterType(e.target.value)} aria-label="Filter by issue type"
          className="input" style={{ width: 'auto', height: 28, padding: '0 28px 0 10px', fontSize: 12 }}>
          <option value="all">All issue types</option>
          {CATEGORY_ORDER.map(c => <option key={c} value={c}>{c}</option>)}
        </select>
        {isAdmin && dupCount > 0 && (
          <button className="btn sm" onClick={handleMerge} disabled={merging}
            title="Combine open tickets that describe the same issue into one">
            {merging ? 'Merging…' : `Merge ${dupCount} duplicate${dupCount > 1 ? 's' : ''}`}
          </button>
        )}
        {isAdmin && unassignedCount > 0 && (
          <button className="btn sm" onClick={handleAssignAll} disabled={assigning}
            title="Give every open ticket that has nobody an assignee, following each team's turn order. No email is sent.">
            {assigning ? 'Assigning…' : `Assign ${unassignedCount} unassigned`}
          </button>
        )}
      </div>

      {/* Tickets table */}
      <div style={{ flex: 1, overflowY: 'auto' }}>
        {filtered.length === 0 ? (
          <div style={{ textAlign: 'center', color: 'var(--text3)', padding: 40 }}>
            No tickets found
          </div>
        ) : (
          <table style={{ width: '100%', borderCollapse: 'collapse' }}>
            <thead>
              <tr style={{ borderBottom: '1px solid var(--border)' }}>
                {['ID', 'Title', 'Device', 'Issue type', 'Assigned to', 'Severity', 'Status', 'Created', 'Actions'].map(h => (
                  <th key={h} style={{
                    padding: '8px 12px', textAlign: 'left', fontSize: 11, fontWeight: 700,
                    color: 'var(--text3)', textTransform: 'uppercase', letterSpacing: 0.5,
                    position: 'sticky', top: 0, background: 'var(--navy2)',
                  }}>{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {filtered.map(ticket => {
                const sc = SEV_COLORS[ticket.severity] || SEV_COLORS.P4;
                const stc = STATUS_COLORS[ticket.status] || STATUS_COLORS.open;
                return (
                  <tr key={ticket.id} style={{ borderBottom: '1px solid var(--border)' }}
                    onMouseEnter={e => e.currentTarget.style.background = 'var(--navy3)'}
                    onMouseLeave={e => e.currentTarget.style.background = 'transparent'}
                  >
                    <td style={{ padding: '10px 12px', fontFamily: 'var(--font-mono)', fontSize: 12, color: 'var(--cyan)' }}>
                      {ticket.id}
                    </td>
                    <td style={{ padding: '10px 12px', fontSize: 13, color: 'var(--text1)', maxWidth: 260 }}>
                      <div>{ticket.title}<RepeatBadges ticket={ticket} /></div>
                    </td>
                    <td style={{ padding: '10px 12px', fontSize: 12, fontFamily: 'var(--font-mono)', color: 'var(--text2)' }}>
                      {ticket.device_name}
                    </td>
                    <td style={{ padding: '10px 12px' }}><TypeChip ticket={ticket} /></td>
                    <td style={{ padding: '10px 12px', fontSize: 13, whiteSpace: 'nowrap' }}>
                      {ticket.assigned_to
                        ? <span style={{ color: 'var(--text1)', fontWeight: 600 }}>{ticket.assigned_to}</span>
                        : ticket.status === 'resolved'
                          ? <span style={{ color: 'var(--text3)' }}>—</span>
                          : <span className="badge amber">Unassigned</span>}
                    </td>
                    <td style={{ padding: '10px 12px' }}>
                      <span style={{ background: sc.bg, color: sc.text, fontSize: 11, fontWeight: 700, padding: '2px 7px', borderRadius: 4 }}>
                        {ticket.severity}
                      </span>
                    </td>
                    <td style={{ padding: '10px 12px' }}>
                      <span style={{ background: stc.bg, color: stc.text, fontSize: 11, padding: '2px 7px', borderRadius: 4, textTransform: 'capitalize' }}>
                        {ticket.status}
                      </span>
                    </td>
                    <td style={{ padding: '10px 12px', fontSize: 12, color: 'var(--text3)', whiteSpace: 'nowrap' }}>
                      {new Date(ticket.created_at).toLocaleString()}
                    </td>
                    <td style={{ padding: '10px 12px' }}>
                      <div style={{ display: 'flex', gap: 5 }}>
                        <button onClick={() => setSelectedTicket(ticket)} style={{
                          padding: '3px 9px', borderRadius: 5, cursor: 'pointer', fontSize: 12,
                          fontFamily: 'var(--font-sans)', background: 'rgba(var(--accent-rgb),0.1)',
                          border: '1px solid rgba(var(--accent-rgb),0.3)', color: 'var(--cyan)',
                        }}>View</button>
                        <button onClick={() => setEditing(ticket)} aria-label={`Edit ${ticket.id}`} style={{
                          padding: '3px 9px', borderRadius: 5, cursor: 'pointer', fontSize: 12,
                          fontFamily: 'var(--font-sans)', background: 'transparent',
                          border: '1px solid var(--border2)', color: 'var(--text2)',
                        }}>Edit</button>
                        {!ticket.rca_summary && ticket.status !== 'resolved' && (
                          <button onClick={() => handleDiagnose(ticket)} style={{
                            padding: '3px 9px', borderRadius: 5, cursor: 'pointer', fontSize: 12,
                            fontFamily: 'var(--font-sans)', background: 'rgba(139,92,246,0.12)',
                            border: '1px solid rgba(139,92,246,0.35)', color: 'var(--purple)',
                          }}>Diagnose</button>
                        )}
                        {ticket.status !== 'resolved' && (
                          <button onClick={() => handleResolve(ticket)} style={{
                            padding: '3px 9px', borderRadius: 5, cursor: 'pointer', fontSize: 12,
                            fontFamily: 'var(--font-sans)', background: 'rgba(16,185,129,0.1)',
                            border: '1px solid rgba(16,185,129,0.3)', color: 'var(--green)',
                          }}>Resolve</button>
                        )}
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </div>

      {selectedTicket && <TicketModal ticket={selectedTicket} onClose={() => setSelectedTicket(null)} onDiagnose={handleDiagnose} onEdit={setEditing} />}
      {editing && <EditTicketModal ticket={editing} onClose={() => setEditing(null)} onSaved={handleSaved} />}
    </div>
  );
}