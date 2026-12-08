import React, { useCallback, useEffect, useState } from 'react';
import { Network, LogIn } from 'lucide-react';
import { login, getMe, setToken, clearToken } from '../utils/api';
import { AuthContext } from '../utils/authContext';

function LoginScreen({ onLoggedIn, notice }) {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const submit = async (e) => {
    e.preventDefault();
    if (busy) return;
    setBusy(true); setError('');
    try {
      const r = await login(username.trim(), password);
      setToken(r.token);
      onLoggedIn(r.user);
    } catch (err) {
      setError(err.message || 'Sign-in failed');
      setPassword('');
    } finally { setBusy(false); }
  };

  return (
    <div style={{ minHeight: '100vh', display: 'grid', placeItems: 'center', background: 'var(--navy1, #0B0E14)', padding: 16 }}>
      <form onSubmit={submit} style={{ width: 340, maxWidth: '100%', background: 'var(--navy2, #151A23)', border: '1px solid var(--border, #263042)', borderRadius: 14, padding: 28, boxShadow: '0 10px 40px rgba(0,0,0,.35)' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 22 }}>
          <div className="brand-mark"><Network size={18} strokeWidth={2.2} /></div>
          <div>
            <div className="brand-name">NetFault<span>Monitor</span></div>
            <div className="brand-sub">Sign in to continue</div>
          </div>
        </div>
        {notice && <div style={{ fontSize: 12.5, color: 'var(--amber)', marginBottom: 12 }}>{notice}</div>}
        <div className="field">
          <label htmlFor="nta-user">Username</label>
          <input id="nta-user" className="input" autoFocus autoComplete="username" value={username}
                 onChange={(e) => setUsername(e.target.value)} />
        </div>
        <div className="field">
          <label htmlFor="nta-pass">Password</label>
          <input id="nta-pass" className="input" type="password" autoComplete="current-password" value={password}
                 onChange={(e) => setPassword(e.target.value)} />
        </div>
        {error && <div role="alert" style={{ color: 'var(--red)', fontSize: 12.5, marginBottom: 12 }}>{error}</div>}
        <button className="btn primary" type="submit" disabled={busy || !username || !password}
                style={{ width: '100%', justifyContent: 'center', height: 36 }}>
          <LogIn size={14} /> {busy ? 'Signing in…' : 'Sign in'}
        </button>
      </form>
    </div>
  );
}

/** Shows the login screen until the server accepts us; then renders the app. */
export default function AuthGate({ children }) {
  const [state, setState] = useState({ status: 'checking', user: null, notice: '' });

  const logout = useCallback((notice = '') => {
    clearToken();
    setState({ status: 'anon', user: null, notice });
  }, []);

  useEffect(() => {
    let alive = true;
    getMe()
      .then((user) => alive && setState({ status: 'authed', user, notice: '' }))
      .catch(() => alive && setState((s) => (s.status === 'checking' ? { status: 'anon', user: null, notice: '' } : s)));
    const expired = () => setState({ status: 'anon', user: null, notice: 'Your session ended — please sign in again.' });
    window.addEventListener('nta-auth-expired', expired);
    return () => { alive = false; window.removeEventListener('nta-auth-expired', expired); };
  }, []);

  if (state.status === 'checking') return null;
  if (state.status === 'anon') {
    return <LoginScreen notice={state.notice} onLoggedIn={(user) => setState({ status: 'authed', user, notice: '' })} />;
  }
  return <AuthContext.Provider value={{ user: state.user, logout: () => logout('') }}>{children}</AuthContext.Provider>;
}
