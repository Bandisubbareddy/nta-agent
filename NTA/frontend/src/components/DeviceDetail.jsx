import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { ResponsiveContainer, AreaChart, Area, XAxis, YAxis, CartesianGrid, Tooltip } from 'recharts';
import {
  ArrowLeft, RefreshCw, Cpu, MemoryStick, Clock, Activity, Cable, Gauge, ChevronDown, ChevronRight,
  LayoutDashboard, Terminal, AlertTriangle, CheckCircle2,
} from 'lucide-react';
import { getDeviceOverview } from '../utils/api';
import { categorize, CATEGORIES, SEVERITY, timeAgo } from '../utils/categories';
import InterfacePanel from './InterfacePanel';
import DiagnosticsPanel from './DiagnosticsPanel';
import { useAutoRefresh } from '../utils/dashboardPrefs';

const STATUS = {
  up:         { cls: 'green',  label: 'Up' },
  down:       { cls: 'red',    label: 'Down' },
  degraded:   { cls: 'amber',  label: 'Degraded' },
  diagnosing: { cls: 'blue',   label: 'Diagnosing' },
  unknown:    { cls: 'gray',   label: 'Unknown' },
};

const tooltipStyle = {
  contentStyle: { background: 'var(--navy3)', border: '1px solid var(--border2)', borderRadius: 8, fontSize: 12, color: 'var(--text1)' },
  labelStyle: { color: 'var(--text2)' },
  itemStyle: { color: 'var(--text1)' },
};
const axisTick = { fill: 'var(--text3)', fontSize: 11 };

const level = (v) => (v == null ? 'var(--text3)' : v >= 85 ? 'var(--red)' : v >= 70 ? 'var(--amber)' : 'var(--green)');
const fmtTime = (ts) => new Date(ts * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });

function Metric({ icon: Icon, label, value, unit, pct, hint, color }) {
  return (
    <div className="dd-metric">
      <div className="top">
        <span className="ico" style={{ color: color || 'var(--cyan)' }}><Icon size={15} /></span>
        <span className="lbl">{label}</span>
      </div>
      <div className={`val${typeof value === 'string' && value.length > 8 ? ' long' : ''}`} style={{ color: color || 'var(--text1)' }}>
        {value ?? '—'}{value != null && unit ? <small>{unit}</small> : null}
      </div>
      {pct != null && <div className="bar"><i style={{ width: `${Math.min(100, pct)}%`, background: color }} /></div>}
      {hint && <div className="hint">{hint}</div>}
    </div>
  );
}

function Spec({ label, value, mono }) {
  return (
    <div className="dd-spec">
      <dt>{label}</dt>
      <dd className={mono ? 'mono' : ''}>{value || <span className="na">Not available</span>}</dd>
    </div>
  );
}

function HistoryChart({ title, data, color, id, unit = '%', domain = [0, 100] }) {
  const pts = (data || []).map(p => ({ t: fmtTime(p.ts), v: Math.round(p.value * 10) / 10 }));
  return (
    <section className="ov-card">
      <header className="ov-card-head"><div><h3>{title}</h3><p>{pts.length ? `${pts.length} samples` : 'Waiting for samples'}</p></div></header>
      <div className="ov-card-body">
        {pts.length < 2 ? (
          <div className="ov-empty" style={{ height: 150 }}>
            <Activity size={22} style={{ color: 'var(--text3)' }} />
            <div className="s">{pts.length ? 'Collecting more samples for a trend…' : 'No samples yet — press Refresh to collect one now.'}</div>
          </div>
        ) : (
          <ResponsiveContainer width="100%" height={170}>
            <AreaChart data={pts} margin={{ top: 6, right: 8, left: -18, bottom: 0 }}>
              <defs>
                <linearGradient id={`g-${id}`} x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor={color} stopOpacity={0.35} />
                  <stop offset="100%" stopColor={color} stopOpacity={0} />
                </linearGradient>
              </defs>
              <CartesianGrid stroke="var(--border)" vertical={false} />
              <XAxis dataKey="t" tick={axisTick} tickLine={false} axisLine={false} minTickGap={36} />
              <YAxis domain={domain} tick={axisTick} tickLine={false} axisLine={false} unit={unit} />
              <Tooltip {...tooltipStyle} formatter={(v) => [`${v}${unit}`, title]} />
              <Area type="monotone" dataKey="v" stroke={color} strokeWidth={2} fill={`url(#g-${id})`} dot={false} />
            </AreaChart>
          </ResponsiveContainer>
        )}
      </div>
    </section>
  );
}

function Skeleton() {
  return (
    <div className="dd-body">
      <div className="dd-metrics">{Array.from({ length: 6 }).map((_, i) => <div key={i} className="dd-metric sk" />)}</div>
      <div className="ov-grid g-6-6"><div className="ov-card sk" style={{ height: 240 }} /><div className="ov-card sk" style={{ height: 240 }} /></div>
    </div>
  );
}

export default function DeviceDetail({ device, interfaceMap, activeAlerts, onBack, onDiagnose }) {
  const [tab, setTab] = useState('overview');
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState('');
  const [showRaw, setShowRaw] = useState(false);

  const load = useCallback(async ({ force = false, quiet = false } = {}) => {
    if (force) setRefreshing(true); else if (!quiet) setLoading(true);
    try {
      const d = await getDeviceOverview(device.id, force);
      setData(d); setError('');
    } catch (e) {
      setError(e.message || 'Could not load device data');
    } finally {
      setLoading(false); setRefreshing(false);
    }
  }, [device.id]);

  // fresh device -> reset and load; then keep the graphs current
  useEffect(() => {
    setTab('overview'); setData(null); setShowRaw(false);
    load();
  }, [device.id, load]);
  useAutoRefresh(() => load({ quiet: true }));

  const s = STATUS[device.status] || STATUS.unknown;
  const m = data?.metrics;
  const hw = data?.hardware;

  // Interface state: prefer the live SSE map, fall back to what the API returned.
  const ifaces = useMemo(() => {
    const live = interfaceMap[device.id];
    if (live && Object.keys(live).length) return Object.entries(live).map(([name, status]) => ({ name, status }));
    return data?.interfaces || [];
  }, [interfaceMap, device.id, data]);
  const ifUp = ifaces.filter(i => i.status === 'up').length;

  // InterfacePanel reads a { device_id: { iface: state } } map that is otherwise only
  // filled by live poll events; seed it with what the API returned so it's never blank.
  const panelMap = useMemo(
    () => ({ ...interfaceMap, [device.id]: Object.fromEntries(ifaces.map(i => [i.name, i.status])) }),
    [interfaceMap, device.id, ifaces]);

  const deviceAlerts = useMemo(
    () => activeAlerts.filter(a => a.device_id === device.id || a.device_name === device.name),
    [activeAlerts, device]);

  const tabs = [
    { id: 'overview',   label: 'Overview',   icon: LayoutDashboard },
    { id: 'interfaces', label: 'Interfaces', icon: Cable, count: ifaces.length || null },
    { id: 'console',    label: 'Console',    icon: Terminal },
  ];

  return (
    <div className="dd">
      <div className="dd-head">
        <button className="btn sm ghost" onClick={onBack}><ArrowLeft size={13} /> All devices</button>
        <div className="dd-title">
          <h2 className="mono">{device.name}</h2>
          <span className={`badge ${s.cls}`}><span className="dot-s" style={{ background: 'currentColor' }} />{s.label}</span>
          <span className="dd-sub mono">{device.ip}</span>
          <span className="dd-sub">{[device.vendor, device.os_type, device.role].filter(Boolean).join(' · ')}</span>
        </div>
        <div style={{ flex: 1 }} />
        {data?.errors?.length > 0 && <span className="dd-warn" title={data.errors.join('\n')}><AlertTriangle size={13} /> Partial data</span>}
        <button className="btn sm" onClick={() => load({ force: true })} disabled={refreshing}>
          <RefreshCw size={13} className={refreshing ? 'spin' : ''} /> {refreshing ? 'Collecting…' : 'Refresh'}
        </button>
      </div>

      <div className="dd-tabs">
        {tabs.map(({ id, label, icon: Icon, count }) => (
          <button key={id} className={tab === id ? 'on' : ''} onClick={() => setTab(id)}>
            <Icon size={14} />{label}{count ? <span className="n">{count}</span> : null}
          </button>
        ))}
      </div>

      {tab === 'overview' && (
        loading && !data ? <Skeleton /> : error && !data ? (
          <div className="ov-empty" style={{ marginTop: 60 }}>
            <AlertTriangle size={26} style={{ color: 'var(--amber)' }} />
            <div className="t">Couldn't load this device</div>
            <div className="s">{error}</div>
            <button className="btn sm" style={{ marginTop: 10 }} onClick={() => load()}>Try again</button>
          </div>
        ) : (
          <div className="dd-body">
            <div className="dd-metrics">
              <Metric icon={Cpu} label="CPU" value={m?.cpu != null ? Math.round(m.cpu) : null} unit="%" pct={m?.cpu} color={level(m?.cpu)}
                hint={m?.cpu == null ? 'No sample yet' : 'Latest sample'} />
              <Metric icon={MemoryStick} label="Memory" value={m?.mem != null ? Math.round(m.mem) : null} unit="%" pct={m?.mem} color={level(m?.mem)}
                hint={m?.mem == null ? 'No sample yet' : 'Memory in use'} />
              <Metric icon={Clock} label="Uptime" value={hw?.uptime ? hw.uptime.split(',').slice(0, 2).join(',') : null} hint={hw?.uptime ? 'Since last reload' : 'Not reported'} />
              <Metric icon={Gauge} label="Latency" value={m?.latency != null ? m.latency.toFixed(1) : null} unit=" ms"
                hint={m?.loss != null ? `${m.loss.toFixed(0)}% packet loss` : 'From ICMP probes'} color={m?.latency > 150 ? 'var(--amber)' : undefined} />
              <Metric icon={Cable} label="Interfaces up" value={ifaces.length ? `${ifUp}/${ifaces.length}` : null}
                hint={ifaces.length ? `${ifaces.length - ifUp} not up` : 'No interface data'} color={ifaces.length && ifUp < ifaces.length ? 'var(--amber)' : undefined} />
              <Metric icon={AlertTriangle} label="Active issues" value={deviceAlerts.length}
                hint={deviceAlerts.length ? 'See list below' : 'None'} color={deviceAlerts.length ? 'var(--red)' : 'var(--green)'} />
            </div>

            <div className="ov-grid g-6-6">
              <HistoryChart title="CPU utilisation" id="cpu" color="var(--cyan)" data={m?.history?.cpu_pct} />
              <HistoryChart title="Memory utilisation" id="mem" color="var(--purple)" data={m?.history?.mem_pct} />
            </div>

            <div className="ov-grid g-6-6">
              <section className="ov-card">
                <header className="ov-card-head"><div><h3>Hardware</h3><p>Platform and chassis</p></div></header>
                <div className="ov-card-body">
                  {hw?.error && !hw.model && <div className="dd-note">Couldn't read hardware details: {hw.error}</div>}
                  <dl className="dd-specs">
                    <Spec label="Model" value={hw?.model} />
                    <Spec label="Serial number" value={hw?.serial} mono />
                    <Spec label="Vendor" value={device.vendor} />
                    <Spec label="Role" value={device.role} />
                  </dl>
                </div>
              </section>
              <section className="ov-card">
                <header className="ov-card-head"><div><h3>Software &amp; management</h3><p>How this device is monitored</p></div></header>
                <div className="ov-card-body">
                  <dl className="dd-specs">
                    <Spec label="Operating system" value={device.os_type} />
                    <Spec label="Software version" value={hw?.os_version} mono />
                    <Spec label="Management IP" value={device.ip} mono />
                    <Spec label="SSH / SNMP" value={`${device.ssh_port ?? 22} / ${device.snmp_port ?? 161}`} mono />
                    <Spec label="Last polled" value={device.last_poll ? timeAgo(device.last_poll) : null} />
                    <Spec label="Device type" value={device.device_type} mono />
                  </dl>
                </div>
              </section>
            </div>

            <section className="ov-card">
              <header className="ov-card-head">
                <div><h3>Hardware inventory</h3><p>{hw?.inventory?.length ? `${hw.inventory.length} components` : 'Chassis, cards and modules'}</p></div>
              </header>
              <div className="ov-card-body flush">
                {hw?.inventory?.length ? (
                  <div className="dd-table-wrap">
                    <table className="dd-table">
                      <thead><tr><th>Name</th><th>Description</th><th>Part number</th><th>Serial</th></tr></thead>
                      <tbody>
                        {hw.inventory.map((r, i) => (
                          <tr key={i}>
                            <td className="mono">{r.name}</td><td>{r.descr}</td>
                            <td className="mono">{r.pid || '—'}</td><td className="mono">{r.sn || '—'}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ) : (
                  <div className="dd-note" style={{ margin: 16 }}>
                    {hw ? 'No component list could be parsed from this device.' : 'Inventory is collected over SSH. Press Refresh once the device is reachable.'}
                  </div>
                )}
                {(hw?.raw_version || hw?.raw_inventory) && (
                  <>
                    <button className="dd-raw-toggle" onClick={() => setShowRaw(v => !v)}>
                      {showRaw ? <ChevronDown size={14} /> : <ChevronRight size={14} />} Raw device output
                    </button>
                    {showRaw && <pre className="dd-raw">{[hw.raw_version, hw.raw_inventory].filter(Boolean).join('\n\n')}</pre>}
                  </>
                )}
              </div>
            </section>

            <section className="ov-card">
              <header className="ov-card-head"><div><h3>Active issues on this device</h3><p>{deviceAlerts.length ? `${deviceAlerts.length} open` : 'Nothing open'}</p></div></header>
              <div className="ov-card-body flush">
                {deviceAlerts.length === 0 ? (
                  <div className="ov-empty" style={{ height: 110 }}>
                    <CheckCircle2 size={22} style={{ color: 'var(--green)' }} />
                    <div className="s">No active issues on {device.name}.</div>
                  </div>
                ) : (
                  <ul className="dd-issues">
                    {deviceAlerts.map(a => {
                      const cat = categorize(a); const C = CATEGORIES[cat]; const sev = SEVERITY[a.severity] || SEVERITY.P4;
                      return (
                        <li key={a.id}>
                          <span className="sev" style={{ background: sev.color }} title={sev.label} />
                          <div className="txt">
                            <div className="t">{a.type}{a.interface ? <span className="mono"> · {a.interface}</span> : null}</div>
                            <div className="s">{a.description}</div>
                          </div>
                          <span className="cat" style={{ color: C.color }}><C.icon size={12} />{cat}</span>
                          <span className="when">{timeAgo(a.triggered_at)}</span>
                          <button className="btn sm" onClick={() => onDiagnose(a)}>Diagnose</button>
                        </li>
                      );
                    })}
                  </ul>
                )}
              </div>
            </section>
          </div>
        )
      )}

      {tab === 'interfaces' && (
        <div className="dd-fill">
          <InterfacePanel device={device} interfaceMap={panelMap} alerts={activeAlerts} onDiagnose={onDiagnose} />
        </div>
      )}

      {tab === 'console' && (
        <div className="dd-fill"><DiagnosticsPanel selectedDevice={device} /></div>
      )}
    </div>
  );
}
