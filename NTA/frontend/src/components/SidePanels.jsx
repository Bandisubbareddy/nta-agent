import React, { useMemo, useState } from 'react';
import { Minus, Plus } from 'lucide-react';
import { assignUnassigned } from '../utils/api';
import { toast } from './Toast';

/* Left-hand group panels for the Overview: live counts + one-click shortcuts.
   Every row is a link to the page that deals with it. */

function Panel({ title, children, startOpen = true }) {
  const [open, setOpen] = useState(startOpen);
  return (
    <section className="sp">
      <header className="sp-head" onClick={() => setOpen(o => !o)}>
        <span>{title}</span>
        <button type="button" className="sp-toggle" aria-label={open ? 'Collapse' : 'Expand'}>{open ? <Minus size={11} /> : <Plus size={11} />}</button>
      </header>
      {open && <div className="sp-body">{children}</div>}
    </section>
  );
}

const Link = ({ onClick, children, count, tone }) => (
  <button type="button" className="sp-link" onClick={onClick}>
    <span>{children}</span>
    {count !== undefined && <span className={`sp-count${tone ? ` ${tone}` : ''}`}>{count}</span>}
  </button>
);

function SevBoxes({ p1, p2, p3, onClick }) {
  return (
    <span className="sp-boxes" onClick={onClick}>
      <b className={`sp-box${p1 ? ' p1' : ''}`} title="Critical (P1)">{p1}</b>
      <b className={`sp-box${p2 ? ' p2' : ''}`} title="High (P2)">{p2}</b>
      <b className={`sp-box${p3 ? ' p3' : ''}`} title="Medium / Low (P3, P4)">{p3}</b>
    </span>
  );
}

export default function SidePanels({ devices = [], alerts = [], tickets = [], onGoTo, onRefreshTickets }) {
  const [busy, setBusy] = useState(false);

  const dev = useMemo(() => {
    const n = (s) => devices.filter(d => d.status === s).length;
    return { all: devices.length, up: n('up'), degraded: n('degraded'), down: n('down') };
  }, [devices]);

  const al = useMemo(() => {
    const since = Date.now() - 3600e3;
    const tally = (list) => ({
      p1: list.filter(a => a.severity === 'P1').length,
      p2: list.filter(a => a.severity === 'P2').length,
      p3: list.filter(a => a.severity === 'P3' || a.severity === 'P4').length,
    });
    return { hour: tally(alerts.filter(a => new Date(a.triggered_at).getTime() >= since)), all: tally(alerts) };
  }, [alerts]);

  const tk = useMemo(() => {
    const open = tickets.filter(t => t.status !== 'resolved');
    return { open: open.length, unassigned: open.filter(t => !(t.assigned_to || '').trim()).length,
             progress: open.filter(t => t.status === 'in-progress' || t.status === 'investigating').length };
  }, [tickets]);

  const assignAll = async () => {
    setBusy(true);
    try {
      const r = await assignUnassigned();
      toast(r.assigned ? `Assigned ${r.assigned} ticket${r.assigned > 1 ? 's' : ''} (no email sent)` : 'Nobody could be assigned — add people with a role on the Ownership tab', r.assigned ? 'success' : 'error');
      onRefreshTickets && onRefreshTickets();
    } catch (e) { toast(e.message, 'error'); }
    finally { setBusy(false); }
  };

  return (
    <aside className="sp-col" aria-label="Quick panels">
      <Panel title="Device Group">
        <Link onClick={() => onGoTo('devices')} count={dev.all}>All Devices</Link>
        <Link onClick={() => onGoTo('devices')} count={dev.up} tone="green">Up</Link>
        <Link onClick={() => onGoTo('devices')} count={dev.degraded} tone={dev.degraded ? 'amber' : ''}>Degraded</Link>
        <Link onClick={() => onGoTo('devices')} count={dev.down} tone={dev.down ? 'red' : ''}>Down</Link>
        <Link onClick={() => onGoTo('topology')}>Topology map</Link>
      </Panel>

      <Panel title="Generated Alerts">
        <div className="sp-legend"><span /><i className="p1">Crit</i><i className="p2">High</i><i className="p3">Other</i></div>
        <div className="sp-row"><span>Last Hour</span><SevBoxes {...al.hour} onClick={() => onGoTo('issues')} /></div>
        <div className="sp-row"><span>All Alerts</span><SevBoxes {...al.all} onClick={() => onGoTo('issues')} /></div>
      </Panel>

      <Panel title="Tickets">
        <Link onClick={() => onGoTo('tickets')} count={tk.open}>Open tickets</Link>
        <Link onClick={() => onGoTo('tickets')} count={tk.progress} tone="blue">In progress</Link>
        <Link onClick={() => onGoTo('tickets')} count={tk.unassigned} tone={tk.unassigned ? 'amber' : ''}>Unassigned</Link>
        {tk.unassigned > 0 && (
          <button type="button" className="btn sm primary sp-action" onClick={assignAll} disabled={busy}>
            {busy ? 'Assigning…' : `Assign ${tk.unassigned} unassigned`}
          </button>
        )}
        <Link onClick={() => onGoTo('ownership')}>Owner review &amp; mail log</Link>
      </Panel>

      <Panel title="Admin Operations">
        <Link onClick={() => onGoTo('ownership')}>Ownership &amp; teams</Link>
        <Link onClick={() => onGoTo('compliance')}>Config compliance</Link>
        <Link onClick={() => onGoTo('physical')}>Optical / physical</Link>
        <Link onClick={() => onGoTo('inventory')}>Inventory</Link>
        <Link onClick={() => onGoTo('logs')}>Logs</Link>
        <Link onClick={() => onGoTo('settings')}>Settings &amp; users</Link>
      </Panel>
    </aside>
  );
}
