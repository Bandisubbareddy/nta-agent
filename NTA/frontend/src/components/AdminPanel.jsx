import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  RefreshCw, UserPlus, KeyRound, Trash2, Search, Eye, EyeOff, Wand2, X, ShieldCheck, Users, Ban,
} from 'lucide-react';
import {
  listAuthUsers, createAuthUser, updateAuthUser, deleteAuthUser, getAudit, changePassword, setToken,
  getUsers, getRoles, addUser, updateUser, deleteUser,
} from '../utils/api';
import { toast } from './Toast';
import { useAuth } from '../utils/authContext';

const ROLES = ['viewer', 'operator', 'admin'];
const ROLE_HELP = {
  viewer: 'Read only',
  operator: 'Acknowledge, resolve, diagnose, poll, read-only CLI',
  admin: 'Everything, including devices, credentials, settings and Apply Fix',
};
const ROLE_BADGE = { viewer: 'gray', operator: 'blue', admin: 'purple' };
const MIN_PW = 10;
// Team data (Settings -> Users / Ownership) and dashboard logins, tied together:
//   team members (Hardware, Optical, Routing ...) -> operator   (work their tickets)
//   Manager = owner, Admin = escalation contact   -> admin      (full control)
const TEAM_FALLBACK = ['Hardware', 'Optical', 'Interface', 'Routing', 'Security', 'Config', 'Performance', 'Connectivity', 'Manager', 'Admin'];
const loginRoleFor = (teamRole) => (teamRole === 'Manager' || teamRole === 'Admin' ? 'admin' : 'operator');
const teamLabel = (r) => (r === 'Manager' ? 'Manager (owner)' : r === 'Admin' ? 'Admin (escalation)' : `${r} team`);
const EMPTY_MEMBER = { name: '', email: '', phone: '', role: 'Hardware', makeLogin: true, password: '' };
const EMPTY_FORM = { username: '', password: '', role: 'operator' };

const fmt = (iso) => (iso ? new Date(iso + (iso.endsWith('Z') ? '' : 'Z')).toLocaleString() : '—');

function genPassword() {
  const chars = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789!@#$%*-_';
  const buf = new Uint32Array(16);
  window.crypto.getRandomValues(buf);
  return Array.from(buf, (n) => chars[n % chars.length]).join('');
}

function PasswordInput({ value, onChange, autoComplete = 'new-password', placeholder, id }) {
  const [show, setShow] = useState(false);
  return (
    <div className="input-wrap">
      <input id={id} className="input" type={show ? 'text' : 'password'} autoComplete={autoComplete}
             placeholder={placeholder} value={value} onChange={(e) => onChange(e.target.value)} />
      <button type="button" onClick={() => setShow((s) => !s)} aria-label={show ? 'Hide password' : 'Show password'}>
        {show ? <EyeOff size={14} /> : <Eye size={14} />}
      </button>
    </div>
  );
}

function Modal({ title, sub, onClose, children, footer }) {
  useEffect(() => {
    const onKey = (e) => { if (e.key === 'Escape') onClose(); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);
  return (
    <div className="modal-backdrop" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="modal" role="dialog" aria-modal="true" aria-label={title}>
        <div className="modal-head">
          <div><div className="modal-title">{title}</div>{sub && <div className="modal-sub">{sub}</div>}</div>
          <button className="icon-btn" onClick={onClose} aria-label="Close"><X size={14} /></button>
        </div>
        <div className="modal-body">{children}</div>
        {footer && <div className="modal-foot">{footer}</div>}
      </div>
    </div>
  );
}

function AddUserModal({ onClose, onCreated, existing }) {
  const [form, setForm] = useState(EMPTY_FORM);
  const [another, setAnother] = useState(false);
  const [err, setErr] = useState('');
  const [saving, setSaving] = useState(false);
  const set = (k) => (v) => setForm((f) => ({ ...f, [k]: v }));

  const submit = async (e) => {
    e.preventDefault();
    const username = form.username.trim().toLowerCase();
    if (!/^[a-z0-9._@-]{3,64}$/.test(username)) return setErr('Username: 3–64 characters (letters, digits . _ @ -).');
    if (existing.has(username)) return setErr(`'${username}' already exists.`);
    if (form.password.length < MIN_PW) return setErr(`Password must be at least ${MIN_PW} characters.`);
    if (form.password.toLowerCase() === username) return setErr('Password must not be the same as the username.');
    setSaving(true); setErr('');
    try {
      await createAuthUser({ ...form, username });
      toast(`Account '${username}' created`, 'success');
      await onCreated();
      if (another) { setForm({ ...EMPTY_FORM, role: form.role }); document.getElementById('adm-new-user')?.focus(); }
      else onClose();
    } catch (ex) { setErr(ex.message || 'Could not create the account'); }
    finally { setSaving(false); }
  };

  return (
    <Modal title="Add user" sub="Create a sign-in account for the dashboard" onClose={onClose}
           footer={(
             <>
               <label className="adm-check"><input type="checkbox" checked={another} onChange={(e) => setAnother(e.target.checked)} /> Add another after saving</label>
               <span style={{ flex: 1 }} />
               <button type="button" className="btn" onClick={onClose}>Cancel</button>
               <button type="submit" form="adm-add-form" className="btn primary" disabled={saving || !form.username || !form.password}>
                 <UserPlus size={13} /> {saving ? 'Creating…' : 'Create account'}
               </button>
             </>
           )}>
      <form id="adm-add-form" onSubmit={submit} autoComplete="off">
        {err && <div className="form-error" role="alert">{err}</div>}
        <div className="field"><label htmlFor="adm-new-user">Username</label>
          <input id="adm-new-user" className="input" autoFocus autoComplete="off" value={form.username}
                 onChange={(e) => set('username')(e.target.value)} placeholder="e.g. rahul.k" /></div>
        <div className="field"><label htmlFor="adm-new-pw">Password</label>
          <PasswordInput id="adm-new-pw" value={form.password} onChange={set('password')} placeholder={`At least ${MIN_PW} characters`} />
          <div className="hint">
            <button type="button" className="adv-toggle" style={{ margin: 0 }}
                    onClick={() => set('password')(genPassword())}><Wand2 size={11} /> Generate a strong password</button>
          </div></div>
        <div className="field" style={{ marginBottom: 0 }}><label htmlFor="adm-new-role">Role</label>
          <select id="adm-new-role" className="input" value={form.role} onChange={(e) => set('role')(e.target.value)}>
            {ROLES.map((r) => <option key={r} value={r}>{r}</option>)}
          </select>
          <div className="hint">{ROLE_HELP[form.role]}</div></div>
      </form>
    </Modal>
  );
}

function ResetPasswordModal({ target, onClose, onDone }) {
  const [pw, setPw] = useState('');
  const [err, setErr] = useState('');
  const [saving, setSaving] = useState(false);
  const submit = async (e) => {
    e.preventDefault();
    if (pw.length < MIN_PW) return setErr(`Password must be at least ${MIN_PW} characters.`);
    setSaving(true); setErr('');
    try { await updateAuthUser(target.id, { password: pw }); toast(`Password reset for ${target.username}`, 'success'); await onDone(); onClose(); }
    catch (ex) { setErr(ex.message || 'Could not reset the password'); setSaving(false); }
  };
  return (
    <Modal title="Reset password" sub={target.username} onClose={onClose}
           footer={(<>
             <button type="button" className="btn" onClick={onClose}>Cancel</button>
             <button type="submit" form="adm-reset-form" className="btn primary" disabled={saving || !pw}>{saving ? 'Saving…' : 'Reset password'}</button>
           </>)}>
      <form id="adm-reset-form" onSubmit={submit}>
        {err && <div className="form-error" role="alert">{err}</div>}
        <div className="field" style={{ marginBottom: 0 }}><label>New password</label>
          <PasswordInput value={pw} onChange={setPw} placeholder={`At least ${MIN_PW} characters`} />
          <div className="hint">
            <button type="button" className="adv-toggle" style={{ margin: 0 }} onClick={() => setPw(genPassword())}><Wand2 size={11} /> Generate a strong password</button>
            {' '}· The user is signed out everywhere and must use the new password.
          </div></div>
      </form>
    </Modal>
  );
}


function AddMemberModal({ roles, emails, onClose, onCreated }) {
  const [f, setF] = useState(EMPTY_MEMBER);
  const [err, setErr] = useState('');
  const [saving, setSaving] = useState(false);
  const set = (k) => (v) => setF((x) => ({ ...x, [k]: v }));
  const loginRole = loginRoleFor(f.role);

  const submit = async (e) => {
    e.preventDefault();
    const email = f.email.trim().toLowerCase();
    if (!f.name.trim()) return setErr('Name is required.');
    if (!/^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$/.test(email)) return setErr('Enter a valid email address.');
    if (emails.has(email)) return setErr(`${email} is already added.`);
    if (f.makeLogin && f.password.length < MIN_PW) return setErr(`Password must be at least ${MIN_PW} characters.`);
    setSaving(true); setErr('');
    let member;
    try { member = await addUser({ username: f.name.trim(), email, phone: f.phone.trim(), role: f.role }); }
    catch (ex) { setErr(ex.message || 'Could not add the team member'); setSaving(false); return; }
    if (f.makeLogin) {
      try { await createAuthUser({ username: email, password: f.password, role: loginRole }); toast(`${member.username} added with ${loginRole} login`, 'success'); }
      catch (ex) { toast(`${member.username} added, but the login failed: ${ex.message}. Use "Create login" on their row.`, 'warning'); }
    } else toast(`${member.username} added`, 'success');
    await onCreated();
    onClose();
  };

  return (
    <Modal title="Add team member" sub="Gets tickets by team; can also sign in to the dashboard" onClose={onClose}
           footer={(<>
             <button type="button" className="btn" onClick={onClose}>Cancel</button>
             <button type="submit" form="adm-member-form" className="btn primary" disabled={saving || !f.name || !f.email}>
               <UserPlus size={13} /> {saving ? 'Adding…' : 'Add member'}</button>
           </>)}>
      <form id="adm-member-form" onSubmit={submit} autoComplete="off">
        {err && <div className="form-error" role="alert">{err}</div>}
        <div className="field"><label>Name</label>
          <input className="input" autoFocus value={f.name} onChange={(e) => set('name')(e.target.value)} placeholder="e.g. Rahul Kumar" /></div>
        <div className="field-row">
          <div className="field"><label>Email</label>
            <input className="input" type="email" value={f.email} onChange={(e) => set('email')(e.target.value)} placeholder="name@company.com" /></div>
          <div className="field"><label>Mobile (optional)</label>
            <input className="input" value={f.phone} onChange={(e) => set('phone')(e.target.value)} placeholder="+91…" /></div>
        </div>
        <div className="field"><label>Team / role</label>
          <select className="input" value={f.role} onChange={(e) => set('role')(e.target.value)}>
            {roles.map((r) => <option key={r} value={r}>{teamLabel(r)}</option>)}
          </select></div>
        <label className="adm-check" style={{ marginBottom: 10 }}>
          <input type="checkbox" checked={f.makeLogin} onChange={(e) => set('makeLogin')(e.target.checked)} />
          Create a dashboard login (sign-in = their email, access: <b>{loginRole}</b>)
        </label>
        {f.makeLogin && (
          <div className="field" style={{ marginBottom: 0 }}><label>Password</label>
            <PasswordInput value={f.password} onChange={set('password')} placeholder={`At least ${MIN_PW} characters`} />
            <div className="hint"><button type="button" className="adv-toggle" style={{ margin: 0 }} onClick={() => set('password')(genPassword())}><Wand2 size={11} /> Generate a strong password</button></div>
          </div>
        )}
      </form>
    </Modal>
  );
}

function LoginForMemberModal({ member, onClose, onDone }) {
  const [pw, setPw] = useState('');
  const [err, setErr] = useState('');
  const [saving, setSaving] = useState(false);
  const role = loginRoleFor(member.role);
  const submit = async (e) => {
    e.preventDefault();
    if (pw.length < MIN_PW) return setErr(`Password must be at least ${MIN_PW} characters.`);
    setSaving(true); setErr('');
    try { await createAuthUser({ username: member.email.toLowerCase(), password: pw, role }); toast(`Login created for ${member.username}`, 'success'); await onDone(); onClose(); }
    catch (ex) { setErr(ex.message || 'Could not create the login'); setSaving(false); }
  };
  return (
    <Modal title="Create dashboard login" sub={`${member.username} — signs in as ${member.email.toLowerCase()} (${role})`} onClose={onClose}
           footer={(<>
             <button type="button" className="btn" onClick={onClose}>Cancel</button>
             <button type="submit" form="adm-mlogin-form" className="btn primary" disabled={saving || !pw}>{saving ? 'Creating…' : 'Create login'}</button>
           </>)}>
      <form id="adm-mlogin-form" onSubmit={submit}>
        {err && <div className="form-error" role="alert">{err}</div>}
        <div className="field" style={{ marginBottom: 0 }}><label>Password</label>
          <PasswordInput value={pw} onChange={setPw} placeholder={`At least ${MIN_PW} characters`} />
          <div className="hint"><button type="button" className="adv-toggle" style={{ margin: 0 }} onClick={() => setPw(genPassword())}><Wand2 size={11} /> Generate a strong password</button></div>
        </div>
      </form>
    </Modal>
  );
}

function ConfirmDelete({ target, onClose, onConfirm, busy, note }) {
  return (
    <Modal title="Delete account" sub={target.username} onClose={onClose}
           footer={(<>
             <button className="btn" onClick={onClose}>Cancel</button>
             <button className="btn danger" disabled={busy} onClick={onConfirm}><Trash2 size={13} /> Delete</button>
           </>)}>
      <p style={{ fontSize: 13, color: 'var(--text2)', lineHeight: 1.5 }}>
        <b className="mono">{target.username}</b>{note || ' will no longer be able to sign in. This cannot be undone. Their past actions stay in the audit log.'}
      </p>
    </Modal>
  );
}

export default function AdminPanel() {
  const { user } = useAuth();
  const [users, setUsers] = useState([]);
  const [audit, setAudit] = useState([]);
  const [team, setTeam] = useState([]);
  const [teamRoles, setTeamRoles] = useState(TEAM_FALLBACK);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [q, setQ] = useState('');
  const [roleFilter, setRoleFilter] = useState('all');
  const [auditQ, setAuditQ] = useState('');
  const [modal, setModal] = useState(null);           // {type:'add'|'reset'|'delete', user?}
  const [pw, setPw] = useState({ current: '', next: '' });

  const load = useCallback(async () => {
    try {
      const [u, a, t, r] = await Promise.all([
        listAuthUsers(), getAudit(200),
        getUsers().catch(() => []), getRoles().catch(() => TEAM_FALLBACK),
      ]);
      setUsers(u); setAudit(a); setTeam(t); setTeamRoles(r);
    } catch (e) { toast(e.message, 'error'); }
    finally { setLoading(false); }
  }, []);
  useEffect(() => { load(); }, [load]);

  const run = async (fn, okMsg) => {
    setBusy(true);
    try { await fn(); if (okMsg) toast(okMsg, 'success'); await load(); }
    catch (e) { toast(e.message, 'error'); }
    finally { setBusy(false); }
  };

  const changeMine = (e) => {
    e.preventDefault();
    if (pw.next.length < MIN_PW) return toast(`New password must be at least ${MIN_PW} characters`, 'error');
    run(async () => {
      const r = await changePassword(pw.current, pw.next);
      if (r.token) setToken(r.token);
      setPw({ current: '', next: '' });
    }, 'Password changed');
  };

  const loginByEmail = useMemo(() => new Map(users.map((u) => [u.username, u])), [users]);
  const memberEmails = useMemo(() => new Set(team.map((m) => (m.email || '').toLowerCase())), [team]);
  const [tq, setTq] = useState('');
  const shownTeam = useMemo(() => {
    const s = tq.trim().toLowerCase();
    return s ? team.filter((m) => `${m.username} ${m.email} ${m.role}`.toLowerCase().includes(s)) : team;
  }, [team, tq]);
  const changeTeamRole = (m, role) => run(async () => {
    await updateUser(m.id, { role });
    const lg = loginByEmail.get((m.email || '').toLowerCase());
    if (lg && lg.role !== loginRoleFor(role)) await updateAuthUser(lg.id, { role: loginRoleFor(role) });
  }, 'Team role updated');

  const existing = useMemo(() => new Set(users.map((u) => u.username)), [users]);
  const stats = useMemo(() => ({
    total: users.length,
    admins: users.filter((u) => u.role === 'admin' && !u.disabled).length,
    team: team.length,
    disabled: users.filter((u) => u.disabled).length,
  }), [users, team.length]);

  const shown = useMemo(() => users.filter((u) =>
    (roleFilter === 'all' || u.role === roleFilter) && (!q || u.username.includes(q.trim().toLowerCase()))), [users, q, roleFilter]);
  const shownAudit = useMemo(() => {
    const s = auditQ.trim().toLowerCase();
    return s ? audit.filter((r) => `${r.username} ${r.ip} ${r.method} ${r.path} ${r.detail}`.toLowerCase().includes(s)) : audit;
  }, [audit, auditQ]);

  return (
    <div className="adm">
      <div className="adm-wrap">
        <div className="adm-top">
          <div>
            <h2>Administration</h2>
            <p>Manage who can sign in, what they can do, and review recent activity.</p>
          </div>
          <div className="adm-actions">
            <button className="btn" onClick={() => { setLoading(true); load(); }} disabled={busy}><RefreshCw size={13} /> Refresh</button>
            <button className="btn" onClick={() => setModal({ type: 'add' })}><KeyRound size={13} /> Add login</button>
            <button className="btn primary" onClick={() => setModal({ type: 'member' })}><UserPlus size={13} /> Add team member</button>
          </div>
        </div>

        <div className="adm-stats">
          <div className="adm-stat"><Users size={16} /><div><b>{stats.team}</b><span>Team members</span></div></div>
          <div className="adm-stat"><KeyRound size={16} /><div><b>{stats.total}</b><span>Logins</span></div></div>
          <div className="adm-stat"><ShieldCheck size={16} /><div><b>{stats.admins}</b><span>Active admins</span></div></div>
          <div className="adm-stat"><Ban size={16} /><div><b>{stats.disabled}</b><span>Disabled</span></div></div>
        </div>

        <section className="ov-card">
          <div className="ov-card-head">
            <div><h3>Team members</h3><p>Everyone tickets can be assigned to. Team members sign in as <b>operator</b>; Manager (owner) and Admin (escalation) as <b>admin</b>.</p></div>
            <div className="adm-tools"><div className="adm-search"><Search size={13} />
              <input className="input" placeholder="Search team" value={tq} onChange={(e) => setTq(e.target.value)} aria-label="Search team members" /></div></div>
          </div>
          <div className="ov-card-body">
            <div className="adm-scroll adm-scroll-users">
              <table className="adm-table">
                <thead><tr><th>Name</th><th>Email</th><th>Mobile</th><th>Team / role</th><th>Dashboard login</th><th className="r">Actions</th></tr></thead>
                <tbody>
                  {shownTeam.map((m) => {
                    const lg = loginByEmail.get((m.email || '').toLowerCase());
                    return (
                      <tr key={m.id}>
                        <td className="strong">{m.username}</td>
                        <td className="mono muted">{m.email}</td>
                        <td className="mono muted">{m.phone || '—'}</td>
                        <td>
                          <select className="input adm-team-role" value={m.role} disabled={busy}
                                  onChange={(e) => changeTeamRole(m, e.target.value)}>
                            {!teamRoles.includes(m.role) && <option value={m.role}>{m.role}</option>}
                            {teamRoles.map((r) => <option key={r} value={r}>{teamLabel(r)}</option>)}
                          </select>
                        </td>
                        <td>{lg
                          ? <span className={`badge ${lg.disabled ? 'red' : ROLE_BADGE[lg.role]}`}>{lg.disabled ? 'disabled' : lg.role}</span>
                          : <span className="badge gray">no login</span>}</td>
                        <td className="r">
                          <div className="adm-row-actions">
                            {!lg && <button className="btn sm" disabled={busy} onClick={() => setModal({ type: 'mlogin', user: m })}><KeyRound size={12} /> Create login</button>}
                            <button className="btn sm danger" disabled={busy} aria-label={`Remove ${m.username}`} onClick={() => setModal({ type: 'mdelete', user: m })}><Trash2 size={12} /></button>
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                  {!shownTeam.length && <tr><td colSpan={6} className="adm-empty">{loading ? 'Loading…' : 'No team members yet — use “Add team member”.'}</td></tr>}
                </tbody>
              </table>
            </div>
          </div>
        </section>

        <section className="ov-card">
          <div className="ov-card-head">
            <div><h3>Dashboard logins</h3><p>{shown.length} of {users.length} shown</p></div>
            <div className="adm-tools">
              <div className="adm-search"><Search size={13} />
                <input className="input" placeholder="Search username" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search accounts" /></div>
              <select className="input adm-filter" value={roleFilter} onChange={(e) => setRoleFilter(e.target.value)} aria-label="Filter by role">
                <option value="all">All roles</option>
                {ROLES.map((r) => <option key={r} value={r}>{r}</option>)}
              </select>
            </div>
          </div>
          <div className="ov-card-body">
            <div className="adm-scroll adm-scroll-users">
              <table className="adm-table">
                <thead><tr><th>User</th><th>Role</th><th>Last sign-in</th><th>Status</th><th className="r">Actions</th></tr></thead>
                <tbody>
                  {shown.map((u) => {
                    const me = u.username === user?.username;
                    return (
                      <tr key={u.id} className={u.disabled ? 'is-off' : ''}>
                        <td><span className="mono strong">{u.username}</span>{me && <span className="badge gray" style={{ marginLeft: 8 }}>you</span>}</td>
                        <td>
                          <select className="input adm-role" value={u.role} disabled={busy || me}
                                  title={me ? 'You cannot change your own role' : ''}
                                  onChange={(e) => run(() => updateAuthUser(u.id, { role: e.target.value }), 'Role updated')}>
                            {ROLES.map((r) => <option key={r} value={r}>{r}</option>)}
                          </select>
                        </td>
                        <td className="muted">{fmt(u.last_login)}</td>
                        <td><span className={`badge ${u.disabled ? 'red' : 'green'}`}>{u.disabled ? 'Disabled' : 'Active'}</span></td>
                        <td className="r">
                          <div className="adm-row-actions">
                            {!me && (
                              <button className="btn sm" disabled={busy}
                                      onClick={() => run(() => updateAuthUser(u.id, { disabled: !u.disabled }), u.disabled ? 'Account enabled' : 'Account disabled')}>
                                {u.disabled ? 'Enable' : 'Disable'}
                              </button>
                            )}
                            <button className="btn sm" disabled={busy} onClick={() => setModal({ type: 'reset', user: u })}><KeyRound size={12} /> Reset password</button>
                            {!me && <button className="btn sm danger" disabled={busy} aria-label={`Delete ${u.username}`} onClick={() => setModal({ type: 'delete', user: u })}><Trash2 size={12} /></button>}
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                  {!shown.length && <tr><td colSpan={5} className="adm-empty">{loading ? 'Loading…' : 'No accounts match.'}</td></tr>}
                </tbody>
              </table>
            </div>
            <div className="adm-legend">
              {ROLES.map((r) => <div key={r}><span className={`badge ${ROLE_BADGE[r]}`}>{r}</span> {ROLE_HELP[r]}</div>)}
            </div>
          </div>
        </section>

        <section className="ov-card">
          <div className="ov-card-head"><div><h3>Change my password</h3><p>You stay signed in on this browser; other sessions are signed out.</p></div></div>
          <form className="ov-card-body adm-pwform" onSubmit={changeMine}>
            <div className="field"><label>Current password</label>
              <PasswordInput value={pw.current} autoComplete="current-password" onChange={(v) => setPw({ ...pw, current: v })} /></div>
            <div className="field"><label>New password (min {MIN_PW})</label>
              <PasswordInput value={pw.next} onChange={(v) => setPw({ ...pw, next: v })} /></div>
            <div className="field"><button className="btn primary" type="submit" disabled={busy || !pw.current || !pw.next}>Change password</button></div>
          </form>
        </section>

        <section className="ov-card">
          <div className="ov-card-head">
            <div><h3>Audit log</h3><p>Last {audit.length} changes and sign-ins</p></div>
            <div className="adm-tools"><div className="adm-search"><Search size={13} />
              <input className="input" placeholder="Filter log" value={auditQ} onChange={(e) => setAuditQ(e.target.value)} aria-label="Filter audit log" /></div></div>
          </div>
          <div className="ov-card-body">
            <div className="adm-scroll adm-scroll-audit">
              <table className="adm-table">
                <thead><tr><th>When</th><th>Who</th><th>IP</th><th>Action</th><th>Result</th><th>Detail</th></tr></thead>
                <tbody>
                  {shownAudit.map((r) => (
                    <tr key={r.id}>
                      <td className="muted nowrap">{fmt(r.ts)}</td>
                      <td className="mono">{r.username || '—'}</td>
                      <td className="mono muted">{r.ip}</td>
                      <td className="mono nowrap">{r.method} {r.path}</td>
                      <td><span className={`badge ${r.status < 400 ? 'green' : r.status < 500 ? 'amber' : 'red'}`}>{r.status}</span></td>
                      <td className="muted">{r.detail}</td>
                    </tr>
                  ))}
                  {!shownAudit.length && <tr><td colSpan={6} className="adm-empty">Nothing recorded yet.</td></tr>}
                </tbody>
              </table>
            </div>
          </div>
        </section>
      </div>

      {modal?.type === 'add' && <AddUserModal existing={existing} onClose={() => setModal(null)} onCreated={load} />}
      {modal?.type === 'member' && <AddMemberModal roles={teamRoles} emails={memberEmails} onClose={() => setModal(null)} onCreated={load} />}
      {modal?.type === 'mlogin' && <LoginForMemberModal member={modal.user} onClose={() => setModal(null)} onDone={load} />}
      {modal?.type === 'mdelete' && (
        <ConfirmDelete target={{ username: modal.user.username }} busy={busy} onClose={() => setModal(null)}
                       note=" will be removed from the team and will no longer receive tickets. Their dashboard login (if any) is deleted too."
                       onConfirm={async () => {
                         const lg = loginByEmail.get((modal.user.email || '').toLowerCase());
                         await run(async () => { await deleteUser(modal.user.id); if (lg) await deleteAuthUser(lg.id); }, 'Team member removed');
                         setModal(null);
                       }} />
      )}
      {modal?.type === 'reset' && <ResetPasswordModal target={modal.user} onClose={() => setModal(null)} onDone={load} />}
      {modal?.type === 'delete' && (
        <ConfirmDelete target={modal.user} busy={busy} onClose={() => setModal(null)}
                       onConfirm={async () => { await run(() => deleteAuthUser(modal.user.id), 'Account deleted'); setModal(null); }} />
      )}
    </div>
  );
}
