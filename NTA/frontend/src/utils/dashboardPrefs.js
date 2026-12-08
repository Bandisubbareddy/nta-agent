// Dashboard-wide display preferences. They are chosen on the Overview page (Time range, Auto-refresh)
// and apply to the WHOLE app: every page that polls refreshes on this timer, and time-based lists
// (Overview charts, Logs) use this range. Stored in localStorage, synced live between components.
import { useCallback, useEffect, useRef, useState } from 'react';

const KEY = 'nta-ov-prefs';          // same key the Overview already used, so saved choices carry over
const EVT = 'nta-prefs-changed';

export const RANGE_SPANS = { '1h': 3600e3, '6h': 6 * 3600e3, '24h': 24 * 3600e3, '7d': 7 * 86400e3 };
export const REFRESH_OPTIONS = [[0, 'Off'], [10, '10 s'], [30, '30 s'], [60, '1 min'], [300, '5 min']];
export const DEFAULTS = { view: 'snapshot', range: '24h', refreshSec: 30 };

export function loadPrefs() {
  try {
    const p = JSON.parse(window.localStorage.getItem(KEY) || '{}');
    return {
      view: typeof p.view === 'string' ? p.view : DEFAULTS.view,
      range: RANGE_SPANS[p.range] ? p.range : DEFAULTS.range,
      refreshSec: REFRESH_OPTIONS.some((r) => r[0] === p.refreshSec) ? p.refreshSec : DEFAULTS.refreshSec,
    };
  } catch { return { ...DEFAULTS }; }
}

export function savePrefs(patch) {
  const next = { ...loadPrefs(), ...patch };
  try { window.localStorage.setItem(KEY, JSON.stringify(next)); } catch { /* storage blocked */ }
  window.dispatchEvent(new CustomEvent(EVT, { detail: next }));
  return next;
}

/** [prefs, setPref(key, value)] — every component using it updates together. */
export function useDashboardPrefs() {
  const [prefs, setPrefs] = useState(loadPrefs);
  useEffect(() => {
    const on = () => setPrefs(loadPrefs());
    window.addEventListener(EVT, on);
    window.addEventListener('storage', on);            // another browser tab
    return () => { window.removeEventListener(EVT, on); window.removeEventListener('storage', on); };
  }, []);
  const setPref = useCallback((key, value) => { savePrefs({ [key]: value }); }, []);
  return [prefs, setPref];
}

/**
 * Run `fn` on the shared Auto-refresh timer (not at all when it is Off).
 * `fn` is called through a ref, so a new function identity never restarts the timer.
 */
export function useAutoRefresh(fn, { immediate = false, minSec = 0 } = {}) {
  const [prefs] = useDashboardPrefs();
  const ref = useRef(fn);
  ref.current = fn;
  const sec = prefs.refreshSec ? Math.max(prefs.refreshSec, minSec) : 0;
  useEffect(() => {
    if (immediate) ref.current();
    if (!sec) return undefined;
    const t = setInterval(() => ref.current(), sec * 1000);
    return () => clearInterval(t);
  }, [sec, immediate]);
  return sec;
}
