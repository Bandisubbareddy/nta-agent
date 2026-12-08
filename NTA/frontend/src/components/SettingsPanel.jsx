import React, { useState, useEffect, useCallback, useMemo } from 'react';
import {
  getUsers, getRoles, addUser, deleteUser, updateUser, testUserSms,
  getSettings, updateSettings, getRules, updateRule,
  getNotificationStatus, sendTestNotification,
} from '../utils/api';
import { toast } from './Toast';

const EMAIL_RE = /^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$/;
const FALLBACK_ROLES = ['Hardware', 'Optical', 'Interface', 'Routing', 'Security', 'Config', 'Performance', 'Connectivity', 'Manager', 'Admin'];

const inputStyle = {
  width: '100%', boxSizing: 'border-box', padding: '9px 11px', fontSize: 13.5,
  background: 'var(--navy2)', border: '1px solid var(--border)', borderRadius: 8,
  color: 'var(--text1)', fontFamily: 'var(--font-sans)', outline: 'none',
};

function Section({ title, hint, action, children }) {
  return (
    <section style={{
      background: 'var(--navy3)', border: '1px solid var(--border)', borderRadius: 10,
      marginBottom: 16, overflow: 'hidden',
    }}>
      <div style={{
        padding: '14px 18px', borderBottom: '1px solid var(--border)',
        display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12,
      }}>
        <div>
          <div style={{ fontSize: 14, fontWeight: 600, color: 'var(--text1)' }}>{title}</div>
          {hint && <div style={{ fontSize: 13, color: 'var(--text2)', marginTop: 2 }}>{hint}</div>}
        </div>
        {action}
      </div>
      <div style={{ padding: '14px 18px' }}>{children}</div>
    </section>
  );
}

function AddUserModal({ roles, user, onClose, onAdded, onSaved }) {
  const isEdit = !!user;
  const initial = isEdit
    ? { username: user.username || '', email: user.email || '', phone: user.phone || '', role: user.role || roles[0] || 'Viewer' }
    : { username: '', email: '', phone: '', role: roles[0] || 'Viewer' };
  // an older user may hold a role that is no longer offered: keep it selectable so saving doesn't change it
  const roleChoices = roles.includes(initial.role) ? roles : [initial.role, ...roles];
  const [form, setForm] = useState(initial);
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);
  const set = (k) => (e) => { setForm(f => ({ ...f, [k]: e.target.value })); setError(''); };

  const submit = async () => {
    const username = form.username.trim();
    const email = form.email.trim();
    if (!username) return setError('Enter a username');
    if (!EMAIL_RE.test(email)) return setError('Enter a valid email address');
    setSaving(true);
    try {
      if (isEdit) {
        const patch = {};
        if (username !== initial.username) patch.username = username;
        if (email.toLowerCase() !== initial.email.toLowerCase()) patch.email = email;
        if (form.role !== initial.role) patch.role = form.role;
        if (form.phone.trim() !== initial.phone) patch.phone = form.phone.trim();
        if (!Object.keys(patch).length) { onClose(); return; }
        const updated = await updateUser(user.id, patch);
        toast(`${updated.username} updated`, 'success');
        onSaved(updated);
        onClose();
        return;
      }
      const created = await addUser({ username, email, phone: form.phone.trim(), role: form.role });
      toast(`${created.username} added`, 'success');
      onAdded(created);
      onClose();
    } catch (e) {
      setError(e.message || 'Could not add user');
    } finally {
      setSaving(false);
    }
  };

  const field = (label, node) => (
    <label style={{ display: 'block' }}>
      <span style={{ fontSize: 12, color: 'var(--text2)', display: 'block', marginBottom: 6 }}>{label}</span>
      {node}
    </label>
  );

  return (
    <div onClick={onClose} style={{
      position: 'fixed', inset: 0, background: 'rgba(0,0,0,0.8)', zIndex: 1000,
      display: 'flex', alignItems: 'center', justifyContent: 'center',
    }}>
      <div onClick={e => e.stopPropagation()} style={{
        background: 'var(--navy3)', border: '1px solid var(--border)', borderRadius: 12,
        width: 420, maxWidth: '92vw', animation: 'fadeIn 0.2s ease',
      }}>
        <div style={{ padding: '16px 20px', borderBottom: '1px solid var(--border)', display: 'flex', justifyContent: 'space-between' }}>
          <div style={{ fontSize: 14, fontWeight: 600, color: 'var(--text1)' }}>{isEdit ? `Edit user — ${user.username}` : 'Add user'}</div>
          <button onClick={onClose} aria-label="Close" style={{ background: 'none', border: 'none', color: 'var(--text3)', cursor: 'pointer', fontSize: 18 }}>✕</button>
        </div>
        <div style={{ padding: '16px 20px', display: 'flex', flexDirection: 'column', gap: 14 }}>
          {field('Username',
            <input autoFocus value={form.username} onChange={set('username')} maxLength={64}
              onKeyDown={e => e.key === 'Enter' && submit()} placeholder="e.g. Raja Kalluri" style={inputStyle} />)}
          {field('Email',
            <input type="email" value={form.email} onChange={set('email')}
              onKeyDown={e => e.key === 'Enter' && submit()} placeholder="name@company.com" style={inputStyle} />)}
          {field('Mobile — optional, adds SMS alerts',
            <input type="tel" value={form.phone} onChange={set('phone')}
              onKeyDown={e => e.key === 'Enter' && submit()} placeholder="+91 98765 43210" style={inputStyle} />)}
          {field('Role',
            <select value={form.role} onChange={set('role')} style={inputStyle}>
              {roleChoices.map(r => <option key={r} value={r}>{r}</option>)}
            </select>)}
          {error && <div role="alert" style={{ fontSize: 13, color: 'var(--red2)' }}>{error}</div>}
        </div>
        <div style={{ padding: '12px 20px', borderTop: '1px solid var(--border)', display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
          <button onClick={onClose} style={{
            padding: '6px 14px', borderRadius: 6, cursor: 'pointer', fontSize: 13, fontFamily: 'var(--font-sans)',
            background: 'transparent', border: '1px solid var(--border)', color: 'var(--text2)',
          }}>Cancel</button>
          <button onClick={submit} disabled={saving} style={{
            padding: '6px 16px', borderRadius: 6, fontSize: 13, fontWeight: 600, fontFamily: 'var(--font-sans)',
            cursor: saving ? 'not-allowed' : 'pointer', opacity: saving ? 0.6 : 1,
            background: 'rgba(16,185,129,0.15)', border: '1px solid rgba(16,185,129,0.45)', color: 'var(--green)',
          }}>{saving ? (isEdit ? 'Saving…' : 'Adding…') : (isEdit ? 'Save changes' : 'Add user')}</button>
        </div>
      </div>
    </div>
  );
}


const btn = (primary) => ({
  padding: '8px 16px', borderRadius: 8, fontSize: 13, fontWeight: 600, cursor: 'pointer',
  fontFamily: 'var(--font-sans)', whiteSpace: 'nowrap',
  background: primary ? 'var(--cyan)' : 'transparent',
  border: `1px solid ${primary ? 'var(--cyan)' : 'var(--border2)'}`,
  color: primary ? '#fff' : 'var(--text2)',
});

function Row({ label, hint, children }) {
  return (
    <div style={{
      display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 20,
      padding: '12px 0', borderBottom: '1px solid var(--border)',
    }}>
      <div style={{ minWidth: 0 }}>
        <div style={{ fontSize: 13.5, fontWeight: 500, color: 'var(--text1)' }}>{label}</div>
        {hint && <div style={{ fontSize: 12.5, color: 'var(--text2)', marginTop: 2, maxWidth: 460 }}>{hint}</div>}
      </div>
      <div style={{ flexShrink: 0 }}>{children}</div>
    </div>
  );
}

function Toggle({ checked, onChange, label }) {
  return (
    <button role="switch" aria-checked={checked} aria-label={label} onClick={() => onChange(!checked)} style={{
      width: 42, height: 24, borderRadius: 12, padding: 2, position: 'relative',
      background: checked ? 'var(--cyan)' : 'var(--navy6)', border: 'none', transition: 'background .15s',
    }}>
      <span style={{
        display: 'block', width: 20, height: 20, borderRadius: 10, background: '#fff',
        transform: `translateX(${checked ? 18 : 0}px)`, transition: 'transform .15s',
      }} />
    </button>
  );
}

// Tickets & de-duplication + notification severities (all live, no restart).
function AlertHandlingSection() {
  const [cfg, setCfg] = useState(null);
  const [draft, setDraft] = useState({});
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    getSettings().then(setCfg).catch(e => toast(e.message || 'Could not load settings', 'error'));
  }, []);
  if (!cfg) return <div style={{ color: 'var(--text3)', fontSize: 13 }}>Loading…</div>;

  const val = (k) => (k in draft ? draft[k] : cfg[k]);
  const setD = (k, v) => setDraft(d => ({ ...d, [k]: v }));
  const dirty = Object.keys(draft).length > 0;
  const minutes = (sec) => Math.round(sec / 60);
  const sevs = String(val('notify_severities')).split(',').filter(Boolean);
  const toggleSev = (p) => {
    const next = sevs.includes(p) ? sevs.filter(x => x !== p) : [...sevs, p];
    setD('notify_severities', next.sort().join(','));
  };

  const save = async () => {
    if (!sevs.length) return toast('Choose at least one severity to notify', 'error');
    setSaving(true);
    try {
      const updated = await updateSettings(draft);
      setCfg(updated); setDraft({});
      toast('Settings saved', 'success');
    } catch (e) {
      toast(e.message || 'Could not save settings', 'error');
    } finally { setSaving(false); }
  };

  const numInput = (k, min, max, unitDiv) => (
    <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
      <input type="number" min={min} max={max} value={minutes(val(k))}
        onChange={e => setD(k, Math.round(Number(e.target.value) * 60))}
        style={{ ...inputStyle, width: 84, textAlign: 'right' }} />
      <span style={{ fontSize: 12.5, color: 'var(--text2)' }}>minutes</span>
    </div>
  );

  return (
    <>
      <Row label="Reopen window"
        hint="If an issue is resolved and the same issue comes back within this time, the old ticket is reopened instead of creating a new one. Set 0 to always open a new ticket.">
        {numInput('reopen_window_seconds', 0, 10080)}
      </Row>
      <Row label="One ticket per alarm"
        hint="On: every alarm on the Alarms / Issues list gets its own ticket and its own assignee, so the Tickets tab always matches. Off: related alarms are grouped into one shared ticket (see Correlation window).">
        <Toggle checked={val('ticket_per_alarm') !== false} onChange={v => setD('ticket_per_alarm', v)} label="One ticket per alarm" />
      </Row>
      <Row label="Correlation window"
        hint="Only used when “One ticket per alarm” is off: related alerts on the same or a neighbouring device within this time of the last activity are grouped into one incident and one ticket.">
        {numInput('correlation_window_seconds', 1, 1440)}
      </Row>
      <Row label="Notify when a ticket reopens" hint="Send an email / Teams message when a recurring issue reopens a resolved ticket.">
        <Toggle checked={!!val('notify_on_reopen')} onChange={v => setD('notify_on_reopen', v)} label="Notify on reopen" />
      </Row>
      <Row label="Notify for severities" hint="Only tickets with these severities are emailed / posted to Teams.">
        <div style={{ display: 'flex', gap: 6 }}>
          {['P1', 'P2', 'P3', 'P4'].map(p => {
            const on = sevs.includes(p);
            return (
              <button key={p} onClick={() => toggleSev(p)} aria-pressed={on} style={{
                ...btn(false), padding: '5px 12px', fontSize: 12.5,
                background: on ? 'rgba(var(--accent-rgb),0.14)' : 'transparent',
                borderColor: on ? 'var(--cyan)' : 'var(--border2)', color: on ? 'var(--cyan)' : 'var(--text2)',
              }}>{p}</button>
            );
          })}
        </div>
      </Row>
      <Row label="Tickets tab opens on" hint="The status filter shown first when you open Tickets.">
        <select value={val('default_ticket_view')} onChange={e => setD('default_ticket_view', e.target.value)}
          style={{ ...inputStyle, width: 160 }}>
          <option value="all">All</option>
          <option value="open">Open</option>
          <option value="in-progress">In progress</option>
          <option value="resolved">Resolved</option>
        </select>
      </Row>
      <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, paddingTop: 14 }}>
        {dirty && <button onClick={() => setDraft({})} style={btn(false)}>Discard</button>}
        <button onClick={save} disabled={!dirty || saving} style={btn(true)}>{saving ? 'Saving…' : 'Save changes'}</button>
      </div>
    </>
  );
}

// Alert thresholds — backed by the existing /api/rules endpoints.
function ThresholdsSection() {
  const [rules, setRules] = useState(null);
  const [draft, setDraft] = useState({});
  const [savingId, setSavingId] = useState(null);

  useEffect(() => {
    getRules().then(setRules).catch(e => toast(e.message || 'Could not load thresholds', 'error'));
  }, []);
  if (!rules) return <div style={{ color: 'var(--text3)', fontSize: 13 }}>Loading…</div>;

  const save = async (r) => {
    const v = Number(draft[r.id]);
    if (!Number.isFinite(v) || v < 0) return toast('Enter a valid number', 'error');
    setSavingId(r.id);
    try {
      const updated = await updateRule(r.id, v);
      setRules(list => list.map(x => (x.id === r.id ? updated : x)));
      setDraft(d => { const n = { ...d }; delete n[r.id]; return n; });
      toast(`${r.label} threshold set to ${v}${r.unit}`, 'success');
    } catch (e) {
      toast(e.message || 'Could not update threshold', 'error');
    } finally { setSavingId(null); }
  };

  return rules.map(r => {
    const editing = r.id in draft;
    return (
      <Row key={r.id} label={r.label}
        hint={`Raises a ${r.severity} alert when the value is ${r.comparator === 'lte' ? 'at or below' : 'at or above'} the threshold.`}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
          <input type="number" value={editing ? draft[r.id] : r.threshold}
            onChange={e => setDraft(d => ({ ...d, [r.id]: e.target.value }))}
            style={{ ...inputStyle, width: 84, textAlign: 'right' }} />
          <span style={{ fontSize: 12.5, color: 'var(--text2)', width: 22 }}>{r.unit}</span>
          <button onClick={() => save(r)} disabled={!editing || savingId === r.id} style={{ ...btn(true), padding: '7px 14px' }}>
            {savingId === r.id ? 'Saving…' : 'Save'}
          </button>
        </div>
      </Row>
    );
  });
}

// Which channels are wired up + a test button.
function NotificationsSection() {
  const [status, setStatus] = useState(null);
  const [testing, setTesting] = useState(false);

  useEffect(() => {
    getNotificationStatus().then(setStatus).catch(() => setStatus({ error: true }));
  }, []);

  const test = async () => {
    setTesting(true);
    try {
      const r = await sendTestNotification();
      toast(r.message || 'Test notification sent', 'success');
    } catch (e) {
      toast(e.message || 'Test failed', 'error');
    } finally { setTesting(false); }
  };

  const chip = (name, on) => (
    <span key={name} style={{
      display: 'inline-flex', alignItems: 'center', gap: 7, fontSize: 12.5, fontWeight: 500,
      padding: '4px 11px', borderRadius: 14, border: '1px solid var(--border2)',
      color: on ? 'var(--green)' : 'var(--text3)', background: on ? 'rgba(47,203,134,0.10)' : 'transparent',
    }}>
      <span style={{ width: 7, height: 7, borderRadius: 4, background: on ? 'var(--green)' : 'var(--text3)' }} />
      {name} {on ? 'connected' : 'not set up'}
    </span>
  );

  if (!status) return <div style={{ color: 'var(--text3)', fontSize: 13 }}>Loading…</div>;
  const channels = status.channels || [];
  return (
    <>
      <Row label="Channels" hint="Set SMTP_*, TEAMS_WEBHOOK_URL and SMS_PROVIDER in backend/.env, then restart the backend. SMS goes to people who have a mobile number saved.">
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', justifyContent: 'flex-end' }}>
          {chip('Email', channels.includes('email'))}
          {chip('Teams', channels.includes('teams'))}
          {chip('SMS', !!status.sms)}
        </div>
      </Row>
      <Row label="Send a test notification" hint="Fires a sample ticket message on every connected channel.">
        <button onClick={test} disabled={testing || !channels.length} style={btn(false)}>
          {testing ? 'Sending…' : 'Send test'}
        </button>
      </Row>
    </>
  );
}

export default function SettingsPanel({ theme, setTheme }) {
  const [users, setUsers] = useState([]);
  const [roles, setRoles] = useState(FALLBACK_ROLES);
  const [loading, setLoading] = useState(true);
  const [adding, setAdding] = useState(false);
  const [editUser, setEditUser] = useState(null);     // the user whose name / email / role is being edited
  const [removing, setRemoving] = useState(null);
  const [editing, setEditing] = useState(null);        // { id, value } while a mobile number is being edited
  const [savingPhone, setSavingPhone] = useState(false);
  const [testingSms, setTestingSms] = useState(null);

  const load = useCallback(async () => {
    try {
      const [u, r] = await Promise.all([getUsers(), getRoles().catch(() => FALLBACK_ROLES)]);
      setUsers(u); setRoles(r);
    } catch (e) {
      toast(e.message || 'Could not load users', 'error');
    } finally {
      setLoading(false);
    }
  }, []);
  useEffect(() => { load(); }, [load]);

  // One block per role (= one team): every member of a role sits together, A-Z inside the block.
  // Order: the role list from the backend (teams first, then Manager / Admin), then any older roles.
  const groupedUsers = useMemo(() => {
    const byRole = {};
    users.forEach(u => { (byRole[u.role || 'No role'] = byRole[u.role || 'No role'] || []).push(u); });
    const known = roles.filter(r => byRole[r]);
    const extra = Object.keys(byRole).filter(r => !roles.includes(r)).sort();
    return [...known, ...extra].map(role => ({
      role,
      members: byRole[role].slice().sort((a, b) => a.username.localeCompare(b.username)),
    }));
  }, [users, roles]);

  const remove = async (user) => {
    if (!window.confirm(`Remove ${user.username} (${user.email})?`)) return;
    setRemoving(user.id);
    try {
      await deleteUser(user.id);
      setUsers(list => list.filter(u => u.id !== user.id));
      toast(`${user.username} removed`, 'success');
    } catch (e) {
      toast(e.message || 'Could not remove user', 'error');
    } finally {
      setRemoving(null);
    }
  };

  const savePhone = async (u) => {
    setSavingPhone(true);
    try {
      const nu = await updateUser(u.id, { phone: editing.value.trim() });
      setUsers(list => list.map(x => (x.id === u.id ? nu : x)));
      setEditing(null);
      toast(nu.phone ? `${u.username}'s mobile saved — alerts will also be sent by SMS` : `${u.username}'s mobile removed`, 'success');
    } catch (e) {
      toast(e.message || 'Could not save the number', 'error');
    } finally {
      setSavingPhone(false);
    }
  };

  const sendTestSms = async (u) => {
    setTestingSms(u.id);
    try {
      const r = await testUserSms(u.id);
      toast(`Test SMS sent to ${r.to}`, 'success');
    } catch (e) {
      toast(e.message || 'Could not send the test SMS', 'error');
    } finally {
      setTestingSms(null);
    }
  };

  const themeBtn = (value, label, swatch) => {
    const active = theme === value;
    return (
      <button key={value} onClick={() => setTheme(value)} aria-pressed={active} style={{
        display: 'flex', alignItems: 'center', gap: 10, padding: '10px 16px', borderRadius: 8,
        cursor: 'pointer', fontSize: 13, fontFamily: 'var(--font-sans)', fontWeight: 500,
        background: active ? 'rgba(var(--accent-rgb),0.12)' : 'var(--navy2)',
        border: `1px solid ${active ? 'var(--cyan)' : 'var(--border)'}`,
        color: active ? 'var(--cyan)' : 'var(--text2)',
      }}>
        <span style={{ width: 18, height: 18, borderRadius: 4, background: swatch, border: '1px solid var(--border2)' }} />
        {label}
      </button>
    );
  };

  return (
    <div style={{ height: '100%', overflowY: 'auto', padding: 20 }}>
      <div style={{ maxWidth: 860 }}>
        <Section title="Appearance" hint="Colour theme of the whole dashboard. Your choice is remembered on this browser.">
          <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
            {themeBtn('classic', 'Classic NOC', '#cfdff2')}
            {themeBtn('dark', 'Dark', '#0A0E1A')}
            {themeBtn('light', 'White', '#FFFFFF')}
          </div>
        </Section>

        <Section title="Tickets & duplicate handling"
          hint="Controls how the same issue raised again is treated — one ticket, counted, not a new ticket every time.">
          <AlertHandlingSection />
        </Section>

        <Section title="Alert thresholds" hint="When a metric crosses these values an alert and ticket are raised. Changes apply immediately.">
          <ThresholdsSection />
        </Section>

        <Section title="Notifications" hint="Where ticket emails and Teams messages go.">
          <NotificationsSection />
        </Section>

        <Section
          title="Users"
          hint="Give each person a role (Hardware, Security, Interface…). The role puts them in that team, and new tickets rotate through the team."
          action={
            <button onClick={() => setAdding(true)} style={{
              padding: '6px 14px', borderRadius: 6, cursor: 'pointer', fontSize: 13, fontWeight: 600,
              fontFamily: 'var(--font-sans)', background: 'rgba(16,185,129,0.12)',
              border: '1px solid rgba(16,185,129,0.4)', color: 'var(--green)', whiteSpace: 'nowrap',
            }}>+ Add user</button>
          }
        >
          {loading ? (
            <div style={{ color: 'var(--text3)', fontSize: 13 }}>Loading…</div>
          ) : users.length === 0 ? (
            <div style={{ color: 'var(--text3)', fontSize: 13, padding: '12px 0' }}>
              No users yet. Add the people who should receive tickets and choose their role.
            </div>
          ) : (
            <div style={{ overflowX: 'auto' }}>
              <table style={{ width: '100%', borderCollapse: 'collapse' }}>
                <thead>
                  <tr>
                    {['Username', 'Email', 'Mobile (SMS)', 'Role', ''].map(h => (
                      <th key={h} style={{
                        padding: '6px 10px', textAlign: 'left', fontSize: 12, fontWeight: 600, color: 'var(--text3)',
                        borderBottom: '1px solid var(--border)',
                      }}>{h}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {groupedUsers.map(g => (
                    <React.Fragment key={g.role}>
                    <tr>
                      <td colSpan={5} style={{
                        padding: '10px 10px 6px', fontSize: 12, fontWeight: 700, letterSpacing: 0.4,
                        color: 'var(--purple2)', background: 'rgba(139,92,246,0.07)', borderBottom: '1px solid var(--border)',
                      }}>
                        {g.role.toUpperCase()}{['Manager', 'Admin'].includes(g.role) ? '' : ' TEAM'}
                        <span style={{ marginLeft: 8, fontWeight: 500, color: 'var(--text3)', letterSpacing: 0 }}>
                          {g.members.length} member{g.members.length === 1 ? '' : 's'}
                          {['Manager', 'Admin'].includes(g.role) ? ' · owners / escalation contacts' : ' · tickets rotate between them'}
                        </span>
                      </td>
                    </tr>
                    {g.members.map(u => (
                    <tr key={u.id} style={{ borderBottom: '1px solid var(--border)' }}>
                      <td style={{ padding: '10px', fontSize: 13, color: 'var(--text1)' }}>{u.username}</td>
                      <td style={{ padding: '10px', fontSize: 13, color: 'var(--cyan)', fontFamily: 'var(--font-mono)' }}>{u.email}</td>
                      <td style={{ padding: '10px', fontSize: 13, whiteSpace: 'nowrap' }}>
                        {editing && editing.id === u.id ? (
                          <span style={{ display: 'inline-flex', gap: 6, alignItems: 'center' }}>
                            <input autoFocus type="tel" value={editing.value} placeholder="+91 98765 43210"
                              onChange={e => setEditing({ id: u.id, value: e.target.value })}
                              onKeyDown={e => { if (e.key === 'Enter') savePhone(u); if (e.key === 'Escape') setEditing(null); }}
                              style={{ ...inputStyle, width: 150, padding: '4px 8px' }} />
                            <button onClick={() => savePhone(u)} disabled={savingPhone} style={btn(true)}>Save</button>
                            <button onClick={() => setEditing(null)} style={btn(false)}>Cancel</button>
                          </span>
                        ) : (
                          <span style={{ display: 'inline-flex', gap: 8, alignItems: 'center' }}>
                            <span style={{ color: u.phone ? 'var(--text1)' : 'var(--text3)', fontFamily: 'var(--font-mono)' }}>{u.phone || '—'}</span>
                            <button onClick={() => setEditing({ id: u.id, value: u.phone || '' })} style={btn(false)}>{u.phone ? 'Edit' : 'Add'}</button>
                            {u.phone && <button onClick={() => sendTestSms(u)} disabled={testingSms === u.id} style={btn(false)}>
                              {testingSms === u.id ? 'Sending…' : 'Test SMS'}</button>}
                          </span>
                        )}
                      </td>
                      <td style={{ padding: '10px' }}>
                        <span style={{
                          fontSize: 12, padding: '2px 8px', borderRadius: 4,
                          background: 'rgba(139,92,246,0.15)', color: 'var(--purple2)',
                        }}>{u.role}</span>
                      </td>
                      <td style={{ padding: '10px', textAlign: 'right', whiteSpace: 'nowrap' }}>
                        <button onClick={() => setEditUser(u)} style={{
                          padding: '3px 9px', borderRadius: 5, fontSize: 12, fontFamily: 'var(--font-sans)', cursor: 'pointer',
                          marginRight: 6, background: 'rgba(59,130,246,0.1)', border: '1px solid rgba(59,130,246,0.4)', color: 'var(--cyan)',
                        }}>Edit</button>
                        <button onClick={() => remove(u)} disabled={removing === u.id} style={{
                          padding: '3px 9px', borderRadius: 5, fontSize: 12, fontFamily: 'var(--font-sans)',
                          cursor: removing === u.id ? 'not-allowed' : 'pointer', opacity: removing === u.id ? 0.4 : 1,
                          background: 'rgba(239,68,68,0.1)', border: '1px solid rgba(239,68,68,0.35)', color: 'var(--red2)',
                        }}>Remove</button>
                      </td>
                    </tr>
                    ))}
                    </React.Fragment>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Section>
      </div>

      {editUser && (
        <AddUserModal roles={roles} user={editUser} onClose={() => setEditUser(null)}
          onSaved={(nu) => setUsers(list => list.map(x => (x.id === nu.id ? nu : x))
            .sort((a, b) => a.username.localeCompare(b.username)))} />
      )}
      {adding && (
        <AddUserModal roles={roles} onClose={() => setAdding(false)}
          onAdded={(u) => setUsers(list => [...list, u].sort((a, b) => a.username.localeCompare(b.username)))} />
      )}
    </div>
  );
}
