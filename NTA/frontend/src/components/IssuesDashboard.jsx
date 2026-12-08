import React, { useState, useMemo } from 'react';
import { CheckCircle2, ChevronRight, ChevronDown, Copy, Search, Stethoscope, Check, Repeat } from 'lucide-react';
import { resolveAlert } from '../utils/api';
import { toast } from './Toast';
import { copyText } from '../utils/clipboard';
import { categorize, CATEGORIES } from '../utils/categories';

const SEV = {
  P1: { cls: 'red',    label: 'Critical', dot: 'var(--red)' },
  P2: { cls: 'amber',  label: 'High',     dot: 'var(--amber)' },
  P3: { cls: 'blue',   label: 'Medium',   dot: 'var(--cyan)' },
  P4: { cls: 'gray',   label: 'Low',      dot: 'var(--text3)' },
};
const STATUS = {
  new:        { cls: 'purple', label: 'New' },
  diagnosing: { cls: 'blue',   label: 'Diagnosing' },
  rca:        { cls: 'amber',  label: 'RCA ready' },
  resolved:   { cls: 'green',  label: 'Resolved' },
};

function timeAgo(iso) {
  const s = Math.max(0, (Date.now() - new Date(iso + (iso.endsWith('Z') ? '' : 'Z')).getTime()) / 1000);
  if (s < 60) return 'just now';
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}

const FALLBACK = {
  summary: 'A monitored condition crossed its alert threshold.',
  impact: 'Depends on the affected device or service.',
  causes: [], steps: ['Run Diagnose to collect CLI evidence.', 'Fix the cause, then Resolve.'], commands: [],
};

function CopyButton({ text }) {
  const [done, setDone] = useState(false);
  return (
    <button className="btn sm ghost copy" onClick={async (e) => {
      e.stopPropagation();
      const okCopy = await copyText(text);
      if (okCopy) { setDone(true); setTimeout(() => setDone(false), 1500); }
      else toast('Copy blocked by the browser — text shown to copy manually', 'error');
    }}>
      {done ? <Check size={12} /> : <Copy size={12} />} {done ? 'Copied' : 'Copy'}
    </button>
  );
}

function IssueDetail({ alert }) {
  const a = alert.advice || FALLBACK;
  return (
    <div className="issue-detail">
      <div>
        <h4>What is happening</h4>
        <p style={{ color: 'var(--text1)' }}>{alert.description}</p>
        <p style={{ marginTop: 6 }}>{a.summary}</p>
        <h4>Impact</h4>
        <p>{a.impact}</p>
        {a.causes?.length > 0 && (<><h4>Likely causes</h4><ul>{a.causes.map((c, i) => <li key={i}>{c}</li>)}</ul></>)}
      </div>
      <div>
        <h4>How to bring it back to normal</h4>
        <ol>{a.steps.map((s, i) => <li key={i}>{s}</li>)}</ol>
        {a.commands?.length > 0 && (
          <>
            <h4>Suggested commands</h4>
            <div className="codebox"><CopyButton text={a.commands.join('\n')} />{a.commands.join('\n')}</div>
            <p style={{ fontSize: 12, color: 'var(--text3)', marginTop: 6 }}>
              Review before running. Use <strong>Diagnose</strong> to let the agent check the device and apply the fix for you.
            </p>
          </>
        )}
        <h4>Details</h4>
        <p style={{ fontSize: 12 }}>
          Device <span className="mono">{alert.device_name}</span>
          {alert.interface ? <> · Interface <span className="mono">{alert.interface}</span></> : null}
          {' · '}First seen {new Date(alert.triggered_at + 'Z').toLocaleString()}
          {alert.ticket_id ? <> · Ticket <span className="mono">{alert.ticket_id}</span></> : null}
        </p>
      </div>
    </div>
  );
}

export default function IssuesDashboard({ alerts, onDiagnose, onRefresh }) {
  const [sev, setSev] = useState('all');
  const [query, setQuery] = useState('');
  const [open, setOpen] = useState(() => new Set());
  const [resolving, setResolving] = useState(null);

  const counts = useMemo(() => ({
    total: alerts.length,
    P1: alerts.filter(a => a.severity === 'P1').length,
    P2: alerts.filter(a => a.severity === 'P2').length,
    diagnosing: alerts.filter(a => a.status === 'diagnosing').length,
  }), [alerts]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return alerts.filter(a =>
      (sev === 'all' || a.severity === sev) &&
      (!q || `${a.device_name} ${a.type} ${a.description} ${a.interface || ''}`.toLowerCase().includes(q)));
  }, [alerts, sev, query]);

  const toggle = (id) => setOpen(prev => { const n = new Set(prev); n.has(id) ? n.delete(id) : n.add(id); return n; });

  const handleResolve = async (alert) => {
    setResolving(alert.id);
    try {
      await resolveAlert(alert.id);
      toast('Issue resolved', 'success');
      onRefresh();
    } catch (e) { toast(e.message, 'error'); }
    finally { setResolving(null); }
  };

  return (
    <div style={{ height: '100%', minHeight: 0, display: 'flex', flexDirection: 'column' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 12, padding: '12px 16px', borderBottom: '1px solid var(--border)', flexWrap: 'wrap' }}>
        <div className="seg" style={{ minWidth: 300 }}>
          {[['all', `All ${counts.total}`], ['P1', `Critical ${counts.P1}`], ['P2', `High ${counts.P2}`], ['P3', 'Medium'], ['P4', 'Low']].map(([k, l]) => (
            <button key={k} className={sev === k ? 'on' : ''} onClick={() => setSev(k)} style={{ textTransform: 'none' }}>{l}</button>
          ))}
        </div>
        <div className="input-wrap" style={{ width: 260 }}>
          <input className="input" placeholder="Search device, type, interface" value={query} onChange={e => setQuery(e.target.value)} />
          <button type="button" tabIndex={-1} style={{ pointerEvents: 'none' }}><Search size={14} /></button>
        </div>
        <div style={{ flex: 1 }} />
        <span style={{ fontSize: 12, color: 'var(--text3)' }}>
          {counts.diagnosing ? `${counts.diagnosing} being diagnosed · ` : ''}Click an issue for details and the suggested fix
        </span>
      </div>

      <div style={{ flex: 1, overflowY: 'auto' }}>
        {filtered.length === 0 ? (
          <div className="empty">
            <CheckCircle2 size={30} style={{ color: 'var(--green)', marginBottom: 10 }} />
            <div style={{ color: 'var(--text1)', fontWeight: 650, fontSize: 15 }}>{alerts.length ? 'No matching issues' : 'All clear'}</div>
            <div style={{ marginTop: 3 }}>{alerts.length ? 'Try a different filter.' : 'No active issues on any device.'}</div>
          </div>
        ) : filtered.map(alert => {
          const s = SEV[alert.severity] || SEV.P4;
          const st = STATUS[alert.status] || STATUS.new;
          const isOpen = open.has(alert.id);
          return (
            <div key={alert.id} className="issue-row">
              <div className="issue-main" onClick={() => toggle(alert.id)}>
                {isOpen ? <ChevronDown size={15} color="var(--text3)" /> : <ChevronRight size={15} color="var(--text3)" />}
                <span className={`badge ${s.cls}`} title={s.label}>{alert.severity}</span>
                <div style={{ minWidth: 0 }}>
                  <div style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--text1)', display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                    {alert.type}
                    {(() => { const n = categorize(alert); const C = CATEGORIES[n]; return (
                      <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 11, fontWeight: 600, color: C.color,
                        padding: '1px 7px', borderRadius: 5, background: `color-mix(in srgb, ${C.color} 13%, transparent)` }}>
                        <C.icon size={11} />{n}
                      </span>); })()}
                  </div>
                  <div className="mono" style={{ fontSize: 12, color: 'var(--cyan)' }}>
                    {alert.device_name}{alert.interface ? ` · ${alert.interface}` : ''}
                  </div>
                </div>
                <div className="hide-md" style={{ fontSize: 12.5, color: 'var(--text2)', overflow: 'hidden', textOverflow: 'ellipsis', display: '-webkit-box', WebkitLineClamp: 2, WebkitBoxOrient: 'vertical' }}>
                  {alert.description}
                  {alert.occurrences > 1 && (
                    <span className="badge gray" style={{ marginLeft: 8 }} title="Times this issue was raised again"><Repeat size={10} /> ×{alert.occurrences}</span>
                  )}
                </div>
                <span className="hide-md" style={{ fontSize: 12, color: 'var(--text3)', whiteSpace: 'nowrap' }}>{timeAgo(alert.triggered_at)}</span>
                <span className={`badge ${st.cls} hide-md`}>{st.label}</span>
                <div style={{ display: 'flex', gap: 6 }} onClick={e => e.stopPropagation()}>
                  <button className="btn sm" onClick={() => onDiagnose(alert)} disabled={alert.status === 'diagnosing'}><Stethoscope size={12} /> Diagnose</button>
                  <button className="btn sm" onClick={() => handleResolve(alert)} disabled={resolving === alert.id}><Check size={12} /> Resolve</button>
                </div>
              </div>
              {isOpen && <IssueDetail alert={alert} />}
            </div>
          );
        })}
      </div>
    </div>
  );
}
