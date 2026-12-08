import React, { useState, useCallback, useEffect } from 'react';
import { CheckCircle2, AlertCircle, AlertTriangle, Info, X } from 'lucide-react';

const ToastContext = React.createContext(null);

let _addToast = null;

export function toast(message, type = 'info') {
  if (_addToast) _addToast(message, type);
}

const ICONS = { info: Info, success: CheckCircle2, warning: AlertTriangle, error: AlertCircle };

export function ToastProvider({ children }) {
  const [toasts, setToasts] = useState([]);

  const dismiss = useCallback((id) => setToasts(prev => prev.filter(t => t.id !== id)), []);

  const addToast = useCallback((message, type = 'info') => {
    const id = Date.now() + Math.random();
    setToasts(prev => [...prev.slice(-3), { id, message, type }]);
    setTimeout(() => setToasts(prev => prev.filter(t => t.id !== id)), 4500);
  }, []);

  useEffect(() => { _addToast = addToast; return () => { _addToast = null; }; }, [addToast]);

  return (
    <ToastContext.Provider value={addToast}>
      {children}
      <div className="toast-stack" role="status" aria-live="polite">
        {toasts.map(t => {
          const Icon = ICONS[t.type] || Info;
          return (
            <div key={t.id} className={`toast ${t.type}`}>
              <Icon size={16} />
              <div style={{ flex: 1, wordBreak: 'break-word' }}>{t.message}</div>
              <button onClick={() => dismiss(t.id)} aria-label="Dismiss"
                style={{ background: 'none', border: 'none', color: 'var(--text3)', display: 'grid', placeItems: 'center' }}>
                <X size={14} />
              </button>
            </div>
          );
        })}
      </div>
    </ToastContext.Provider>
  );
}
