import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Search, Server, CornerDownLeft, Compass } from 'lucide-react';

/**
 * Header search: type a hostname / IP / vendor to jump to a device, or a page
 * name to jump to that page. Press "/" anywhere to focus it.
 */
export default function GlobalSearch({ devices, pages, onOpenDevice, onGoTo }) {
  const [q, setQ] = useState('');
  const [open, setOpen] = useState(false);
  const [idx, setIdx] = useState(0);
  const inputRef = useRef(null);
  const wrapRef = useRef(null);

  const results = useMemo(() => {
    const s = q.trim().toLowerCase();
    if (!s) return [];
    const dev = devices
      .filter(d => `${d.name} ${d.ip} ${d.vendor || ''} ${d.os_type || ''} ${d.role || ''}`.toLowerCase().includes(s))
      .slice(0, 6)
      .map(d => ({ kind: 'device', key: `d${d.id}`, label: d.name, sub: `${d.ip} · ${d.os_type || d.device_type || ''}`, d }));
    const pg = pages
      .filter(p => p.label.toLowerCase().includes(s))
      .slice(0, 4)
      .map(p => ({ kind: 'page', key: `p${p.id}`, label: p.label, sub: 'Go to page', p }));
    return [...dev, ...pg];
  }, [q, devices, pages]);

  useEffect(() => { setIdx(0); }, [q]);

  // "/" focuses the box (unless the user is already typing somewhere)
  useEffect(() => {
    const onKey = (e) => {
      const tag = (e.target.tagName || '').toLowerCase();
      if (e.key === '/' && !e.ctrlKey && !e.metaKey && tag !== 'input' && tag !== 'textarea' && tag !== 'select' && !e.target.isContentEditable) {
        e.preventDefault();
        inputRef.current?.focus();
      }
    };
    const onDown = (e) => { if (wrapRef.current && !wrapRef.current.contains(e.target)) setOpen(false); };
    window.addEventListener('keydown', onKey);
    window.addEventListener('mousedown', onDown);
    return () => { window.removeEventListener('keydown', onKey); window.removeEventListener('mousedown', onDown); };
  }, []);

  const choose = (r) => {
    if (!r) return;
    if (r.kind === 'device') onOpenDevice(r.d); else onGoTo(r.p.id);
    setQ(''); setOpen(false); inputRef.current?.blur();
  };

  const onKeyDown = (e) => {
    if (e.key === 'Escape') { setOpen(false); inputRef.current?.blur(); }
    else if (e.key === 'ArrowDown') { e.preventDefault(); setIdx(i => Math.min(i + 1, results.length - 1)); }
    else if (e.key === 'ArrowUp')   { e.preventDefault(); setIdx(i => Math.max(i - 1, 0)); }
    else if (e.key === 'Enter')     { choose(results[idx]); }
  };

  return (
    <div className="gsearch" ref={wrapRef}>
      <Search size={14} className="gs-icon" />
      <input ref={inputRef} value={q} placeholder="Search devices or pages"
        onChange={e => { setQ(e.target.value); setOpen(true); }}
        onFocus={() => setOpen(true)} onKeyDown={onKeyDown} aria-label="Search devices or pages" />
      <kbd>/</kbd>
      {open && q.trim() && (
        <div className="gs-pop" role="listbox">
          {results.length === 0 && <div className="gs-empty">No matches for “{q}”</div>}
          {results.map((r, i) => (
            <button key={r.key} role="option" aria-selected={i === idx}
              className={`gs-row${i === idx ? ' on' : ''}`}
              onMouseEnter={() => setIdx(i)} onClick={() => choose(r)}>
              {r.kind === 'device' ? <Server size={14} /> : <Compass size={14} />}
              <span className="gs-main"><b>{r.label}</b><small>{r.sub}</small></span>
              {i === idx && <CornerDownLeft size={12} />}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
