/**
 * InterfacePanel — shows a live interface state table for the selected device.
 * Receives updates via the 'interfaces:update' SSE event.
 *
 * Props:
 *   device        — the currently selected device object
 *   interfaceMap  — { [device_id]: { [iface_name]: "up"|"down"|"admin-down" } }
 *   alerts        — all active alerts (used to highlight alerted interfaces)
 *   onDiagnose    — fn(alert) called when Diagnose is clicked for a downed iface
 */
import React, { useState, useRef, useEffect } from 'react';
import { Wrench } from 'lucide-react';

const STATUS_COLORS = {
  up:          { bg: 'rgba(16,185,129,0.12)',  border: 'rgba(16,185,129,0.35)',  text: 'var(--green)', dot: 'var(--green)'  },
  down:        { bg: 'rgba(239,68,68,0.12)',   border: 'rgba(239,68,68,0.35)',   text: 'var(--red)', dot: 'var(--red)'  },
  'admin-down':{ bg: 'rgba(245,158,11,0.12)',  border: 'rgba(245,158,11,0.35)',  text: 'var(--amber)', dot: 'var(--amber)'  },
  unknown:     { bg: 'rgba(100,116,139,0.12)', border: 'rgba(100,116,139,0.35)', text: 'var(--gray2)', dot: 'var(--gray2)'  },
};

function StatusBadge({ status }) {
  const s = STATUS_COLORS[status] || STATUS_COLORS.unknown;
  return (
    <span style={{
      display: 'inline-flex', alignItems: 'center', gap: 5,
      padding: '2px 8px', borderRadius: 4, fontSize: 12, fontWeight: 600,
      background: s.bg, border: `1px solid ${s.border}`, color: s.text,
      fontFamily: 'var(--font-mono)',
    }}>
      <span style={{ width: 6, height: 6, borderRadius: '50%', background: s.dot, flexShrink: 0 }} />
      {status.toUpperCase()}
    </span>
  );
}

export default function InterfacePanel({ device, interfaceMap, alerts, onDiagnose }) {
  const [filter, setFilter] = useState('all');
  const [recentlyFixed, setRecentlyFixed] = useState(new Set());
  const prevIfaceRef = useRef({});

  // Detect interfaces that just changed from down → up and flash them
  useEffect(() => {
    const prev = prevIfaceRef.current;
    const curr = interfaceMap?.[device?.id] || {};
    const justFixed = Object.entries(curr)
      .filter(([name, status]) => status === 'up' && (prev[name] === 'down' || prev[name] === 'admin-down'))
      .map(([name]) => name);
    if (justFixed.length > 0) {
      setRecentlyFixed(new Set(justFixed));
      setTimeout(() => setRecentlyFixed(new Set()), 4000);
    }
    prevIfaceRef.current = curr;
  }, [interfaceMap, device?.id]);

  if (!device) {
    return (
      <div style={{ padding: 32, color: 'var(--text3)', textAlign: 'center', fontSize: 13 }}>
        Select a device to view its interfaces
      </div>
    );
  }

  const ifaces    = interfaceMap?.[device.id] || {};
  const ifaceList = Object.entries(ifaces).sort(([a], [b]) => a.localeCompare(b));

  const filtered = ifaceList.filter(([, status]) => {
    if (filter === 'all')  return true;
    if (filter === 'down') return status === 'down' || status === 'admin-down';
    if (filter === 'up')   return status === 'up';
    return true;
  });

  // Map interface names to their active alerts
  const ifaceAlertMap = {};
  for (const alert of (alerts || [])) {
    if (alert.device_id === device.id && alert.interface) {
      ifaceAlertMap[alert.interface] = alert;
    }
  }

  const downCount  = ifaceList.filter(([, s]) => s === 'down' || s === 'admin-down').length;
  const upCount    = ifaceList.filter(([, s]) => s === 'up').length;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', height: '100%', overflow: 'hidden' }}>
      {/* Header */}
      <div style={{
        padding: '12px 16px', borderBottom: '1px solid var(--border)',
        display: 'flex', alignItems: 'center', gap: 12, flexShrink: 0,
      }}>
        <span style={{ fontWeight: 600, fontSize: 13, color: 'var(--text1)' }}>
          Interfaces — {device.name}
        </span>
        <span style={{ fontSize: 12, color: 'var(--text3)' }}>
          {ifaceList.length} total
        </span>
        {downCount > 0 && (
          <span style={{
            fontSize: 12, padding: '2px 7px', borderRadius: 4,
            background: 'rgba(239,68,68,0.15)', color: 'var(--red)',
            border: '1px solid rgba(239,68,68,0.3)', fontWeight: 600,
          }}>
            {downCount} DOWN
          </span>
        )}
        {/* Filter tabs */}
        <div style={{ marginLeft: 'auto', display: 'flex', gap: 4 }}>
          {['all', 'down', 'up'].map(f => (
            <button key={f} onClick={() => setFilter(f)} style={{
              padding: '3px 10px', borderRadius: 4, border: 'none', cursor: 'pointer',
              fontSize: 12, fontWeight: 500,
              background: filter === f ? 'rgba(var(--accent-rgb),0.15)' : 'transparent',
              color: filter === f ? 'var(--cyan)' : 'var(--text3)',
            }}>
              {f.toUpperCase()}
            </button>
          ))}
        </div>
      </div>

      {/* No data state */}
      {ifaceList.length === 0 && (
        <div style={{ padding: 24, color: 'var(--text3)', fontSize: 13, textAlign: 'center' }}>
          {device.status === 'up'
            ? 'Polling interfaces… (next poll in up to 60s)'
            : 'Device unreachable — interface data unavailable'}
        </div>
      )}

      {/* Table */}
      <div style={{ flex: 1, overflowY: 'auto' }}>
        <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13 }}>
          <thead>
            <tr style={{ borderBottom: '1px solid var(--border)' }}>
              {['Interface', 'Status', 'Alert', 'Action'].map(h => (
                <th key={h} style={{
                  padding: '7px 14px', textAlign: 'left', fontSize: 11,
                  color: 'var(--text3)', textTransform: 'uppercase', letterSpacing: 0.6,
                  fontWeight: 600, position: 'sticky', top: 0,
                  background: 'var(--navy)',
                }}>
                  {h}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {filtered.map(([iface, status]) => {
              const activeAlert = ifaceAlertMap[iface];
              const isDown      = status === 'down' || status === 'admin-down';
              const wasJustFixed = recentlyFixed.has(iface);
              return (
                <tr key={iface} style={{
                  borderBottom: '1px solid var(--navy7)',
                  background: wasJustFixed
                    ? 'rgba(16,185,129,0.10)'
                    : isDown ? 'rgba(239,68,68,0.04)' : 'transparent',
                  transition: 'background 0.6s',
                }}>
                  <td style={{
                    padding: '8px 14px', fontFamily: 'var(--font-mono)',
                    color: wasJustFixed ? 'var(--green)' : isDown ? 'var(--red)' : 'var(--gray1)',
                    fontWeight: isDown || wasJustFixed ? 600 : 400,
                  }}>
                    {iface}
                    {wasJustFixed && (
                      <span style={{
                        marginLeft: 8, fontSize: 11, padding: '1px 5px', borderRadius: 3,
                        background: 'rgba(16,185,129,0.2)', color: 'var(--green)',
                        border: '1px solid rgba(16,185,129,0.35)', verticalAlign: 'middle',
                      }}>FIXED</span>
                    )}
                  </td>
                  <td style={{ padding: '8px 14px' }}>
                    <StatusBadge status={status} />
                  </td>
                  <td style={{ padding: '8px 14px' }}>
                    {activeAlert ? (
                      <span style={{
                        fontSize: 11, padding: '2px 6px', borderRadius: 3,
                        background: 'rgba(239,68,68,0.15)', color: 'var(--red)',
                        border: '1px solid rgba(239,68,68,0.25)',
                      }}>
                        {activeAlert.severity} — {activeAlert.type}
                      </span>
                    ) : (
                      <span style={{ color: 'var(--navy6)', fontSize: 12 }}>—</span>
                    )}
                  </td>
                  <td style={{ padding: '8px 14px' }}>
                    {activeAlert && onDiagnose && (
                      <button
                        onClick={() => onDiagnose(activeAlert)}
                        style={{
                          padding: '3px 10px', borderRadius: 4, cursor: 'pointer',
                          fontSize: 12, fontWeight: 600,
                          background: 'rgba(239,68,68,0.15)',
                          color: 'var(--red)',
                          border: '1px solid rgba(239,68,68,0.3)',
                          transition: 'all 0.15s',
                        }}
                        onMouseOver={e => e.currentTarget.style.background = 'rgba(239,68,68,0.25)'}
                        onMouseOut={e  => e.currentTarget.style.background = 'rgba(239,68,68,0.15)'}
                      >
                        <Wrench size={11} style={{ marginRight: 5, verticalAlign: '-1px' }} />Diagnose &amp; Fix
                      </button>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {/* Summary footer */}
      {ifaceList.length > 0 && (
        <div style={{
          padding: '8px 14px', borderTop: '1px solid var(--border)',
          display: 'flex', gap: 16, fontSize: 12, color: 'var(--text3)', flexShrink: 0,
        }}>
          <span style={{ color: 'var(--green)' }}>● {upCount} up</span>
          {downCount > 0 && <span style={{ color: 'var(--red)' }}>● {downCount} down</span>}
          <span style={{ marginLeft: 'auto' }}>Auto-refreshes every poll cycle (60s)</span>
        </div>
      )}
    </div>
  );
}
