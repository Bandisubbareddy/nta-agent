import React, { useState, useEffect, useReducer, useCallback, useRef } from 'react';
import { ToastProvider, toast } from './components/Toast';
import DeviceSidebar from './components/DeviceSidebar';
import IssuesDashboard from './components/IssuesDashboard';
import SettingsPanel from './components/SettingsPanel';
import TicketsPanel from './components/TicketsPanel';
import OverviewDashboard from './components/OverviewDashboard';
import SidePanels from './components/SidePanels';
import DeviceDetail from './components/DeviceDetail';
import InventoryPanel from './components/InventoryPanel';
import CompliancePanel from './components/CompliancePanel';
import GlobalSearch from './components/GlobalSearch';
import OpticalPanel from './components/OpticalPanel';
import OwnershipPanel from './components/OwnershipPanel';
import TopologyMap from './components/TopologyMap';
import AgentDrawer from './components/AgentDrawer';
import { useSSE } from './hooks/useSSE';
import LogsPanel from './components/LogsPanel';
import AdminPanel from './components/AdminPanel';
import ChangePasswordModal from './components/ChangePasswordModal';
import { useDashboardPrefs, loadPrefs } from './utils/dashboardPrefs';
import { useAuth } from './utils/authContext';
import {
  getDevices, getAlerts, getTickets,
  applyFix, deleteDevice,
} from './utils/api';
import { streamDiagnostic, cancelPageRequests } from './utils/api';
import {
  Ticket, AlertTriangle, ScrollText, Settings, Sun, Moon, Network, LayoutDashboard,
  Server, Waypoints, FileCheck2, HardDrive, Cable, Users, ShieldCheck, LogOut, KeyRound } from 'lucide-react';

// No seed data — always load from real backend
const SEED_DEVICES = [];
const SEED_ALERTS  = [];

// ── Reducer ───────────────────────────────────────────────────────────────────
function appReducer(state, action) {
  switch (action.type) {
    case 'SET_DEVICES':  return { ...state, devices: action.payload };
    case 'SET_ALERTS':   return { ...state, alerts: action.payload };
    case 'SET_TICKETS':  return { ...state, tickets: action.payload };
    case 'ADD_DEVICE':   return { ...state, devices: [...state.devices, action.payload] };
    case 'REMOVE_DEVICE':
      return { ...state, devices: state.devices.filter(d => d.id !== action.payload) };
    case 'UPDATE_DEVICE_STATUS':
      return {
        ...state,
        devices: state.devices.map(d =>
          d.id === action.payload.id ? { ...d, status: action.payload.status } : d
        ),
      };
    case 'UPDATE_DEVICE':
      return { ...state, devices: state.devices.map(d => d.id === action.payload.id ? { ...d, ...action.payload } : d) };
    case 'ADD_ALERT':
      if (state.alerts.some(a => a.id === action.payload.id)) return state;   // never show the same issue twice
      return { ...state, alerts: [action.payload, ...state.alerts] };
    case 'RESOLVE_ALERT':
      return { ...state, alerts: state.alerts.filter(a => a.id !== action.payload) };
    case 'UPDATE_ALERT_STATUS':
      return {
        ...state,
        alerts: state.alerts.map(a =>
          a.id === action.payload.id ? { ...a, status: action.payload.status } : a
        ),
      };
    case 'ADD_TICKET':
      return { ...state, tickets: [action.payload, ...state.tickets] };
    case 'RESOLVE_TICKET':
      return {
        ...state,
        tickets: state.tickets.filter(t => t.id !== action.payload),      // resolved tickets are not shown
      };
    case 'ADD_LOG':
      // Newest first, capped so the panel doesn't grow unbounded in a long session
      return { ...state, logs: [action.payload, ...state.logs].slice(0, 300) };
    case 'SET_INTERFACE_STATES':
      return { ...state, interfaceMap: action.payload };

    case 'UPDATE_INTERFACES':
      return {
        ...state,
        interfaceMap: {
          ...state.interfaceMap,
          [action.payload.device_id]: action.payload.interfaces,
        },
      };

    case 'MARK_INTERFACE_UP': {
      const { device_id, iface } = action.payload;
      const existing = state.interfaceMap[device_id] || {};
      return {
        ...state,
        interfaceMap: {
          ...state.interfaceMap,
          [device_id]: { ...existing, [iface]: 'up' },
        },
      };
    }

    default: return state;
  }
}

const THEMES = ['classic', 'light', 'dark'];
const VALID_TABS = ['overview', 'devices', 'inventory', 'topology', 'physical', 'compliance', 'ownership',
                    'tickets', 'issues', 'logs', 'settings', 'admin'];
const tabFromHash = () => {
  const h = window.location.hash.replace(/^#\/?/, '');
  return VALID_TABS.includes(h) ? h : 'overview';
};
// Where the app is when it loads: a refresh keeps the page you were on (browser history
// remembers it), anything else opens on Overview.
const initialNav = () => {
  const st = window.history.state;
  if (st && st.nta && VALID_TABS.includes(st.tab)) return { tab: st.tab, device: st.device || null };
  return { tab: tabFromHash(), device: null };
};

// ── Main App ─────────────────────────────────────────────────────────────────
export default function App() {
  const { user: authUser, logout } = useAuth();
  const isAdmin = authUser?.role === 'admin';
  const [pwOpen, setPwOpen] = useState(false);
  const teamLabel = Array.isArray(authUser?.team) ? (authUser.team.join(', ') || 'no team') : null;   // null = sees every team
  const [state, dispatch] = useReducer(appReducer, {
    devices: SEED_DEVICES,
    alerts: SEED_ALERTS,
    tickets: [],
    interfaceMap: {},
    logs: [],
  });

  const [activeTab, setActiveTabState]     = useState(() => initialNav().tab);
  const [selectedId, setSelectedId]         = useState(() => initialNav().device);   // device open on the Overview tab
  const [agentOpen, setAgentOpen]           = useState(false);
  const [activeAlert, setActiveAlert]       = useState(null);
  const [agentSessionId, setAgentSessionId] = useState(null);
  const [agentEvents, setAgentEvents]       = useState([]);
  const [backendOnline, setBackendOnline]   = useState(false);


  // ── Navigation ───────────────────────────────────────────────────────────
  // Every page change is a real browser-history entry, so the browser's Back / Forward
  // buttons move between the tool's own pages instead of leaving the tool. Overview is
  // always the first entry, so Back from any page ends up on Overview.
  const goTo = useCallback((tab, deviceId = null) => {
    if (!VALID_TABS.includes(tab)) return;
    setActiveTabState(tab);
    setSelectedId(deviceId);
    const cur = window.history.state;
    if (cur && cur.nta && cur.tab === tab && (cur.device || null) === deviceId) return;
    window.history.pushState({ nta: true, tab, device: deviceId }, '', `#/${tab}`);
  }, []);
  const setActiveTab = useCallback((tab) => goTo(tab), [goTo]);

  useEffect(() => {
    if (!(window.history.state && window.history.state.nta)) {
      const tab = tabFromHash();
      window.history.replaceState({ nta: true, tab: 'overview', device: null }, '', '#/overview');
      if (tab !== 'overview') window.history.pushState({ nta: true, tab, device: null }, '', `#/${tab}`);
    }
    const onPop = (e) => {
      const st = e.state;
      const tab = st && st.nta ? st.tab : tabFromHash();
      setActiveTabState(VALID_TABS.includes(tab) ? tab : 'overview');
      setSelectedId(st && st.nta ? (st.device || null) : null);
    };
    window.addEventListener('popstate', onPop);
    return () => window.removeEventListener('popstate', onPop);
  }, []);

  // Leaving a page stops whatever it still had in flight (reads, polls, checks, discovery…).
  useEffect(() => () => cancelPageRequests(), [activeTab, selectedId]);

  // ── Theme (dark / light) ─────────────────────────────────────────────────
  const [theme, setTheme] = useState(() => {
    const saved = window.localStorage.getItem('nta-theme');
    if (THEMES.includes(saved)) return saved;
    return 'classic';
  });

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme);
    window.localStorage.setItem('nta-theme', theme);
  }, [theme]);

  const toggleTheme = useCallback(() => {
    setTheme(t => THEMES[(THEMES.indexOf(t) + 1) % THEMES.length]);
  }, []);

  // ── Try to load real data from backend ──────────────────────────────────
  // Each request is independent: a failing alerts/tickets call used to throw out of
  // Promise.all, so the device list stayed empty and the 15 s refresh never started.
  // Now whatever loads is shown, and the load retries every 5 s until the backend answers.
  useEffect(() => {
    let cancelled = false;
    let timer = null;
    const load = async () => {
      const [devs, alts, tkts] = await Promise.allSettled([getDevices(), getAlerts(), getTickets()]);
      if (cancelled) return;
      let ok = false;
      if (devs.status === 'fulfilled') {
        ok = true;
        if (devs.value?.length) dispatch({ type: 'SET_DEVICES', payload: devs.value });
      }
      if (alts.status === 'fulfilled') { ok = true; dispatch({ type: 'SET_ALERTS', payload: alts.value || [] }); }
      if (tkts.status === 'fulfilled') {
        ok = true;
        if (tkts.value?.length) dispatch({ type: 'SET_TICKETS', payload: tkts.value.filter(t => t.status !== 'resolved') });
      }
      if (ok) setBackendOnline(true);
      if (devs.status !== 'fulfilled' || alts.status !== 'fulfilled' || tkts.status !== 'fulfilled') {
        timer = setTimeout(load, 5000);       // backend still starting / one endpoint failed: try again
      }
    };
    load();
    return () => { cancelled = true; if (timer) clearTimeout(timer); };
  }, []);

  // Re-fetch tickets, coalescing bursts of events into one request.
  const ticketTimer = useRef(null);
  const refreshTickets = useCallback(() => {
    if (ticketTimer.current) return;
    ticketTimer.current = setTimeout(() => {
      ticketTimer.current = null;
      getTickets().then(tkts => dispatch({ type: 'SET_TICKETS', payload: (tkts || []).filter(t => t.status !== 'resolved') })).catch(() => {});
    }, 400);
  }, []);

  const [refreshPrefs] = useDashboardPrefs();
  // Backstop refresh (SSE can drop). Tickets are included so the Tickets page
  // never needs a manual browser refresh; also refreshes when the tab regains focus.
  useEffect(() => {
    if (!backendOnline) return undefined;
    const tick = () => {
      getAlerts().then(a => dispatch({ type: 'SET_ALERTS', payload: a })).catch(() => {});
      getDevices().then(d => dispatch({ type: 'SET_DEVICES', payload: d })).catch(() => {});
      refreshTickets();
    };
    const sec = loadPrefs().refreshSec;                       // Overview "Auto-refresh" (Off = only on focus / SSE)
    const t = sec ? setInterval(tick, Math.max(5, sec) * 1000) : null;
    const onVisible = () => { if (document.visibilityState === 'visible') tick(); };
    document.addEventListener('visibilitychange', onVisible);
    window.addEventListener('focus', tick);
    return () => {
      if (t) clearInterval(t);
      document.removeEventListener('visibilitychange', onVisible);
      window.removeEventListener('focus', tick);
    };
  }, [backendOnline, refreshTickets, refreshPrefs.refreshSec]);

  // ── WebSocket (real-time updates from backend) ───────────────────────────
  useSSE({
    'device:status': (data) => {
      dispatch({ type: 'UPDATE_DEVICE_STATUS', payload: data });
    },
    'alert:new': (data) => {
      if (data.duplicate) return;
      dispatch({ type: 'ADD_ALERT', payload: data });
      toast(`New ${data.severity} alert — ${data.device_name}: ${data.type}`, 'error');
      // re-fetch so the row gets its explanation / suggested fix
      getAlerts().then(a => dispatch({ type: 'SET_ALERTS', payload: a })).catch(() => {});
      refreshTickets();   // the alert usually opens a ticket at the same moment
    },
    'alert:resolved': (data) => {
      dispatch({ type: 'RESOLVE_ALERT', payload: data.id });
      toast(`Alert resolved automatically`, 'success');
      // its ticket is resolved (and removed from the database) with it
      getTickets().then(tkts => dispatch({ type: 'SET_TICKETS', payload: (tkts || []).filter(t => t.status !== 'resolved') })).catch(() => {});
    },
    'device_deleted': (data) => {
      dispatch({ type: 'REMOVE_DEVICE', payload: data.device_id });
      setSelectedId(prev => (prev === data.device_id ? null : prev));
    },
    'ticket:created': (data) => {
      toast(`Ticket created: ${data.id}`, 'success');
      refreshTickets();
    },
    'ticket:updated': () => {
      refreshTickets();
    },
    // structured backend log lines (ticket raised / diagnosis complete) —
    // rendered verbatim in the Logs tab, console-style
    'log:entry': (data) => {
      dispatch({ type: 'ADD_LOG', payload: data });
    },
    // interface state updates from poller
    'interfaces:update': (data) => {
      dispatch({ type: 'UPDATE_INTERFACES', payload: data });
      if (data.changed?.length > 0) {
        data.changed
          .filter(c => c.state === 'down')
          .forEach(c => toast(`${data.device_name}: ${c.interface} went DOWN`, 'error'));
        data.changed
          .filter(c => c.state === 'up' && c.prev === 'down')
          .forEach(c => toast(`${data.device_name}: ${c.interface} is back UP`, 'success'));
      }
    },
  });

  // ── Keyboard shortcuts ───────────────────────────────────────────────────
  useEffect(() => {
    const handler = (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key === 'd') {
        e.preventDefault();
        if (state.alerts.length > 0) handleDiagnose(state.alerts[0]);
      }
      if ((e.ctrlKey || e.metaKey) && e.key === 't') {
        e.preventDefault();
        setActiveTab('tickets');
      }
    };
    window.addEventListener('keydown', handler);
    return () => window.removeEventListener('keydown', handler);
  }, [state.alerts]);

  // ── Diagnose handler ─────────────────────────────────────────────────────
  const diagRef = useRef(null);   // the diagnosis currently running: { ctrl, alert, prevAlert, prevDevice, done }

  // Stop the running diagnosis (close button, or a new one starting) and put the
  // alert / device back the way they were if it had not finished.
  const stopDiagnosis = useCallback(() => {
    const d = diagRef.current;
    if (!d) return;
    diagRef.current = null;
    d.ctrl.abort();
    if (!d.done) {
      dispatch({ type: 'UPDATE_ALERT_STATUS', payload: { id: d.alert.id, status: d.prevAlert || 'open' } });
      if (d.alert.device_id) dispatch({ type: 'UPDATE_DEVICE_STATUS', payload: { id: d.alert.device_id, status: d.prevDevice || 'degraded' } });
    }
  }, []);
  useEffect(() => stopDiagnosis, [stopDiagnosis]);

  const handleDiagnose = useCallback((alert) => {
    stopDiagnosis();
    setActiveAlert(alert);
    setAgentOpen(true);
    setAgentEvents([]);
    setAgentSessionId(null);

    dispatch({ type: 'UPDATE_ALERT_STATUS', payload: { id: alert.id, status: 'diagnosing' } });
    dispatch({ type: 'UPDATE_DEVICE_STATUS', payload: { id: alert.device_id, status: 'diagnosing' } });

    const device = state.devices.find(d => d.id === alert.device_id) ||
      state.devices.find(d => d.name === alert.device_name);
    const rec = { ctrl: null, alert, prevAlert: alert.status === 'diagnosing' ? 'open' : alert.status, prevDevice: device?.status === 'diagnosing' ? 'degraded' : device?.status, done: false };

    if (backendOnline) {
      // Real backend streaming
      diagRef.current = rec;
      rec.ctrl = streamDiagnostic(alert.id, (event) => {
        if (diagRef.current !== rec) return;           // stopped / replaced -- ignore late events
        if (event.type === 'complete' || event.type === 'error') rec.done = true;
        setAgentEvents(prev => [...prev, event]);
        if (event.type === 'session_start') setAgentSessionId(event.sessionId);
        if (event.type === 'complete') {
          dispatch({ type: 'UPDATE_ALERT_STATUS', payload: { id: alert.id, status: 'rca' } });
          dispatch({ type: 'UPDATE_DEVICE_STATUS', payload: { id: alert.device_id, status: device?.status === 'diagnosing' ? 'degraded' : device?.status || 'degraded' } });
        }
        if (event.type === 'ticket_created') {
          getTickets().then(tkts => dispatch({ type: 'SET_TICKETS', payload: (tkts || []).filter(t => t.status !== 'resolved') })).catch(() => {});
        }
      });
    } else {
      // Frontend-only AI mode (no backend)
      rec.ctrl = new AbortController();
      diagRef.current = rec;
      runFrontendDiagnostic(alert, device, rec.ctrl.signal).finally(() => { rec.done = true; });
    }
  }, [state.devices, state.alerts, backendOnline, stopDiagnosis]);

  // ── Apply fix handler ────────────────────────────────────────────────────
  const handleApplyFix = useCallback(async (alert, fixBlocks) => {
    const device = state.devices.find(d => d.id === alert.device_id || d.name === alert.device_name);
    const commands = fixBlocks.flatMap(b =>
      b.trim().split('\n').map(l => l.trim()).filter(Boolean)
    );

    if (backendOnline && device?.id) {
      // Real SSH apply via backend
      const result = await applyFix(device.id, commands);
      if (!result.success) throw new Error(result.error || 'Apply failed');
    }
    // Optimistically mark the alerted interface as UP
    if (alert.interface && alert.device_id) {
      dispatch({ type: 'MARK_INTERFACE_UP', payload: { device_id: alert.device_id, iface: alert.interface } });
    }
    // Mark alert resolved
    dispatch({ type: 'UPDATE_ALERT_STATUS', payload: { id: alert.id, status: 'resolved' } });
    dispatch({ type: 'UPDATE_DEVICE_STATUS', payload: { id: alert.device_id, status: 'up' } });
    toast(`Fix applied — ${alert.interface || 'interface'} is now UP`, 'success');
  }, [state.devices, backendOnline]);

  // ── Frontend-only AI diagnostic (when backend is offline) ────────────────
  const runFrontendDiagnostic = useCallback(async (alert, device, signal) => {
    const sessionId = `sess-${Date.now()}`;
    setAgentSessionId(sessionId);

    const addEvent = (ev) => { if (!signal.aborted) setAgentEvents(prev => [...prev, ev]); };
    const pause = async (ms) => { await new Promise(r => setTimeout(r, ms)); return signal.aborted; };

    addEvent({ type: 'session_start', sessionId });
    addEvent({ type: 'step', step: 1, label: 'Connecting to device and running diagnostics...' });

    // Simulate realistic CLI commands based on issue type
    if (await pause(600)) return;
    const cliOutputs = generateCliOutputs(alert, device);
    for (const cli of cliOutputs) {
      if (await pause(300)) return;
      addEvent({ type: 'cli_result', command: cli.command, output: cli.output, error: null });
    }

    addEvent({ type: 'step', step: 2, label: 'Building analysis context...' });
    if (await pause(400)) return;

    addEvent({ type: 'step', step: 3, label: 'Running AI root cause analysis...' });

    // Call Anthropic API directly from frontend
    const cliSection = cliOutputs.map(c => `\`\`\`\n${device?.name || alert.device_name}# ${c.command}\n${c.output}\n\`\`\``).join('\n\n');
    const userMsg = `DEVICE: ${device?.name || alert.device_name} (${device?.ip || 'unknown'}) — ${device?.vendor || 'Cisco'} ${device?.os_type || 'IOS-XE'}\nALERT: [${alert.severity}] ${alert.type} — ${alert.description}\n\nCLI OUTPUT:\n${cliSection}\n\nDiagnose this issue.`;

    try {
      const response = await fetch('https://api.anthropic.com/v1/messages', {
        method: 'POST',
        signal,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          model: 'claude-sonnet-4-20250514',
          max_tokens: 1800,
          system: `You are a Senior Network Operations AI agent with 15+ years experience in Cisco IOS-XE, IOS-XR, NX-OS, and Juniper JunOS. Diagnose network issues with this EXACT structure:\n\n## 🔍 TRIAGE\nBrief diagnostic plan.\n\n## 📡 DISCOVERY\nKey findings from each command output.\n\n## 🧠 ANALYSIS\nDetailed technical analysis referencing specific values, counters, timestamps from the CLI output.\n\n## 🎯 ROOT CAUSE\n**Root Cause:** [one clear sentence]\n**Confidence:** [0-100]%\n**Evidence:** [bullet points from CLI]\n\n## 🔧 REMEDIATION\nExact CLI commands to fix. Use code blocks.\n\n## ⚠️ IMPACT & RISK\nBusiness impact and fix risk.`,
          messages: [{ role: 'user', content: userMsg }],
          stream: true,
        }),
      });

      if (!response.ok) throw new Error(`API error: ${response.statusText}`);

      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';
      let fullText = '';

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split('\n');
        buffer = lines.pop();
        for (const line of lines) {
          if (line.startsWith('data: ')) {
            const raw = line.slice(6).trim();
            if (raw === '[DONE]') continue;
            try {
              const parsed = JSON.parse(raw);
              const token = parsed.delta?.text || '';
              if (token) {
                fullText += token;
                addEvent({ type: 'ai_token', text: token });
              }
            } catch { /* ignore */ }
          }
        }
      }

      // Extract confidence & RCA
      const confMatch = fullText.match(/\*\*Confidence:\*\*\s*(\d+)%/i);
      const confidence = confMatch ? parseInt(confMatch[1]) : 82;
      const rcaMatch = fullText.match(/\*\*Root Cause:\*\*\s*(.+)/i);
      const rca = rcaMatch ? rcaMatch[1].trim() : alert.description;
      const remSection = fullText.split('## 🔧 REMEDIATION')[1] || '';
      const fixBlocks = [...remSection.matchAll(/```[^\n]*\n([\s\S]*?)```/g)].map(m => m[1]);

      addEvent({ type: 'complete', sessionId, rca, confidence, fixBlocks });

      // Create a ticket in local state
      const ticket = {
        id: `TKT-${Math.floor(1000 + Math.random() * 9000)}`,
        alert_id: alert.id,
        title: `${alert.device_name} — ${alert.type}`,
        device_name: alert.device_name,
        severity: alert.severity,
        status: 'in-progress',
        rca_summary: rca,
        fix_applied: fixBlocks.join('\n---\n'),
        ai_confidence: confidence,
        raw_diag: fullText,
        created_at: new Date().toISOString(),
        resolved_at: null,
      };
      dispatch({ type: 'ADD_TICKET', payload: ticket });
      addEvent({ type: 'ticket_created', ticketId: ticket.id });
      toast(`Ticket ${ticket.id} created`, 'success');

      dispatch({ type: 'UPDATE_ALERT_STATUS', payload: { id: alert.id, status: 'rca' } });
      dispatch({ type: 'UPDATE_DEVICE_STATUS', payload: { id: alert.device_id, status: alert.severity === 'P1' ? 'down' : 'degraded' } });

    } catch (err) {
      if (signal.aborted || err.name === 'AbortError') return;   // stopped on purpose
      addEvent({ type: 'error', message: err.message });
      toast(err.message, 'error');
    }
  }, []);

  const handleDeviceAdded = useCallback((device) => {
    dispatch({ type: 'ADD_DEVICE', payload: device });
  }, []);

  const handleDeviceUpdated = useCallback((device) => {
    dispatch({ type: 'UPDATE_DEVICE', payload: device });
  }, []);

  const handleDeviceDeleted = useCallback(async (device) => {
    try {
      if (backendOnline) {
        await deleteDevice(device.id);
      }
      dispatch({ type: 'REMOVE_DEVICE', payload: device.id });
      setSelectedId(prev => (prev === device.id ? null : prev));
      toast(`Device ${device.name} removed`, 'success');
    } catch (e) {
      toast(e.message || 'Failed to delete device', 'error');
    }
  }, [backendOnline]);

  const handleRefreshAlerts = useCallback(async () => {
    if (backendOnline) {
      try {
        const alts = await getAlerts();
        dispatch({ type: 'SET_ALERTS', payload: alts });
        // resolving an issue also resolves its ticket — keep that list current too
        const tkts = await getTickets();
        dispatch({ type: 'SET_TICKETS', payload: (tkts || []).filter(t => t.status !== 'resolved') });
      } catch { /* ignore */ }
    }
  }, [backendOnline]);

  const handleRefreshTickets = useCallback(async () => {
    if (backendOnline) {
      try {
        const tkts = await getTickets();
        dispatch({ type: 'SET_TICKETS', payload: (tkts || []).filter(t => t.status !== 'resolved') });
      } catch { /* ignore */ }
    }
  }, [backendOnline]);

  const handleResolveTicket = useCallback((ticketId) => {
    dispatch({ type: 'RESOLVE_TICKET', payload: ticketId });
  }, []);

  const alertDevice = activeAlert
    ? state.devices.find(d => d.id === activeAlert.device_id || d.name === activeAlert.device_name)
    : null;

  const selectedDevice = state.devices.find(d => d.id === selectedId) || null;

  const activeAlerts = state.alerts.filter(a => a.status !== 'resolved');
  const openTickets  = state.tickets.filter(t => t.status !== 'resolved');

  const tabs = [
    { id: 'overview',   label: 'Overview',   icon: LayoutDashboard },
    { id: 'devices',    label: 'Devices',    icon: HardDrive, count: state.devices.length },
    { id: 'inventory',  label: 'Inventory',  icon: Server },
    { id: 'topology',   label: 'Topology',   icon: Waypoints },
    { id: 'physical',   label: 'Optical',    icon: Cable },
    { id: 'compliance', label: 'Config',     icon: FileCheck2 },
    { id: 'ownership button',  label: 'Ownership button',  icon: Users },
    { id: 'tickets buttons',    label: 'Tickets buttons',    icon: Ticket,        count: openTickets.length },
    { id: 'issues',     label: 'Alarms',     icon: AlertTriangle, count: activeAlerts.length, danger: true },
    { id: 'logs',       label: 'Logs',       icon: ScrollText },
    { id: 'settings',   label: 'Settings',   icon: Settings },
    ...(isAdmin ? [{ id: 'admin', label: 'Admin', icon: ShieldCheck }] : []),
  ];

  // Used by Inventory / Topology to jump straight to a device's
  // full detail page, which lives under the Overview tab.
  const openDeviceDetail = (device) => goTo('overview', device.id);

  // Two rows like classic NMS consoles: the familiar flat tab bar on top, and
  // a contextual "related pages" toolbar underneath that changes per tab.
  const pageById = Object.fromEntries(tabs.map(t => [t.id, t]));
  const SUB_LINKS = {
    overview:   ['devices', 'issues', 'tickets', 'compliance', 'topology', 'physical'],
    devices:    ['inventory', 'topology', 'compliance'],
    inventory:  ['devices', 'topology', 'compliance'],
    topology:   ['devices', 'issues', 'inventory', 'physical'],
    physical:   ['issues', 'topology', 'devices', 'tickets'],
    compliance: ['devices', 'logs', 'ownership'],
    ownership:  ['devices', 'tickets', 'issues', 'settings'],
    tickets:    ['issues', 'logs', 'overview'],
    issues:     ['tickets', 'logs', 'devices'],
    logs:       ['issues', 'tickets'],
    settings:   ['overview', 'devices', 'ownership'],
    admin:      ['settings', 'logs'],
  };
  const sevCount = (...ps) => activeAlerts.filter(a => ps.includes(a.severity)).length;

  return (
    <ToastProvider>
      <div className="app-shell">
        {/* ── HEADER ── */}
        <header className="app-header">
          <div className="brand">
            <div className="brand-mark"><Network size={18} strokeWidth={2.2} /></div>
            <div>
              <div className="brand-name">NetFault<span>Monitor</span></div>
              <div className="brand-sub">Network Fault Monitoring</div>
            </div>
          </div>

          <nav className="nav" aria-label="Main">
            {tabs.map(({ id, label, icon: Icon, count, danger }) => (
              <button key={id} className={`nav-item${activeTab === id ? ' active' : ''}`} onClick={() => setActiveTab(id)}>
                <Icon size={15} strokeWidth={2} />
                <span className="lbl">{label}</span>
                {count > 0 && <span className={`nav-badge${danger ? ' danger' : ''}`}>{count}</span>}
              </button>
            ))}
          </nav>

          <div className="kbd-hints" style={{ display: 'flex', gap: 12, fontSize: 12, color: 'var(--text3)' }}>
            <span><kbd>/</kbd> Search</span>
            <span><kbd>Ctrl</kbd> <kbd>D</kbd> Diagnose</span>
            <span><kbd>Ctrl</kbd> <kbd>T</kbd> Tickets</span>
          </div>

          <span className={`pill ${backendOnline ? 'live' : 'off'}`}>
            <span className="dot" />{backendOnline ? 'Live' : 'Offline'}
          </span>

          <button className="icon-btn" onClick={toggleTheme}
            title={`Theme: ${theme === 'classic' ? 'Classic NOC' : theme} — click to change`}
            aria-label="Change theme">
            {theme === 'dark' ? <Sun size={16} /> : <Moon size={16} />}
          </button>

          {teamLabel !== null && (
            <span className="pill" title="You only see issues that belong to your team. Other teams' tickets and alarms are hidden.">
              {teamLabel} team
            </span>
          )}

          <button className="icon-btn" onClick={() => setPwOpen(true)} aria-label="Change password"
            title={`Signed in as ${authUser?.username || '?'} (${authUser?.role || '?'}) — change password`}>
            <KeyRound size={16} />
          </button>

          <button className="icon-btn" onClick={logout} aria-label="Sign out"
            title={`Signed in as ${authUser?.username || '?'} (${authUser?.role || '?'}) — click to sign out`}>
            <LogOut size={16} />
          </button>

        </header>

        {/* ── SUB-NAV: pages of the active group + live alarm counters + search ── */}
        <div className="subnav">
          <nav className="subnav-links" aria-label="Related pages">
            <span className="subnav-title">{pageById[activeTab]?.label}</span>
            {(SUB_LINKS[activeTab] || []).map(id => {
              const { label, icon: Icon, count, danger } = pageById[id];
              return (
                <button key={id} className="subnav-item" onClick={() => setActiveTab(id)}>
                  <Icon size={14} strokeWidth={2} />
                  <span>{label}</span>
                  {count > 0 && <span className={`nav-badge${danger ? ' danger' : ''}`}>{count}</span>}
                </button>
              );
            })}
          </nav>
          <div style={{ flex: 1 }} />
          <div className="alert-chips" title="Active alarms by severity — click to open Alarms">
            <button className="chip red"   onClick={() => setActiveTab('issues')}><b>{sevCount('P1')}</b> Critical</button>
            <button className="chip amber" onClick={() => setActiveTab('issues')}><b>{sevCount('P2')}</b> High</button>
            <button className="chip blue"  onClick={() => setActiveTab('issues')}><b>{sevCount('P3', 'P4')}</b> Other</button>
          </div>
          <GlobalSearch devices={state.devices} pages={tabs} onOpenDevice={openDeviceDetail} onGoTo={setActiveTab} />
        </div>

        {/* ── BODY ── */}
        <div style={{ flex: 1, display: 'flex', overflow: 'hidden' }}>
          <main style={{ flex: 1, display: 'flex', flexDirection: 'column', overflow: 'hidden', minWidth: 0 }}>
            {activeTab === 'overview' && (
              selectedDevice ? (
                <DeviceDetail
                  key={selectedDevice.id}
                  device={selectedDevice}
                  interfaceMap={state.interfaceMap}
                  activeAlerts={activeAlerts}
                  onBack={() => (window.history.state && window.history.state.device ? window.history.back() : goTo('overview'))}
                  onDiagnose={handleDiagnose}
                />
              ) : (
                <div className="ov-with-panels">
                  <SidePanels
                    devices={state.devices}
                    alerts={activeAlerts}
                    tickets={state.tickets}
                    onGoTo={setActiveTab}
                    onRefreshTickets={handleRefreshTickets}
                  />
                  <div className="ov-main">
                    <OverviewDashboard
                      devices={state.devices}
                      alerts={activeAlerts}
                      tickets={state.tickets}
                      interfaceMap={state.interfaceMap}
                      onOpenDevice={(d) => goTo('overview', d.id)}
                      onGoTo={setActiveTab}
                    />
                  </div>
                </div>
              )
            )}
            {activeTab === 'devices' && (
              <DeviceSidebar
                wide
                devices={state.devices}
                selectedDevice={null}
                onSelect={openDeviceDetail}
                onDeviceAdded={handleDeviceAdded}
                onDeviceUpdated={handleDeviceUpdated}
                onDeviceDeleted={handleDeviceDeleted}
              />
            )}
            {activeTab === 'inventory' && (
              <InventoryPanel devices={state.devices} onOpenDevice={openDeviceDetail} />
            )}
            {activeTab === 'physical' && <OpticalPanel devices={state.devices} />}
            {activeTab === 'ownership' && <OwnershipPanel />}
            {activeTab === 'topology' && (
              <div style={{ flex: 1, display: 'flex', minHeight: 0 }}>
                <TopologyMap
                  devices={state.devices}
                  selectedDevice={null}
                  onSelectDevice={openDeviceDetail}
                />
              </div>
            )}
            {activeTab === 'compliance' && <CompliancePanel />}
            {activeTab === 'issues' && (
              <IssuesDashboard
                alerts={activeAlerts}
                onDiagnose={handleDiagnose}
                onRefresh={handleRefreshAlerts}
              />
            )}
            {activeTab === 'tickets' && (
              <TicketsPanel
                tickets={state.tickets}
                alerts={state.alerts}
                onRefresh={handleRefreshTickets}
                onResolve={handleResolveTicket}
                onDiagnose={handleDiagnose}
              />
            )}
            {activeTab === 'logs' && <LogsPanel logs={state.logs} />}
            {activeTab === 'settings' && <SettingsPanel theme={theme} setTheme={setTheme} />}
            {activeTab === 'admin' && isAdmin && <AdminPanel />}
          </main>

          {pwOpen && <ChangePasswordModal username={authUser?.username} onClose={() => setPwOpen(false)} />}

          {agentOpen && (
            <AgentDrawer
              isOpen={agentOpen}
              activeAlert={activeAlert}
              activeDevice={alertDevice}
              sessionId={agentSessionId}
              externalEvents={agentEvents}
              onClose={() => { stopDiagnosis(); setAgentOpen(false); }}
              onApplyFix={handleApplyFix}
            />
          )}
        </div>
      </div>
    </ToastProvider>
  );
}

// ── Realistic CLI output generator ───────────────────────────────────────────
function generateCliOutputs(alert, device) {
  const name = device?.name || alert.device_name;
  const isJunos = device?.os_type?.toLowerCase().includes('junos');
  const isNxos  = device?.os_type?.toLowerCase().includes('nx-os');

  const outputs = {
    'Link Down': isJunos ? [
      { command: 'show interfaces terse',
        output: `Interface               Admin Link Proto    Local                 Remote\nge-0/0/1                up    down\nge-0/0/2                up    up\nge-0/0/3                up    up\nlo0                     up    up   inet  10.0.0.1` },
      { command: 'show interfaces ge-0/0/1 detail',
        output: `Physical interface: ge-0/0/1, Enabled, Physical link is Down\n  Link-level type: Ethernet, MTU: 1514\n  Current address: 2c:6b:f5:aa:11:02, Hardware address: 2c:6b:f5:aa:11:02\n  Last flapped   : 2024-01-15 09:32:11 UTC (00:12:04 ago)\n  Statistics last cleared: Never\n    Input  packets:  1482903  bytes: 124567823\n    Output packets:  1396210  bytes: 118432901\n    Input  errors: 0, Output errors: 0\n    CRC/Align errors: 0` },
    ] : [
      { command: 'show ip interface brief',
        output: `Interface              IP-Address      OK? Method Status                Protocol\nGigabitEthernet1/0/1   unassigned      YES unset  administratively down down\nGigabitEthernet1/0/2   10.10.2.254     YES manual up                    up\nLoopback0              10.10.2.1       YES manual up                    up` },
      { command: 'show interfaces GigabitEthernet1/0/1',
        output: `GigabitEthernet1/0/1 is down, line protocol is down (notconnect)\n  Hardware is Gigabit Ethernet, address is 3c4a.9221.b401\n  MTU 1500 bytes, BW 1000000 Kbit/sec, DLY 10 usec\n  Last input never, output 00:00:02, output hang never\n  Last clearing of "show interface" counters: 1d02h\n  Input queue: 0/75/0/0 (size/max/drops/flushes)\n  5 minute input rate 0 bits/sec, 0 packets/sec\n  5 minute output rate 0 bits/sec, 0 packets/sec\n     0 packets input, 0 bytes, 0 no buffer\n     0 input errors, 0 CRC, 0 frame, 0 overrun, 0 ignored` },
      { command: 'show logging | last 20',
        output: `Jan 15 09:32:08: %LINK-3-UPDOWN: Interface GigabitEthernet1/0/1, changed state to down\nJan 15 09:32:09: %LINEPROTO-5-UPDOWN: Line protocol on Interface GigabitEthernet1/0/1, changed state to down\nJan 15 09:30:44: %LINK-3-UPDOWN: Interface GigabitEthernet1/0/1, changed state to up\nJan 15 09:30:45: %LINEPROTO-5-UPDOWN: Line protocol on Interface GigabitEthernet1/0/1, changed state to up` },
    ],
    'BGP Session Down': isJunos ? [
      { command: 'show bgp summary',
        output: `Groups: 2 Peers: 3 Down peers: 1\nTable          Tot Paths  Act Paths Suppressed    History Damp State    Pending\ninet.0               412        412          0          0          0          0\nPeer                     AS      InPkt     OutPkt    OutQ   Flaps Last Up/Dwn State|#Active/Received/Accepted/Damped...\n203.0.113.254         65001      12304      11892       0       3       3:14 Active\n10.0.1.1              65000       4821       4819       0       0    2d 4:32 Establ` },
    ] : [
      { command: 'show bgp summary',
        output: `BGP router identifier 10.0.1.1, local AS number 65000\nBGP table version is 512, main routing table version 512\n\nNeighbor        V           AS MsgRcvd MsgSent   TblVer  InQ OutQ Up/Down  State/PfxRcd\n203.0.113.254   4        65001   12304   11892      512    0    0 00:00:43  Active\n10.0.1.2        4        65000    4821    4819      512    0    0 2d04h32m       38` },
      { command: 'show bgp neighbors 203.0.113.254',
        output: `BGP neighbor is 203.0.113.254,  remote AS 65001, external link\n  BGP version 4, remote router ID 0.0.0.0\n  BGP state = Active\n  Last read 00:00:03, last write 00:00:03, hold time is 180, keepalive interval is 60 seconds\n  Configured hold time is 180, keepalive interval is 60 seconds\n  Message statistics:\n    InQ depth is 0, OutQ depth is 0\n    Opens:         3          3\n    Notifications: 2          0\n    Keepalives:  12304      11892\n    Total:       12309      11895\n  Connections established 3; dropped 3\n  Last reset 00:00:43, due to BGP Notification sent, hold time expired\n  Connection attempts: 8` },
    ],
    'OSPF Flap': [
      { command: 'show ip ospf neighbor',
        output: `Neighbor ID     Pri   State           Dead Time   Address         Interface\n10.0.1.1          1   FULL/DR         00:00:31    10.0.1.1        GigE0/0\n10.0.1.2          1   EXSTART/DR      00:00:38    10.0.1.2        GigE0/1\n192.168.1.1       1   FULL/DR         00:00:27    192.168.1.1     Loopback0` },
      { command: 'show logging | include OSPF | last 20',
        output: `Jan 15 09:38:02: %OSPF-5-ADJCHG: Process 1, Nbr 10.0.1.2 on GigabitEthernet0/1 from LOADING to FULL, Loading Done\nJan 15 09:36:14: %OSPF-5-ADJCHG: Process 1, Nbr 10.0.1.2 on GigabitEthernet0/1 from FULL to DOWN, Neighbor Down: Dead timer expired\nJan 15 09:35:58: %OSPF-5-ADJCHG: Process 1, Nbr 10.0.1.2 on GigabitEthernet0/1 from LOADING to FULL, Loading Done\nJan 15 09:34:12: %OSPF-5-ADJCHG: Process 1, Nbr 10.0.1.2 on GigabitEthernet0/1 from FULL to DOWN, Neighbor Down: Dead timer expired` },
    ],
    'High Error Rate': [
      { command: isJunos ? 'show interfaces ge-0/0/2 detail | match error' : 'show interface counters errors',
        output: isJunos
          ? `Input  errors:\n  Errors: 0, Drops: 0, Framing errors: 0, Runts: 0, Policed discards: 0\n  L3 incompletes: 0, L2 channel errors: 0, L2 mismatch timeouts: 0\n  FIFO errors: 0, Resource errors: 0\n  CRC/Align errors: 8423\nOutput errors:\n  Carrier transitions: 0, Errors: 0, Drops: 21443`
          : `Port      Align-Err     FCS-Err   Xmit-Err    Rcv-Err  UnderSize  OutDiscards\nGi1/0/2        0       8,423         0          0          0            0\nGi1/0/3        0           0         0          0          0            0\nGi1/0/4        0           0         0          0          0            0` },
    ],
  };

  return outputs[alert.type] || outputs['Link Down'];
}