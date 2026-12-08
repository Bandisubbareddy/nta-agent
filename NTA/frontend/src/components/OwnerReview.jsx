import React, { useCallback, useEffect, useState } from 'react';
import { Mail, RefreshCw, ChevronRight, ChevronDown, Check } from 'lucide-react';
import { getOwners, getOwnerReview, emailOwnerReview, ackTicket, sendTicketMail, sendPendingMail } from '../utils/api';
import { CATEGORIES, timeAgo } from '../utils/categories';
import { toast } from './Toast';
import { useAutoRefresh } from '../utils/dashboardPrefs';

const STATE = {
  awaiting:     { label: 'Awaiting acknowledge', cls: 'gray' },
  acknowledged: { label: 'Acknowledged', cls: 'green' },
  escalated:    { label: 'Escalated', cls: 'amber' },
  resolved:     { label: 'Resolved', cls: 'green' },
};
const FILTERS = [['open', 'Open'], ['all', 'All'], ['resolved', 'Resolved']];
const fmt = (iso) => (iso ? new Date(iso + (iso.endsWith('Z') ? '' : 'Z')).toLocaleString() : '—');

function MailCell({ m }) {
  if (m.status === 'sent') return <span className="badge green"><Check size={11} /> Sent · {timeAgo(m.at)}</span>;
  const failed = m.status === 'failed';
  return (
    <div>
      <span className={`badge ${failed ? 'red' : 'gray'}`}>{failed ? 'Failed' : 'Not emailed'}</span>
      {m.reason && <div className="muted" style={{ fontSize: 11, maxWidth: 230, whiteSpace: 'normal', marginTop: 3 }}>{m.reason}</div>}
    </div>
  );
}

function Stat({ label, value, tone }) {
  return (
    <div style={{ flex: '1 1 110px', padding: '10px 14px', border: '1px solid var(--border)', borderRadius: 8 }}>
      <div style={{ fontSize: 22, fontWeight: 700, color: tone ? `var(--${tone})` : 'var(--text1)' }}>{value}</div>
      <div className="muted" style={{ fontSize: 12 }}>{label}</div>
    </div>
  );
}

export default function OwnerReview() {
  const [owners, setOwners] = useState(null);
  const [ownerId, setOwnerId] = useState('');
  const [rv, setRv] = useState(null);
  const [filter, setFilter] = useState('open');
  const [open, setOpen] = useState({});
  const [sending, setSending] = useState(false);
  const [busy, setBusy] = useState('');

  useEffect(() => {
    getOwners().then(o => { setOwners(o); if (o.length) setOwnerId(id => id || o[0].id); }).catch(() => setOwners([]));
  }, []);

  const load = useCallback(() => {
    if (!ownerId) return;
    getOwnerReview(ownerId).then(setRv).catch(e => toast(e.message || 'Could not load the review', 'error'));
  }, [ownerId]);
  useEffect(() => { setRv(null); load(); }, [load]);
  useAutoRefresh(load);

  const emailMe = async () => {
    setSending(true);
    try { const r = await emailOwnerReview(ownerId); toast(`Review emailed to ${r.to}`, 'success'); }
    catch (e) { toast(e.message || 'Could not send the email', 'error'); }
    finally { setSending(false); }
  };
  const sendOne = async (i) => {
    setBusy(i.ticket_id);
    try {
      const r = await sendTicketMail(i.ticket_id);
      if (r.status === 'failed') toast(`Email failed: ${r.error}`, 'error');
      else toast(r.status === 'already_sent' ? 'Already emailed' : `Emailed ${r.to.join(', ')}`, 'success');
      load();
    } catch (e) { toast(e.message || 'Could not send', 'error'); }
    finally { setBusy(''); }
  };
  const sendAll = async () => {
    const n = (rv?.issues || []).filter(i => i.state !== 'resolved' && i.mail.status !== 'sent').length;
    if (!window.confirm(`Assign and email ${n} issue(s) that have not been mailed yet? Each goes to the next person on its team.`)) return;
    setBusy('all');
    try {
      const r = await sendPendingMail(ownerId);
      toast(`${r.sent} emailed, ${r.failed} failed, ${r.skipped} skipped${r.errors[0] ? ` — ${r.errors[0]}` : ''}`, r.failed || r.skipped ? 'error' : 'success');
      load();
    } catch (e) { toast(e.message || 'Could not send', 'error'); }
    finally { setBusy(''); }
  };
  const ack = async (i) => { try { await ackTicket(i.ticket_id); toast(`${i.ticket_id} acknowledged`, 'success'); load(); } catch (e) { toast(e.message, 'error'); } };

  const rows = (rv?.issues || []).filter(i => filter === 'all' || (filter === 'open') === (i.state !== 'resolved'));
  const s = rv?.summary;
  const pending = (rv?.issues || []).filter(i => i.state !== 'resolved' && i.mail.status !== 'sent').length;

  return (
    <section className="ov-card">
      <header className="ov-card-head">
        <div><h3>Owner review — issues on my devices</h3>
          <p>Every issue found on the devices a person owns, who it was emailed to, and whether they picked it up</p></div>
        {owners?.length > 0 && (
          <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
            <select className="sel" value={ownerId} onChange={e => setOwnerId(Number(e.target.value))}>
              {owners.map(o => <option key={o.id} value={o.id}>{o.username} — {o.devices} device{o.devices === 1 ? '' : 's'}, {o.open} open</option>)}
            </select>
            <button className="btn sm" onClick={load} title="Refresh"><RefreshCw size={13} /></button>
            <button className="btn sm" onClick={emailMe} disabled={sending}><Mail size={13} /> {sending ? 'Sending…' : 'Email me this review'}</button>
          </div>
        )}
      </header>
      <div className="ov-card-body">
        {owners && owners.length === 0 && (
          <div className="ov-empty" style={{ minHeight: 90 }}>
            <div className="t">No device owners yet</div>
            <div className="s">Pick an owner per device (or a default owner) above and save — they will appear here.</div>
          </div>
        )}
        {rv && (
          <>
            <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', marginBottom: 12 }}>
              <Stat label="Devices owned" value={s.devices} />
              <Stat label="Open issues" value={s.open} tone={s.open ? 'amber' : ''} />
              <Stat label="Awaiting acknowledge" value={s.awaiting} tone={s.awaiting ? 'amber' : ''} />
              <Stat label="Escalated" value={s.escalated} tone={s.escalated ? 'red' : ''} />
              <Stat label="Email failed" value={s.mail_failed} tone={s.mail_failed ? 'red' : ''} />
              <Stat label="Resolved" value={s.resolved} tone="green" />
            </div>
            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center', marginBottom: 10 }}>
              {FILTERS.map(([k, l]) => <button key={k} className={`btn sm${filter === k ? ' primary' : ''}`} onClick={() => setFilter(k)}>{l}</button>)}
              {pending > 0 && <button className="btn sm" onClick={sendAll} disabled={busy === 'all'}><Mail size={13} /> {busy === 'all' ? 'Sending…' : `Send mail for ${pending} not emailed`}</button>}
              <span className="muted" style={{ fontSize: 12, marginLeft: 8 }}>
                Devices: {rv.devices.map(d => `${d.name} (${d.open} open)`).join(' · ') || 'none'}
              </span>
            </div>
            {rows.length === 0 ? (
              <div className="ov-empty" style={{ minHeight: 90 }}>
                <div className="t">{filter === 'open' ? 'No open issues on these devices' : 'Nothing to show'}</div>
              </div>
            ) : (
              <div className="ov-table-wrap">
                <table className="ov-table">
                  <thead><tr><th /><th>Issue</th><th>Device</th><th>Domain</th><th>Sev</th><th>Assigned to</th><th>Email</th><th>Status</th><th>Found</th><th /></tr></thead>
                  <tbody>
                    {rows.map(i => {
                      const st = STATE[i.state]; const C = CATEGORIES[i.domain]; const x = !!open[i.ticket_id];
                      return (
                        <React.Fragment key={i.ticket_id}>
                          <tr className="click" onClick={() => setOpen(o => ({ ...o, [i.ticket_id]: !x }))}>
                            <td>{x ? <ChevronDown size={14} /> : <ChevronRight size={14} />}</td>
                            <td><span className="strong">{i.title}</span>{i.occurrences > 1 && <span className="muted"> ×{i.occurrences}</span>}
                              <div className="muted mono" style={{ fontSize: 11 }}>{i.ticket_id}</div></td>
                            <td className="mono">{i.device_name}</td>
                            <td>{C ? <span className="cat" style={{ color: C.color }}><C.icon size={12} /> {i.domain}</span> : i.domain}</td>
                            <td className="mono">{i.severity}</td>
                            <td>{i.sent_to.length ? i.sent_to.map(p => <div key={p.email}>{p.name}<span className="muted"> · {p.role}</span></div>)
                              : i.assigned_to ? <div>{i.assigned_to}<div className="muted" style={{ fontSize: 11 }}>assigned by hand · no email</div></div>
                              : <span className="muted">nobody yet</span>}</td>
                            <td><MailCell m={i.mail} /></td>
                            <td><span className={`badge ${st.cls}`}>{st.label}</span></td>
                            <td className="muted">{timeAgo(i.created_at)}</td>
                            <td onClick={e => e.stopPropagation()}>
                              <div style={{ display: 'flex', gap: 6 }}>
                                {i.state !== 'resolved' && i.mail.status !== 'sent' && <button className="btn sm" disabled={busy === i.ticket_id} onClick={() => sendOne(i)}><Mail size={12} /> {i.mail.status === 'failed' ? 'Retry' : 'Send mail'}</button>}
                                {(i.state === 'awaiting' || i.state === 'escalated') && <button className="btn sm" onClick={() => ack(i)}><Check size={12} /> Acknowledge</button>}
                              </div>
                            </td>
                          </tr>
                          {x && (
                            <tr><td /><td colSpan={9} style={{ background: 'var(--navy3, transparent)' }}>
                              {i.description && <div style={{ marginBottom: 8 }}><b>Issue:</b> {i.description}</div>}
                              {i.mail.status !== 'sent' && i.mail.reason && <div style={{ marginBottom: 8, color: 'var(--amber)' }}>{i.mail.reason}</div>}
                              {i.acked_at && <div style={{ marginBottom: 8 }}><b>Acknowledged</b> by {i.acked_by} · {fmt(i.acked_at)}</div>}
                              <b>Emails sent for this issue</b>
                              {i.mails.filter(m => m.kind !== 'acknowledged').length === 0 ? <div className="muted">None on record.</div> : (
                                <table className="ov-table" style={{ marginTop: 6 }}>
                                  <thead><tr><th>When</th><th>What</th><th>From</th><th>To</th><th>Cc</th><th>Result</th></tr></thead>
                                  <tbody>
                                    {i.mails.filter(m => m.kind !== 'acknowledged').map((m, k) => (
                                      <tr key={k}>
                                        <td className="muted">{fmt(m.at)}</td><td>{m.label}</td>
                                        <td className="mono">{m.from || '—'}</td><td className="mono">{m.to.join(', ') || '—'}</td>
                                        <td className="mono">{m.cc.join(', ') || '—'}</td>
                                        <td>{m.ok ? <span className="badge green">Sent</span> : <span className="badge red" title={m.note}>Failed</span>}</td>
                                      </tr>
                                    ))}
                                  </tbody>
                                </table>
                              )}
                            </td></tr>
                          )}
                        </React.Fragment>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </>
        )}
      </div>
    </section>
  );
}
