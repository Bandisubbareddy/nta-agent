import React, { useState } from 'react';
import { useDashboardPrefs, RANGE_SPANS } from '../utils/dashboardPrefs';

const RANGE_LABEL = { '1h': 'last hour', '6h': 'last 6 hours', '24h': 'last 24 hours', '7d': 'last 7 days' };

const SEV_COLORS = {
  P1: 'var(--red2)',
  P2: 'var(--amber2)',
  P3: 'var(--green2)',
  P4: 'var(--purple2)',
};

function fmtTime(ts) {
  try {
    return new Date(ts).toLocaleTimeString();
  } catch {
    return ts;
  }
}

function TicketRaisedLine({ entry }) {
  const sevColor = SEV_COLORS[entry.severity] || 'var(--text2)';
  return (
    <div style={{ marginBottom: 10, fontSize: 13, lineHeight: 1.6 }}>
      <span style={{ color: 'var(--text3)' }}>[{fmtTime(entry.timestamp)}] </span>
      <span style={{ color: 'var(--cyan)', fontWeight: 700 }}>[TICKET RAISED]</span>{' '}
      <span style={{ color: 'var(--text1)', fontWeight: 700 }}>{entry.ticketId}</span>{' '}
      <span style={{ color: sevColor, fontWeight: 700 }}>({entry.severity})</span>
      <div style={{ paddingLeft: 18, color: 'var(--text2)' }}>
        <div>Device:&nbsp;&nbsp;&nbsp;<span style={{ color: 'var(--text1)' }}>{entry.device}</span></div>
        <div>Cause:&nbsp;&nbsp;&nbsp;&nbsp;<span style={{ color: 'var(--text1)' }}>{entry.cause}</span></div>
        <div>Timestamp: <span style={{ color: 'var(--text1)' }}>{entry.timestamp}</span></div>
      </div>
    </div>
  );
}

function wrapText(text, width) {
  const words = (text || '').split(/\s+/);
  const lines = [];
  let cur = '';
  for (const w of words) {
    if ((cur + ' ' + w).trim().length > width) {
      if (cur) lines.push(cur);
      cur = w;
    } else {
      cur = (cur + ' ' + w).trim();
    }
  }
  if (cur) lines.push(cur);
  return lines.length ? lines : ['(none)'];
}

function DiagnosisCompleteBlock({ entry }) {
  const issueLines = wrapText(entry.issue, 45);
  const solutionText = Array.isArray(entry.solution) ? entry.solution.join('\n---\n') : (entry.solution || '');
  const solutionLines = solutionText.split('\n').filter((_, i, arr) => !(arr.length === 1 && arr[0] === ''));
  const rows = Math.max(issueLines.length, solutionLines.length || 1);

  return (
    <div style={{ marginBottom: 14, fontSize: 13, lineHeight: 1.6 }}>
      <span style={{ color: 'var(--text3)' }}>[{fmtTime(entry.timestamp)}] </span>
      <span style={{ color: 'var(--purple)', fontWeight: 700 }}>[DIAGNOSIS COMPLETE]</span>{' '}
      <span style={{ color: 'var(--text1)', fontWeight: 700 }}>{entry.device}</span>{' '}
      <span style={{ color: 'var(--text2)' }}>({entry.alertType})</span>{' '}
      <span style={{ color: 'var(--green)' }}>confidence={entry.confidence}%</span>

      <div style={{
        marginTop: 6, display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 0,
        border: '1px solid var(--border)', borderRadius: 6, overflow: 'hidden',
      }}>
        <div style={{
          padding: '4px 10px', fontWeight: 700, fontSize: 11, textTransform: 'uppercase',
          letterSpacing: 0.5, color: 'var(--amber)', background: 'var(--navy2)',
          borderRight: '1px solid var(--border)', borderBottom: '1px solid var(--border)',
        }}>Core Issue</div>
        <div style={{
          padding: '4px 10px', fontWeight: 700, fontSize: 11, textTransform: 'uppercase',
          letterSpacing: 0.5, color: 'var(--green)', background: 'var(--navy2)',
          borderBottom: '1px solid var(--border)',
        }}>Solution (commands)</div>

        {Array.from({ length: rows }).map((_, i) => (
          <React.Fragment key={i}>
            <div style={{
              padding: '3px 10px', color: 'var(--text1)', borderRight: '1px solid var(--border)',
              whiteSpace: 'pre-wrap', wordBreak: 'break-word',
            }}>{issueLines[i] || ''}</div>
            <div style={{
              padding: '3px 10px', color: 'var(--text1)', fontFamily: 'var(--font-mono)',
              whiteSpace: 'pre-wrap', wordBreak: 'break-word',
            }}>{solutionLines[i] || ''}</div>
          </React.Fragment>
        ))}
      </div>
    </div>
  );
}

export default function LogsPanel({ logs = [] }) {
  const [filter, setFilter] = useState('all'); // all | ticket_raised | diagnosis_complete

  const [prefs] = useDashboardPrefs();                 // Time range chosen on the Overview page
  const since = Date.now() - RANGE_SPANS[prefs.range];
  const inRange = (l) => { const t = new Date(l.timestamp).getTime(); return Number.isNaN(t) || t >= since; };
  const filtered = logs.filter(l => (filter === 'all' || l.kind === filter) && inRange(l));

  return (
    <div style={{ height: '100%', minHeight: 0, display: 'flex', flexDirection: 'column' }}>
      {/* Filter bar */}
      <div style={{ display: 'flex', gap: 6, padding: '10px 16px', borderBottom: '1px solid var(--border)' }}>
        {[
          { id: 'all', label: 'All' },
          { id: 'ticket_raised', label: 'Tickets Raised' },
          { id: 'diagnosis_complete', label: 'Diagnoses' },
        ].map(f => (
          <button key={f.id} onClick={() => setFilter(f.id)} style={{
            padding: '4px 12px', borderRadius: 5, cursor: 'pointer', fontSize: 12,
            fontFamily: 'var(--font-sans)', fontWeight: 600, border: 'none',
            background: filter === f.id ? 'rgba(var(--accent-rgb),0.15)' : 'transparent',
            color: filter === f.id ? 'var(--cyan)' : 'var(--text3)',
          }}>{f.label}</button>
        ))}
        <div style={{ flex: 1 }} />
        <span style={{ fontSize: 11.5, color: 'var(--text3)', alignSelf: 'center' }}>Showing {RANGE_LABEL[prefs.range]} (set on Overview)</span>
      </div>

      {/* Console body */}
      <div style={{
        flex: 1, overflowY: 'auto', padding: '14px 16px',
        background: 'var(--navy)', fontFamily: 'var(--font-mono)',
      }}>
        {filtered.length === 0 ? (
          <div style={{ color: 'var(--text3)', fontSize: 13 }}>
            No log entries yet — logs appear here when a ticket is raised or a diagnosis completes.
          </div>
        ) : (
          filtered.map((entry, i) =>
            entry.kind === 'ticket_raised'
              ? <TicketRaisedLine key={i} entry={entry} />
              : <DiagnosisCompleteBlock key={i} entry={entry} />
          )
        )}
      </div>
    </div>
  );
}
