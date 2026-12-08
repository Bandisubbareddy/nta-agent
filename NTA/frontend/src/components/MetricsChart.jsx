/**
 * MetricsChart.jsx
 * Renders a before-vs-after sparkline chart for a ticket's error-rate metrics.
 * Pure SVG — no external charting library required.
 *
 * Props:
 *   ticketId  {string}   – ticket ID used to fetch /api/tickets/:id/metrics
 *   iface     {string}   – interface name (display only)
 */
import React, { useEffect, useState, useRef } from 'react';
import { authFetch } from '../utils/api';
import { useAutoRefresh } from '../utils/dashboardPrefs';

const W = 540;   // viewBox width
const H = 110;   // viewBox height
const PAD = { top: 12, right: 16, bottom: 28, left: 42 };

/** Map a value to SVG Y coordinate */
function scaleY(v, minV, maxV) {
  const range = maxV - minV || 1;
  const inner = H - PAD.top - PAD.bottom;
  return PAD.top + inner * (1 - (v - minV) / range);
}

/** Map index to SVG X coordinate within a segment */
function scaleX(i, len, xStart, xEnd) {
  if (len <= 1) return (xStart + xEnd) / 2;
  return xStart + (i / (len - 1)) * (xEnd - xStart);
}

function Sparkline({ points, color, xStart, xEnd, minV, maxV, label, labelX }) {
  if (!points || points.length === 0) return null;
  const pts = points
    .map((p, i) => `${scaleX(i, points.length, xStart, xEnd)},${scaleY(p.value, minV, maxV)}`)
    .join(' ');
  const last = points[points.length - 1];
  const lastX = scaleX(points.length - 1, points.length, xStart, xEnd);
  const lastY = scaleY(last.value, minV, maxV);

  return (
    <g>
      {/* Area fill */}
      <polygon
        points={`${xStart},${H - PAD.bottom} ${pts} ${lastX},${H - PAD.bottom}`}
        fill={color}
        opacity={0.12}
      />
      {/* Line */}
      <polyline points={pts} fill="none" stroke={color} strokeWidth={1.8} strokeLinejoin="round" />
      {/* Dots */}
      {points.map((p, i) => (
        <circle
          key={i}
          cx={scaleX(i, points.length, xStart, xEnd)}
          cy={scaleY(p.value, minV, maxV)}
          r={2.2}
          fill={color}
        />
      ))}
      {/* Segment label */}
      <text x={labelX} y={H - PAD.bottom + 16} textAnchor="middle"
        fontSize={10} fill={color} fontFamily="JetBrains Mono Variable, JetBrains Mono, ui-monospace, monospace" fontWeight={700}>
        {label}
      </text>
    </g>
  );
}

function NoData({ message }) {
  return (
    <div style={{
      display: 'flex', alignItems: 'center', justifyContent: 'center',
      height: 90, fontSize: 12, color: 'var(--text3)', fontFamily: 'var(--font-sans)',
      background: 'var(--navy)', borderRadius: 8, border: '1px dashed var(--border)',
    }}>
      {message}
    </div>
  );
}

export default function MetricsChart({ ticketId, iface }) {
  const [data, setData]     = useState(null);
  const [error, setError]   = useState(null);
  const [loading, setLoading] = useState(true);

  const ctrlRef = useRef(null);

  const load = async () => {
    if (ctrlRef.current) ctrlRef.current.abort();
    const ctrl = new AbortController();
    ctrlRef.current = ctrl;
    try {
      const res = await authFetch(`/api/tickets/${ticketId}/metrics`, { signal: ctrl.signal });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const json = await res.json();
      setData(json);
      setError(null);
    } catch (e) {
      if (e.name === 'AbortError') return;
      setError(e.message);
    } finally {
      if (!ctrl.signal.aborted) setLoading(false);
    }
  };

  useEffect(() => {
    load();
    return () => { if (ctrlRef.current) ctrlRef.current.abort(); };
  }, [ticketId]);
  useAutoRefresh(() => load());                 // picks up new after-fix data points on the shared timer

  if (loading) {
    return (
      <NoData message="Loading metrics…" />
    );
  }
  if (error) {
    return <NoData message={`Metrics unavailable: ${error}`} />;
  }
  if (!data) return null;

  const before = data.before || [];
  const after  = data.after  || [];

  if (before.length === 0 && after.length === 0) {
    return (
      <NoData
        message={
          iface
            ? `No counter data recorded yet for ${iface} — metrics populate on the next poll cycle.`
            : 'No historical counter data captured for this ticket.'
        }
      />
    );
  }

  const allValues = [...before, ...after].map(p => p.value);
  const minV = Math.min(0, ...allValues);
  const maxV = Math.max(...allValues, 1);

  // X layout: split canvas with a divider at 55%
  const innerLeft  = PAD.left;
  const innerRight = W - PAD.right;
  const dividerX   = innerLeft + (innerRight - innerLeft) * 0.52;

  const beforeLabelX = (innerLeft + dividerX) / 2;
  const afterLabelX  = (dividerX + innerRight) / 2;

  // Y-axis ticks
  const ticks = [minV, (minV + maxV) / 2, maxV].map(v => ({
    v: Math.round(v),
    y: scaleY(v, minV, maxV),
  }));

  // Determine improvement
  const avgBefore = before.length
    ? before.reduce((s, p) => s + p.value, 0) / before.length : null;
  const avgAfter = after.length
    ? after.reduce((s, p) => s + p.value, 0) / after.length : null;

  let delta = null;
  let deltaLabel = '';
  let deltaColor = 'var(--text2)';
  if (avgBefore !== null && avgAfter !== null && avgBefore > 0) {
    delta = ((avgBefore - avgAfter) / avgBefore) * 100;
    if (delta > 5) {
      deltaLabel = `↓ ${delta.toFixed(0)}% errors after fix`;
      deltaColor = 'var(--green)';
    } else if (delta < -5) {
      deltaLabel = `↑ ${Math.abs(delta).toFixed(0)}% errors after fix`;
      deltaColor = 'var(--red)';
    } else {
      deltaLabel = 'Errors unchanged';
      deltaColor = 'var(--amber)';
    }
  } else if (avgAfter !== null && avgBefore === null) {
    deltaLabel = 'Post-fix data available';
    deltaColor = 'var(--text2)';
  }

  return (
    <div>
      {/* Header row */}
      <div style={{
        display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6,
      }}>
        <div style={{ fontSize: 12, fontWeight: 700, color: 'var(--amber)', textTransform: 'uppercase', letterSpacing: 0.5 }}>
          Error Rate — Before vs After Fix
        </div>
        {deltaLabel && (
          <div style={{
            fontSize: 12, fontWeight: 700, color: deltaColor,
            background: `${deltaColor}18`, border: `1px solid ${deltaColor}40`,
            borderRadius: 5, padding: '2px 8px',
          }}>
            {deltaLabel}
          </div>
        )}
      </div>

      {/* SVG chart */}
      <svg viewBox={`0 0 ${W} ${H}`} style={{ width: '100%', display: 'block' }}>
        {/* Background */}
        <rect x={0} y={0} width={W} height={H} fill="var(--navy)" rx={6} />

        {/* Grid lines + Y-axis labels */}
        {ticks.map(({ v, y }) => (
          <g key={v}>
            <line x1={PAD.left} y1={y} x2={W - PAD.right} y2={y}
              stroke="var(--border)" strokeWidth={1} strokeDasharray="3 3" />
            <text x={PAD.left - 4} y={y + 3.5} textAnchor="end"
              fontSize={10} fill="var(--text3)" fontFamily="JetBrains Mono Variable, JetBrains Mono, ui-monospace, monospace">
              {v}
            </text>
          </g>
        ))}

        {/* Divider line */}
        <line
          x1={dividerX} y1={PAD.top - 4} x2={dividerX} y2={H - PAD.bottom}
          stroke="var(--amber)" strokeWidth={1.5} strokeDasharray="4 3" opacity={0.7}
        />
        <text x={dividerX} y={PAD.top - 6} textAnchor="middle"
          fontSize={10} fill="var(--amber)" fontFamily="Inter Variable, Inter, system-ui, sans-serif" opacity={0.85}>
          FIX APPLIED
        </text>

        {/* Before sparkline */}
        <Sparkline
          points={before}
          color="var(--red)"
          xStart={innerLeft + 4}
          xEnd={dividerX - 10}
          minV={minV}
          maxV={maxV}
          label="BEFORE"
          labelX={beforeLabelX}
        />

        {/* After sparkline */}
        {after.length > 0 ? (
          <Sparkline
            points={after}
            color="var(--green)"
            xStart={dividerX + 10}
            xEnd={innerRight - 4}
            minV={minV}
            maxV={maxV}
            label="AFTER"
            labelX={afterLabelX}
          />
        ) : (
          <text x={afterLabelX} y={(PAD.top + H - PAD.bottom) / 2}
            textAnchor="middle" fontSize={10} fill="var(--text3)"
            fontFamily="Inter Variable, Inter, system-ui, sans-serif">
            Awaiting post-fix data…
          </text>
        )}
      </svg>

      {/* Legend */}
      <div style={{ display: 'flex', gap: 16, marginTop: 6, fontSize: 11, color: 'var(--text2)', fontFamily: 'var(--font-sans)' }}>
        {[
          { color: 'var(--red)', label: `Before (${before.length} samples, avg ${avgBefore !== null ? avgBefore.toFixed(1) : '–'} errors/poll)` },
          { color: 'var(--green)', label: after.length > 0
              ? `After (${after.length} samples, avg ${avgAfter !== null ? avgAfter.toFixed(1) : '–'} errors/poll)`
              : 'After — refreshes every 30 s' },
        ].map(l => (
          <span key={l.color} style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
            <span style={{ width: 10, height: 3, background: l.color, borderRadius: 2, display: 'inline-block' }} />
            {l.label}
          </span>
        ))}
      </div>
    </div>
  );
}
