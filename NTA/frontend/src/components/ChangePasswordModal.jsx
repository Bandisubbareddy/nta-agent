import React, { useEffect, useState } from 'react';
import { Eye, EyeOff, KeyRound, X } from 'lucide-react';
import { changePassword, setToken } from '../utils/api';
import { toast } from './Toast';

const MIN_PW = 10;                       // keep in step with backend auth.MIN_PASSWORD

function Field({ id, label, value, onChange, autoComplete, autoFocus }) {
  const [show, setShow] = useState(false);
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      <div className="input-wrap">
        <input id={id} className="input" type={show ? 'text' : 'password'} autoComplete={autoComplete}
               autoFocus={autoFocus} value={value} onChange={(e) => onChange(e.target.value)} />
        <button type="button" onClick={() => setShow((s) => !s)} aria-label={show ? 'Hide password' : 'Show password'}>
          {show ? <EyeOff size={14} /> : <Eye size={14} />}
        </button>
      </div>
    </div>
  );
}

/** Self-service password change for ANY signed-in user (team member, viewer or admin). */
export default function ChangePasswordModal({ username, onClose }) {
  const [cur, setCur] = useState('');
  const [next, setNext] = useState('');
  const [again, setAgain] = useState('');
  const [err, setErr] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const onKey = (e) => { if (e.key === 'Escape' && !busy) onClose(); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose, busy]);

  const problem = () => {
    if (!cur) return 'Enter your current password.';
    if (next.length < MIN_PW) return `The new password must be at least ${MIN_PW} characters.`;
    if (next === cur) return 'The new password must be different from the current one.';
    if (next.toLowerCase() === (username || '').toLowerCase()) return 'The password must not be the same as your username.';
    if (next !== again) return 'The two new passwords do not match.';
    return '';
  };

  const submit = async (e) => {
    e.preventDefault();
    if (busy) return;
    const p = problem();
    if (p) { setErr(p); return; }
    setBusy(true); setErr('');
    try {
      const r = await changePassword(cur, next);
      if (r.token) setToken(r.token);            // the old token stops working the moment the password changes
      toast('Password changed. Other devices were signed out.', 'success');
      onClose();
    } catch (ex) {
      setErr(ex.message || 'Could not change the password.');
      setBusy(false);
    }
  };

  return (
    <div className="modal-backdrop" onMouseDown={(e) => { if (e.target === e.currentTarget && !busy) onClose(); }}>
      <div className="modal" role="dialog" aria-modal="true" aria-label="Change password">
        <div className="modal-head">
          <div>
            <div className="modal-title"><KeyRound size={15} style={{ verticalAlign: -2, marginRight: 6 }} />Change password</div>
            <div className="modal-sub">{username}</div>
          </div>
          <button className="icon-btn" onClick={onClose} disabled={busy} aria-label="Close"><X size={14} /></button>
        </div>
        <form onSubmit={submit}>
          <div className="modal-body">
            {err && <div className="form-error" role="alert">{err}</div>}
            <Field id="cp-cur" label="Current password" value={cur} onChange={setCur} autoComplete="current-password" autoFocus />
            <Field id="cp-new" label="New password" value={next} onChange={setNext} autoComplete="new-password" />
            <Field id="cp-again" label="Repeat new password" value={again} onChange={setAgain} autoComplete="new-password" />
            <div className="hint">At least {MIN_PW} characters. After the change you stay signed in here; every other browser is signed out.</div>
          </div>
          <div className="modal-foot">
            <button type="button" className="btn" onClick={onClose} disabled={busy}>Cancel</button>
            <button type="submit" className="btn primary" disabled={busy || !cur || !next || !again}>
              {busy ? 'Saving…' : 'Change password'}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
