import React, { useState, useEffect } from 'react';
import { Trash2, Pencil, Plus, Eye, EyeOff, X, Search } from 'lucide-react';
import { addDevice, updateDevice } from '../utils/api';
import { toast } from './Toast';

const STATUS = {
  up:         { cls: 'green',  label: 'Up' },
  down:       { cls: 'red',    label: 'Down' },
  degraded:   { cls: 'amber',  label: 'Degraded' },
  diagnosing: { cls: 'blue',   label: 'Diagnosing' },
  unknown:    { cls: 'gray',   label: 'Unknown' },
};

function StatusBadge({ status }) {
  const s = STATUS[status] || STATUS.unknown;
  return <span className={`badge ${s.cls}`}><span className="dot-s" style={{ background: 'currentColor' }} />{s.label}</span>;
}

const ROLES = ['Core Router', 'Edge Router', 'Distribution Switch', 'Spine Switch', 'Leaf Switch', 'Firewall'];
const TYPES = ['cisco_xr', 'cisco_ios', 'cisco_nxos', 'junos', 'arista_eos', 'nokia_srl'];

function blankForm() {
  return { name: '', ip: '', device_type: 'cisco_xr', role: 'Core Router',
           username: '', password: '', port: 22, snmp_community: 'public', snmp_port: 161 };
}

/** One form for both Add and Edit — identical fields, edit just pre-fills them. */
function DeviceFormModal({ device, onClose, onSaved }) {
  const editing = !!device;
  const [form, setForm] = useState(() => editing ? {
    name: device.name, ip: device.ip, device_type: device.device_type || 'cisco_ios',
    role: device.role || 'Core Router', username: device.ssh_user || '', password: '',
    port: device.ssh_port ?? 22, snmp_community: device.snmp_community || 'public',
    snmp_port: device.snmp_port ?? 161,
  } : blankForm());
  const [showPw, setShowPw] = useState(false);
  const [showAdv, setShowAdv] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    const onKey = (e) => e.key === 'Escape' && onClose();
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  const set = (k) => (e) => setForm(p => ({ ...p, [k]: e.target.value }));

  const submit = async (e) => {
    e.preventDefault();
    setError('');
    if (!form.name.trim() || !form.ip.trim()) { setError('Hostname and IP address are required.'); return; }
    const payload = {
      name: form.name.trim(), ip: form.ip.trim(), device_type: form.device_type.trim(),
      role: form.role, ssh_user: form.username, ssh_port: parseInt(form.port, 10) || 22,
      snmp_community: form.snmp_community, snmp_port: parseInt(form.snmp_port, 10) || 161,
    };
    if (form.password) payload.ssh_pass = form.password;     // blank on edit = keep current
    setSaving(true);
    try {
      const saved = editing ? await updateDevice(device.id, payload) : await addDevice(payload);
      toast(editing ? `${saved.name} updated` : `Device ${saved.name} added`, 'success');
      onSaved(saved);
      onClose();
    } catch (err) {
      setError(err.message);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="modal-backdrop" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <form className="modal" onSubmit={submit}>
        <div className="modal-head">
          <div>
            <div className="modal-title">{editing ? `Edit ${device.name}` : 'Add device'}</div>
            <div className="modal-sub">{editing ? 'Changes apply immediately and the device is re-polled.' : 'SSH credentials are used for diagnostics and fixes.'}</div>
          </div>
          <button type="button" className="icon-btn" onClick={onClose} aria-label="Close"><X size={15} /></button>
        </div>

        <div className="modal-body">
          {error && <div className="form-error">{error}</div>}

          <div className="field-row">
            <div className="field">
              <label>Hostname</label>
              <input className="input" value={form.name} onChange={set('name')} placeholder="router-01" autoFocus />
            </div>
            <div className="field">
              <label>IP address</label>
              <input className="input mono" value={form.ip} onChange={set('ip')} placeholder="192.168.1.1" />
            </div>
          </div>

          <div className="field-row">
            <div className="field">
              <label>Device type</label>
              <input className="input" list="device-types" value={form.device_type} onChange={set('device_type')} />
              <datalist id="device-types">{TYPES.map(t => <option key={t} value={t} />)}</datalist>
            </div>
            <div className="field">
              <label>Role</label>
              <select className="input" value={form.role} onChange={set('role')}>
                {[...new Set([form.role, ...ROLES])].map(r => <option key={r}>{r}</option>)}
              </select>
            </div>
          </div>

          <div className="field-row">
            <div className="field">
              <label>SSH username</label>
              <input className="input" value={form.username} onChange={set('username')} autoComplete="off" />
            </div>
            <div className="field">
              <label>SSH password</label>
              <div className="input-wrap">
                <input className="input" type={showPw ? 'text' : 'password'} value={form.password}
                  onChange={set('password')} autoComplete="new-password"
                  placeholder={editing ? '•••••••• (unchanged)' : ''} />
                <button type="button" onClick={() => setShowPw(v => !v)} aria-label="Toggle password visibility">
                  {showPw ? <EyeOff size={14} /> : <Eye size={14} />}
                </button>
              </div>
              {editing && <div className="hint">Leave blank to keep the current password.</div>}
            </div>
          </div>

          <button type="button" className="adv-toggle" onClick={() => setShowAdv(v => !v)}>
            {showAdv ? 'Hide' : 'Show'} advanced (SSH port, SNMP)
          </button>
          {showAdv && (
            <div className="field-row">
              <div className="field"><label>SSH port</label>
                <input className="input mono" type="number" value={form.port} onChange={set('port')} /></div>
              <div className="field"><label>SNMP port</label>
                <input className="input mono" type="number" value={form.snmp_port} onChange={set('snmp_port')} /></div>
              <div className="field" style={{ gridColumn: '1 / -1' }}><label>SNMP community</label>
                <input className="input mono" value={form.snmp_community} onChange={set('snmp_community')} /></div>
            </div>
          )}
        </div>

        <div className="modal-foot">
          <button type="button" className="btn" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn primary" disabled={saving}>
            {saving ? 'Saving…' : editing ? 'Save changes' : 'Add device'}
          </button>
        </div>
      </form>
    </div>
  );
}

export default function DeviceSidebar({ devices, selectedDevice, onSelect, onDeviceAdded, onDeviceUpdated, onDeviceDeleted, wide = false }) {
  const [search, setSearch] = useState('');
  const [filterStatus, setFilterStatus] = useState('all');
  const [formFor, setFormFor] = useState(null);          // null | 'new' | device
  const [confirmDeleteId, setConfirmDeleteId] = useState(null);

  const q = search.toLowerCase();
  const filtered = devices.filter(d =>
    (d.name.toLowerCase().includes(q) || d.ip.includes(search)) &&
    (filterStatus === 'all' || d.status === filterStatus));

  return (
    <aside style={wide
      ? { flex: 1, minWidth: 0, minHeight: 0, background: 'var(--navy)', display: 'flex', flexDirection: 'column' }
      : { width: 280, background: 'var(--navy2)', borderRight: '1px solid var(--border)', display: 'flex', flexDirection: 'column', flexShrink: 0 }}>
      <div style={{ padding: '16px 14px 12px', borderBottom: '1px solid var(--border)' }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 12 }}>
          <span style={{ fontSize: 12, fontWeight: 700, color: 'var(--text2)', textTransform: 'uppercase', letterSpacing: '.08em' }}>
            Devices <span style={{ color: 'var(--text3)', fontWeight: 600 }}>{devices.length}</span>
          </span>
          <button className="btn sm primary" onClick={() => setFormFor('new')}><Plus size={13} /> Add</button>
        </div>
        <div className="input-wrap" style={{ marginBottom: 8 }}>
          <input className="input" value={search} onChange={e => setSearch(e.target.value)} placeholder="Search name or IP" />
          <button type="button" tabIndex={-1} style={{ pointerEvents: 'none' }}><Search size={14} /></button>
        </div>
        <div className="seg">
          {['all', 'up', 'degraded', 'down'].map(s => (
            <button key={s} className={filterStatus === s ? 'on' : ''} onClick={() => setFilterStatus(s)}>{s}</button>
          ))}
        </div>
      </div>

      <div style={wide
        ? { flex: 1, overflowY: 'auto', padding: 16, display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(320px, 1fr))', gap: 10, alignContent: 'start' }
        : { flex: 1, overflowY: 'auto', padding: 8 }}>
        {filtered.length === 0 && <div className="empty" style={{ padding: '28px 8px', fontSize: 13, gridColumn: '1 / -1' }}>No devices found</div>}
        {filtered.map(device => {
          const sel = selectedDevice?.id === device.id;
          const confirming = confirmDeleteId === device.id;
          return (
            <div key={device.id} className={`dev-item${sel ? ' sel' : ''}`} onClick={() => !confirming && onSelect(device)}>
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
                <span style={{ fontSize: 13.5, fontWeight: 600, color: sel ? 'var(--cyan)' : 'var(--text1)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                  {device.name}
                </span>
                <StatusBadge status={device.status} />
              </div>
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginTop: 3 }}>
                <div style={{ minWidth: 0 }}>
                  <div className="mono" style={{ fontSize: 12, color: 'var(--text2)' }}>{device.ip}</div>
                  <div style={{ fontSize: 11.5, color: 'var(--text3)' }}>{device.os_type} · {device.role}</div>
                </div>
                <div className="dev-actions" onClick={e => e.stopPropagation()}>
                  <button className="edit" title="Edit device" aria-label={`Edit ${device.name}`} onClick={() => setFormFor(device)}><Pencil size={13} /></button>
                  <button className="del" title="Delete device" aria-label={`Delete ${device.name}`} onClick={() => setConfirmDeleteId(device.id)}><Trash2 size={13} /></button>
                </div>
              </div>

              {confirming && (
                <div onClick={e => e.stopPropagation()} style={{ marginTop: 8, padding: '9px 10px', borderRadius: 8, background: 'rgba(244,97,109,.08)', border: '1px solid rgba(244,97,109,.3)' }}>
                  <div style={{ fontSize: 12, color: 'var(--text1)', marginBottom: 8 }}>Delete <strong>{device.name}</strong>? This can't be undone.</div>
                  <div style={{ display: 'flex', gap: 6, justifyContent: 'flex-end' }}>
                    <button className="btn sm" onClick={() => setConfirmDeleteId(null)}>Cancel</button>
                    <button className="btn sm danger" onClick={() => { onDeviceDeleted(device); setConfirmDeleteId(null); }}>Delete</button>
                  </div>
                </div>
              )}
            </div>
          );
        })}
      </div>

      {formFor && (
        <DeviceFormModal
          device={formFor === 'new' ? null : formFor}
          onClose={() => setFormFor(null)}
          onSaved={(d) => (formFor === 'new' ? onDeviceAdded(d) : onDeviceUpdated(d))}
        />
      )}
    </aside>
  );
}
