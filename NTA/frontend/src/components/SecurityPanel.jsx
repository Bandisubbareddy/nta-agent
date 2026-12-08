import React, { useMemo } from 'react';
import { ShieldCheck, ShieldAlert, ShieldOff, KeyRound, CheckCircle2 } from 'lucide-react';
import { categorize, SEVERITY, timeAgo } from '../utils/categories';

function Kpi({ icon: Icon, label, value, hint, tone }) {
  return (
    <div className="ov-kpi">
      <div className="ov-kpi-icon" style={{ color: tone, background: `color-mix(in srgb, ${tone} 14%, transparent)` }}>
        <Icon size={18} strokeWidth={2} />
      </div>
      <div className="ov-kpi-text">
        <div className="ov-kpi-label">{label}</div>
        <div className="ov-kpi-value">{value}</div>
        {hint && <div className="ov-kpi-hint">{hint}</div>}
      </div>
    </div>
  );
}

export default function SecurityPanel({ devices, alerts, tickets, onOpenDevice, onDiagnose }) {
  const securityAlerts = useMemo(() => alerts.filter(a => categorize(a) === 'Security'), [alerts]);
  const securityTicketsTotal = useMemo(() => tickets.filter(t => categorize(t) === 'Security').length, [tickets]);
  const noCreds = devices.filter(d => !d.has_credentials);
  const nonStandardSsh = devices.filter(d => d.ssh_port && d.ssh_port !== 22);

  const perDevice = useMemo(() => devices.map(d => {
    const devAlerts = securityAlerts.filter(a => a.device_id === d.id || a.device_name === d.name);
    const last = devAlerts.slice().sort((a, b) => String(b.triggered_at).localeCompare(String(a.triggered_at)))[0];
    return { device: d, count: devAlerts.length, last };
  }).sort((a, b) => b.count - a.count), [devices, securityAlerts]);

  return (
    <div className="ov-page">
      <div className="ov-title">
        <div>
          <h2>Security</h2>
          <p>Authentication and access-control issues, plus each device's credential posture.</p>
        </div>
      </div>

      <div className="ov-kpis" style={{ gridTemplateColumns: 'repeat(4, minmax(0,1fr))' }}>
        <Kpi icon={ShieldAlert} label="Active security alerts" value={securityAlerts.length}
             hint={securityAlerts.length ? 'Needs review' : 'None active'} tone={securityAlerts.length ? 'var(--red)' : 'var(--green)'} />
        <Kpi icon={ShieldCheck} label="Security tickets (all time)" value={securityTicketsTotal} hint="Open + resolved" tone="var(--purple)" />
        <Kpi icon={ShieldOff}   label="Devices without SSH credentials" value={noCreds.length}
             hint={noCreds.length ? 'Can\u2019t be actively verified' : 'All devices covered'} tone={noCreds.length ? 'var(--amber)' : 'var(--green)'} />
        <Kpi icon={KeyRound}    label="Non-standard SSH port" value={nonStandardSsh.length} hint="Devices not on port 22" tone="var(--cyan)" />
      </div>

      <div className="ov-grid g-7-5">
        <section className="ov-card">
          <header className="ov-card-head"><div><h3>Active security alerts</h3><p>Authentication failures, ACL and access issues</p></div></header>
          <div className="ov-card-body flush">
            {securityAlerts.length === 0 ? (
              <div className="ov-empty" style={{ height: 140 }}>
                <CheckCircle2 size={22} style={{ color: 'var(--green)' }} />
                <div className="t">No active security alerts</div>
              </div>
            ) : (
              <ul className="dd-issues">
                {securityAlerts.map(a => {
                  const sev = SEVERITY[a.severity] || SEVERITY.P4;
                  return (
                    <li key={a.id}>
                      <span className="sev" style={{ background: sev.color }} title={sev.label} />
                      <div className="txt">
                        <div className="t">{a.type}</div>
                        <div className="s">{a.description}</div>
                      </div>
                      <span className="when mono">{a.device_name}</span>
                      <span className="when">{timeAgo(a.triggered_at)}</span>
                      <button className="btn sm" onClick={() => onDiagnose(a)}>Diagnose</button>
                    </li>
                  );
                })}
              </ul>
            )}
          </div>
        </section>

        <section className="ov-card">
          <header className="ov-card-head"><div><h3>Credential coverage</h3><p>Devices NTA can actively manage over SSH</p></div></header>
          <div className="ov-card-body">
            {devices.length === 0 ? (
              <div className="ov-empty" style={{ height: 120 }}><div className="t">No devices yet</div></div>
            ) : (
              <>
                <div className="ov-donut" style={{ width: 140, margin: '0 auto' }}>
                  <svg viewBox="0 0 100 100" width="100%" height="140">
                    <circle cx="50" cy="50" r="40" fill="none" stroke="var(--navy4)" strokeWidth="14" />
                    <circle cx="50" cy="50" r="40" fill="none" stroke="var(--green)" strokeWidth="14"
                      strokeDasharray={`${((devices.length - noCreds.length) / devices.length) * 251.2} 251.2`}
                      strokeLinecap="round" transform="rotate(-90 50 50)" />
                  </svg>
                  <div className="ov-donut-center">
                    <b>{Math.round(((devices.length - noCreds.length) / devices.length) * 100)}%</b>
                    <span>covered</span>
                  </div>
                </div>
                {noCreds.length > 0 && (
                  <ul className="ov-recent" style={{ marginTop: 10 }}>
                    {noCreds.map(d => (
                      <li key={d.id} onClick={() => onOpenDevice(d)}>
                        <span className="sev" style={{ background: 'var(--amber)' }} />
                        <div className="txt"><div className="t">{d.name}</div><div className="s mono">{d.ip}</div></div>
                        <span className="badge amber">No credentials</span>
                      </li>
                    ))}
                  </ul>
                )}
              </>
            )}
          </div>
        </section>
      </div>

      <section className="ov-card">
        <header className="ov-card-head"><div><h3>Per-device security posture</h3><p>Security alert history by device</p></div></header>
        <div className="ov-card-body flush">
          {devices.length === 0 ? (
            <div className="ov-empty" style={{ height: 120 }}><div className="t">No devices yet</div></div>
          ) : (
            <div className="dd-table-wrap">
              <table className="dd-table">
                <thead><tr><th>Device</th><th>IP</th><th>Credentials</th><th>SSH / SNMP port</th><th>Security alerts</th><th>Last alert</th></tr></thead>
                <tbody>
                  {perDevice.map(({ device: d, count, last }) => (
                    <tr key={d.id} style={{ cursor: 'pointer' }} onClick={() => onOpenDevice(d)}>
                      <td className="mono" style={{ fontWeight: 600, color: 'var(--text1)' }}>{d.name}</td>
                      <td className="mono">{d.ip}</td>
                      <td>{d.has_credentials ? <span className="badge green">Configured</span> : <span className="badge gray">None</span>}</td>
                      <td className="mono">{d.ssh_port ?? 22} / {d.snmp_port ?? 161}</td>
                      <td>{count > 0 ? <span className="badge red">{count} active</span> : <span className="badge gray">0</span>}</td>
                      <td>{last ? timeAgo(last.triggered_at) : '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </section>
    </div>
  );
}
