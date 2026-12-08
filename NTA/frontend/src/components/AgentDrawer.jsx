import React, { useState, useRef, useEffect } from 'react';
import { Sparkles, X } from 'lucide-react';
import { streamChat } from '../utils/api';
import { copyText } from '../utils/clipboard';

function CopyBtn({ text }) {
  const [done, setDone] = useState(false);
  return (
    <button type="button" onClick={async () => { if (await copyText(text)) { setDone(true); setTimeout(() => setDone(false), 1500); } }}
      style={{ background: 'none', border: 'none', cursor: 'pointer', fontSize: 11, fontFamily: 'inherit',
               color: done ? 'var(--green)' : 'var(--text3)' }}>
      {done ? 'Copied' : 'Copy'}
    </button>
  );
}

function CliBlock({ command, output, error, device }) {
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    if (await copyText(`${device}# ${command}\n${output || error}`)) {
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    }
  };

  return (
    <div style={{
      background: 'var(--navy)', border: '1px solid var(--border)', borderRadius: 8,
      marginBottom: 12, fontFamily: 'var(--font-mono)', fontSize: 12,
      overflow: 'hidden',
    }}>
      <div style={{
        background: 'var(--navy2)', padding: '6px 12px', display: 'flex',
        justifyContent: 'space-between', alignItems: 'center',
        borderBottom: '1px solid var(--border)',
      }}>
        <span style={{ color: 'var(--cyan)' }}>
          <span style={{ color: 'var(--text3)' }}>{device}#</span> {command}
        </span>
        <button onClick={copy} style={{
          background: 'none', border: 'none', color: copied ? 'var(--green)' : 'var(--text3)',
          cursor: 'pointer', fontSize: 11, fontFamily: 'inherit',
        }}>
          {copied ? 'Copied' : 'Copy'}
        </button>
      </div>
      <div style={{ padding: '8px 12px', whiteSpace: 'pre-wrap', lineHeight: 1.5 }}>
        {error ? (
          <span style={{ color: 'var(--red)' }}>{error}</span>
        ) : (
          <span style={{ color: 'var(--text1)' }}>{output}</span>
        )}
      </div>
    </div>
  );
}

function StepIndicator({ step, label, total = 3 }) {
  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '8px 0', color: 'var(--cyan)', fontSize: 13 }}>
      <div style={{
        width: 20, height: 20, borderRadius: '50%', background: 'rgba(var(--accent-rgb),0.15)',
        border: '1px solid var(--cyan)', display: 'flex', alignItems: 'center', justifyContent: 'center',
        fontSize: 11, fontWeight: 700, flexShrink: 0,
      }}>{step}</div>
      <span>{label}</span>
      <span style={{ color: 'var(--text3)', marginLeft: 'auto', fontSize: 11 }}>Step {step}/{total}</span>
    </div>
  );
}

export default function AgentDrawer({ isOpen, activeAlert, activeDevice, sessionId, externalEvents, onClose, onApplyFix }) {
  const [events, setEvents] = useState([]);
  const [aiText, setAiText] = useState('');
  const [chatInput, setChatInput] = useState('');
  const [chatLoading, setChatLoading] = useState(false);
  const [currentSessionId, setCurrentSessionId] = useState(null);
  const [applyState, setApplyState] = useState({}); // keyed by event index
  const bottomRef = useRef(null);
  const abortRef = useRef(null);
  const lastExternalLen = useRef(0);

  // closing the drawer stops any chat reply that is still streaming
  useEffect(() => () => { if (abortRef.current) abortRef.current.abort(); }, []);

  useEffect(() => {
    if (sessionId) setCurrentSessionId(sessionId);
  }, [sessionId]);

  // Accept externalEvents fed from App.jsx (frontend-only AI mode)
  useEffect(() => {
    if (!externalEvents || externalEvents.length === lastExternalLen.current) return;
    const newOnes = externalEvents.slice(lastExternalLen.current);
    lastExternalLen.current = externalEvents.length;
    newOnes.forEach(ev => {
      if (ev.type === 'session_start') {
        setCurrentSessionId(ev.sessionId);
        return;
      }
      if (ev.type === 'ai_token') {
        setEvents(prev => {
          const last = prev[prev.length - 1];
          if (last?.type === 'ai_reply_streaming') {
            return [...prev.slice(0, -1), { type: 'ai_reply_streaming', text: last.text + ev.text }];
          }
          return [...prev, { type: 'ai_reply_streaming', text: ev.text }];
        });
        return;
      }
      if (ev.type === 'complete') {
        setEvents(prev => {
          const last = prev[prev.length - 1];
          if (last?.type === 'ai_reply_streaming') {
            return [...prev.slice(0, -1), { type: 'ai_reply', text: last.text }, ev];
          }
          return [...prev, ev];
        });
        return;
      }
      setEvents(prev => [...prev, ev]);
    });
  }, [externalEvents]);

  // Reset when alert changes
  useEffect(() => {
    if (activeAlert) {
      setEvents([]);
      setAiText('');
      lastExternalLen.current = 0;
    }
  }, [activeAlert?.id]);

  // Auto-scroll
  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [events, aiText]);

  const handleChatSend = async () => {
    if (!chatInput.trim() || chatLoading) return;
    const msg = chatInput.trim();
    setChatInput('');
    setChatLoading(true);
    setEvents(prev => [...prev, { type: 'user_message', text: msg }]);

    let reply = '';
    const sid = currentSessionId || sessionId;
    if (!sid) {
      setEvents(prev => [...prev, { type: 'ai_reply', text: 'No active diagnostic session. Please run a diagnostic first.' }]);
      setChatLoading(false);
      return;
    }

    abortRef.current = streamChat(sid, msg, (event) => {
      if (event.type === 'ai_token') {
        reply += event.text;
        setEvents(prev => {
          const last = prev[prev.length - 1];
          if (last?.type === 'ai_reply_streaming') {
            return [...prev.slice(0, -1), { type: 'ai_reply_streaming', text: last.text + event.text }];
          }
          return [...prev, { type: 'ai_reply_streaming', text: event.text }];
        });
      }
      if (event.type === 'complete') {
        setEvents(prev => {
          const last = prev[prev.length - 1];
          if (last?.type === 'ai_reply_streaming') {
            return [...prev.slice(0, -1), { type: 'ai_reply', text: last.text }];
          }
          return prev;
        });
        setChatLoading(false);
      }
      if (event.type === 'error') {
        setEvents(prev => [...prev, { type: 'error', text: event.message }]);
        setChatLoading(false);
      }
    });
  };

  // Render markdown-ish text with syntax highlighting
  const renderAiText = (text) => {
    if (!text) return null;
    const lines = text.split('\n');
    return lines.map((line, i) => {
      if (line.startsWith('## ')) {
        return <div key={i} style={{ color: 'var(--cyan)', fontWeight: 700, fontSize: 13, marginTop: 14, marginBottom: 6 }}>{line.slice(3)}</div>;
      }
      if (line.startsWith('**') && line.endsWith('**')) {
        return <div key={i} style={{ color: 'var(--text1)', fontWeight: 600 }}>{line.slice(2, -2)}</div>;
      }
      if (line.startsWith('- ') || line.startsWith('• ')) {
        return <div key={i} style={{ color: 'var(--text2)', paddingLeft: 12 }}>{line}</div>;
      }
      if (line.startsWith('```')) {
        return null; // handled below
      }
      if (line.match(/^\*\*.*\*\*:/)) {
        const [bold, ...rest] = line.split(':');
        return <div key={i}><span style={{ color: 'var(--amber)', fontWeight: 600 }}>{bold.replace(/\*/g, '')}:</span><span style={{ color: 'var(--text2)' }}>{rest.join(':')}</span></div>;
      }
      return <div key={i} style={{ color: 'var(--text2)', lineHeight: 1.6 }}>{line || <br />}</div>;
    });
  };

  if (!isOpen) return null;

  return (
    <aside style={{
      width: 420, background: 'var(--navy2)', borderLeft: '1px solid var(--border)',
      display: 'flex', flexDirection: 'column', flexShrink: 0,
      animation: 'fadeIn 0.2s ease',
    }}>
      {/* Header */}
      <div style={{
        padding: '12px 16px', borderBottom: '1px solid var(--border)',
        display: 'flex', alignItems: 'center', justifyContent: 'space-between',
      }}>
        <div>
          <div style={{ fontSize: 13, fontWeight: 600, color: 'var(--cyan)', display: 'flex', alignItems: 'center', gap: 8 }}>
            <Sparkles size={16} /> AI Diagnostic Agent
          </div>
          {activeAlert && (
            <div style={{ fontSize: 11, color: 'var(--text2)', marginTop: 2 }}>
              {activeDevice?.name || activeAlert.device_name} · {activeAlert.type}
            </div>
          )}
        </div>
        <button onClick={onClose} style={{
          background: 'none', border: 'none', color: 'var(--text3)',
          cursor: 'pointer', lineHeight: 1, display: 'grid', placeItems: 'center',
        }}><X size={18} /></button>
      </div>

      {/* Output area */}
      <div style={{ flex: 1, overflowY: 'auto', padding: '12px 14px' }}>
        {!activeAlert && events.length === 0 && (
          <div style={{ color: 'var(--text3)', fontSize: 13, textAlign: 'center', padding: 40, lineHeight: 1.8 }}>
            Select an alert and click<br />
            <span style={{ color: 'var(--cyan)' }}>Diagnose</span> to start AI analysis
          </div>
        )}

        {events.map((ev, i) => {
          if (ev.type === 'session_start') return null;

          if (ev.type === 'step') {
            return <StepIndicator key={i} step={ev.step} label={ev.label} />;
          }

          if (ev.type === 'cli_result') {
            return (
              <CliBlock key={i}
                command={ev.command}
                output={ev.output}
                error={ev.error}
                device={activeDevice?.name || ''}
              />
            );
          }

          if (ev.type === 'cli_error') {
            return (
              <div key={i} style={{
                background: 'rgba(239,68,68,0.08)', border: '1px solid rgba(239,68,68,0.2)',
                borderRadius: 6, padding: '8px 12px', color: 'var(--red)', fontSize: 12, marginBottom: 8,
              }}>
                {ev.error}
              </div>
            );
          }

          if (ev.type === 'ai_token') {
            // Tokens are accumulated into aiText separately
            return null;
          }

          if (ev.type === 'complete') {
            const fixBlocks = ev.fixBlocks || [];
            const applyStatus = applyState[i]; // 'applying' | 'success' | 'error' | undefined

            return (
              <div key={i} style={{ marginTop: 8 }}>
                {/* Analysis complete banner */}
                <div style={{
                  background: 'rgba(16,185,129,0.08)', border: '1px solid rgba(16,185,129,0.2)',
                  borderRadius: 6, padding: '8px 12px', fontSize: 12, color: 'var(--green)', marginBottom: 8,
                }}>
                  Analysis complete · Confidence: {ev.confidence}%
                </div>

                {/* Configuration to apply */}
                {fixBlocks.length > 0 && (
                  <div style={{
                    background: 'var(--navy)', border: '1px solid var(--border)',
                    borderRadius: 8, overflow: 'hidden', marginBottom: 8,
                  }}>
                    <div style={{
                      background: 'var(--navy2)', padding: '6px 12px',
                      borderBottom: '1px solid var(--border)',
                      display: 'flex', alignItems: 'center', gap: 8,
                    }}>
                      <span style={{ color: 'var(--amber)', fontSize: 12, fontWeight: 700 }}>
                        Configuration to Apply
                      </span>
                      <span style={{ color: 'var(--text3)', fontSize: 11, marginLeft: 'auto' }}>
                        {fixBlocks.reduce((acc, b) => acc + b.trim().split('\n').length, 0)} commands
                      </span>
                      <CopyBtn text={fixBlocks.map(b => b.trim()).join('\n')} />
                    </div>
                    <pre style={{
                      margin: 0, padding: '10px 12px',
                      fontFamily: 'var(--font-mono)', fontSize: 12,
                      color: 'var(--text1)', whiteSpace: 'pre-wrap', lineHeight: 1.6,
                      maxHeight: 200, overflowY: 'auto',
                    }}>
                      {fixBlocks.map((b, bi) => (
                        <span key={bi}>
                          {bi > 0 && <span style={{ color: 'var(--border)' }}>{'\n---\n'}</span>}
                          <span style={{ color: 'var(--cyan)' }}>{b.trim()}</span>
                        </span>
                      ))}
                    </pre>
                  </div>
                )}

                {/* Apply button */}
                {fixBlocks.length > 0 && onApplyFix && (
                  <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                    {applyStatus === 'success' ? (
                      <div style={{
                        display: 'flex', alignItems: 'center', gap: 8,
                        background: 'rgba(16,185,129,0.12)', border: '1px solid rgba(16,185,129,0.3)',
                        borderRadius: 6, padding: '7px 14px', fontSize: 12, color: 'var(--green)',
                      }}>
                        Fix applied — interface is now UP
                      </div>
                    ) : applyStatus === 'error' ? (
                      <div style={{
                        background: 'rgba(239,68,68,0.1)', border: '1px solid rgba(239,68,68,0.3)',
                        borderRadius: 6, padding: '7px 14px', fontSize: 12, color: 'var(--red)',
                      }}>
                        Apply failed — check SSH credentials
                      </div>
                    ) : (
                      <button
                        disabled={applyStatus === 'applying'}
                        onClick={async () => {
                          setApplyState(prev => ({ ...prev, [i]: 'applying' }));
                          try {
                            await onApplyFix(activeAlert, fixBlocks);
                            setApplyState(prev => ({ ...prev, [i]: 'success' }));
                          } catch {
                            setApplyState(prev => ({ ...prev, [i]: 'error' }));
                          }
                        }}
                        style={{
                          display: 'flex', alignItems: 'center', gap: 7,
                          padding: '7px 16px', borderRadius: 6, cursor: applyStatus === 'applying' ? 'not-allowed' : 'pointer',
                          fontSize: 13, fontWeight: 700,
                          background: applyStatus === 'applying' ? 'rgba(var(--accent-rgb),0.08)' : 'rgba(var(--accent-rgb),0.15)',
                          color: 'var(--cyan)',
                          border: '1px solid rgba(var(--accent-rgb),0.35)',
                          opacity: applyStatus === 'applying' ? 0.7 : 1,
                          transition: 'all 0.15s',
                        }}
                        onMouseOver={e => { if (applyStatus !== 'applying') e.currentTarget.style.background = 'rgba(var(--accent-rgb),0.25)'; }}
                        onMouseOut={e => { if (applyStatus !== 'applying') e.currentTarget.style.background = 'rgba(var(--accent-rgb),0.15)'; }}
                      >
                        {applyStatus === 'applying' ? (
                          <>⏳ Applying fix…</>
                        ) : (
                          <>▶ Apply Fix to Device</>
                        )}
                      </button>
                    )}
                    {applyStatus !== 'success' && applyStatus !== 'error' && (
                      <span style={{ fontSize: 11, color: 'var(--text3)' }}>
                        Will run via SSH on {activeDevice?.name || activeAlert?.device_name}
                      </span>
                    )}
                  </div>
                )}
              </div>
            );
          }

          if (ev.type === 'ticket_created') {
            return (
              <div key={i} style={{
                background: 'rgba(var(--accent-rgb),0.08)', border: '1px solid rgba(var(--accent-rgb),0.2)',
                borderRadius: 6, padding: '8px 12px', fontSize: 12, color: 'var(--cyan)', marginTop: 4,
              }}>
                Ticket created: {ev.ticketId}
              </div>
            );
          }

          if (ev.type === 'user_message') {
            return (
              <div key={i} style={{
                background: 'rgba(var(--accent-rgb),0.06)', border: '1px solid rgba(var(--accent-rgb),0.15)',
                borderRadius: 8, padding: '8px 12px', marginBottom: 8,
                marginLeft: 20, fontSize: 13, color: 'var(--text1)',
              }}>
                {ev.text}
              </div>
            );
          }

          if (ev.type === 'ai_reply' || ev.type === 'ai_reply_streaming') {
            return (
              <div key={i} style={{
                background: 'var(--navy3)', border: '1px solid var(--border)',
                borderRadius: 8, padding: '10px 12px', marginBottom: 8,
                fontSize: 12, fontFamily: 'var(--font-mono)', lineHeight: 1.6,
              }}>
                {renderAiText(ev.text)}
                {ev.type === 'ai_reply_streaming' && (
                  <span style={{ color: 'var(--cyan)', animation: 'pulse 1s infinite' }}>▌</span>
                )}
              </div>
            );
          }

          if (ev.type === 'error') {
            return (
              <div key={i} style={{ color: 'var(--red)', fontSize: 12, padding: '6px 0' }}>
                Error: {ev.text || ev.message}
              </div>
            );
          }

          return null;
        })}

        {/* Streaming AI text as it arrives */}
        {aiText && (
          <div style={{
            background: 'var(--navy3)', border: '1px solid var(--border)',
            borderRadius: 8, padding: '10px 12px', marginBottom: 8,
            fontSize: 12, fontFamily: 'var(--font-mono)', lineHeight: 1.6,
          }}>
            {renderAiText(aiText)}
            <span style={{ color: 'var(--cyan)', animation: 'pulse 1s infinite' }}>▌</span>
          </div>
        )}

        <div ref={bottomRef} />
      </div>

      {/* Chat input */}
      <div style={{ padding: '10px 14px', borderTop: '1px solid var(--border)' }}>
        <div style={{ display: 'flex', gap: 8 }}>
          <input
            value={chatInput}
            onChange={e => setChatInput(e.target.value)}
            onKeyDown={e => e.key === 'Enter' && !e.shiftKey && handleChatSend()}
            placeholder="Ask a follow-up question…"
            style={{
              flex: 1, background: 'var(--navy)', border: '1px solid var(--border)',
              borderRadius: 8, padding: '8px 12px', color: 'var(--text1)',
              fontSize: 13, fontFamily: 'var(--font-sans)', outline: 'none',
            }}
          />
          <button
            onClick={handleChatSend}
            disabled={chatLoading || !chatInput.trim()}
            style={{
              background: 'rgba(var(--accent-rgb),0.1)', border: '1px solid rgba(var(--accent-rgb),0.3)',
              color: 'var(--cyan)', borderRadius: 8, padding: '8px 14px',
              cursor: chatLoading ? 'not-allowed' : 'pointer', fontSize: 13,
              fontFamily: 'var(--font-sans)', opacity: chatLoading ? 0.5 : 1,
            }}
          >
            {chatLoading ? '…' : '→'}
          </button>
        </div>
        <div style={{ fontSize: 11, color: 'var(--text3)', marginTop: 6 }}>
          Enter to send · Powered by Claude
        </div>
      </div>
    </aside>
  );
}
