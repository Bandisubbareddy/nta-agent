import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { UserPlus, Save, RotateCcw, Mail, ArrowRight, ShieldCheck, X, Check, Repeat } from 'lucide-react';
import {
  getOwnership, saveOwnership, previewRouting, sendRoutingTest, getRoutingLog, ackTicket,
  getRoles, addUser,
} from '../utils/api';
import { CATEGORIES, timeAgo } from '../utils/categories';
import { toast } from './Toast';
import OwnerReview from './OwnerReview';
import { useAuth } from '../utils/authContext';
import { useAutoRefresh } from '../utils/dashboardPrefs';

const SEVS = ['P1', 'P2', 'P3', 'P4'];
const SEV_NAME = { P1: 'Critical', P2: 'High', P3: 'Medium', P4: 'Low' };
// "Other" has no column: anything unclassified simply goes to the device owner.
const MATRIX_DOMAINS = ['Optical', 'Routing', 'Interface', 'Hardware', 'Security', 'Config', 'Performance', 'Connectivity'];
const FALLBACK_ROLES = ['Hardware', 'Optical', 'Interface', 'Routing', 'Security', 'Config', 'Performance', 'Connectivity', 'Manager', 'Admin'];

const first = (v) => (Array.isArray(v) ? v[0] : v) ?? '';

function toDraft(cfg) {
  const norm = (e, team = false) => ({
    owner: e?.owner ?? '', escalation: e?.escalation ?? '',
    // default entry: a domain is an ordered TEAM (array); per-device entry: one specialist
    domains: Object.fromEntries(Object.entries(e?.domains || {}).map(([k, v]) => [k, team ? (Array.isArray(v) ? v : [v]) : first(v)])),
  });
  return {
    policy: { rotate_teams: true, ...JSON.parse(JSON.stringify(cfg.policy)) },
    default: { ...norm(cfg.default), domains: {} },          // teams come from roles, not from a hand-made list
    devices: Object.fromEntries((cfg.devices_list || []).map(d => [d.id, { ...norm(cfg.devices?.[d.id]), domains: {} }])),
  };
}

function PersonSelect({ value, onChange, users, empty = '—', title }) {
  return (
    <select className="sel own-sel" value={value ?? ''} title={title}
      onChange={e => onChange(e.target.value === '' ? '' : Number(e.target.value))}>
      <option value="">{empty}</option>
      {users.map(u => <option key={u.id} value={u.id}>{u.username}</option>)}
    </select>
  );
}

function AddPersonModal({ onClose, onAdded }) {
  const [roles, setRoles] = useState(FALLBACK_ROLES);
  const [f, setF] = useState({ username: '', email: '', phone: '', role: 'Hardware' });
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState('');
  useEffect(() => { getRoles().then(setRoles).catch(() => {}); }, []);
  const set = (k) => (e) => setF(p => ({ ...p, [k]: e.target.value }));
  const submit = async (e) => {
    e.preventDefault(); setSaving(true); setErr('');
    try { const u = await addUser(f); toast(`${u.username} added`, 'success'); onAdded(u); }
    catch (ex) { setErr(ex.message || 'Could not add person'); }
    finally { setSaving(false); }
  };
  return (
    <div className="modal-backdrop" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <form className="modal" style={{ width: 'min(460px, 94vw)' }} onSubmit={submit}>
        <div className="modal-head">
          <div><div className="modal-title">Add a person</div>
            <div className="modal-sub">A person’s role puts them in that team automatically.</div></div>
          <button type="button" className="ov-tool" onClick={onClose} aria-label="Close"><X size={16} /></button>
        </div>
        <div className="modal-body" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          <label className="fld"><span>Name</span><input className="input" required maxLength={64} autoFocus value={f.username} onChange={set('username')} /></label>
          <label className="fld"><span>Email</span><input className="input" type="email" required value={f.email} onChange={set('email')} /></label>
          <label className="fld"><span>Mobile — optional, adds SMS alerts</span><input className="input" type="tel" placeholder="+91 98765 43210" value={f.phone} onChange={set('phone')} /></label>
          <label className="fld"><span>Role — decides which team they join</span>
            <select className="sel" value={f.role} onChange={set('role')}>{roles.map(r => <option key={r}>{r}</option>)}</select></label>
          <div className="topo-hint">Someone with the <b>{f.role}</b> role {['Manager', 'Admin'].includes(f.role) ? 'is not in a team — pick them as a device owner or escalation contact.' : 'joins the ' + f.role + ' team and takes turns on ' + f.role.toLowerCase() + ' tickets.'}</div>
          {err && <div style={{ color: 'var(--red)', fontSize: 13 }}>{err}</div>}
        </div>
        <div className="modal-foot">
          <button type="button" className="btn sm" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn sm primary" disabled={saving}>{saving ? 'Adding…' : 'Add person'}</button>
        </div>
      </form>
    </div>
  );
}

function statusOf(r) {
  if (r.resolved_at || r.ticket_status === 'resolved') return { label: 'Resolved', cls: 'green' };
  if (r.acked_at) return { label: `Acknowledged${r.acked_by ? ` · ${r.acked_by}` : ''}`, cls: 'green' };
  if (r.level >= 2) return { label: 'Escalated L2', cls: 'red' };
  if (r.level === 1) return { label: 'Escalated L1 → owner', cls: 'amber' };
  return { label: 'Awaiting acknowledge', cls: 'gray' };
}

export default function OwnershipPanel() {
  const { user: authUser } = useAuth();
  const isAdmin = authUser?.role === 'admin';       // owner-wide review spans every team
  const [data, setData] = useState(null);
  const [draft, setDraft] = useState(null);
  const [dirty, setDirty] = useState(false);
  const [saving, setSaving] = useState(false);
  const [adding, setAdding] = useState(false);
  const [routing, setRouting] = useState([]);
  const [pv, setPv] = useState({ device_id: '', domain: 'Optical', severity: 'P1' });
  const [preview, setPreview] = useState(null);
  const [testing, setTesting] = useState(false);

  const load = useCallback(async () => {
    try {
      const d = await getOwnership();
      setData(d); setDraft(toDraft(d)); setDirty(false);
      setPv(p => ({ ...p, device_id: p.device_id || d.devices_list?.[0]?.id || '' }));
    } catch (e) { toast(e.message || 'Could not load ownership', 'error'); }
  }, []);
  const loadRouting = useCallback(() => getRoutingLog().then(setRouting).catch(() => {}), []);
  useEffect(() => { load(); loadRouting(); }, [load, loadRouting]);
  useAutoRefresh(loadRouting);

  const users = useMemo(() => data?.users || [], [data]);

  const edit = (fn) => { setDraft(d => { const n = JSON.parse(JSON.stringify(d)); fn(n); return n; }); setDirty(true); };
  const setEntry = (scope, patch) => edit(n => { const e = scope === 'default' ? n.default : n.devices[scope]; Object.assign(e, patch); });
  const setPolicy = (patch) => edit(n => Object.assign(n.policy, patch));

  const save = async () => {
    setSaving(true);
    try {
      const clean = (e) => ({ owner: e.owner || null, escalation: e.escalation || null,
        domains: Object.fromEntries(Object.entries(e.domains).filter(([, v]) => v !== '' && v != null && !(Array.isArray(v) && !v.length))) });
      await saveOwnership({
        policy: draft.policy, default: clean(draft.default),
        devices: Object.fromEntries(Object.entries(draft.devices).map(([id, e]) => [id, clean(e)])),
      });
      toast('Ownership saved — new tickets will be routed with these rules', 'success');
      await load(); refreshPreview();
    } catch (e) { toast(e.message || 'Could not save', 'error'); }
    finally { setSaving(false); }
  };

  const refreshPreview = useCallback(() => {
    if (!pv.device_id) return;
    previewRouting(pv).then(setPreview).catch(() => setPreview(null));
  }, [pv]);
  useEffect(() => { if (!dirty) refreshPreview(); }, [refreshPreview, dirty, data]);

  const sendTest = async () => {
    setTesting(true);
    try {
      const r = await sendRoutingTest(pv);
      toast(`Test email sent to ${[...r.to, ...r.cc].join(', ')}`, 'success');
    } catch (e) { toast(e.message || 'Could not send test email', 'error'); }
    finally { setTesting(false); }
  };

  const ack = async (r) => {
    try { await ackTicket(r.ticket_id); toast(`${r.ticket_id} acknowledged`, 'success'); loadRouting(); }
    catch (e) { toast(e.message || 'Could not acknowledge', 'error'); }
  };

  if (!draft || !data) return <div className="ov-page"><div className="ov-empty"><div className="t">Loading…</div></div></div>;
  const pol = draft.policy;
  const noOne = users.length === 0;
  const P1 = pol.ack_minutes.P1;

  const teamOf = (dom) => users.filter(u => u.role === dom).sort((x, y) => x.id - y.id);   // same order the backend rotates in
  // The line for one domain: everyone with that role, who is next, who comes after.
  // Hidden while editing (the pointer belongs to the saved rules).
  const TeamRow = ({ dom }) => {
    const members = teamOf(dom);
    const nextId = !dirty && members.length > 1 ? data.next_in_line?.[dom] : null;
    const C = CATEGORIES[dom];
    return (
      <div className="own-team">
        <div className="own-team-dom" style={{ color: C?.color }}>{C && <C.icon size={13} />} {dom}</div>
        <div className="own-team-line">
          {members.length === 0 && <span className="muted">No one has the {dom} role yet — these issues go to the device owner</span>}
          {members.map((u, i) => (
            <React.Fragment key={u.id}>
              {i > 0 && <ArrowRight size={12} className="own-arrow" />}
              <span className={`own-chip ro${u.id === nextId ? ' next' : ''}`} title={u.phone ? `${u.email} · ${u.phone}` : u.email}>
                <b>{i + 1}</b>{u.username}{u.id === nextId && <em>next</em>}
              </span>
            </React.Fragment>
          ))}
          {members.length > 1 && pol.rotate_teams && <span className="own-loop" title="After the last person it starts again from the first"><Repeat size={12} /> then back to {members[0].username}</span>}
        </div>
        <span className="muted" style={{ fontSize: 12, textAlign: 'right' }}>{members.length} member{members.length === 1 ? '' : 's'}</span>
      </div>
    );
  };

  return (
    <div className="ov-page" style={{ paddingBottom: dirty ? 70 : undefined }}>
      <div className="ov-title">
        <div>
          <h2>Ownership &amp; escalation</h2>
          <p>Each kind of issue goes to its domain team (for example all hardware engineers), one engineer at a time in a line. The device owner is kept informed and only pulled in if nobody picks it up.</p>
        </div>
        <button className="btn sm primary" onClick={() => setAdding(true)}><UserPlus size={13} /> Add person</button>
      </div>

      {/* how it works, using the live numbers from the policy */}
      <div className="own-flow">
        <div className="own-step"><b>1 · Issue → ticket</b><span>classified into a domain (optical, routing, security…)</span></div>
        <ArrowRight size={16} className="own-arrow" />
        <div className="own-step"><b>2 · Next person in the role’s team emailed</b><span>{pol.rotate_teams ? 'the domain team takes turns — one person per ticket, then back to the first' : 'everyone in the domain team'}, with a one-click Acknowledge</span></div>
        <ArrowRight size={16} className="own-arrow" />
        <div className="own-step"><b>3 · Device owner informed</b><span>the owner of that device gets their own email: which issue, and who it was assigned to ({pol.cc_owner_severities.length ? pol.cc_owner_severities.join(', ') : 'no severities'}); steps in if nobody acknowledges</span></div>
        <ArrowRight size={16} className="own-arrow" />
        <div className="own-step warn"><b>4 · Not acknowledged in {P1} min (P1)</b><span>owner is asked to act (L1)</span></div>
        <ArrowRight size={16} className="own-arrow" />
        <div className="own-step crit"><b>5 · Still nothing after ×{pol.second_escalation_multiplier}</b><span>escalation contact is told (L2)</span></div>
      </div>

      {noOne && (
        <div className="own-banner">No people yet. Click <b>Add person</b> to add your owners and engineers, then their role will place them in a team below. Until an owner or specialist is set for a device, its emails keep going to the single SMTP_TO list.</div>
      )}

      {/* ── domain teams: the line ── */}
      <section className="ov-card">
        <header className="ov-card-head">
          <div><h3>Domain teams</h3>
            <p>Teams are built from people’s <b>roles</b> — add a user with the role Security, Hardware, Interface… and they join that team. {pol.rotate_teams
              ? 'Each new ticket is emailed to the next person in the team; after the last person it starts again from the first. The same ticket stays with the same person.'
              : 'Every new ticket is emailed to the whole team at once.'}</p></div>
          <button className="btn sm" style={{ whiteSpace: 'nowrap' }} onClick={() => setAdding(true)}><UserPlus size={13} /> Add person</button>
        </header>
        <div className="ov-card-body" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
          {MATRIX_DOMAINS.map(dom => <TeamRow key={dom} dom={dom} />)}
        </div>
      </section>

      {/* ── matrix ── */}
      <section className="ov-card">
        <header className="ov-card-head">
          <div><h3>Device owners</h3>
            <p>Pick the owner of each device — the same person for all devices, or a different one per device. Issues are never pinned to one engineer: a hardware issue on any device goes to the next person in the Hardware team above. The owner is emailed separately, telling them which issue it is and who it was assigned to, and is asked to act if that person doesn’t acknowledge in time.</p></div>
        </header>
        <div className="ov-card-body">
          <div className="ov-table-wrap">
            <table className="ov-table own-table">
              <thead>
                <tr>
                  <th>Device</th><th>Owner</th><th>Escalation contact</th>
                </tr>
              </thead>
              <tbody>
                <tr className="own-default">
                  <td><b>Default</b><div className="sub">all other devices</div></td>
                  <td><PersonSelect users={users} value={draft.default.owner} onChange={v => setEntry('default', { owner: v })} /></td>
                  <td><PersonSelect users={users} value={draft.default.escalation} onChange={v => setEntry('default', { escalation: v })} /></td>
                </tr>
                {data.devices_list.map(d => (
                  <tr key={d.id}>
                    <td><span className="mono strong">{d.name}</span><div className="sub mono">{d.ip}</div></td>
                    <td><PersonSelect users={users} value={draft.devices[d.id].owner} onChange={v => setEntry(d.id, { owner: v })} empty="default" /></td>
                    <td><PersonSelect users={users} value={draft.devices[d.id].escalation} onChange={v => setEntry(d.id, { escalation: v })} empty="default" /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </section>

      <div className="ov-grid g-6-6">
        {/* ── policy ── */}
        <section className="ov-card">
          <header className="ov-card-head"><div><h3>Escalation policy</h3><p>How fast someone must pick a ticket up, per severity</p></div></header>
          <div className="ov-card-body" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
            <label className="own-check"><input type="checkbox" checked={pol.rotate_teams} onChange={e => setPolicy({ rotate_teams: e.target.checked })} />
              Take turns inside each domain team (one engineer per ticket, then back to the first)</label>
            <div>
              <div className="tb-field" style={{ marginBottom: 6 }}><span>Acknowledge within (minutes)</span></div>
              <div className="own-sla">
                {SEVS.map(s => (
                  <label key={s} className="fld"><span>{s} · {SEV_NAME[s]}</span>
                    <input className="input mono" type="number" min="1" max="10080" value={pol.ack_minutes[s]}
                      onChange={e => setPolicy({ ack_minutes: { ...pol.ack_minutes, [s]: e.target.value } })} /></label>
                ))}
              </div>
            </div>
            <div>
              <div className="tb-field" style={{ marginBottom: 6 }}><span>Tell the device owner (FYI) about</span></div>
              <div style={{ display: 'flex', gap: 14 }}>
                {SEVS.map(s => (
                  <label key={s} className="own-check">
                    <input type="checkbox" checked={pol.cc_owner_severities.includes(s)}
                      onChange={e => setPolicy({ cc_owner_severities: e.target.checked ? [...pol.cc_owner_severities, s] : pol.cc_owner_severities.filter(x => x !== s) })} />
                    {s}
                  </label>
                ))}
              </div>
            </div>
            <label className="own-check"><input type="checkbox" checked={pol.escalate_to_owner} onChange={e => setPolicy({ escalate_to_owner: e.target.checked })} />
              Ask the owner to act when nobody acknowledges in time (L1)</label>
            <label className="fld" style={{ flexDirection: 'row', alignItems: 'center', gap: 10 }}>
              <span>Then tell the escalation contact after</span>
              <input className="input mono" type="number" min="1" max="10" step="0.5" style={{ width: 80 }} value={pol.second_escalation_multiplier}
                onChange={e => setPolicy({ second_escalation_multiplier: e.target.value })} />
              <span>× the acknowledge time (L2)</span></label>
            <label className="own-check"><input type="checkbox" checked={pol.notify_resolution} onChange={e => setPolicy({ notify_resolution: e.target.checked })} />
              Email the same people when the ticket is resolved</label>
            <div className="topo-hint">Acknowledge links in the emails point to <span className="mono">{data.public_url}</span>. Set <code>PUBLIC_URL</code> in <code>backend/.env</code> to the address your team can reach. Only severities allowed in Settings → Alert handling are emailed at all (default P1, P2).</div>
          </div>
        </section>

        {/* ── preview ── */}
        <section className="ov-card">
          <header className="ov-card-head"><div><h3>Check the routing</h3><p>See exactly who would be told, and when</p></div></header>
          <div className="ov-card-body" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
            <div className="topo-form">
              <select className="sel" value={pv.device_id} onChange={e => setPv(p => ({ ...p, device_id: e.target.value }))}>
                {data.devices_list.map(d => <option key={d.id} value={d.id}>{d.name}</option>)}
              </select>
              <select className="sel" value={pv.domain} onChange={e => setPv(p => ({ ...p, domain: e.target.value }))}>
                {Object.entries(data.domains).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
              </select>
              <select className="sel" value={pv.severity} onChange={e => setPv(p => ({ ...p, severity: e.target.value }))}>
                {SEVS.map(s => <option key={s} value={s}>{s} · {SEV_NAME[s]}</option>)}
              </select>
            </div>
            {dirty && <div className="topo-hint">Save your changes first — this shows the saved rules.</div>}
            {preview && (
              <ol className="own-chain">
                <li><b>{preview.rotating ? 'Next ticket' : 'Now'}</b> → {preview.to.length ? preview.to.map(u => `${u.username} <${u.email}>`).join(', ') : <span className="muted">nobody configured — falls back to the SMTP_TO list</span>}
                  {preview.source && <span className="badge gray" style={{ marginLeft: 6 }}>{preview.source}</span>}</li>
                {preview.rotating && <li><b>Then the line continues</b> → {(() => { const i = preview.team.findIndex(u => u.id === preview.to[0].id);
                  return [...preview.team.slice(i + 1), ...preview.team.slice(0, i + 1)].map(u => u.username).join(' → '); })()} <span className="muted">(then repeats)</span></li>}
                {preview.cc.length > 0 && <li><b>Owner informed</b> → {preview.cc.map(u => u.username).join(', ')} <span className="muted">(told which issue and who it was assigned to)</span></li>}
                {preview.escalate_to_owner && preview.owner && !preview.to.some(u => u.id === preview.owner.id) &&
                  <li><b>After {preview.sla_minutes} min, not acknowledged</b> → {preview.owner.username} (owner) is asked to act</li>}
                {preview.escalation && <li><b>After {preview.sla2_minutes} min</b> → {preview.escalation.username} (escalation contact)</li>}
              </ol>
            )}
            <div><button className="btn sm" onClick={sendTest} disabled={testing || dirty || !preview?.to?.length}><Mail size={13} /> {testing ? 'Sending…' : 'Send a test email'}</button></div>
          </div>
        </section>
      </div>

      {isAdmin && <OwnerReview />}

      {/* ── recent routing ── */}
      <section className="ov-card">
        <header className="ov-card-head"><div><h3>Recent tickets — who was told</h3><p>Live view of routing and escalation</p></div></header>
        <div className="ov-card-body">
          {routing.length === 0 ? (
            <div className="ov-empty" style={{ minHeight: 100 }}><ShieldCheck size={22} style={{ color: 'var(--text3)' }} />
              <div className="t">Nothing routed yet</div><div className="s">Tickets appear here once an issue is assigned to an engineer.</div></div>
          ) : (
            <div className="ov-table-wrap">
              <table className="ov-table">
                <thead><tr><th>Ticket</th><th>Device</th><th>Domain</th><th>Sev</th><th>Told</th><th>Status</th><th>Opened</th><th /></tr></thead>
                <tbody>
                  {routing.map(r => {
                    const st = statusOf(r); const C = CATEGORIES[r.domain];
                    const waiting = st.label.startsWith('Awaiting') || st.label.startsWith('Escalated');
                    return (
                      <tr key={r.ticket_id}>
                        <td className="mono strong">{r.ticket_id}</td>
                        <td className="mono">{r.device_name}</td>
                        <td>{C ? <span className="cat" style={{ color: C.color }}><C.icon size={12} /> {r.domain}</span> : r.domain}</td>
                        <td><span className="mono">{r.severity}</span></td>
                        <td>{r.to.join(', ')}{r.cc?.length ? <span className="muted"> · cc {r.cc.join(', ')}</span> : null}</td>
                        <td><span className={`badge ${st.cls}`}>{st.label}</span></td>
                        <td className="muted">{timeAgo(r.created_at)}</td>
                        <td>{waiting && r.ticket_status !== 'resolved' && <button className="btn sm" onClick={() => ack(r)}><Check size={12} /> Acknowledge</button>}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </section>

      {dirty && (
        <div className="own-savebar">
          <span>You have unsaved changes</span>
          <button className="btn sm" onClick={load} disabled={saving}><RotateCcw size={13} /> Discard</button>
          <button className="btn sm primary" onClick={save} disabled={saving}><Save size={13} /> {saving ? 'Saving…' : 'Save ownership'}</button>
        </div>
      )}
      {adding && <AddPersonModal onClose={() => setAdding(false)} onAdded={() => { setAdding(false); load(); }} />}
    </div>
  );
}
