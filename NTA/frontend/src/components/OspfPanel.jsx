/**
 * OspfPanel — view OSPF neighbors and configure OSPF on the selected device.
 *
 * Safe flow: fill the form -> Preview (nothing is sent) -> Apply (confirm
 * dialog; the backend only accepts the exact commands that were previewed)
 * -> neighbors are re-checked -> Roll back if needed.
 */
import React, { useState, useEffect, useCallback } from 'react';
import {
  getOspfStatus, previewOspf, applyOspf, rollbackOspf, getOspfAudit,
} from '../utils/api';
import { toast } from './Toast';

const mono = { fontFamily: 'JetBrains Mono, monospace' };
const card = {
  background: 'var(--navy3)', border: '1px solid var(--border)',
  borderRadius: 8, padding: 16, marginBottom: 16,
};
const input = {
  background: 'var(--navy2)', border: '1px solid var(--border)', color: 'var(--text1)',
  borderRadius: 6, padding: '7px 10px', fontSize: 13, ...mono, width: '100%', boxSizing: 'border-box',
};
const label = { fontSize: 11, color: 'var(--text2)', marginBottom: 4, display: 'block' };
const btn = (color = 'var(--cyan)', disabled = false) => ({
  background: disabled ? 'var(--navy5)' : 'transparent', color: disabled ? 'var(--text3)' : color,
  border: `1px solid ${disabled ? 'var(--border)' : color}`, borderRadius: 6,
  padding: '7px 14px', fontSize: 12, fontWeight: 600, cursor: disabled ? 'not-allowed' : 'pointer',
});

const blankIface = () => ({ name: '', cost: '', network_type: '', passive: false });

function StateBadge({ state }) {
  const full = (state || '').toLowerCase().startsWith('full');
  const c = full ? 'var(--green)' : 'var(--amber)';
  return (
    <span style={{ ...mono, fontSize: 11, fontWeight: 700, color: c,
      border: `1px solid ${c}`, borderRadius: 4, padding: '2px 8px' }}>
      {(state || '?').toUpperCase()}
    </span>
  );
}

function CommandBlock({ title, commands }) {
  if (!commands || !commands.length) return null;
  return (
    <div style={{ marginTop: 12 }}>
      <div style={label}>{title}</div>
      <pre style={{ ...mono, fontSize: 12, background: 'var(--navy8)', color: 'var(--green2)',
        border: '1px solid var(--border)', borderRadius: 6, padding: 12, margin: 0,
        overflowX: 'auto', whiteSpace: 'pre' }}>{commands.join('\n')}</pre>
    </div>
  );
}

export default function OspfPanel({ device }) {
  const [neighbors, setNeighbors] = useState(null);
  const [nbrError, setNbrError]   = useState('');
  const [loadingNbr, setLoadingNbr] = useState(false);

  const [processId, setProcessId] = useState('1');
  const [routerId, setRouterId]   = useState('');
  const [area, setArea]           = useState('0');
  const [ifaces, setIfaces]       = useState([blankIface()]);
  const [force, setForce]         = useState(false);

  const [pv, setPv]           = useState(null);     // preview response
  const [result, setResult]   = useState(null);     // apply response
  const [busy, setBusy]       = useState('');
  const [error, setError]     = useState('');
  const [history, setHistory] = useState([]);

  const buildConfig = () => ({
    process_id: processId,
    router_id: routerId.trim(),
    area: area.trim(),
    interfaces: ifaces
      .filter(i => i.name.trim())
      .map(i => ({
        name: i.name.trim(),
        passive: i.passive,
        ...(i.cost !== '' ? { cost: i.cost } : {}),
        ...(i.network_type ? { network_type: i.network_type } : {}),
      })),
  });

  const refreshNeighbors = useCallback(async () => {
    if (!device) return;
    setLoadingNbr(true); setNbrError('');
    try {
      const r = await getOspfStatus(device.id);
      setNeighbors(r.neighbors);
    } catch (e) {
      setNeighbors(null); setNbrError(e.message);
    } finally { setLoadingNbr(false); }
  }, [device]);

  const refreshHistory = useCallback(async () => {
    if (!device) return;
    try { setHistory(await getOspfAudit(device.id)); } catch { /* non-fatal */ }
  }, [device]);

  // new device selected: reset everything
  useEffect(() => {
    setPv(null); setResult(null); setError(''); setNeighbors(null); setNbrError('');
    setHistory([]);
    if (device) { refreshNeighbors(); refreshHistory(); }
  }, [device && device.id]); // eslint-disable-line react-hooks/exhaustive-deps

  // any edit invalidates the preview, so Apply can never send something unreviewed
  const touch = (fn) => (...a) => { fn(...a); setPv(null); setResult(null); setError(''); };

  const doPreview = async () => {
    setBusy('preview'); setError(''); setResult(null);
    try { setPv(await previewOspf(device.id, buildConfig(), force)); }
    catch (e) { setPv(null); setError(e.message); }
    finally { setBusy(''); }
  };

  const doApply = async () => {
    const ok = window.confirm(
      `Apply ${pv.commands.length} commands to ${device.name}?\n\n` +
      `This changes the live device configuration. The current OSPF config will be backed up first.`
    );
    if (!ok) return;
    setBusy('apply'); setError('');
    try {
      const r = await applyOspf(device.id, buildConfig(), pv.hash, force, 'dashboard');
      setResult(r);
      toast(r.status === 'ok' ? 'OSPF configuration applied' : 'Applied with warnings', r.status === 'ok' ? 'success' : 'warning');
      refreshNeighbors(); refreshHistory();
    } catch (e) { setError(e.message); }
    finally { setBusy(''); }
  };

  const doRollback = async () => {
    if (!window.confirm(`Roll back the last change on ${device.name}?`)) return;
    setBusy('rollback'); setError('');
    try {
      await rollbackOspf(device.id, result.audit_id);
      toast('Rolled back', 'success');
      setResult(null); setPv(null);
      refreshNeighbors(); refreshHistory();
    } catch (e) { setError(e.message); }
    finally { setBusy(''); }
  };

  if (!device) {
    return <div style={{ padding: 32, color: 'var(--text2)' }}>Select a device in the sidebar to configure OSPF.</div>;
  }

  const setIface = (idx, patch) => touch(() => setIfaces(list => list.map((r, i) => (i === idx ? { ...r, ...patch } : r))))();
  const needsForce = /management interface/i.test(error);

  return (
    <div style={{ padding: 20, overflowY: 'auto', flex: 1 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 16 }}>
        <div>
          <div style={{ fontSize: 16, fontWeight: 700, color: 'var(--text1)' }}>OSPF — {device.name}</div>
          <div style={{ ...mono, fontSize: 11, color: 'var(--text2)' }}>
            {device.ip} · {device.os_type || device.device_type}
          </div>
        </div>
        <button style={btn()} onClick={refreshNeighbors} disabled={loadingNbr}>
          {loadingNbr ? 'Reading…' : '↻ Refresh neighbors'}
        </button>
      </div>

      {/* Neighbors */}
      <div style={card}>
        <div style={{ fontSize: 13, fontWeight: 700, color: 'var(--text1)', marginBottom: 10 }}>Current neighbors</div>
        {nbrError && <div style={{ color: 'var(--red2)', fontSize: 12 }}>{nbrError}</div>}
        {neighbors && neighbors.length === 0 && (
          <div style={{ color: 'var(--text2)', fontSize: 12 }}>No OSPF neighbors found (OSPF may not be configured yet).</div>
        )}
        {neighbors && neighbors.length > 0 && (
          <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12 }}>
            <thead>
              <tr style={{ color: 'var(--text2)', textAlign: 'left' }}>
                <th style={{ padding: 6 }}>Neighbor</th><th style={{ padding: 6 }}>Interface</th><th style={{ padding: 6 }}>State</th>
              </tr>
            </thead>
            <tbody>
              {neighbors.map((n, i) => (
                <tr key={i} style={{ borderTop: '1px solid var(--border)', color: 'var(--text1)', ...mono }}>
                  <td style={{ padding: 6 }}>{n.neighbor_id}</td>
                  <td style={{ padding: 6 }}>{n.interface || '—'}</td>
                  <td style={{ padding: 6 }}><StateBadge state={n.state} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      {/* Form */}
      <div style={card}>
        <div style={{ fontSize: 13, fontWeight: 700, color: 'var(--text1)', marginBottom: 12 }}>Configure OSPF</div>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: 12 }}>
          <div>
            <label style={label}>Process ID</label>
            <input style={input} value={processId} onChange={e => touch(setProcessId)(e.target.value)} />
          </div>
          <div>
            <label style={label}>Router ID (optional)</label>
            <input style={input} placeholder="1.1.1.1" value={routerId} onChange={e => touch(setRouterId)(e.target.value)} />
          </div>
          <div>
            <label style={label}>Area</label>
            <input style={input} placeholder="0 or 0.0.0.0" value={area} onChange={e => touch(setArea)(e.target.value)} />
          </div>
        </div>

        <div style={{ ...label, marginTop: 16 }}>Interfaces</div>
        {ifaces.map((row, idx) => (
          <div key={idx} style={{ display: 'grid', gridTemplateColumns: '2fr 1fr 1.4fr auto auto', gap: 8, marginBottom: 8, alignItems: 'center' }}>
            <input style={input} placeholder="GigabitEthernet0/0/0/1" value={row.name}
              onChange={e => setIface(idx, { name: e.target.value })} />
            <input style={input} placeholder="cost" value={row.cost}
              onChange={e => setIface(idx, { cost: e.target.value })} />
            <select style={input} value={row.network_type} onChange={e => setIface(idx, { network_type: e.target.value })}>
              <option value="">network type: default</option>
              <option value="point-to-point">point-to-point</option>
              <option value="broadcast">broadcast</option>
            </select>
            <label style={{ ...label, margin: 0, display: 'flex', gap: 4, alignItems: 'center' }}>
              <input type="checkbox" checked={row.passive} onChange={e => setIface(idx, { passive: e.target.checked })} /> passive
            </label>
            <button style={btn('var(--red2)', ifaces.length === 1)} disabled={ifaces.length === 1}
              onClick={() => touch(() => setIfaces(l => l.filter((_, i) => i !== idx)))()}>✕</button>
          </div>
        ))}
        <button style={btn('var(--text2)')} onClick={() => touch(() => setIfaces(l => [...l, blankIface()]))()}>+ Add interface</button>

        {needsForce && (
          <label style={{ ...label, marginTop: 12, display: 'flex', gap: 6, alignItems: 'center', color: 'var(--amber)' }}>
            <input type="checkbox" checked={force} onChange={e => touch(setForce)(e.target.checked)} />
            Force: I know this is a management interface and accept the risk of losing the SSH session
          </label>
        )}

        <div style={{ display: 'flex', gap: 10, marginTop: 16 }}>
          <button style={btn('var(--cyan)', busy !== '')} disabled={busy !== ''} onClick={doPreview}>
            {busy === 'preview' ? 'Checking…' : '1. Preview commands'}
          </button>
          <button style={btn('var(--green)', !pv || busy !== '')} disabled={!pv || busy !== ''} onClick={doApply}>
            {busy === 'apply' ? 'Applying…' : '2. Apply to device'}
          </button>
        </div>

        {error && (
          <div style={{ marginTop: 12, color: 'var(--red2)', fontSize: 12, border: '1px solid var(--red)', borderRadius: 6, padding: 10 }}>
            {error}
          </div>
        )}

        {pv && (
          <>
            <CommandBlock title={`Commands that will be sent (${pv.platform})`} commands={pv.commands} />
            <CommandBlock title="Rollback commands (stored if you apply)" commands={pv.rollback_commands} />
          </>
        )}
      </div>

      {/* Result */}
      {result && (
        <div style={{ ...card, borderColor: result.status === 'ok' ? 'var(--green)' : 'var(--amber)' }}>
          <div style={{ fontSize: 13, fontWeight: 700, color: result.status === 'ok' ? 'var(--green)' : 'var(--amber)', marginBottom: 8 }}>
            {result.status === 'ok' ? '✓ Applied — all neighbors FULL' : result.status === 'failed' ? '✕ Device rejected commands' : '⚠ Applied — check neighbors'}
          </div>
          {result.cli_errors && result.cli_errors.length > 0 && (
            <CommandBlock title="Device errors" commands={result.cli_errors} />
          )}
          {result.neighbors_not_full && result.neighbors_not_full.length > 0 && (
            <div style={{ fontSize: 12, color: 'var(--amber)', marginTop: 8 }}>
              Not FULL yet: {result.neighbors_not_full.map(n => `${n.neighbor_id} (${n.state})`).join(', ')}.
              Adjacencies can take a minute to form — use Refresh neighbors.
            </div>
          )}
          {result.verify_error && <div style={{ fontSize: 12, color: 'var(--red2)', marginTop: 8 }}>Verify failed: {result.verify_error}</div>}
          <div style={{ marginTop: 12 }}>
            <button style={btn('var(--red2)', busy !== '')} disabled={busy !== ''} onClick={doRollback}>
              {busy === 'rollback' ? 'Rolling back…' : '↩ Roll back this change'}
            </button>
          </div>
        </div>
      )}

      {/* History */}
      <div style={card}>
        <div style={{ fontSize: 13, fontWeight: 700, color: 'var(--text1)', marginBottom: 8 }}>Change history</div>
        {history.length === 0 && <div style={{ color: 'var(--text2)', fontSize: 12 }}>No changes recorded yet.</div>}
        {history.map(h => (
          <div key={h.id} style={{ ...mono, fontSize: 11, color: 'var(--text2)', padding: '4px 0', borderTop: '1px solid var(--border)' }}>
            {h.ts.replace('T', ' ').slice(0, 19)} · {h.kind} · <span style={{ color: h.status === 'ok' ? 'var(--green)' : 'var(--amber)' }}>{h.status}</span>
            {h.rolled_back ? ' · rolled back' : ''} · {(h.commands || []).length} cmds
          </div>
        ))}
      </div>
    </div>
  );
}
