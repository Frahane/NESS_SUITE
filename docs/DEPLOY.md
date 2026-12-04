# Deploy NESS Suite

## A. No root (home account, e.g. `/home/debian`)

Use this when you **cannot** `sudo`:

```bash
bash scripts/deploy-user.sh
```

What it does:

- Installs under `~/ness-suite` (configurable)
- Creates a **user** Python venv and installs dependencies
- Writes `.env` with `FLASK_DEBUG=0` (never overwrites an existing `.env`)
- Starts via **systemd --user** *or* **tmux/screen/nohup**
- SMTP forced to **2525** (cannot bind privileged port 25 without root)

### Limits without root

| Need | Reality |
|------|---------|
| Public HTTP :80/:443 | Only if hoster proxies to your high port, or firewall allows e.g. 5000 |
| Public SMTP MX :25 | **Not possible** without root/CAP_NET_BIND / host SMTP relay |
| Survive logout | `loginctl enable-linger $USER` (needs admin once) **or** use `tmux` |
| system nginx | Use hoster panel / ask admin / expose app port |

### Day-to-day

```bash
~/ness-suite/start.sh
~/ness-suite/stop.sh
# or
systemctl --user status ness-suite
```

---

## B. Full VPS (root / sudo)

```bash
sudo bash scripts/deploy-vps.sh
```

System user, `/opt/ness-suite`, systemd system unit, optional nginx + UFW, optional CAP for SMTP :25.

---

## Security (both modes)

- Keep `.env` mode `600`
- Prefer xPub mode; the deployment script asks only for the Account xPub without echoing it and validates its `/0/0..2` derivations against all three wallet receive-address vectors before writing `.env`; branch xPubs are optional supplemental audit inputs
- The deployment script stores only the Account xPub; branch xPubs are validation-only and are not persisted
- Legacy `NCH_PAYMENT_ADDRESS` mode is an explicit fallback, not unique-address settlement
- Upgrade note: if an existing `.env` omits `NCH_XPUB_ENABLED`, the new default is `1` and new paid intents fail closed until a valid Account xPub is configured. Set `NCH_XPUB_ENABLED=0` plus `NCH_PAYMENT_ADDRESS` only for a deliberate temporary legacy migration; existing pending intents retain their stored destination.
- Leave `FLASK_DEBUG=0`
- Prefer bind `127.0.0.1` if a reverse proxy terminates TLS in front of you

## C. Production WSGI runtime (mandatory)

Production must run through the single-process Waitress entry point. Do not use
`python app.py`, Flask's development server, or the stdlib fallback on a public
host.

```bash
python -m pip install -r requirements.txt
NESS_ENV=production python scripts/production_preflight.py
NESS_ENV=production python scripts/serve.py
```

The production entry point fails closed unless the local environment has Flask,
Waitress, aiosmtpd, cryptography, a persistent private SQLite path, and a valid
payment treasury. When `NCH_XPUB_ENABLED=1` (the recommended production mode),
install `requirements-xpub.txt` and provide an Account xPub matching the three
wallet vectors. Browser Web Push is a separate optional transport; install
`requirements-webpush.txt` only when VAPID delivery is configured. a real mail domain,
a canonical HTTPS public origin, trusted loopback TLS termination, HSTS, and
working public SMTP ingress on TCP/25 (or an explicitly declared provider
forward to the configured fallback port).

The Waitress runtime is intentionally single-process. NESS Suite currently has
process-local dispatchers, rate-limit buckets, Console state and an embedded
SMTP controller. Increasing WSGI process count would multiply these services
and invalidate their singleton assumptions. Scale out only after moving all
background dispatchers, cleanup jobs and SMTP reception into separately
supervised singleton services and replacing process-local rate limiting with a
shared store.

`/health/live` is a process liveness probe. `/health/ready` is a no-store,
non-diagnostic readiness probe and remains 503 until the database schema,
SQLite quick-check and SMTP listener are all ready. Neither endpoint exposes
secrets or internal paths.

`NESS_PRODUCTION_ALLOW_DEGRADED=1` is an explicit exception for a deliberately
limited rollout only. It does not make NESS Voice TURN or native FCM/APNs
available; the preflight continues to report those capabilities as degraded.
Do not use the exception to claim full-suite production readiness.

When a deployment finds an existing `.env`, it writes `.env.new` and stops
before creating/restarting the service. Review and merge that file manually,
then rerun with `NESS_DEPLOY_REUSE_ENV=1` so the installer preserves the reviewed
secrets instead of overwriting them.
