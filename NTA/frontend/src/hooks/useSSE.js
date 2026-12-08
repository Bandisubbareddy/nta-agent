import { useEffect, useRef } from 'react';
import { getSseTicket } from '../utils/api';

// Backend SSE endpoint (see app.py: @app.get("/api/events"))
const SSE_URL = '/api/events';
const RECONNECT_MIN_MS = 2000;
const RECONNECT_MAX_MS = 30000;

/**
 * useSSE — subscribes to the backend's Server-Sent Events stream and
 * dispatches each incoming event to the matching handler by its `type`.
 *
 * Usage:
 *   useSSE({
 *     'device:status': (data) => { ... },
 *     'alert:new':     (data) => { ... },
 *   });
 *
 * Authentication: EventSource cannot send an Authorization header, so before every
 * (re)connect we ask the backend for a short-lived (60 s) single-purpose ticket
 * (POST /api/auth/sse-ticket, which IS sent with the bearer token) and pass it as
 * /api/events?ticket=...  If that request is rejected (401) the user is signed out
 * (api.js fires 'nta-auth-expired') and we stop retrying instead of hammering the
 * server. Reconnects back off from 2 s up to 30 s.
 */
export function useSSE(handlers) {
  // Keep the latest handlers in a ref so the EventSource connection isn't
  // torn down and reopened every render just because an inline object
  // literal was passed as `handlers`.
  const handlersRef = useRef(handlers);
  handlersRef.current = handlers;

  useEffect(() => {
    let es = null;
    let reconnectTimer = null;
    let cancelled = false;
    let delay = RECONNECT_MIN_MS;

    const scheduleReconnect = () => {
      if (cancelled) return;
      reconnectTimer = setTimeout(connect, delay);
      delay = Math.min(delay * 2, RECONNECT_MAX_MS);
    };

    const connect = async () => {
      if (cancelled) return;
      let ticket = '';
      try {
        ({ ticket = '' } = await getSseTicket());
      } catch (e) {
        // 401 -> signed out (AuthGate shows the login screen); anything else -> retry later
        if (!/authentication required|sign in/i.test(e && e.message ? e.message : '')) scheduleReconnect();
        return;
      }
      if (cancelled) return;

      es = new EventSource(ticket ? `${SSE_URL}?ticket=${encodeURIComponent(ticket)}` : SSE_URL);

      es.onopen = () => {
        delay = RECONNECT_MIN_MS;
        console.log('[SSE] connected');
      };

      es.onmessage = (event) => {
        let parsed;
        try {
          parsed = JSON.parse(event.data);
        } catch {
          return; // ignore malformed payloads (shouldn't happen)
        }
        if (!parsed || !parsed.type) return;

        if (parsed.type === 'connected') {
          // Initial heartbeat sent by the server on connect — nothing to dispatch.
          return;
        }

        const handler = handlersRef.current?.[parsed.type];
        if (handler) {
          handler(parsed.data);
        }
      };

      es.onerror = () => {
        // Close and reconnect ourselves: the ticket is single-use/short-lived, so the
        // browser's built-in auto-reconnect (same URL) would be rejected with 401.
        es.close();
        scheduleReconnect();
      };
    };

    connect();

    return () => {
      cancelled = true;
      if (reconnectTimer) clearTimeout(reconnectTimer);
      if (es) es.close();
    };
  }, []); // connect once; handler updates flow through the ref
}
