import React, { useState } from 'react';
import { runCommand, testDevice } from '../utils/api';
import { toast } from './Toast';
import { copyText } from '../utils/clipboard';

const COMMAND_LIBRARY = {
  'Interfaces': [
    { cmd: 'show ipv4 interface brief', desc: 'Interface status summary' },
    { cmd: 'show interfaces', desc: 'Detailed interface info' },
    { cmd: 'show interfaces brief', desc: 'Brief interface state table' },
    { cmd: 'show interfaces description', desc: 'Interface descriptions and status' },
    { cmd: 'show interfaces accounting', desc: 'Per-interface error/traffic accounting' },
    { cmd: 'show cdp neighbors detail', desc: 'CDP neighbor details' },
    { cmd: 'show lldp neighbors detail', desc: 'LLDP neighbor details' },
  ],
  'Routing': [
    { cmd: 'show route', desc: 'Full routing table' },
    { cmd: 'show route summary', desc: 'Route count summary' },
    { cmd: 'show route ipv4', desc: 'IPv4 routing table' },
    { cmd: 'show protocols', desc: 'Configured routing protocols' },
  ],
  'OSPF': [
    { cmd: 'show ospf neighbor', desc: 'OSPF neighbor states' },
    { cmd: 'show ospf neighbor detail', desc: 'Detailed OSPF neighbor info' },
    { cmd: 'show ospf interface', desc: 'OSPF-enabled interfaces' },
    { cmd: 'show ospf interface brief', desc: 'Brief OSPF interface summary' },
    { cmd: 'show ospf database', desc: 'OSPF link-state database' },
    { cmd: 'show ospf', desc: 'OSPF process summary' },
    { cmd: 'show route ospf', desc: 'OSPF-learned routes' },
  ],
  'BGP': [
    { cmd: 'show bgp summary', desc: 'BGP peer summary' },
    { cmd: 'show bgp ipv4 unicast summary', desc: 'IPv4 unicast BGP summary' },
    { cmd: 'show bgp neighbors', desc: 'Detailed BGP neighbor state' },
    { cmd: 'show bgp', desc: 'BGP table' },
    { cmd: 'show route bgp', desc: 'BGP-learned routes' },
  ],
  'System': [
    { cmd: 'show version', desc: 'Hardware/software version' },
    { cmd: 'show processes cpu', desc: 'CPU utilization' },
    { cmd: 'show memory summary', desc: 'Memory utilization' },
    { cmd: 'show inventory', desc: 'Hardware inventory' },
    { cmd: 'show logging last 50', desc: 'Recent syslog entries' },
    { cmd: 'show platform', desc: 'Node/card status (XRv has no physical sensors)' },
  ],
};

function CommandResult({ result }) {
  const [copied, setCopied] = useState(false);
  return (
    <div style={{
      background: 'var(--navy)', border: '1px solid var(--border)', borderRadius: 8,
      marginBottom: 10, overflow: 'hidden',
    }}>
      <div style={{
        background: 'var(--navy2)', padding: '6px 12px', borderBottom: '1px solid var(--border)',
        display: 'flex', justifyContent: 'space-between', alignItems: 'center',
      }}>
        <span style={{ fontFamily: 'var(--font-mono)', fontSize: 12, color: 'var(--cyan)' }}>
          {result.device}# {result.command}
        </span>
        <button onClick={async () => {
          if (await copyText(result.output || result.error)) { setCopied(true); setTimeout(() => setCopied(false), 1500); }
        }} style={{ background: 'none', border: 'none', cursor: 'pointer', fontSize: 11, color: copied ? 'var(--green)' : 'var(--text3)', fontFamily: 'inherit' }}>
          {copied ? 'Copied' : 'Copy'}
        </button>
      </div>
      <pre style={{
        padding: '8px 12px', margin: 0, whiteSpace: 'pre-wrap', wordBreak: 'break-all',
        fontSize: 12, fontFamily: 'var(--font-mono)', lineHeight: 1.5,
        color: result.error ? 'var(--red)' : 'var(--text1)', maxHeight: 300, overflow: 'auto',
      }}>
        {result.output || result.error}
      </pre>
    </div>
  );
}

export default function DiagnosticsPanel({ selectedDevice }) {
  const [customCmd, setCustomCmd] = useState('');
  const [results, setResults] = useState([]);
  const [loading, setLoading] = useState(false);
  const [testResult, setTestResult] = useState(null);
  const [testing, setTesting] = useState(false);

  if (!selectedDevice) {
    return (
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', height: '100%', color: 'var(--text3)' }}>
        Select a device from the sidebar to run diagnostics
      </div>
    );
  }

  const runCmd = async (cmd) => {
    setLoading(true);
    try {
      const res = await runCommand(selectedDevice.id, cmd);
      setResults(prev => [res, ...prev]);
    } catch (e) {
      setResults(prev => [{ command: cmd, output: '', error: e.message, device: selectedDevice.name }, ...prev]);
      toast(e.message, 'error');
    } finally {
      setLoading(false);
    }
  };

  const handleTest = async () => {
    setTesting(true);
    setTestResult(null);
    try {
      const res = await testDevice(selectedDevice.id);
      setTestResult(res);
    } catch (e) {
      toast(e.message, 'error');
    } finally {
      setTesting(false);
    }
  };

  const STATUS_COLORS = { up: 'var(--green)', degraded: 'var(--amber)', down: 'var(--red)', unknown: 'var(--purple)' };

  return (
    <div style={{ height: '100%', display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
      {/* Device info header */}
      <div style={{ padding: '12px 16px', borderBottom: '1px solid var(--border)', background: 'var(--navy2)' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <div>
            <span style={{ fontSize: 14, fontWeight: 600, color: 'var(--cyan)', fontFamily: 'var(--font-mono)' }}>
              {selectedDevice.name}
            </span>
            <span style={{ fontSize: 12, color: 'var(--text2)', marginLeft: 12 }}>{selectedDevice.ip}</span>
            <span style={{ fontSize: 12, color: 'var(--text3)', marginLeft: 8 }}>
              {selectedDevice.os_type} · {selectedDevice.role}
            </span>
          </div>
          <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
            <span style={{
              fontSize: 11, fontWeight: 700, padding: '2px 8px', borderRadius: 4, textTransform: 'uppercase',
              background: `${STATUS_COLORS[selectedDevice.status] || 'var(--purple)'}22`,
              color: STATUS_COLORS[selectedDevice.status] || 'var(--purple)',
            }}>{selectedDevice.status}</span>
            <button onClick={handleTest} disabled={testing} style={{
              background: 'rgba(var(--accent-rgb),0.1)', border: '1px solid rgba(var(--accent-rgb),0.3)',
              color: 'var(--cyan)', borderRadius: 6, padding: '5px 12px', cursor: testing ? 'not-allowed' : 'pointer',
              fontSize: 12, fontFamily: 'var(--font-sans)', opacity: testing ? 0.5 : 1,
            }}>
              {testing ? 'Testing…' : 'Test Connection'}
            </button>
          </div>
        </div>

        {testResult && (
          <div style={{
            marginTop: 8, display: 'flex', gap: 12, fontSize: 12,
            background: 'var(--navy)', borderRadius: 6, padding: '6px 10px',
          }}>
            <span style={{ color: testResult.reachable ? 'var(--green)' : 'var(--red)' }}>
              ICMP: {testResult.reachable ? `${testResult.latency}ms` : 'unreachable'}
            </span>
            <span style={{ color: testResult.sshOk ? 'var(--green)' : 'var(--red)' }}>
              SSH: {testResult.sshOk ? 'ok' : `${testResult.error || 'failed'}`}
            </span>
          </div>
        )}
      </div>

      <div style={{ flex: 1, display: 'flex', overflow: 'hidden' }}>
        {/* Command library */}
        <div style={{ width: 220, borderRight: '1px solid var(--border)', overflowY: 'auto', padding: '8px 0' }}>
          {Object.entries(COMMAND_LIBRARY).map(([category, cmds]) => (
            <div key={category}>
              <div style={{
                padding: '6px 12px', fontSize: 11, fontWeight: 700, color: 'var(--text3)',
                textTransform: 'uppercase', letterSpacing: 0.5,
              }}>{category}</div>
              {cmds.map(({ cmd, desc }) => (
                <button key={cmd} onClick={() => runCmd(cmd)} disabled={loading} style={{
                  width: '100%', textAlign: 'left', padding: '5px 12px',
                  background: 'none', border: 'none', cursor: loading ? 'not-allowed' : 'pointer',
                  fontSize: 12, fontFamily: 'var(--font-mono)', color: 'var(--cyan)',
                  opacity: loading ? 0.5 : 1,
                }}
                  title={desc}
                  onMouseEnter={e => e.currentTarget.style.background = 'var(--navy4)'}
                  onMouseLeave={e => e.currentTarget.style.background = 'none'}
                >
                  {cmd}
                </button>
              ))}
            </div>
          ))}
        </div>

        {/* Output area */}
        <div style={{ flex: 1, display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
          {/* Custom command input */}
          <div style={{ padding: '10px 14px', borderBottom: '1px solid var(--border)', display: 'flex', gap: 8 }}>
            <span style={{ fontFamily: 'var(--font-mono)', fontSize: 13, color: 'var(--cyan)', alignSelf: 'center' }}>
              {selectedDevice.name}#
            </span>
            <input
              value={customCmd}
              onChange={e => setCustomCmd(e.target.value)}
              onKeyDown={e => e.key === 'Enter' && customCmd.trim() && runCmd(customCmd.trim())}
              placeholder="enter command…"
              style={{
                flex: 1, background: 'var(--navy)', border: '1px solid var(--border)',
                borderRadius: 6, padding: '6px 10px', color: 'var(--text1)',
                fontSize: 13, fontFamily: 'var(--font-mono)', outline: 'none',
              }}
            />
            <button onClick={() => customCmd.trim() && runCmd(customCmd.trim())} disabled={loading || !customCmd.trim()}
              style={{
                background: 'rgba(var(--accent-rgb),0.1)', border: '1px solid rgba(var(--accent-rgb),0.3)',
                color: 'var(--cyan)', borderRadius: 6, padding: '6px 14px', cursor: 'pointer',
                fontSize: 13, fontFamily: 'var(--font-sans)', opacity: loading ? 0.5 : 1,
              }}>
              Run
            </button>
          </div>

          {/* Results */}
          <div style={{ flex: 1, overflowY: 'auto', padding: '12px 14px' }}>
            {loading && (
              <div style={{ color: 'var(--cyan)', fontSize: 12, marginBottom: 8, fontFamily: 'var(--font-mono)' }}>

                Running…
              </div>
            )}
            {results.length === 0 && !loading && (
              <div style={{ color: 'var(--text3)', textAlign: 'center', padding: 40 }}>
                Select a command from the library or type one above
              </div>
            )}
            {results.map((r, i) => <CommandResult key={i} result={r} />)}
          </div>
        </div>
      </div>
    </div>
  );
}