import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Cable, RefreshCw, Plus, Trash2, X, MapPin, AlertTriangle, ChevronDown, ChevronUp, FlaskConical, Activity,
} from 'lucide-react';
import { getOptical, pollOptical, addOtdrResult, deleteOtdrResult, simulateOptical, diagnoseOptical } from '../utils/api';
import { timeAgo } from '../utils/categories';
import { toast } from './Toast';
import { useAutoRefresh } from '../utils/dashboardPrefs';

const STATUS = {
  ok:         { label: 'Healthy',  color: 'var(--green)', cls: 'green' },
  warn:       { label: 'Warning',  color: 'var(--amber)', cls: 'amber' },
  crit:       { label: 'Critical', color: 'var(--red)',   cls: 'red' },
  'no-light': { label: 'No light', color: 'var(--red)',   cls: 'red' },
  na:         { label: 'Not in use', color: 'var(--text3)', cls: 'gray' },
};
const OTDR_STATUS = {
  pass:     { label: 'Pass',     color: 'var(--green)', cls: 'green' },
  degraded: { label: 'Degraded', color: 'var(--amber)', cls: 'amber' },
  fail:     { label: 'Fail',     color: 'var(--red)',   cls: 'red' },
};
const EVENT_TYPES = ['splice', 'connector', 'bend', 'break', 'end'];

const fmt = (v, unit, d = 1) => (v == null ? '—' : `${Number(v).toFixed(d)} ${unit}`);

function Sparkline({ values, color }) {
  if (!values || values.length < 2) return <span className="muted">—</span>;
  const w = 84, h = 22, min = Math.min(...values), max = Math.max(...values), span = max - min || 1;
  const pts = values.map((v, i) => `${(i / (values.length - 1)) * w},${h - 2 - ((v - min) / span) * (h - 4)}`).join(' ');
  return (
    <svg width={w} height={h} aria-label="Rx power trend">
      <polyline points={pts} fill="none" stroke={color} strokeWidth="1.6" strokeLinejoin="round" strokeLinecap="round" />
    </svg>
  );
}

function RxBar({ rx, color }) {
  if (rx == null) return <span className="muted">—</span>;
  const pct = Math.max(0, Math.min(100, ((rx + 40) / 40) * 100));
  return (
    <div className="mcell">
      <div className="mbar"><i style={{ width: `${pct}%`, background: color }} /></div>
      <span className="mono" style={{ width: 62 }}>{rx <= -40 ? 'no light' : `${rx.toFixed(1)} dBm`}</span>
    </div>
  );
}

/** OTDR-style trace: distance on X, cumulative loss going DOWN on Y. Events are dots; a break is a red line. */
function OtdrTrace({ r }) {
  const W = 620, H = 150, padL = 34, padR = 12, padT = 10, padB = 22;
  const L = Math.max(r.length_km || 0, r.expected_length_km || 0, 0.1);
  const evs = (r.events || []).filter(e => e.distance_km != null);
  const evLoss = evs.reduce((a, e) => a + (e.loss_db || 0), 0);
  const total = r.total_loss_db != null ? r.total_loss_db : evLoss;
  const slope = Math.max(0, (total - evLoss) / Math.max(r.length_km || 1, 0.1));
  const pts = [[0, 0]];
  let cum = 0, last = 0;
  evs.forEach(e => {
    cum += slope * (e.distance_km - last); pts.push([e.distance_km, cum]);
    cum += e.loss_db || 0; pts.push([e.distance_km, cum]); last = e.distance_km;
  });
  cum += slope * Math.max(0, (r.length_km || last) - last); pts.push([r.length_km || last, cum]);
  const maxY = Math.max(cum, 1) * 1.15;
  const x = (d) => padL + (d / L) * (W - padL - padR);
  const y = (v) => padT + (v / maxY) * (H - padT - padB);
  const brk = (r.findings || []).find(f => f.kind === 'break' && f.distance_km != null);
  return (
    <svg viewBox={`0 0 ${W} ${H}`} style={{ width: '100%', height: 'auto', maxHeight: 170 }} role="img" aria-label="OTDR trace">
      {[0, 0.5, 1].map(t => <line key={t} x1={padL} x2={W - padR} y1={y(maxY * t)} y2={y(maxY * t)} stroke="var(--border)" strokeWidth="1" />)}
      <text x={padL - 6} y={y(0) + 4} textAnchor="end" fontSize="9" fill="var(--text3)">0 dB</text>
      <text x={padL - 6} y={y(maxY) + 4} textAnchor="end" fontSize="9" fill="var(--text3)">{maxY.toFixed(0)}</text>
      <text x={padL} y={H - 6} fontSize="9" fill="var(--text3)">0 km</text>
      <text x={W - padR} y={H - 6} textAnchor="end" fontSize="9" fill="var(--text3)">{L.toFixed(1)} km</text>
      {r.expected_length_km && r.length_km < r.expected_length_km && (
        <>
          <line x1={x(r.expected_length_km)} x2={x(r.expected_length_km)} y1={padT} y2={H - padB} stroke="var(--text3)" strokeDasharray="3 3" />
          <text x={x(r.expected_length_km) - 4} y={padT + 9} textAnchor="end" fontSize="9" fill="var(--text3)">expected {r.expected_length_km} km</text>
        </>
      )}
      <polyline points={pts.map(([d, v]) => `${x(d)},${y(v)}`).join(' ')} fill="none" stroke="var(--cyan)" strokeWidth="2" strokeLinejoin="round" />
      {evs.map((e, i) => (
        <circle key={i} cx={x(e.distance_km)} cy={y(pts.find(p => p[0] === e.distance_km)?.[1] || 0)} r="3.5"
          fill={(e.loss_db || 0) >= 1 ? 'var(--amber)' : 'var(--bg, #0B0E14)'} stroke="var(--cyan)" strokeWidth="1.5">
          <title>{`${e.type} @ ${e.distance_km} km${e.loss_db != null ? ` · ${e.loss_db} dB` : ''}`}</title>
        </circle>
      ))}
      {brk && (
        <>
          <line x1={x(brk.distance_km)} x2={x(brk.distance_km)} y1={padT} y2={H - padB} stroke="var(--red)" strokeWidth="2" />
          <text x={x(brk.distance_km) + 5} y={padT + 10} fontSize="10" fontWeight="700" fill="var(--red)">CUT · {brk.distance_km} km</text>
        </>
      )}
    </svg>
  );
}

function OtdrCard({ r, onDelete }) {
  const st = OTDR_STATUS[r.status] || OTDR_STATUS.pass;
  return (
    <div className="otdr-item">
      <div className="otdr-head">
        <span className={`badge ${st.cls}`}>{st.label}</span>
        <b className="mono">{r.device_name}{r.interface ? ` · ${r.interface}` : ''}</b>
        {r.peer && <span className="muted">→ {r.peer}</span>}
        {r.fibre_id && <span className="badge gray">{r.fibre_id}</span>}
        {r.is_reference && <span className="badge gray">reference</span>}
        <span style={{ flex: 1 }} />
        <span className="muted" style={{ fontSize: 12 }}>{timeAgo(r.tested_at)} · {r.source}</span>
        <button className="ov-tool" onClick={() => onDelete(r)} title="Delete result" aria-label="Delete result"><Trash2 size={13} /></button>
      </div>
      <div className="otdr-stats">
        <span>Length <b>{fmt(r.length_km, 'km', 2)}</b></span>
        <span>Total loss <b>{fmt(r.total_loss_db, 'dB')}</b></span>
        {r.wavelength_nm && <span>λ <b>{r.wavelength_nm} nm</b></span>}
        <span>Events <b>{r.events?.length || 0}</b></span>
      </div>
      {r.findings?.length > 0 && (
        <ul className="otdr-findings">
          {r.findings.map((f, i) => (
            <li key={i} className={f.level}><MapPin size={12} />{f.text}</li>
          ))}
        </ul>
      )}
      <OtdrTrace r={r} />
    </div>
  );
}

function OtdrModal({ devices, onClose, onSaved }) {
  const [f, setF] = useState({ device_id: devices[0]?.id || '', interface: '', fibre_id: '', length_km: '', expected_length_km: '', total_loss_db: '', wavelength_nm: '1550', reference: false });
  const [events, setEvents] = useState([]);
  const [saving, setSaving] = useState(false);
  const set = (k) => (e) => setF(p => ({ ...p, [k]: e.target.type === 'checkbox' ? e.target.checked : e.target.value }));
  const setEv = (i, k, v) => setEvents(es => es.map((e, j) => (j === i ? { ...e, [k]: v } : e)));

  const submit = async (e) => {
    e.preventDefault();
    setSaving(true);
    try {
      const r = await addOtdrResult({ ...f, source: 'manual', events: events.filter(x => x.distance_km !== '') });
      const msg = r.status === 'pass' ? 'OTDR result saved — fibre passes.'
        : r.status === 'fail' ? 'OTDR result saved — FAIL, a ticket was raised.' : 'OTDR result saved — degradation, a ticket was raised.';
      toast(msg, r.status === 'pass' ? 'success' : 'warning');
      onSaved();
    } catch (err) { toast(err.message || 'Could not save OTDR result', 'error'); }
    finally { setSaving(false); }
  };

  return (
    <div className="modal-backdrop" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <form className="modal" style={{ width: 'min(680px, 94vw)' }} onSubmit={submit}>
        <div className="modal-head">
          <div><div className="modal-title">Add OTDR result</div>
            <div className="modal-sub">Enter what your OTDR measured from the A-end. A break or high-loss event raises a ticket.</div></div>
          <button type="button" className="ov-tool" onClick={onClose} aria-label="Close"><X size={16} /></button>
        </div>
        <div className="modal-body" style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
          <label className="fld"><span>A-end device</span>
            <select className="sel" value={f.device_id} onChange={set('device_id')} required>
              {devices.map(d => <option key={d.id} value={d.id}>{d.name}</option>)}
            </select></label>
          <label className="fld"><span>Interface</span>
            <input className="input mono" placeholder="e.g. Gi0/0/0/1" value={f.interface} onChange={set('interface')} /></label>
          <label className="fld"><span>Fibre / route ID (optional)</span>
            <input className="input" placeholder="e.g. Core-12 Site A–B" value={f.fibre_id} onChange={set('fibre_id')} /></label>
          <label className="fld"><span>Wavelength</span>
            <select className="sel" value={f.wavelength_nm} onChange={set('wavelength_nm')}>
              <option value="1310">1310 nm</option><option value="1550">1550 nm</option><option value="1625">1625 nm</option>
            </select></label>
          <label className="fld"><span>Measured length (km) *</span>
            <input className="input mono" type="number" step="any" min="0" required value={f.length_km} onChange={set('length_km')} /></label>
          <label className="fld"><span>Expected length (km)</span>
            <input className="input mono" type="number" step="any" min="0" placeholder="if known" value={f.expected_length_km} onChange={set('expected_length_km')} /></label>
          <label className="fld"><span>Total loss (dB)</span>
            <input className="input mono" type="number" step="any" value={f.total_loss_db} onChange={set('total_loss_db')} /></label>
          <label className="fld" style={{ justifyContent: 'flex-end', flexDirection: 'row', alignItems: 'center', gap: 8 }}>
            <input type="checkbox" checked={f.reference} onChange={set('reference')} />
            <span>Use as the reference (healthy) trace</span></label>

          <div style={{ gridColumn: '1 / -1' }}>
            <div className="fld"><span>Events on the trace</span></div>
            {events.map((ev, i) => (
              <div key={i} className="otdr-ev-row">
                <select className="sel" value={ev.type} onChange={e => setEv(i, 'type', e.target.value)}>
                  {EVENT_TYPES.map(t => <option key={t} value={t}>{t}</option>)}
                </select>
                <input className="input mono" type="number" step="any" placeholder="km" value={ev.distance_km} onChange={e => setEv(i, 'distance_km', e.target.value)} />
                <input className="input mono" type="number" step="any" placeholder="loss dB" value={ev.loss_db} onChange={e => setEv(i, 'loss_db', e.target.value)} />
                <input className="input mono" type="number" step="any" placeholder="reflect. dB" value={ev.reflectance_db} onChange={e => setEv(i, 'reflectance_db', e.target.value)} />
                <button type="button" className="ov-tool" onClick={() => setEvents(es => es.filter((_, j) => j !== i))} aria-label="Remove event"><X size={13} /></button>
              </div>
            ))}
            <button type="button" className="btn sm" onClick={() => setEvents(es => [...es, { type: 'splice', distance_km: '', loss_db: '', reflectance_db: '' }])}>
              <Plus size={12} /> Add event
            </button>
          </div>
        </div>
        <div className="modal-foot">
          <button type="button" className="btn sm" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn sm primary" disabled={saving || !f.device_id}>{saving ? 'Saving…' : 'Save result'}</button>
        </div>
      </form>
    </div>
  );
}

export default function OpticalPanel({ devices }) {
  const [data, setData] = useState(null);
  const [polling, setPolling] = useState(false);
  const [showModal, setShowModal] = useState(false);
  const [showTools, setShowTools] = useState(false);
  const [showAll, setShowAll] = useState(false);
  const [diag, setDiag] = useState({});          // 'device|iface' -> { loading } | result | { error }
  const [sim, setSim] = useState({ device_id: '', interface: '', rx: '-40', tx: '', temp: '' });

  const load = useCallback(() => getOptical().then(setData).catch(e => toast(e.message || 'Could not load optical data', 'error')), []);
  useEffect(() => { load(); }, [load]);
  useAutoRefresh(load);                        // Overview "Auto-refresh" applies here too
  useEffect(() => { if (!sim.device_id && devices[0]) setSim(s => ({ ...s, device_id: devices[0].id })); }, [devices, sim.device_id]);

  const kpi = useMemo(() => {
    const ifs = data?.interfaces || [], ot = data?.otdr || [];
    const latest = {};                                  // newest OTDR result per fibre
    ot.forEach(r => { const k = `${r.device_id}|${r.interface}`; if (!latest[k]) latest[k] = r; });
    return {
      total: ifs.length,
      warn: ifs.filter(i => i.status === 'warn').length,
      crit: ifs.filter(i => i.status === 'crit' || i.status === 'no-light').length,
      fibre: Object.values(latest).filter(r => r.status !== 'pass').length,
    };
  }, [data]);

  const toggleDiag = async (i) => {
    const k = `${i.device_id}|${i.interface}`;
    if (diag[k] && !diag[k].loading) { setDiag(d => { const n = { ...d }; delete n[k]; return n; }); return; }
    setDiag(d => ({ ...d, [k]: { loading: true } }));
    try { const r = await diagnoseOptical(i.device_id, i.interface); setDiag(d => ({ ...d, [k]: r })); }
    catch (e) { setDiag(d => ({ ...d, [k]: { error: e.message || 'Diagnosis failed' } })); }
  };

  const pollNow = async () => {
    setPolling(true);
    try { setData(await pollOptical()); toast('Optical poll complete', 'success'); }
    catch (e) { toast(e.message || 'Poll failed', 'error'); }
    finally { setPolling(false); }
  };

  const removeOtdr = async (r) => {
    if (!window.confirm('Delete this OTDR result?')) return;
    try { await deleteOtdrResult(r.id); await load(); } catch (e) { toast(e.message || 'Delete failed', 'error'); }
  };

  const inject = async () => {
    if (!sim.interface) { toast('Enter an interface name', 'error'); return; }
    try {
      // send twice: the backend needs the fault on two consecutive readings before it raises a ticket
      await simulateOptical(sim);
      setData(await simulateOptical(sim));
      toast('Reading injected — a ticket appears if the value is out of range', 'info');
    } catch (e) { toast(e.message || 'Could not inject reading', 'error'); }
  };

  const th = data?.thresholds;
  const otdr = data?.otdr || [];
  const reportNotes = Object.entries(data?.report || {}).filter(([, r]) => !r.count && r.note);

  return (
    <div className="ov-page">
      <div className="ov-title">
        <div>
          <h2>Optical &amp; fibre health</h2>
          <p>Transceiver light levels, temperature and OTDR fibre tests. A weak signal, dead optic or fibre break raises a ticket automatically.</p>
        </div>
        <div style={{ display: 'flex', gap: 8 }}>
          <button className="btn sm" onClick={pollNow} disabled={polling}><RefreshCw size={13} className={polling ? 'spin' : ''} /> Poll now</button>
          <button className="btn sm primary" onClick={() => setShowModal(true)} disabled={!devices.length}><Plus size={13} /> Add OTDR result</button>
        </div>
      </div>

      <div className="ov-kpis" style={{ gridTemplateColumns: 'repeat(4, minmax(0, 1fr))' }}>
        <div className="ov-kpi"><div className="ov-kpi-icon" style={{ color: 'var(--cyan)', background: 'color-mix(in srgb, var(--cyan) 14%, transparent)' }}><Activity size={18} /></div>
          <div className="ov-kpi-text"><div className="ov-kpi-label">Optics monitored</div><div className="ov-kpi-value">{kpi.total}</div></div></div>
        <div className="ov-kpi"><div className="ov-kpi-icon" style={{ color: 'var(--amber)', background: 'color-mix(in srgb, var(--amber) 14%, transparent)' }}><AlertTriangle size={18} /></div>
          <div className="ov-kpi-text"><div className="ov-kpi-label">Warnings</div><div className="ov-kpi-value">{kpi.warn}</div></div></div>
        <div className="ov-kpi"><div className="ov-kpi-icon" style={{ color: 'var(--red)', background: 'color-mix(in srgb, var(--red) 14%, transparent)' }}><Cable size={18} /></div>
          <div className="ov-kpi-text"><div className="ov-kpi-label">Critical / no light</div><div className="ov-kpi-value">{kpi.crit}</div></div></div>
        <div className="ov-kpi"><div className="ov-kpi-icon" style={{ color: kpi.fibre ? 'var(--red)' : 'var(--green)', background: `color-mix(in srgb, ${kpi.fibre ? 'var(--red)' : 'var(--green)'} 14%, transparent)` }}><MapPin size={18} /></div>
          <div className="ov-kpi-text"><div className="ov-kpi-label">Fibres failing OTDR</div><div className="ov-kpi-value">{kpi.fibre}</div></div></div>
      </div>

      {/* ── Optics table ── */}
      <section className="ov-card">
        <header className="ov-card-head">
          <div><h3>Transceiver light levels</h3>
            {th && <p>Warning ≤ {th.rx_warn_dbm} dBm · Critical ≤ {th.rx_crit_dbm} dBm · No light ≤ {th.rx_los_dbm} dBm · Tx low ≤ {th.tx_low_dbm} dBm · Overload ≥ {th.rx_high_dbm} dBm · Temp ≥ {th.temp_warn_c} °C</p>}</div>
        </header>
        <div className="ov-card-body">
          {!data ? (
            <div className="ov-empty" style={{ minHeight: 120 }}><div className="t">Loading…</div></div>
          ) : data.interfaces.length === 0 ? (
            <div className="ov-empty" style={{ minHeight: 150 }}>
              <Cable size={24} style={{ color: 'var(--text3)' }} />
              <div className="t">No optical readings yet</div>
              <div className="s">Readings appear after the first optical poll (every minute) on devices with real optics. Virtual routers and copper ports have none — use the test tools below to try it.</div>
              {reportNotes.length > 0 && (
                <ul className="topo-report" style={{ textAlign: 'left', marginTop: 8 }}>
                  {reportNotes.map(([n, r]) => <li key={n}><b className="mono">{n}</b> — {r.note}</li>)}
                </ul>
              )}
            </div>
          ) : (
            <div className="ov-table-wrap">
              <table className="ov-table">
                <thead><tr><th>Device</th><th>Interface</th><th>Rx power</th><th>Tx power</th><th>Temp</th><th>Rx trend</th><th>Status</th><th>Updated</th><th></th></tr></thead>
                <tbody>
                  {data.interfaces.map(i => {
                    const st = STATUS[i.status] || STATUS.ok;
                    const k = `${i.device_id}|${i.interface}`;
                    const dg = diag[k];
                    const dgColor = !dg || dg.loading || dg.error ? 'var(--text3)'
                      : dg.verdict === 'not-applicable' ? 'var(--text3)' : dg.verdict === 'healthy' ? 'var(--green)' : dg.confidence === 'low' ? 'var(--amber)' : 'var(--red)';
                    return (
                      <React.Fragment key={k}>
                      <tr>
                        <td className="mono strong">{i.device_name}</td>
                        <td className="mono">{i.interface}{i.simulated && <span className="badge gray" style={{ marginLeft: 6 }}>test</span>}</td>
                        <td><RxBar rx={i.rx} color={st.color} /></td>
                        <td className="mono" style={i.tx != null && th && i.tx <= th.tx_low_dbm ? { color: 'var(--amber)' } : undefined}>{fmt(i.tx, 'dBm')}</td>
                        <td className="mono" style={i.temp != null && th && i.temp >= th.temp_warn_c ? { color: 'var(--amber)' } : undefined}>{i.temp != null ? `${i.temp.toFixed(0)} °C` : '—'}</td>
                        <td><Sparkline values={i.history} color={st.color} /></td>
                        <td><span className={`badge ${st.cls}`} title={i.note || undefined}>{st.label}</span></td>
                        <td className="muted">{timeAgo(i.updated)}{i.stale && <span className="badge amber" title="No fresh reading — the optic may be removed or the device unreachable" style={{ marginLeft: 6 }}>stale</span>}</td>
                        <td><button className="btn sm" onClick={() => toggleDiag(i)}>{dg ? (dg.loading ? '…' : 'Hide') : 'Why?'}</button></td>
                      </tr>
                      {dg && !dg.loading && (
                        <tr><td colSpan={9} style={{ background: 'var(--bg2, rgba(255,255,255,.03))' }}>
                          {dg.error ? <span style={{ color: 'var(--red)' }}>{dg.error}</span> : (
                            <div style={{ padding: '6px 4px', lineHeight: 1.5 }}>
                              <div style={{ color: dgColor, fontWeight: 600 }}>{dg.cause} <span className="muted" style={{ fontWeight: 400 }}>({dg.confidence} confidence)</span></div>
                              {dg.evidence?.length > 0 && <div className="muted" style={{ marginTop: 4 }}>Evidence: {dg.evidence.join(' · ')}</div>}
                              {dg.actions?.length > 0 && <ul style={{ margin: '6px 0 0 18px', padding: 0 }}>{dg.actions.map((a, n) => <li key={n}>{a}</li>)}</ul>}
                            </div>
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
        </div>
      </section>

      {/* ── OTDR ── */}
      <section className="ov-card">
        <header className="ov-card-head">
          <div><h3>OTDR fibre tests</h3><p>Where on the fibre a break or high-loss event is, measured from the A-end device</p></div>
        </header>
        <div className="ov-card-body">
          {otdr.length === 0 ? (
            <div className="ov-empty" style={{ minHeight: 130 }}>
              <MapPin size={24} style={{ color: 'var(--text3)' }} />
              <div className="t">No OTDR results yet</div>
              <div className="s">Add a result by hand, or have your OTDR system POST it to <span className="mono">/api/optical/otdr</span> (example below).</div>
            </div>
          ) : (
            <>
              <div className="otdr-list">
                {(showAll ? otdr : otdr.slice(0, 4)).map(r => <OtdrCard key={r.id} r={r} onDelete={removeOtdr} />)}
              </div>
              {otdr.length > 4 && (
                <button className="btn sm ghost" style={{ marginTop: 10 }} onClick={() => setShowAll(v => !v)}>
                  {showAll ? 'Show fewer' : `Show all ${otdr.length} results`}
                </button>
              )}
            </>
          )}
        </div>
      </section>

      {/* ── Automation + test tools ── */}
      <section className="ov-card">
        <header className="ov-card-head">
          <div><h3>Automation &amp; test tools</h3><p>Connect an OTDR system, or inject a reading to see the ticket flow without hardware</p></div>
          <div className="ov-card-tools">
            <button className="ov-tool" onClick={() => setShowTools(v => !v)} aria-label="Toggle">{showTools ? <ChevronUp size={14} /> : <ChevronDown size={14} />}</button>
          </div>
        </header>
        {showTools && (
          <div className="ov-card-body" style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
            <div>
              <div className="tb-field" style={{ marginBottom: 6 }}><span>OTDR webhook (from your OTDR system or a script)</span></div>
              <pre className="cfg-diff" style={{ padding: 12, margin: 0, whiteSpace: 'pre-wrap', maxHeight: 'none' }}>{`curl -X POST ${window.location.origin}/api/optical/otdr \\
  -H "Content-Type: application/json" \\
  -d '{"device_name":"RR1","interface":"Gi0/0/0/1","fibre_id":"Core-12",
       "length_km":12.4,"expected_length_km":40,"total_loss_db":5.1,
       "events":[{"type":"break","distance_km":12.4}]}'`}</pre>
            </div>
            <div>
              <div className="tb-field" style={{ marginBottom: 6 }}><FlaskConical size={13} /><span>Inject a test optic reading (raises a real ticket if out of range)</span></div>
              <div className="topo-form">
                <select className="sel" value={sim.device_id} onChange={e => setSim(s => ({ ...s, device_id: e.target.value }))}>
                  {devices.map(d => <option key={d.id} value={d.id}>{d.name}</option>)}
                </select>
                <input className="input mono" placeholder="Interface" value={sim.interface} onChange={e => setSim(s => ({ ...s, interface: e.target.value }))} />
                <input className="input mono" style={{ width: 110 }} placeholder="Rx dBm" value={sim.rx} onChange={e => setSim(s => ({ ...s, rx: e.target.value }))} />
                <input className="input mono" style={{ width: 110 }} placeholder="Tx dBm" value={sim.tx} onChange={e => setSim(s => ({ ...s, tx: e.target.value }))} />
                <input className="input mono" style={{ width: 110 }} placeholder="Temp °C" value={sim.temp} onChange={e => setSim(s => ({ ...s, temp: e.target.value }))} />
                <button className="btn sm" onClick={inject}>Inject</button>
              </div>
              <div className="topo-hint" style={{ marginTop: 6 }}>Rx −40 simulates a cut fibre (no light). Send a healthy value such as −3 to clear it again.</div>
            </div>
          </div>
        )}
      </section>

      {showModal && (
        <OtdrModal devices={devices} onClose={() => setShowModal(false)}
          onSaved={() => { setShowModal(false); load(); }} />
      )}
    </div>
  );
}
