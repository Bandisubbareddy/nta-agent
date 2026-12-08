import React, { useMemo, useState } from 'react';
import { Download, ArrowUpDown, Server, KeyRound, ShieldOff } from 'lucide-react';

const STATUS_ORDER = { down: 0, degraded: 1, diagnosing: 2, unknown: 3, up: 4 };

function StatusBadge({ status }) {
  const map = {
    up: 'green', down: 'red', degraded: 'amber', diagnosing: 'blue', unknown: 'gray',
  };
  return <span className={`badge ${map[status] || 'gray'}`}>{status || 'unknown'}</span>;
}

function csvEscape(v) {
  const s = String(v ?? '');
  return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
}

export default function InventoryPanel({ devices, onOpenDevice }) {
  const [q, setQ] = useState('');
  const [statusFilter, setStatusFilter] = useState('all');
  const [vendorFilter, setVendorFilter] = useState('all');
  const [sortKey, setSortKey] = useState('name');
  const [sortDir, setSortDir] = useState('asc');

  const vendors = useMemo(() => [...new Set(devices.map(d => d.vendor).filter(Boolean))].sort(), [devices]);

  const rows = useMemo(() => {
    let r = devices.filter(d => {
      if (statusFilter !== 'all' && d.status !== statusFilter) return false;
      if (vendorFilter !== 'all' && d.vendor !== vendorFilter) return false;
      if (q) {
        const t = q.toLowerCase();
        if (!(`${d.name} ${d.ip} ${d.vendor} ${d.os_type} ${d.role}`.toLowerCase().includes(t))) return false;
      }
      return true;
    });
    r.sort((a, b) => {
      let av, bv;
      if (sortKey === 'status') { av = STATUS_ORDER[a.status] ?? 9; bv = STATUS_ORDER[b.status] ?? 9; }
      else { av = (a[sortKey] || '').toString().toLowerCase(); bv = (b[sortKey] || '').toString().toLowerCase(); }
      const cmp = av < bv ? -1 : av > bv ? 1 : 0;
      return sortDir === 'asc' ? cmp : -cmp;
    });
    return r;
  }, [devices, q, statusFilter, vendorFilter, sortKey, sortDir]);

  const toggleSort = (key) => {
    if (sortKey === key) setSortDir(d => (d === 'asc' ? 'desc' : 'asc'));
    else { setSortKey(key); setSortDir('asc'); }
  };

  const counts = useMemo(() => {
    const c = { up: 0, down: 0, degraded: 0, unknown: 0, diagnosing: 0 };
    devices.forEach(d => { c[d.status] = (c[d.status] || 0) + 1; });
    return c;
  }, [devices]);
  const noCreds = devices.filter(d => !d.has_credentials).length;

  const exportCsv = () => {
    const cols = ['name', 'ip', 'status', 'vendor', 'os_type', 'device_type', 'role', 'ssh_port', 'snmp_port', 'has_credentials', 'last_poll'];
    const lines = [cols.join(',')].concat(rows.map(d => cols.map(c => csvEscape(d[c])).join(',')));
    const blob = new Blob([lines.join('\n')], { type: 'text/csv' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url; a.download = `device-inventory-${new Date().toISOString().slice(0, 10)}.csv`;
    a.click(); URL.revokeObjectURL(url);
  };

  const Th = ({ k, children, style }) => (
    <th style={{ cursor: 'pointer', userSelect: 'none', ...style }} onClick={() => toggleSort(k)}>
      <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
        {children}
        <ArrowUpDown size={11} style={{ opacity: sortKey === k ? 1 : 0.3 }} />
      </span>
    </th>
  );

  return (
    <div className="ov-page">
      <div className="ov-title">
        <div>
          <h2>Device inventory</h2>
          <p>Every managed device, its reachability and how it's configured.</p>
        </div>
        <div style={{ flex: 1 }} />
        <button className="btn sm" onClick={exportCsv}><Download size={13} /> Export CSV</button>
      </div>

      <div className="ov-kpis" style={{ gridTemplateColumns: 'repeat(5, minmax(0,1fr))' }}>
        <div className="ov-kpi"><div className="ov-kpi-icon" style={{ color: 'var(--cyan)', background: 'rgba(var(--accent-rgb),.14)' }}><Server size={18} /></div>
          <div className="ov-kpi-text"><div className="ov-kpi-label">Total devices</div><div className="ov-kpi-value">{devices.length}</div></div></div>
        <div className="ov-kpi"><div className="ov-kpi-icon" style={{ color: 'var(--green)', background: 'rgba(47,203,134,.14)' }}><Server size={18} /></div>
          <div className="ov-kpi-text"><div className="ov-kpi-label">Up</div><div className="ov-kpi-value">{counts.up || 0}</div></div></div>
        <div className="ov-kpi"><div className="ov-kpi-icon" style={{ color: 'var(--amber)', background: 'rgba(245,165,36,.14)' }}><Server size={18} /></div>
          <div className="ov-kpi-text"><div className="ov-kpi-label">Degraded</div><div className="ov-kpi-value">{counts.degraded || 0}</div></div></div>
        <div className="ov-kpi"><div className="ov-kpi-icon" style={{ color: 'var(--red)', background: 'rgba(244,97,109,.14)' }}><Server size={18} /></div>
          <div className="ov-kpi-text"><div className="ov-kpi-label">Down</div><div className="ov-kpi-value">{counts.down || 0}</div></div></div>
        <div className="ov-kpi"><div className="ov-kpi-icon" style={{ color: 'var(--text3)', background: 'var(--navy4)' }}><ShieldOff size={18} /></div>
          <div className="ov-kpi-text"><div className="ov-kpi-label">No SSH credentials</div><div className="ov-kpi-value">{noCreds}</div></div></div>
      </div>

      <section className="ov-card">
        <div style={{ display: 'flex', gap: 10, alignItems: 'center', padding: '14px 18px 0', flexWrap: 'wrap' }}>
          <input className="input" style={{ maxWidth: 240 }} placeholder="Search name, IP, OS…" value={q} onChange={e => setQ(e.target.value)} />
          <select className="input" style={{ width: 'auto', height: 34 }} value={statusFilter} onChange={e => setStatusFilter(e.target.value)}>
            <option value="all">All statuses</option>
            <option value="up">Up</option><option value="degraded">Degraded</option>
            <option value="down">Down</option><option value="unknown">Unknown</option>
          </select>
          {vendors.length > 1 && (
            <select className="input" style={{ width: 'auto', height: 34 }} value={vendorFilter} onChange={e => setVendorFilter(e.target.value)}>
              <option value="all">All vendors</option>
              {vendors.map(v => <option key={v} value={v}>{v}</option>)}
            </select>
          )}
          <span style={{ fontSize: 12, color: 'var(--text3)' }}>{rows.length} of {devices.length}</span>
        </div>
        <div className="ov-card-body flush">
          {devices.length === 0 ? (
            <div className="ov-empty" style={{ height: 160 }}>
              <Server size={24} style={{ color: 'var(--text3)' }} />
              <div className="t">No devices yet</div>
              <div className="s">Add a device from the Overview tab to populate the inventory.</div>
            </div>
          ) : rows.length === 0 ? (
            <div className="ov-empty" style={{ height: 140 }}><div className="t">No devices match these filters</div></div>
          ) : (
            <div className="dd-table-wrap">
              <table className="dd-table">
                <thead>
                  <tr>
                    <Th k="name">Device</Th>
                    <Th k="ip">Management IP</Th>
                    <Th k="status">Status</Th>
                    <Th k="vendor">Vendor</Th>
                    <Th k="os_type">OS</Th>
                    <Th k="role">Role</Th>
                    <th>SSH / SNMP</th>
                    <th>Credentials</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map(d => (
                    <tr key={d.id} style={{ cursor: 'pointer' }} onClick={() => onOpenDevice(d)}>
                      <td className="mono" style={{ fontWeight: 600, color: 'var(--text1)' }}>{d.name}</td>
                      <td className="mono">{d.ip}</td>
                      <td><StatusBadge status={d.status} /></td>
                      <td>{d.vendor || '—'}</td>
                      <td>{d.os_type || '—'}</td>
                      <td>{d.role || '—'}</td>
                      <td className="mono">{d.ssh_port ?? 22} / {d.snmp_port ?? 161}</td>
                      <td>
                        {d.has_credentials
                          ? <span className="badge green"><KeyRound size={11} />Configured</span>
                          : <span className="badge gray"><ShieldOff size={11} />None</span>}
                      </td>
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
