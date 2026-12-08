import React, { useState, useEffect } from 'react';
import { getTicketForAlert, getUsers, shareTicket } from '../utils/api';
import { toast } from './Toast';
import { categorize } from '../utils/categories';

const EMAIL_RE = /^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$/;

function Detail({ label, children, wide }) {
  return (
    <div style={{ gridColumn: wide ? '1 / -1' : 'auto' }}>
      <div style={{ fontSize: 11, color: 'var(--text3)', marginBottom: 3 }}>{label}</div>
      <div style={{ fontSize: 13, color: 'var(--text1)', whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>{children}</div>
    </div>
  );
}

/**
 * Email the ticket behind an issue. Shows the complete ticket, lets the
 * operator tick which saved users (Settings -> Users) should get it, and
 * sends it to exactly those people.
 */
export default function ShareTicketModal({ alert, onClose, onOpenSettings }) {
  const [ticket, setTicket] = useState(null);
  const [users, setUsers]   = useState([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState('');
  const [picked, setPicked] = useState([]);       // user ids
  const [extra, setExtra]   = useState('');
  const [note, setNote]     = useState('');
  const [error, setError]   = useState('');
  const [sending, setSending] = useState(false);

  useEffect(() => {
    let live = true;
    Promise.all([getTicketForAlert(alert.id), getUsers()])
      .then(([t, u]) => { if (live) { setTicket(t); setUsers(u); } })
      .catch(e => { if (live) setLoadError(e.message || 'Could not load the ticket'); })
      .finally(() => { if (live) setLoading(false); });
    return () => { live = false; };
  }, [alert.id]);

  const toggle = (id) => { setPicked(p => p.includes(id) ? p.filter(x => x !== id) : [...p, id]); setError(''); };

  const send = async () => {
    const emails = users.filter(u => picked.includes(u.id)).map(u => u.email);
    const others = extra.split(/[\s,;]+/).map(e => e.trim()).filter(Boolean);
    const badOther = others.find(e => !EMAIL_RE.test(e));
    if (badOther) return setError(`"${badOther}" is not a valid email address`);
    const all = [...new Set([...emails, ...others])];
    if (all.length === 0) return setError('Select at least one person to send this ticket to');
    setSending(true); setError('');
    try {
      const res = await shareTicket(alert.id, all, note.trim());
      toast(`Ticket ${res.ticket_id} emailed to ${res.sent_to.join(', ')}`, 'success');
      onClose();
    } catch (e) {
      setError(e.message || 'Could not send email');
    } finally {
      setSending(false);
    }
  };

  const sevColor = { P1: 'var(--red2)', P2: 'var(--amber2)', P3: 'var(--green2)' }[ticket?.severity] || 'var(--text1)';
  const inputStyle = {
    width: '100%', boxSizing: 'border-box', padding: 8, background: 'var(--navy2)',
    border: '1px solid var(--border)', borderRadius: 8, color: 'var(--text1)',
    fontSize: 13, fontFamily: 'var(--font-sans)', outline: 'none',
  };

  return (
    <div onClick={onClose} style={{
      position: 'fixed', inset: 0, background: 'rgba(0,0,0,0.8)', zIndex: 1000,
      display: 'flex', alignItems: 'center', justifyContent: 'center',
    }}>
      <div onClick={e => e.stopPropagation()} style={{
        background: 'var(--navy3)', border: '1px solid var(--border)', borderRadius: 12,
        width: 640, maxWidth: '94vw', maxHeight: '88vh', display: 'flex', flexDirection: 'column',
        animation: 'fadeIn 0.2s ease',
      }}>
        <div style={{ padding: '16px 20px', borderBottom: '1px solid var(--border)', display: 'flex', justifyContent: 'space-between' }}>
          <div>
            <div style={{ fontSize: 14, fontWeight: 600, color: 'var(--text1)' }}>Email this ticket</div>
            <div style={{ fontSize: 13, color: 'var(--text2)', marginTop: 2 }}>
              Choose who should receive it. They get everything shown below.
            </div>
          </div>
          <button onClick={onClose} aria-label="Close" style={{ background: 'none', border: 'none', color: 'var(--text3)', cursor: 'pointer', fontSize: 18 }}>✕</button>
        </div>

        <div style={{ flex: 1, overflowY: 'auto', padding: '16px 20px', display: 'flex', flexDirection: 'column', gap: 16 }}>
          {loading && <div style={{ color: 'var(--text3)', fontSize: 13 }}>Loading ticket…</div>}
          {!loading && loadError && <div role="alert" style={{ color: 'var(--red2)', fontSize: 13 }}>{loadError}</div>}

          {ticket && (
            <>
              {/* Complete ticket details */}
              <div style={{ background: 'var(--navy2)', border: '1px solid var(--border)', borderRadius: 8, padding: 14 }}>
                <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 12, marginBottom: 12 }}>
                  <Detail label="Ticket"><span style={{ fontFamily: 'var(--font-mono)', color: 'var(--cyan)' }}>{ticket.id}</span></Detail>
                  <Detail label="Device">{ticket.device_name || '—'}</Detail>
                  <Detail label="Severity"><span style={{ color: sevColor, fontWeight: 700 }}>{ticket.severity}</span></Detail>
                  <Detail label="Status">{ticket.status}</Detail>
                  <Detail label="Opened" wide={false}>{ticket.created_at ? new Date(ticket.created_at + (ticket.created_at.endsWith('Z') ? '' : 'Z')).toLocaleString() : '—'}</Detail>
                  <Detail label="Issue type">{categorize(ticket)}</Detail>
                </div>
                <div style={{ display: 'grid', gap: 12 }}>
                  <Detail label="Issue" wide>{ticket.title}</Detail>
                  <Detail label="Details" wide>{ticket.description || '—'}</Detail>
                  <Detail label="Root cause analysis" wide>{ticket.rca_summary || 'Not diagnosed yet — click Diagnose first to include a root cause.'}</Detail>
                  {ticket.fix_applied && <Detail label="Fix / commands" wide>{ticket.fix_applied}</Detail>}
                </div>
              </div>

              {/* Recipients */}
              <div>
                <div style={{ fontSize: 12, color: 'var(--text2)', marginBottom: 6 }}>Send to</div>
                {users.length === 0 ? (
                  <div style={{
                    padding: 14, borderRadius: 8, fontSize: 13, color: 'var(--text2)',
                    border: '1px dashed var(--border2)', display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10,
                  }}>
                    <span>No users saved yet.</span>
                    {onOpenSettings && (
                      <button onClick={() => { onClose(); onOpenSettings(); }} style={{
                        padding: '4px 12px', borderRadius: 6, cursor: 'pointer', fontSize: 12, fontFamily: 'var(--font-sans)',
                        background: 'rgba(16,185,129,0.12)', border: '1px solid rgba(16,185,129,0.4)', color: 'var(--green)',
                      }}>Add users in Settings</button>
                    )}
                  </div>
                ) : (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 6, maxHeight: 190, overflowY: 'auto' }}>
                    {users.map(u => {
                      const on = picked.includes(u.id);
                      return (
                        <label key={u.id} style={{
                          display: 'flex', alignItems: 'center', gap: 10, padding: '8px 10px', borderRadius: 8, cursor: 'pointer',
                          background: on ? 'rgba(139,92,246,0.12)' : 'var(--navy2)',
                          border: `1px solid ${on ? 'rgba(139,92,246,0.5)' : 'var(--border)'}`,
                        }}>
                          <input type="checkbox" checked={on} onChange={() => toggle(u.id)} />
                          <span style={{ fontSize: 13, color: 'var(--text1)', minWidth: 110 }}>{u.username}</span>
                          <span style={{ fontSize: 12, color: 'var(--purple2)' }}>{u.role}</span>
                          <span style={{ fontSize: 12, color: 'var(--text2)', marginLeft: 'auto', fontFamily: 'var(--font-mono)' }}>{u.email}</span>
                        </label>
                      );
                    })}
                  </div>
                )}
              </div>

              <div>
                <label style={{ fontSize: 12, color: 'var(--text2)', display: 'block', marginBottom: 6 }}>
                  Another address (optional)
                </label>
                <input value={extra} onChange={e => { setExtra(e.target.value); setError(''); }}
                  placeholder="someone@company.com, another@company.com" style={inputStyle} />
              </div>

              <div>
                <label style={{ fontSize: 12, color: 'var(--text2)', display: 'block', marginBottom: 6 }}>Note (optional)</label>
                <textarea value={note} onChange={e => setNote(e.target.value)} rows={2} maxLength={500}
                  placeholder="e.g. Please check the uplink on RR1 before the maintenance window."
                  style={{ ...inputStyle, resize: 'vertical' }} />
              </div>

              {error && <div role="alert" style={{ fontSize: 13, color: 'var(--red2)' }}>{error}</div>}
            </>
          )}
        </div>

        <div style={{ padding: '12px 20px', borderTop: '1px solid var(--border)', display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
          <button onClick={onClose} style={{
            padding: '6px 14px', borderRadius: 6, cursor: 'pointer', fontSize: 13, fontFamily: 'var(--font-sans)',
            background: 'transparent', border: '1px solid var(--border)', color: 'var(--text2)',
          }}>Cancel</button>
          <button onClick={send} disabled={sending || !ticket} style={{
            padding: '6px 16px', borderRadius: 6, fontSize: 13, fontWeight: 600, fontFamily: 'var(--font-sans)',
            cursor: sending || !ticket ? 'not-allowed' : 'pointer', opacity: sending || !ticket ? 0.5 : 1,
            background: 'rgba(139,92,246,0.18)', border: '1px solid rgba(139,92,246,0.5)', color: 'var(--purple2)',
          }}>{sending ? 'Sending…' : 'Send ticket'}</button>
        </div>
      </div>
    </div>
  );
}
