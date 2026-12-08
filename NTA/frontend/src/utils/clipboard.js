// Copy text to the clipboard on ANY page, including plain http://<ip>:5000.
//
// navigator.clipboard only exists in a "secure context" (https or localhost).
// The dashboard is normally opened as http://<server-ip>:5000, where
// navigator.clipboard is undefined, so every Copy button threw and copied
// nothing. This falls back to a hidden textarea + execCommand('copy'), which
// works over http, and finally to a prompt the user can Ctrl+C from.
export async function copyText(text) {
  const value = String(text ?? '');
  try {
    if (window.isSecureContext && navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(value);
      return true;
    }
  } catch (e) { /* fall through to the legacy path */ }

  try {
    const ta = document.createElement('textarea');
    ta.value = value;
    ta.setAttribute('readonly', '');
    ta.style.cssText = 'position:fixed;top:0;left:0;width:1px;height:1px;opacity:0;';
    const active = document.activeElement;
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    ta.setSelectionRange(0, value.length);
    const ok = document.execCommand('copy');
    document.body.removeChild(ta);
    if (active && active.focus) active.focus();
    if (ok) return true;
  } catch (e) { /* fall through */ }

  try { window.prompt('Press Ctrl+C to copy, then Enter:', value); } catch (e) { /* ignore */ }
  return false;
}
