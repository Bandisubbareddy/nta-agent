import React, { useState, useEffect, useRef } from 'react';
import { getTopology, triggerTopologyDiscovery, addTopologyLink, deleteTopologyLink } from '../utils/api';
import { Share2, Plus, X, Link2 } from 'lucide-react';
import { toast } from './Toast';
import { useAutoRefresh } from '../utils/dashboardPrefs';

const STATUS_COLOR = {
  up:         'var(--green)',
  down:       'var(--red)',
  degraded:   'var(--amber)',
  unknown:    'var(--purple)',
  diagnosing: 'var(--cyan)',
};

const ROLE_ICON = {
  'Core Router':          '⬡',
  'Edge Router':          '⬢',
  'Distribution Switch':  '◈',
  'Spine Switch':         '◇',
  'Leaf Switch':          '◆',
  'Firewall':             '⛉',
};

// Layout devices in a rough topology shape
function computeLayout(devices) {
  if (!devices.length) return [];

  const roles = ['Core Router', 'Distribution Switch', 'Spine Switch', 'Edge Router', 'Leaf Switch', 'Firewall'];
  const tiers = {};
  devices.forEach(d => {
    const role = d.role || 'Core Router';
    if (!tiers[role]) tiers[role] = [];
    tiers[role].push(d);
  });

  const W = 780, H = 420;
  const orderedRoles = roles.filter(r => tiers[r]);
  const positioned = [];

  // All devices share one role (very common: everything is a "Core Router"):
  // a straight row would make links run *through* the devices in between, so
  // spread them around an ellipse instead — every link stays visible.
  if (orderedRoles.length === 1 && devices.length > 2) {
    const n = devices.length;
    devices.forEach((d, i) => {
      const ang = -Math.PI / 2 + (i / n) * Math.PI * 2;
      positioned.push({ ...d, x: W / 2 + Math.cos(ang) * 270, y: H / 2 - 8 + Math.sin(ang) * 140 });
    });
    return positioned;
  }

  orderedRoles.forEach((role, ri) => {
    const tier = tiers[role];
    const y = 60 + (ri / Math.max(orderedRoles.length - 1, 1)) * (H - 120);
    tier.forEach((d, i) => {
      const x = 80 + (i / Math.max(tier.length - 1, 1)) * (W - 160);
      positioned.push({ ...d, x: tier.length === 1 ? W / 2 : x, y });
    });
  });

  return positioned;
}

// Build links from real LLDP-discovered edges (services/topology.py), mapped
// onto the positioned nodes by device id. Falls back to null if the edges
// reference devices we don't have positions for (e.g. an unmanaged neighbor).
function computeLinksFromLLDP(positioned, edges) {
  if (!edges || !edges.length) return null;
  const byId = Object.fromEntries(positioned.map(d => [d.id, d]));
  const links = [];
  edges.forEach(e => {
    if (!e.b_known) return; // neighbor isn't a device we manage/have positioned
    const from = byId[e.a_device_id];
    const to = byId[e.b_device_id];
    if (from && to) links.push({ from, to, aIface: e.a_iface, bIface: e.b_iface, manual: e.source === 'manual' });
  });
  return links.length ? links : null;
}

// Generate links between adjacent tiers (fallback when no LLDP data yet)
function computeLinks(positioned) {
  const tiers = {};
  positioned.forEach(d => {
    const y = Math.round(d.y / 40);
    if (!tiers[y]) tiers[y] = [];
    tiers[y].push(d);
  });

  const tierKeys = Object.keys(tiers).sort((a, b) => a - b);
  const links = [];

  for (let i = 0; i < tierKeys.length - 1; i++) {
    const upper = tiers[tierKeys[i]];
    const lower = tiers[tierKeys[i + 1]];
    upper.forEach(u => {
      lower.forEach(l => {
        links.push({ from: u, to: l });
      });
    });
  }

  return links;
}

function NodeTooltip({ device, x, y }) {
  return (
    <foreignObject x={x + 14} y={y - 40} width={180} height={90} style={{ pointerEvents: 'none' }}>
      <div style={{
        background: 'var(--navy3)', border: '1px solid var(--border)', borderRadius: 8,
        padding: '8px 10px', fontSize: 12, color: 'var(--text1)', fontFamily: 'var(--font-sans)',
      }}>
        <div style={{ fontWeight: 600, marginBottom: 3 }}>{device.name}</div>
        <div style={{ color: 'var(--text2)', fontFamily: 'var(--font-mono)', marginBottom: 2 }}>{device.ip}</div>
        <div style={{ color: 'var(--text3)' }}>{device.os_type} · {device.role}</div>
        <div style={{ marginTop: 4 }}>
          <span style={{
            fontSize: 11, fontWeight: 700, padding: '2px 6px', borderRadius: 3,
            textTransform: 'uppercase', letterSpacing: 0.5,
            background: `${STATUS_COLOR[device.status]}22`,
            color: STATUS_COLOR[device.status] || 'var(--purple)',
          }}>
            {device.status}
          </span>
        </div>
      </div>
    </foreignObject>
  );
}

export default function TopologyMap({ devices, selectedDevice, onSelectDevice }) {
  const [hoveredId, setHoveredId] = useState(null);
  const [topology, setTopology] = useState(null); // { edges, last_discovered_at } from /api/topology
  const [discovering, setDiscovering] = useState(false);
  const [showForm, setShowForm] = useState(false);
  const [form, setForm] = useState({ a: '', aIf: '', b: '', bIf: '' });
  const [saving, setSaving] = useState(false);

  const load = () => getTopology().then(setTopology).catch(() => {});

  const loadRef = useRef(null);
  useEffect(() => {
    let cancelled = false;
    const safeLoad = () => getTopology().then(t => { if (!cancelled) setTopology(t); }).catch(() => {});
    loadRef.current = safeLoad;
    safeLoad();
    return () => { cancelled = true; };
  }, []);
  useAutoRefresh(() => loadRef.current && loadRef.current());      // Overview "Auto-refresh" applies here too

  const runDiscovery = async () => {
    setDiscovering(true);
    try { await triggerTopologyDiscovery(); await load(); }
    finally { setDiscovering(false); }
  };

  const saveLink = async () => {
    if (!form.a || !form.b) { toast('Pick a device on both ends', 'error'); return; }
    setSaving(true);
    try {
      await addTopologyLink({ a_device_id: form.a, a_iface: form.aIf, b_device_id: form.b, b_iface: form.bIf });
      toast('Link added', 'success');
      setForm({ a: '', aIf: '', b: '', bIf: '' });
      await load();
    } catch (e) { toast(e.message || 'Could not add link', 'error'); }
    finally { setSaving(false); }
  };

  const removeLink = async (id) => {
    try { await deleteTopologyLink(id); await load(); }
    catch (e) { toast(e.message || 'Could not remove link', 'error'); }
  };

  const manualLinks = topology?.manual_links || [];
  const report = topology?.report || {};
  const noLldp = Object.entries(report).filter(([, r]) => !r.neighbors);
  const positioned = computeLayout(devices);
  const lldpLinks = computeLinksFromLLDP(positioned, topology?.edges);
  const links = lldpLinks || computeLinks(positioned); // real adjacency when discovered, synthetic tiers until then
  const isRealTopology = !!lldpLinks;

  const glowAnim = {
    up:         'glow-green 2s ease-in-out infinite',
    down:       'glow-red 1s ease-in-out infinite',
    degraded:   'glow-amber 1.5s ease-in-out infinite',
    diagnosing: 'glow-cyan 1s ease-in-out infinite',
  };


  return (
    <div style={{ position: 'relative', height: '100%', width: '100%', minWidth: 0, display: 'flex', flexDirection: 'column' }}>
      <div style={{ padding: '10px 16px', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
        <div style={{ display: 'flex', gap: 16, fontSize: 12, color: 'var(--text2)' }}>
          {[
            { color: 'var(--green)', label: 'Healthy' },
            { color: 'var(--amber)', label: 'Degraded' },
            { color: 'var(--red)', label: 'Down' },
            { color: 'var(--purple)', label: 'Unknown' },
          ].map(({ color, label }) => (
            <span key={label} style={{ display: 'flex', alignItems: 'center', gap: 5 }}>
              <span style={{ width: 8, height: 8, borderRadius: '50%', background: color, display: 'inline-block' }} />
              {label}
            </span>
          ))}
          <span style={{ color: 'var(--text3)', fontStyle: 'italic', whiteSpace: 'nowrap' }}>
            {isRealTopology ? '● Discovered / manual links' : '○ No links yet — run LLDP discovery or add links manually'}
          </span>
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexShrink: 0 }}>
          {topology?.last_discovered_at && (
            <span style={{ fontSize: 12, color: 'var(--text3)' }}>
              Last discovery: {new Date(topology.last_discovered_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}
            </span>
          )}
          <button className={`btn sm${showForm ? ' primary' : ''}`} onClick={() => setShowForm(v => !v)}>
            <Plus size={12} /> Add link
          </button>
          <button className="btn sm" onClick={runDiscovery} disabled={discovering}>
            <Share2 size={12} className={discovering ? 'spin' : ''} /> {discovering ? 'Discovering…' : 'Run LLDP discovery'}
          </button>
        </div>
      </div>

      {showForm && (
        <div className="topo-panel">
          <div className="topo-form">
            <select className="sel" value={form.a} onChange={e => setForm(f => ({ ...f, a: e.target.value }))}>
              <option value="">Device A…</option>
              {devices.map(d => <option key={d.id} value={d.id}>{d.name}</option>)}
            </select>
            <input className="input mono" placeholder="Interface (optional)" value={form.aIf} onChange={e => setForm(f => ({ ...f, aIf: e.target.value }))} />
            <Link2 size={14} style={{ color: 'var(--text3)', flexShrink: 0 }} />
            <select className="sel" value={form.b} onChange={e => setForm(f => ({ ...f, b: e.target.value }))}>
              <option value="">Device B…</option>
              {devices.filter(d => d.id !== form.a).map(d => <option key={d.id} value={d.id}>{d.name}</option>)}
            </select>
            <input className="input mono" placeholder="Interface (optional)" value={form.bIf} onChange={e => setForm(f => ({ ...f, bIf: e.target.value }))} />
            <button className="btn sm primary" onClick={saveLink} disabled={saving}>{saving ? 'Saving…' : 'Add link'}</button>
          </div>
          {manualLinks.length > 0 && (
            <div className="topo-chips">
              {manualLinks.map(l => (
                <span key={l.id} className="topo-chip">
                  {l.a_device_name}{l.a_iface ? ` (${l.a_iface})` : ''} ↔ {l.b_device_name}{l.b_iface ? ` (${l.b_iface})` : ''}
                  <button title="Remove link" aria-label="Remove link" onClick={() => removeLink(l.id)}><X size={11} /></button>
                </span>
              ))}
            </div>
          )}
          <div className="topo-hint">
            Use this for devices that don't run LLDP. To get links discovered automatically, enable LLDP on the devices
            (IOS-XR: <code>lldp</code> · Arista: <code>lldp run</code> · Junos: <code>set protocols lldp interface all</code> · SR Linux: <code>set / system lldp admin-state enable</code>).
          </div>
          {noLldp.length > 0 && (
            <ul className="topo-report">
              {noLldp.map(([name, r]) => <li key={name}><b className="mono">{name}</b> — {r.note || 'no neighbors found'}</li>)}
            </ul>
          )}
        </div>
      )}

      <div style={{ flex: 1, padding: '0 16px 16px', overflow: 'hidden' }}>
        <svg
          viewBox="0 0 780 420"
          style={{ width: '100%', height: '100%', cursor: 'default' }}
        >
          {/* Grid background */}
          <defs>
            <pattern id="grid" width="40" height="40" patternUnits="userSpaceOnUse">
              <path d="M 40 0 L 0 0 0 40" fill="none" stroke="rgba(30,45,74,0.5)" strokeWidth="0.5" />
            </pattern>
          </defs>
          <rect width="780" height="420" fill="url(#grid)" />

          {/* Links */}
          {links.map((link, i) => {
            const isSelected = selectedDevice &&
              (link.from.id === selectedDevice.id || link.to.id === selectedDevice.id);
            const fromStatus = link.from.status;
            const toStatus = link.to.status;
            const isDown = fromStatus === 'down' || toStatus === 'down';
            const isDegraded = fromStatus === 'degraded' || toStatus === 'degraded';

            const dx = link.to.x - link.from.x, dy = link.to.y - link.from.y;
            const at = (t) => ({ x: link.from.x + dx * t, y: link.from.y + dy * t });
            const p1 = at(0.24), p2 = at(0.76);
            return (
              <g key={i}>
                <line
                  x1={link.from.x} y1={link.from.y}
                  x2={link.to.x} y2={link.to.y}
                  stroke={isDown ? '#EF444480' : isDegraded ? '#F59E0B80' : isSelected ? 'var(--cyan)' : 'var(--border2)'}
                  strokeWidth={isSelected ? 2 : 1.5}
                  strokeDasharray={isDown ? '4 4' : link.manual ? '6 3' : undefined}
                />
                {link.aIface && <text x={p1.x} y={p1.y - 3} textAnchor="middle" fontSize="8" fill="var(--text3)" style={{ fontFamily: 'var(--font-mono)' }}>{link.aIface}</text>}
                {link.bIface && <text x={p2.x} y={p2.y - 3} textAnchor="middle" fontSize="8" fill="var(--text3)" style={{ fontFamily: 'var(--font-mono)' }}>{link.bIface}</text>}
              </g>
            );
          })}

          {/* Nodes */}
          {positioned.map(device => {
            const isSelected = selectedDevice?.id === device.id;
            const isHovered = hoveredId === device.id;
            const color = STATUS_COLOR[device.status] || 'var(--purple)';
            const r = 20;

            return (
              <g
                key={device.id}
                transform={`translate(${device.x},${device.y})`}
                style={{ cursor: 'pointer' }}
                onClick={() => onSelectDevice(device)}
                onMouseEnter={() => setHoveredId(device.id)}
                onMouseLeave={() => setHoveredId(null)}
              >
                {/* Glow ring */}
                <circle r={r + 6} fill="none"
                  stroke={color} strokeWidth={1.5} opacity={0.3}
                  style={{ animation: `${glowAnim[device.status] || 'none'}` }}
                />
                {/* Main node */}
                <circle r={r}
                  fill={isSelected ? `${color}30` : 'var(--navy2)'}
                  stroke={color}
                  strokeWidth={isSelected || isHovered ? 2 : 1.5}
                />
                {/* Icon */}
                <text textAnchor="middle" dy="5" fontSize="14" fill={color} style={{ userSelect: 'none' }}>
                  {ROLE_ICON[device.role] || '●'}
                </text>
                {/* Label */}
                <text textAnchor="middle" dy={r + 14} fontSize="10"
                  fill={isSelected ? 'var(--cyan)' : 'var(--text2)'}
                  style={{ fontFamily: 'var(--font-mono)', userSelect: 'none' }}>
                  {device.name}
                </text>

                {/* Down indicator */}
                {device.status === 'down' && (
                  <text textAnchor="middle" dy="-r-8" fontSize="10" fill="var(--red)"
                    style={{ animation: 'pulse 1s infinite' }}>
                    ✕
                  </text>
                )}

                {/* Tooltip */}
                {isHovered && <NodeTooltip device={device} x={0} y={0} />}
              </g>
            );
          })}
        </svg>
      </div>
    </div>
  );
}
