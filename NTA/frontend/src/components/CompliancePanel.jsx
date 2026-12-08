import React, { useEffect, useMemo, useState } from 'react';
import { copyText } from '../utils/clipboard';
import {
  FileCheck2, Camera, RefreshCw, Trash2, ChevronDown, ChevronRight,
  CheckCircle2, AlertTriangle, FileWarning, Plus, Minus, Eye, Copy, X,
} from 'lucide-react';
import { getCompliance, getDeviceCompliance, getBaseline, captureBaseline, checkComplianceNow, deleteBaseline } from '../utils/api';
import { timeAgo } from '../utils/categories';
import { toast } from './Toast';

function StatusPill({ status }) {
  if (status === 'clean') return <span className="badge green"><CheckCircle2 size={11} />Clean</span>;
  if (status === 'drift') return <span className="badge amber"><FileWarning size={11} />Drift detected</span>;
  return <span className="badge gray">Never checked</span>;
}

function DiffView({ record }) {
  if (!record) return null;
  if (record.changed === 0) {
    const at = record.checked_at ? new Date(record.checked_at + (String(record.checked_at).endsWith('Z') ? '' : 'Z')).toLocaleTimeString() : '';
    return (
      <div className="dd-note" style={{ margin: '0 0 4px' }}>
        <b style={{ color: 'var(--green)' }}>Matches the baseline.</b>{' '}
        {record.current_lines != null
          ? `Compared ${record.current_lines} current config lines against ${record.baseline_lines} baseline lines — 0 differences.`
          : 'No changes from baseline at this check.'}
        {at && <> Checked at {at}.</>}
      </div>
    );
  }
  return (
    <div className="cfg-diff">
      {record.removed?.map((l, i) => <div key={`r${i}`} className="del"><Minus size={11} />{l}</div>)}
      {record.added?.map((l, i) => <div key={`a${i}`} className="add"><Plus size={11} />{l}</div>)}
    </div>
  );
}

function DeviceRow({ row, expanded, onToggle, onCapture, onCheck, onDelete, onView, busy }) {
  const [history, setHistory] = useState(null);

  // Re-fetch whenever the row is opened OR a new check has finished
  // (row.last_checked changes) — otherwise the panel keeps showing the first
  // cached result and a fresh Check appears to "show nothing".
  useEffect(() => {
    if (expanded) {
      getDeviceCompliance(row.id).then(d => setHistory(d.history || [])).catch(() => setHistory([]));
    }
  }, [expanded, row.id, row.last_checked]);

  return (
    <>
      <tr style={{ cursor: row.has_baseline ? 'pointer' : 'default' }} onClick={() => row.has_baseline && onToggle(row.id)}>
        <td style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
          {row.has_baseline ? (expanded ? <ChevronDown size={14} /> : <ChevronRight size={14} />) : <span style={{ width: 14, display: 'inline-block' }} />}
          <span className="mono" style={{ fontWeight: 600, color: 'var(--text1)' }}>{row.name}</span>
        </td>
        <td className="mono">{row.ip}</td>
        <td>{row.vendor} · {row.os_type}</td>
        <td>{row.has_ssh ? <span className="badge green">Yes</span> : <span className="badge gray">No</span>}</td>
        <td><StatusPill status={row.last_status} /></td>
        <td>{row.last_changed > 0 ? <span className="badge amber">{row.last_changed} lines</span> : row.last_status === 'clean' ? <span className="badge green">0 lines</span> : '—'}</td>
        <td>{row.last_checked ? timeAgo(row.last_checked) : '—'}</td>
        <td onClick={e => e.stopPropagation()}>
          <div style={{ display: 'flex', gap: 6 }}>
            <button className="btn sm" disabled={!row.has_ssh || busy === row.id} onClick={() => onCapture(row)} title="Capture current config as the golden baseline">
              <Camera size={12} /> {row.has_baseline ? 'Recapture' : 'Capture'}
            </button>
            {row.has_baseline && (
              <>
                <button className="btn sm" disabled={!row.has_ssh || busy === row.id} onClick={() => onCheck(row)} title="Check now">
                  <RefreshCw size={12} className={busy === row.id ? 'spin' : ''} /> Check
                </button>
                <button className="btn sm" onClick={() => onView(row)} title="View the saved baseline config"><Eye size={12} /> View</button>
                <button className="btn sm danger" onClick={() => onDelete(row)} title="Delete baseline"><Trash2 size={12} /></button>
              </>
            )}
          </div>
        </td>
      </tr>
      {expanded && row.has_baseline && (
        <tr>
          <td colSpan={8} style={{ padding: 0, background: 'var(--navy2)' }}>
            {history == null ? (
              <div style={{ padding: 16, fontSize: 12.5, color: 'var(--text3)' }}>Loading history…</div>
            ) : history.length === 0 ? (
              <div style={{ padding: 16, fontSize: 12.5, color: 'var(--text3)' }}>No checks run yet — press Check to compare against the baseline.</div>
            ) : (
              <div style={{ padding: '12px 18px' }}>
                <div style={{ fontSize: 11, textTransform: 'uppercase', letterSpacing: '.06em', color: 'var(--text3)', fontWeight: 650, marginBottom: 8 }}>
                  Drift history · most recent first
                </div>
                {history.slice(0, 5).map((h, i) => (
                  <div key={i} style={{ marginBottom: 10, paddingBottom: 10, borderBottom: i < history.length - 1 ? '1px solid var(--border)' : 'none' }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: h.changed > 0 ? 6 : 0 }}>
                      <StatusPill status={h.status} />
                      <span style={{ fontSize: 12, color: 'var(--text3)' }}>{timeAgo(h.checked_at)}</span>
                      {h.changed > 0 && <span style={{ fontSize: 12, color: 'var(--text2)' }}>{h.changed} line(s) changed</span>}
                    </div>
                    <DiffView record={h} />
                  </div>
                ))}
              </div>
            )}
          </td>
        </tr>
      )}
    </>
  );
}

export default function CompliancePanel() {
  const [rows, setRows] = useState(null);
  const [expandedId, setExpandedId] = useState(null);
  const [busy, setBusy] = useState(null);
  const [viewing, setViewing] = useState(null);   // { name, text, count }

  const view = async (row) => {
    try {
      const b = await getBaseline(row.id);
      setViewing({ name: row.name, text: b.text, count: b.lines.length });
    } catch (e) { toast(e.message || 'Could not load baseline', 'error'); }
  };

  const load = () => getCompliance().then(setRows).catch(e => toast(e.message || 'Could not load config compliance', 'error'));
  useEffect(() => { load(); }, []);

  const capture = async (row) => {
    setBusy(row.id);
    try {
      const r = await captureBaseline(row.id);
      toast(`Baseline captured for ${r.device_name} (${r.line_count} lines)`, 'success');
      setExpandedId(null);
      await load();
    } catch (e) { toast(e.message || 'Capture failed', 'error'); }
    finally { setBusy(null); }
  };

  const check = async (row) => {
    setBusy(row.id);
    try {
      const r = await checkComplianceNow(row.id);
      toast(r.changed > 0 ? `Drift detected on ${row.name}: ${r.changed} line(s) changed`
                          : `${row.name} matches its baseline (${r.current_lines ?? '?'} lines compared, 0 differences)`,
            r.changed > 0 ? 'warning' : 'success');
      setExpandedId(row.id);
      await load();
    } catch (e) { toast(e.message || 'Check failed', 'error'); }
    finally { setBusy(null); }
  };

  const remove = async (row) => {
    if (!window.confirm(`Delete the saved baseline for ${row.name}? This can't be undone.`)) return;
    try { await deleteBaseline(row.id); toast(`Baseline deleted for ${row.name}`, 'success'); await load(); }
    catch (e) { toast(e.message || 'Delete failed', 'error'); }
  };

  const kpis = useMemo(() => {
    if (!rows) return null;
    return {
      total: rows.length,
      baselined: rows.filter(r => r.has_baseline).length,
      drift: rows.filter(r => r.last_status === 'drift').length,
      clean: rows.filter(r => r.last_status === 'clean').length,
    };
  }, [rows]);

  return (
    <div className="ov-page">
      <div className="ov-title">
        <div>
          <h2>Config compliance</h2>
          <p>Capture a golden running-config per device and get alerted the moment it drifts.</p>
        </div>
      </div>

      {kpis && (
        <div className="ov-kpis" style={{ gridTemplateColumns: 'repeat(4, minmax(0,1fr))' }}>
          <div className="ov-kpi"><div className="ov-kpi-icon" style={{ color: 'var(--cyan)', background: 'rgba(var(--accent-rgb),.14)' }}><FileCheck2 size={18} /></div>
            <div className="ov-kpi-text"><div className="ov-kpi-label">Devices</div><div className="ov-kpi-value">{kpis.total}</div></div></div>
          <div className="ov-kpi"><div className="ov-kpi-icon" style={{ color: 'var(--purple)', background: 'rgba(167,139,250,.14)' }}><Camera size={18} /></div>
            <div className="ov-kpi-text"><div className="ov-kpi-label">Baselined</div><div className="ov-kpi-value">{kpis.baselined}</div></div></div>
          <div className="ov-kpi"><div className="ov-kpi-icon" style={{ color: 'var(--green)', background: 'rgba(47,203,134,.14)' }}><CheckCircle2 size={18} /></div>
            <div className="ov-kpi-text"><div className="ov-kpi-label">Clean</div><div className="ov-kpi-value">{kpis.clean}</div></div></div>
          <div className="ov-kpi"><div className="ov-kpi-icon" style={{ color: 'var(--amber)', background: 'rgba(245,165,36,.14)' }}><AlertTriangle size={18} /></div>
            <div className="ov-kpi-text"><div className="ov-kpi-label">Drifted</div><div className="ov-kpi-value">{kpis.drift}</div></div></div>
        </div>
      )}

      <section className="ov-card">
        <header className="ov-card-head"><div><h3>Devices</h3><p>Click a row with a baseline to see its drift history</p></div></header>
        <div className="ov-card-body flush">
          {!rows ? (
            <div className="ov-empty" style={{ height: 140 }}><div className="t">Loading…</div></div>
          ) : rows.length === 0 ? (
            <div className="ov-empty" style={{ height: 140 }}>
              <FileCheck2 size={22} style={{ color: 'var(--text3)' }} />
              <div className="t">No devices yet</div>
              <div className="s">Add a device from the Overview tab, then capture its baseline here.</div>
            </div>
          ) : (
            <div className="dd-table-wrap">
              <table className="dd-table">
                <thead>
                  <tr><th>Device</th><th>IP</th><th>Platform</th><th>SSH</th><th>Status</th><th>Drift</th><th>Last checked</th><th>Actions</th></tr>
                </thead>
                <tbody>
                  {rows.map(row => (
                    <DeviceRow key={row.id} row={row} expanded={expandedId === row.id}
                      onToggle={(id) => setExpandedId(x => (x === id ? null : id))}
                      onCapture={capture} onCheck={check} onDelete={remove} onView={view} busy={busy} />
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </section>
      {viewing && (
        <div className="modal-backdrop" onMouseDown={(e) => e.target === e.currentTarget && setViewing(null)}>
          <div className="modal" style={{ width: 'min(820px, 94vw)' }}>
            <div className="modal-head">
              <div>
                <div className="modal-title">{viewing.name} — golden baseline</div>
                <div className="modal-sub">{viewing.count} normalised lines (sorted, timestamps and comments removed)</div>
              </div>
              <button className="ov-tool" onClick={() => setViewing(null)} aria-label="Close"><X size={16} /></button>
            </div>
            <div className="modal-body">
              <pre className="cfg-diff" style={{ maxHeight: '55vh', margin: 0, padding: 12, whiteSpace: 'pre-wrap' }}>{viewing.text}</pre>
            </div>
            <div className="modal-foot">
              <button className="btn sm" type="button" onClick={async () => { (await copyText(viewing.text)) ? toast('Copied to clipboard', 'success') : toast('Copy blocked — select the text and press Ctrl+C', 'error'); }}><Copy size={12} /> Copy</button>
              <button className="btn sm primary" type="button" onClick={() => setViewing(null)}>Close</button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
