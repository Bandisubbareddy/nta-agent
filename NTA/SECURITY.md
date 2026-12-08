# Security overview

## What protects the system

| Area | What is in place |
|---|---|
| Access | Every `/api/*` call needs a signed token. Only `/api/healthz`, `/api/readyz`, the login call and the emailed one-click acknowledge link (own per-ticket token) are open. |
| Roles | **viewer** read-only · **operator** acknowledge/resolve/diagnose/poll/read-only CLI · **admin** devices & credentials, accounts, settings, rules, *Apply Fix*. Enforced on the server, not just hidden in the UI. |
| Passwords | Salted scrypt hashes, 10-character minimum, changing one signs out that user's other sessions. Lock-out after 5 wrong attempts (15 min). |
| Router credentials | Encrypted in `devices.yaml` (`enc:v1:…`, key derived from the secret key), file mode 0600, never returned by the API. |
| Device commands | The CLI box accepts **read-only** commands only (show/display/ping/traceroute…), no `;` `&` `` ` `` `$` or multi-line input, no output redirection. *Apply Fix* is admin-only and refuses reload / erase / format / delete flash / user & AAA changes / removing a routing process. |
| Audit | Every change and every sign-in (good, bad, locked) is logged with user, IP, action and result — no request bodies, no passwords. |
| Web | CSP, `X-Frame-Options`, `nosniff`, `no-referrer`, no-store on API responses, optional HSTS, 2 MB request cap, JSON errors without stack traces, no CORS unless configured. |
| Live stream | Browsers get a 60-second, stream-only ticket instead of putting the main token in a URL. Slow clients are dropped, connections are capped. |

## What the customer / operator must still do

1. **Serve it over HTTPS** (Caddy profile in `docker-compose.yml`, or your own proxy) and set `TRUST_PROXY=1`, `FORCE_HTTPS=1`.
2. **Set a strong `ADMIN_PASSWORD`** (or note the generated one from the first-start log) and create named accounts; don't share the admin login.
3. **Restrict network access**: dashboard to the management network/VPN; UDP 1162/5514 to the device subnets; the monitoring user on routers should be least-privilege (read-only, plus a separate account only if *Apply Fix* is used).
4. **Use SNMPv2 community strings that are not `public`**, and ideally SNMPv3 where devices support it.
5. **Rotate** any credential that was ever stored in a shared file, ticket or chat.
6. **Copy backups off the server** and test a restore.

## Known limits (be honest with customers)

* SSH host keys of devices are not pinned (Netmiko default); a hostile network position could impersonate a device.
* Tokens are stateless: a stolen token works until it expires (12 h by default) or that user's password is changed / the account is disabled.
* One application process (by design); there is no active-active clustering.
* Alerts are runtime state: open **tickets** survive a restart, un-ticketed alert history does not.

Report vulnerabilities to your vendor contact; do not post secrets in tickets.
