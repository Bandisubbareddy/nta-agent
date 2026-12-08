import { ShieldAlert, Cpu, Cable, Route, Gauge, Wifi, CircleHelp, Zap, FileCheck2 } from 'lucide-react';

/**
 * Issue categories. The backend has no category field, so it is derived from
 * the alert/ticket type + description. Order matters: the first match wins,
 * so specific families (security, hardware, routing) are checked before
 * generic ones (interface, connectivity).
 */
export const CATEGORIES = {
  Security:     { icon: ShieldAlert, color: 'var(--red)',    re: /security|authenticat|auth fail|login|unauthori[sz]ed|permission denied|intrusion|attack|brute|\bacl\b|password|certificate|malicious|breach/ },
  Optical:      { icon: Zap,         color: '#E879F9',       re: /optic|fib(?:re|er)|otdr|transceiver|\bsfp\b|\blos\b|loss of signal|\bdbm\b/ },
  Config:       { icon: FileCheck2,  color: '#84CC16',       re: /config(?:uration)? drift|configuration|compliance|baseline/ },
  Hardware:     { icon: Cpu,         color: 'var(--amber)',  re: /environmental|\bfan\b|power supply|\bpsu\b|temperature|thermal|hardware|line ?card|chassis|voltage|disk|battery/ },
  Routing:      { icon: Route,       color: 'var(--purple)', re: /\bbgp\b|\bospf\b|\bis-?is\b|\beigrp\b|\bbfd\b|routing|route |neighbou?r|adjacen/ },
  Performance:  { icon: Gauge,       color: 'var(--green)',  re: /\bcpu\b|memory|bandwidth|utili[sz]ation|latency|packet loss|throughput|congestion/ },
  Interface:    { icon: Cable,       color: 'var(--cyan)',   re: /interface|link down|link up|\bcrc\b|flap|errors?\b|\bport\b|duplex/ },
  Connectivity: { icon: Wifi,        color: 'var(--gray1)',  re: /unreachable|\bssh\b|\bsnmp\b|\bicmp\b|\bping\b|reachab|timeout|not responding/ },
  Other:        { icon: CircleHelp,  color: 'var(--text3)',  re: null },
};

export const CATEGORY_ORDER = Object.keys(CATEGORIES);

/** category name for an alert or ticket */
export function categorize(item) {
  const text = `${item.type || ''} ${item.title || ''} ${item.description || ''}`.toLowerCase();
  for (const [name, c] of Object.entries(CATEGORIES)) {
    if (c.re && c.re.test(text)) return name;
  }
  return 'Other';
}

export const SEVERITY = {
  P1: { label: 'Critical', color: 'var(--red)' },
  P2: { label: 'High',     color: 'var(--amber)' },
  P3: { label: 'Medium',   color: 'var(--cyan)' },
  P4: { label: 'Low',      color: 'var(--text3)' },
};

export function timeAgo(iso) {
  if (!iso) return '—';
  const s = Math.max(0, (Date.now() - new Date(iso + (String(iso).endsWith('Z') ? '' : 'Z')).getTime()) / 1000);
  if (s < 60) return 'just now';
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}
