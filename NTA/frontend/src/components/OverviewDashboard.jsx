import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  ResponsiveContainer, PieChart, Pie, Cell, AreaChart, Area, BarChart, Bar,
  XAxis, YAxis, CartesianGrid, Tooltip, Legend,
} from 'recharts';
import {
  Server, ShieldAlert, Ticket, Flame, Cpu, MemoryStick, CheckCircle2, ArrowRight,
  BellRing, Grid3x3, RefreshCw, ChevronDown, ChevronUp, Maximize2, Minimize2, Download, ArrowUpDown,
} from 'lucide-react';
import { getFleetMetrics, getTickets } from '../utils/api';
import { categorize, CATEGORIES, SEVERITY, timeAgo } from '../utils/categories';
import { useDashboardPrefs, REFRESH_OPTIONS } from '../utils/dashboardPrefs';

const STATUS_META = {
  up:         { label: 'Up',         color: 'var(--green)' },
  degraded:   { label: 'Degraded',   color: 'var(--amber)' },
  down:       { label: 'Down',       color: 'var(--red)' },
  diagnosing: { label: 'Diagnosing', color: 'var(--cyan)' },
  unknown:    { label: 'Unknown',    color: 'var(--gray2)' },
};

const IFACE_META = {
  up:           { label: 'Up',         color: 'var(--green)' },
  down:         { label: 'Down',       color: 'var(--red)' },
  'admin-down': { label: 'Admin down', color: 'var(--amber)' },
  unknown:      { label: 'Unknown',    color: 'var(--gray2)' },
};

// Dashboard views — each one is a different selection of widgets.
const VIEWS = {
  snapshot: { label: 'Network Snapshot',          sections: ['kpi', 'heat', 'alarms', 'top', 'resource', 'sev', 'type', 'affected', 'trend'] },
  health:   { label: 'Device Health & Resources', sections: ['kpi', 'heat', 'top', 'resource'] },
  alarms:   { label: 'Alarms & Incidents',        sections: ['kpi', 'sev', 'type', 'affected', 'trend', 'recent'] },
};

const RANGES = {
  '1h':  { label: 'Last hour',     span: 3600e3,      step: 5 * 60e3,  day: false },
  '6h':  { label: 'Last 6 hours',  span: 6 * 3600e3,  step: 30 * 60e3, day: false },
  '24h': { label: 'Last 24 hours', span: 24 * 3600e3, step: 3600e3,    day: false },
  '7d':  { label: 'Last 7 days',   span: 7 * 86400e3, step: 86400e3,   day: true },
};

const REFRESH = REFRESH_OPTIONS;

const tooltipStyle = {
  contentStyle: {
    background: 'var(--navy3)', border: '1px solid var(--border2)', borderRadius: 8,
    fontSize: 12, color: 'var(--text1)', boxShadow: 'var(--shadow-soft)',
  },
  labelStyle: { color: 'var(--text2)', marginBottom: 2 },
  itemStyle: { color: 'var(--text1)' },
  cursor: { fill: 'rgba(var(--accent-rgb), 0.06)' },
};
const axisTick = { fill: 'var(--text3)', fontSize: 11 };

/** Widget frame: collapsible, and can be maximised to a full-screen overlay (Esc closes). */
function Card({ title, sub, right, className = '', children }) {
  const [collapsed, setCollapsed] = useState(false);
  const [maxed, setMaxed] = useState(false);

  useEffect(() => {
    if (!maxed) return undefined;
    const onKey = (e) => e.key === 'Escape' && setMaxed(false);
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [maxed]);

  return (
    <>
      {maxed && <div className="ov-backdrop" onClick={() => setMaxed(false)} />}
      <section className={`ov-card ${className}${maxed ? ' maxed' : ''}`}>
        <header className="ov-card-head">
          <div>
            <h3>{title}</h3>
            {sub && <p>{sub}</p>}
          </div>
          <div className="ov-card-tools">
            {right}
            <button className="ov-tool" onClick={() => setCollapsed(c => !c)}
              title={collapsed ? 'Expand widget' : 'Collapse widget'} aria-label={collapsed ? 'Expand widget' : 'Collapse widget'}>
              {collapsed ? <ChevronDown size={14} /> : <ChevronUp size={14} />}
            </button>
            <button className="ov-tool" onClick={() => setMaxed(m => !m)}
              title={maxed ? 'Restore' : 'Maximize'} aria-label={maxed ? 'Restore widget' : 'Maximize widget'}>
              {maxed ? <Minimize2 size={14} /> : <Maximize2 size={14} />}
            </button>
          </div>
        </header>
        {!collapsed && <div className="ov-card-body">{children}</div>}
      </section>
    </>
  );
}

function Kpi({ icon: Icon, label, value, hint, tone, onClick }) {
  return (
    <div className={`ov-kpi${onClick ? ' click' : ''}`} onClick={onClick}
      role={onClick ? 'button' : undefined} tabIndex={onClick ? 0 : undefined}
      onKeyDown={onClick ? (e) => (e.key === 'Enter' || e.key === ' ') && onClick() : undefined}>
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

function ChartEmpty({ icon: Icon = CheckCircle2, tone = 'var(--green)', title, text, h, action }) {
  return (
    <div className="ov-empty" style={h ? { minHeight: h } : undefined}>
      <Icon size={26} style={{ color: tone }} />
      <div className="t">{title}</div>
      {text && <div className="s">{text}</div>}
      {action}
    </div>
  );
}

/** Ring donut with a big number + label centered in the hole. Slices are clickable. */
function RingStat({ data, total, centerIcon: CenterIcon, centerLabel, size = 176, onSliceClick }) {
  return (
    <div className="ov-donut" style={{ width: size, margin: '0 auto' }}>
      <ResponsiveContainer width="100%" height={size}>
        <PieChart>
          <Pie data={data} dataKey="value" innerRadius={size * 0.33} outerRadius={size * 0.46} startAngle={90} endAngle={-270} stroke="none"
            onClick={onSliceClick} style={onSliceClick ? { cursor: 'pointer' } : undefined}>
            {data.map(d => <Cell key={d.key || d.name} fill={d.color} />)}
          </Pie>
          <Tooltip {...tooltipStyle} />
        </PieChart>
      </ResponsiveContainer>
      <div className="ov-donut-center">
        {CenterIcon && <CenterIcon size={16} style={{ color: 'var(--text3)', marginBottom: 2 }} />}
        <b>{total}</b>
        <span>{centerLabel}</span>
      </div>
    </div>
  );
}

/** One grid row of widgets; empty rows vanish, a lone widget spans the full width. */
function Row({ cls, children }) {
  const kids = React.Children.toArray(children).filter(Boolean);
  if (!kids.length) return null;
  return <div className={`ov-grid ${kids.length === 1 ? 'g-1' : cls}`}>{kids}</div>;
}

const pct = (v) => (v == null ? '—' : `${Math.round(v)}%`);
const avg = (xs) => (xs.length ? xs.reduce((a, b) => a + b, 0) / xs.length : null);
const loadTone = (v) => (v == null ? 'var(--text3)' : v >= 90 ? 'var(--red)' : v >= 75 ? 'var(--amber)' : 'var(--cyan)');

function MeterCell({ value }) {
  if (value == null) return <span className="muted">—</span>;
  return (
    <div className="mcell">
      <div className="mbar"><i style={{ width: `${Math.min(100, Math.max(0, value))}%`, background: loadTone(value) }} /></div>
      <span className="mono">{Math.round(value)}%</span>
    </div>
  );
}

function downloadCsv(filename, rows) {
  const esc = (v) => `"${String(v ?? '').replace(/"/g, '""')}"`;
  const csv = rows.map(r => r.map(esc).join(',')).join('\r\n');
  const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8' }));
  const a = document.createElement('a');
  a.href = url; a.download = filename;
  document.body.appendChild(a); a.click(); a.remove();
  URL.revokeObjectURL(url);
}

export default function OverviewDashboard({ devices, alerts, tickets, interfaceMap, onOpenDevice, onGoTo }) {
  const [prefs, setSharedPref] = useDashboardPrefs();       // shared with the whole app (Time range + Auto-refresh)
  const VIEW_OK = VIEWS[prefs.view] ? prefs.view : 'snapshot';
  const { range, refreshSec } = prefs;
  const view = VIEW_OK;
  const setPref = (k) => (e) => setSharedPref(k, k === 'refreshSec' ? Number(e.target.value) : e.target.value);

  const [fleet, setFleet] = useState([]);
  const [lastUpdated, setLastUpdated] = useState(null);
  const [refreshing, setRefreshing] = useState(false);
  const [, setTick] = useState(0);
  const [sort, setSort] = useState({ key: 'cpu', dir: 'desc' });

  // Every ticket raised (open AND already resolved) so "Issues raised — last 24 h" counts what was
  // raised in that window, not only what is still open. The server returns only this team's tickets.
  const [raised, setRaised] = useState(null);

  const loadFleet = useCallback((quiet) => {
    if (!quiet) setRefreshing(true);
    getTickets(true).then(setRaised).catch(() => {});
    return getFleetMetrics()
      .then(d => { setFleet(d); setLastUpdated(new Date()); })
      .catch(() => {})
      .finally(() => setRefreshing(false));
  }, []);

  useEffect(() => {
    loadFleet(true);
    if (!refreshSec) return undefined;
    const t = setInterval(() => loadFleet(true), refreshSec * 1000);
    return () => clearInterval(t);
  }, [loadFleet, devices.length, refreshSec]);

  // re-render every 15 s so "Updated 32s ago" and alarm ages stay honest
  useEffect(() => {
    const t = setInterval(() => setTick(n => n + 1), 15000);
    return () => clearInterval(t);
  }, []);

  const S = new Set(VIEWS[view].sections);
  const has = (k) => S.has(k);

  const openTickets = useMemo(() => tickets.filter(t => t.status !== 'resolved'), [tickets]);

  // ── device health ring ──
  const health = useMemo(() => {
    const counts = {};
    devices.forEach(d => { const k = STATUS_META[d.status] ? d.status : 'unknown'; counts[k] = (counts[k] || 0) + 1; });
    return Object.entries(counts).map(([k, v]) => ({ key: k, name: STATUS_META[k].label, value: v, color: STATUS_META[k].color }));
  }, [devices]);

  // ── interface heat-map ──
  const heatmap = useMemo(() => {
    const cells = [];
    const counts = { up: 0, down: 0, 'admin-down': 0, unknown: 0 };
    devices.forEach(d => {
      const ifaces = interfaceMap?.[d.id] || {};
      Object.entries(ifaces).forEach(([name, status]) => {
        const k = IFACE_META[status] ? status : 'unknown';
        counts[k] += 1;
        cells.push({ device: d, name, status: k });
      });
    });
    const rank = { down: 0, 'admin-down': 1, unknown: 2, up: 3 };
    cells.sort((a, b) => rank[a.status] - rank[b.status]);
    return { cells, counts, total: cells.length };
  }, [devices, interfaceMap]);

  // ── severity + category from ACTIVE issues ──
  const bySeverity = useMemo(() => ['P1', 'P2', 'P3', 'P4']
    .map(p => ({ key: p, name: SEVERITY[p].label, value: alerts.filter(a => a.severity === p).length, color: SEVERITY[p].color }))
    .filter(s => s.value > 0), [alerts]);

  const byCategory = useMemo(() => {
    const c = {};
    alerts.forEach(a => { const k = categorize(a); c[k] = (c[k] || 0) + 1; });
    return Object.entries(c).map(([name, value]) => ({ key: name, name, value, color: CATEGORIES[name].color }))
      .sort((a, b) => b.value - a.value);
  }, [alerts]);

  // ── issues raised over the selected time range ──
  const timeline = useMemo(() => {
    const { span, step, day } = RANGES[range];
    const n = Math.round(span / step);
    const tz = -new Date().getTimezoneOffset() * 60000;            // align buckets to LOCAL clock (e.g. IST +5:30)
    const now = Date.now();
    const last = Math.floor((now + tz) / step) * step - tz;
    const first = last - (n - 1) * step;
    const buckets = Array.from({ length: n }, (_, i) => {
      const ts = first + i * step;
      const d = new Date(ts);
      const label = day
        ? d.toLocaleDateString(undefined, { weekday: 'short', day: 'numeric' })
        : `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
      return { ts, label, count: 0 };
    });
    [...(raised || tickets).map(t => t.created_at), ...alerts.filter(a => !a.ticket_id).map(a => a.triggered_at)].forEach(iso => {
      if (!iso) return;
      const t = new Date(iso + (String(iso).endsWith('Z') ? '' : 'Z')).getTime();
      const i = Math.floor((t - first) / step);
      if (i >= 0 && i < n && t <= now) buckets[i].count += 1;
    });
    return buckets;
  }, [tickets, raised, alerts, range]);
  const timelineTotal = timeline.reduce((a, b) => a + b.count, 0);

  // ── most affected devices ──
  const topAffected = useMemo(() => {
    const c = {};
    alerts.forEach(a => { c[a.device_name] = (c[a.device_name] || 0) + 1; });
    const max = Math.max(1, ...Object.values(c));
    return Object.entries(c).sort((a, b) => b[1] - a[1]).slice(0, 5)
      .map(([name, n]) => ({ name, n, w: (n / max) * 100, dev: devices.find(d => d.name === name) }));
  }, [alerts, devices]);

  // ── fleet resource usage ──
  const resource = useMemo(() => fleet
    .filter(f => f.cpu != null || f.mem != null)
    .map(f => ({ name: f.name, CPU: f.cpu != null ? Math.round(f.cpu) : null, Memory: f.mem != null ? Math.round(f.mem) : null })),
  [fleet]);
  const avgCpu = avg(fleet.filter(f => f.cpu != null).map(f => f.cpu));
  const avgMem = avg(fleet.filter(f => f.mem != null).map(f => f.mem));

  // ── top-devices table (sortable) ──
  const deviceRows = useMemo(() => {
    const rows = devices.map(d => {
      const f = fleet.find(x => x.id === d.id) || {};
      return { d, name: d.name, cpu: f.cpu ?? null, mem: f.mem ?? null, latency: f.latency ?? null, loss: f.loss ?? null };
    });
    const { key, dir } = sort;
    const mult = dir === 'asc' ? 1 : -1;
    return rows.sort((a, b) => {
      if (key === 'name') return mult * a.name.localeCompare(b.name);
      if (a[key] == null && b[key] == null) return 0;
      if (a[key] == null) return 1;            // no data always sinks to the bottom
      if (b[key] == null) return -1;
      return mult * (a[key] - b[key]);
    }).slice(0, 8);
  }, [devices, fleet, sort]);
  const toggleSort = (key) => setSort(s => (s.key === key ? { key, dir: s.dir === 'desc' ? 'asc' : 'desc' } : { key, dir: key === 'name' ? 'asc' : 'desc' }));
  const SortTh = ({ k, children }) => (
    <th className={`sortable${sort.key === k ? ' on' : ''}`} onClick={() => toggleSort(k)}>
      {children}<ArrowUpDown size={11} />
    </th>
  );

  const up = devices.filter(d => d.status === 'up').length;
  const p1 = alerts.filter(a => a.severity === 'P1').length;
  const sortedAlerts = useMemo(() => [...alerts].sort((a, b) => String(b.triggered_at).localeCompare(String(a.triggered_at))), [alerts]);
  const recent = sortedAlerts.slice(0, 7);

  const exportAlerts = () => downloadCsv(`active-alarms-${new Date().toISOString().slice(0, 10)}.csv`, [
    ['Severity', 'Type', 'Device', 'Category', 'Status', 'Triggered at', 'Description'],
    ...sortedAlerts.map(a => [SEVERITY[a.severity]?.label || a.severity, a.type, a.device_name, categorize(a), a.status, a.triggered_at, a.description]),
  ]);

  const goAlarms = () => onGoTo('issues');

  return (
    <div className="ov-page">
      {/* ── Dashboard toolbar ── */}
      <div className="ov-toolbar">
        <label className="tb-field">
          <span>Dashboard</span>
          <select className="sel" value={view} onChange={setPref('view')}>
            {Object.entries(VIEWS).map(([k, v]) => <option key={k} value={k}>{v.label}</option>)}
          </select>
        </label>
        <label className="tb-field">
          <span>Time range</span>
          <select className="sel" value={range} onChange={setPref('range')}>
            {Object.entries(RANGES).map(([k, v]) => <option key={k} value={k}>{v.label}</option>)}
          </select>
        </label>
        <div style={{ flex: 1 }} />
        <span className="ov-updated">{lastUpdated ? `Updated ${timeAgo(lastUpdated.toISOString())}` : 'Loading…'}</span>
        <label className="tb-field">
          <span>Auto-refresh</span>
          <select className="sel" value={refreshSec} onChange={setPref('refreshSec')}>
            {REFRESH.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
        </label>
        <button className="btn sm" onClick={() => loadFleet(false)} disabled={refreshing} title="Refresh live metrics now">
          <RefreshCw size={13} className={refreshing ? 'spin' : ''} /> Refresh
        </button>
      </div>

      <div className="ov-title">
        <div>
          <h2>{VIEWS[view].label}</h2>
          <p>Live health of every monitored device. Click any widget, ring segment or row to drill down.</p>
        </div>
      </div>

      {/* KPIs */}
      {has('kpi') && (
        <div className="ov-kpis">
          <Kpi icon={Server} label="Devices online" value={`${up} / ${devices.length}`} onClick={() => onGoTo('devices')}
               hint={devices.length ? `${devices.length - up} need attention` : 'No devices added'}
               tone={devices.length && up < devices.length ? 'var(--amber)' : 'var(--green)'} />
          <Kpi icon={ShieldAlert} label="Active issues" value={alerts.length} onClick={goAlarms}
               hint={alerts.length ? `${p1} critical` : 'All clear'} tone={alerts.length ? 'var(--red)' : 'var(--green)'} />
          <Kpi icon={Ticket} label="Open tickets" value={openTickets.length} onClick={() => onGoTo('tickets')}
               hint={`${tickets.length} total`} tone="var(--purple)" />
          <Kpi icon={Flame} label="Critical (P1)" value={p1} onClick={goAlarms}
               hint={p1 ? 'Act now' : 'None'} tone={p1 ? 'var(--red)' : 'var(--green)'} />
          <Kpi icon={Cpu} label="Avg CPU" value={pct(avgCpu)} hint="across devices" tone="var(--cyan)" />
          <Kpi icon={MemoryStick} label="Avg memory" value={pct(avgMem)} hint="across devices" tone="var(--cyan)" />
        </div>
      )}

      {/* Row — heat-map + alarms */}
      <Row cls="g-7-5">
        {has('heat') && (
          <Card title="Network heat-map" sub="Device health and every known interface state — click a square to open its device">
            {devices.length === 0 ? (
              <ChartEmpty icon={Server} tone="var(--text3)" title="No devices yet" text="Add your first device to start monitoring."
                action={<button className="btn sm primary" style={{ marginTop: 10 }} onClick={() => onGoTo('devices')}>Go to Devices</button>} />
            ) : (
              <div className="ov-heat">
                <div className="ov-heat-ring">
                  <RingStat data={health} total={devices.length} centerLabel="devices" onSliceClick={() => onGoTo('devices')} />
                  <ul className="ov-legend">
                    {health.map(h => <li key={h.key}><i style={{ background: h.color }} />{h.name}<b>{h.value}</b></li>)}
                  </ul>
                </div>
                <div className="ov-heat-grid-wrap">
                  <div className="ov-heat-legend">
                    {Object.entries(IFACE_META).map(([k, v]) => (
                      <span key={k}><i style={{ background: v.color }} />{v.label}<b>{heatmap.counts[k]}</b></span>
                    ))}
                  </div>
                  {heatmap.total === 0 ? (
                    <ChartEmpty icon={Grid3x3} tone="var(--text3)" h={140}
                      title="No interface data yet" text="Interface states arrive live as the poller checks each device." />
                  ) : (
                    <div className="ov-heat-grid">
                      {heatmap.cells.slice(0, 240).map((c, i) => (
                        <span key={i} className="cell" style={{ background: IFACE_META[c.status].color }}
                          onClick={() => onOpenDevice(c.device)}
                          title={`${c.device.name} · ${c.name} — ${IFACE_META[c.status].label}`} />
                      ))}
                    </div>
                  )}
                </div>
              </div>
            )}
          </Card>
        )}

        {has('alarms') && (
          <Card title="Alarms" sub="Active issues, most recent first"
            right={<span className="ov-bell" title={`${alerts.length} active`}><BellRing size={14} /></span>}>
            {alerts.length === 0 ? (
              <ChartEmpty title="All clear" text="No active issues on any device." />
            ) : (
              <>
                <RingStat data={bySeverity} total={alerts.length} centerIcon={BellRing} centerLabel="alarms" size={128} onSliceClick={goAlarms} />
                <ul className="ov-recent" style={{ marginTop: 6 }}>
                  {recent.map(a => {
                    const cat = categorize(a); const C = CATEGORIES[cat]; const sev = SEVERITY[a.severity] || SEVERITY.P4;
                    return (
                      <li key={a.id} onClick={goAlarms}>
                        <span className="sev" style={{ background: sev.color }} title={sev.label} />
                        <div className="txt">
                          <div className="t">{a.type}</div>
                          <div className="s"><span className="mono">{a.device_name}</span> · {timeAgo(a.triggered_at)}</div>
                        </div>
                        <span className="cat" style={{ color: C.color }}><C.icon size={12} />{cat}</span>
                      </li>
                    );
                  })}
                </ul>
                <button className="btn sm ghost" style={{ width: '100%', marginTop: 8, justifyContent: 'center' }} onClick={goAlarms}>
                  View all issues <ArrowRight size={12} />
                </button>
              </>
            )}
          </Card>
        )}
      </Row>

      {/* Row — device table + CPU/memory chart */}
      <Row cls="g-6-6">
        {has('top') && (
          <Card title="Top devices by load" sub="Click a column to sort · click a row to open the device"
            right={<button className="btn sm ghost" onClick={() => onGoTo('devices')}>All devices <ArrowRight size={12} /></button>}>
            {devices.length === 0 ? (
              <ChartEmpty icon={Server} tone="var(--text3)" title="No devices yet" text="Add a device to see its live load here." />
            ) : (
              <div className="ov-table-wrap">
                <table className="ov-table">
                  <thead>
                    <tr>
                      <SortTh k="name">Device</SortTh>
                      <SortTh k="cpu">CPU</SortTh>
                      <SortTh k="mem">Memory</SortTh>
                      <SortTh k="latency">Latency</SortTh>
                      <SortTh k="loss">Loss</SortTh>
                    </tr>
                  </thead>
                  <tbody>
                    {deviceRows.map(r => {
                      const st = STATUS_META[r.d.status] || STATUS_META.unknown;
                      return (
                        <tr key={r.d.id} className="click" onClick={() => onOpenDevice(r.d)}>
                          <td>
                            <span className="sdot" style={{ background: st.color }} title={st.label} />
                            <span className="mono strong">{r.name}</span>
                            <div className="sub mono">{r.d.ip}</div>
                          </td>
                          <td><MeterCell value={r.cpu} /></td>
                          <td><MeterCell value={r.mem} /></td>
                          <td className="mono">{r.latency != null ? `${r.latency.toFixed(1)} ms` : <span className="muted">—</span>}</td>
                          <td className="mono" style={r.loss > 0 ? { color: 'var(--red)' } : undefined}>{r.loss != null ? `${r.loss.toFixed(1)}%` : <span className="muted">—</span>}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </Card>
        )}

        {has('resource') && (
          <Card title="CPU & memory by device" sub="Latest sample per device (refreshes automatically)">
            {resource.length === 0 ? (
              <ChartEmpty icon={Cpu} tone="var(--text3)" title="Collecting metrics…"
                text="The first CPU and memory samples arrive within about a minute of a device coming online." />
            ) : (
              <ResponsiveContainer width="100%" height={260}>
                <BarChart data={resource} margin={{ top: 8, right: 8, left: -18, bottom: 0 }} barGap={4}>
                  <CartesianGrid stroke="var(--border)" vertical={false} />
                  <XAxis dataKey="name" tick={axisTick} tickLine={false} axisLine={false} />
                  <YAxis domain={[0, 100]} unit="%" tick={axisTick} tickLine={false} axisLine={false} />
                  <Tooltip {...tooltipStyle} formatter={(v, n) => [v == null ? 'n/a' : `${v}%`, n]} />
                  <Legend iconType="circle" iconSize={8} wrapperStyle={{ fontSize: 12, color: 'var(--text2)' }} />
                  <Bar dataKey="CPU" fill="var(--cyan)" radius={[5, 5, 0, 0]} maxBarSize={28} />
                  <Bar dataKey="Memory" fill="var(--purple)" radius={[5, 5, 0, 0]} maxBarSize={28} />
                </BarChart>
              </ResponsiveContainer>
            )}
          </Card>
        )}
      </Row>

      {/* Row — breakdown rings + most affected */}
      <Row cls="g-4-4-4">
        {has('sev') && (
          <Card title="Issues by severity" sub="Where the risk is">
            {bySeverity.length === 0 ? (
              <ChartEmpty title="No active issues" text="Everything is running normally." />
            ) : (
              <>
                <RingStat data={bySeverity} total={alerts.length} centerLabel="issues" size={144} onSliceClick={goAlarms} />
                <ul className="ov-legend" style={{ marginTop: 10 }}>
                  {bySeverity.map(s => <li key={s.key}><i style={{ background: s.color }} />{s.name}<b>{s.value}</b></li>)}
                </ul>
              </>
            )}
          </Card>
        )}

        {has('type') && (
          <Card title="Issues by type" sub="Security, hardware, routing…">
            {byCategory.length === 0 ? (
              <ChartEmpty title="No active issues" text="Nothing to categorise." />
            ) : (
              <>
                <RingStat data={byCategory} total={alerts.length} centerLabel="issues" size={144} onSliceClick={goAlarms} />
                <ul className="ov-legend" style={{ marginTop: 10 }}>
                  {byCategory.map(c => <li key={c.key}><i style={{ background: c.color }} />{c.name}<b>{c.value}</b></li>)}
                </ul>
              </>
            )}
          </Card>
        )}

        {has('affected') && (
          <Card title="Most affected devices" sub="By number of active issues">
            {topAffected.length === 0 ? (
              <ChartEmpty title="No affected devices" text="No device has an active issue." />
            ) : (
              <ul className="ov-rank">
                {topAffected.map(d => (
                  <li key={d.name} onClick={() => d.dev && onOpenDevice(d.dev)} className={d.dev ? 'click' : ''}>
                    <div className="row"><span className="mono">{d.name}</span><b>{d.n}</b></div>
                    <div className="bar"><i style={{ width: `${d.w}%` }} /></div>
                  </li>
                ))}
              </ul>
            )}
          </Card>
        )}
      </Row>

      {/* Row — trend (+ full alarm table on the Alarms view) */}
      <Row cls="g-5-7">
        {has('trend') && (
          <Card title={`Issues raised — ${RANGES[range].label.toLowerCase()}`}
            sub={`${timelineTotal} new issue${timelineTotal === 1 ? '' : 's'} in this period`}>
            <ResponsiveContainer width="100%" height={220}>
              <AreaChart data={timeline} margin={{ top: 8, right: 8, left: -18, bottom: 0 }}>
                <defs>
                  <linearGradient id="ovArea" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="0%" stopColor="var(--cyan)" stopOpacity={0.35} />
                    <stop offset="100%" stopColor="var(--cyan)" stopOpacity={0} />
                  </linearGradient>
                </defs>
                <CartesianGrid stroke="var(--border)" vertical={false} />
                <XAxis dataKey="label" tick={axisTick} tickLine={false} axisLine={false} interval={Math.max(0, Math.ceil(timeline.length / 8) - 1)} />
                <YAxis tick={axisTick} tickLine={false} axisLine={false} allowDecimals={false} />
                <Tooltip {...tooltipStyle} formatter={(v) => [v, 'Issues']} />
                <Area type="monotone" dataKey="count" stroke="var(--cyan)" strokeWidth={2} fill="url(#ovArea)" />
              </AreaChart>
            </ResponsiveContainer>
          </Card>
        )}

        {has('recent') && (
          <Card title="Active alarms" sub="Most recent first · click a row to open Alarms"
            right={<button className="btn sm ghost" onClick={exportAlerts} disabled={!alerts.length} title="Download as CSV"><Download size={12} /> CSV</button>}>
            {alerts.length === 0 ? (
              <ChartEmpty title="All clear" text="No active issues on any device." />
            ) : (
              <div className="ov-table-wrap">
                <table className="ov-table">
                  <thead><tr><th>Severity</th><th>Alarm</th><th>Device</th><th>Category</th><th>Age</th></tr></thead>
                  <tbody>
                    {sortedAlerts.slice(0, 10).map(a => {
                      const sev = SEVERITY[a.severity] || SEVERITY.P4; const cat = categorize(a); const C = CATEGORIES[cat];
                      const dev = devices.find(d => d.id === a.device_id || d.name === a.device_name);
                      return (
                        <tr key={a.id} className="click" onClick={goAlarms}>
                          <td><span className="badge" style={{ background: `color-mix(in srgb, ${sev.color} 16%, transparent)`, color: sev.color }}>{sev.label}</span></td>
                          <td className="strong">{a.type}</td>
                          <td>
                            <span className="mono link" onClick={(e) => { if (dev) { e.stopPropagation(); onOpenDevice(dev); } }}>{a.device_name}</span>
                          </td>
                          <td><span className="cat" style={{ color: C.color }}><C.icon size={12} /> {cat}</span></td>
                          <td className="muted">{timeAgo(a.triggered_at)}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </Card>
        )}
      </Row>
    </div>
  );
}
