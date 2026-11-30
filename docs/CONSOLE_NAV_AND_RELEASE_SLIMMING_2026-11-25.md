# NESS Suite Console navigation and slim release bundle

Date: 2026-11-25

## Console entry point

The OSI console is a separate page at `/console`; it is not an SSH terminal and is not embedded in `/ssh-access`. The shared suite drawer now includes **NESS Suite Console · OSI L0 → L7** on every product page, including EmerSSH. The Console entry is highlighted when `/console` is active.

## Control security boundary

`CONSOLE_CONTROL=1` is necessary but not sufficient. Control is intentionally granted only to a direct loopback peer using a loopback `Host`, without forwarded-IP headers, and with same-origin/token/rate-limit checks on mutating requests. A phone opening a remote VPS through its public domain, a LAN IP, or a reverse-proxy hostname is a remote client and does not receive the control token or local component probes. This is independent of screen size and is not fixed by setting `CONSOLE_PUBLIC_PROBES=1`.

For remote operation, use a private local-access path such as an SSH port-forward/VPN design, or implement a separately authenticated remote-admin plane. Do not relax the loopback boundary or expose process-control actions merely to make mobile buttons appear.

## Open Graph assets in release bundles

The packaging script now omits only `static/og/` from generated distribution ZIPs. The files remain in the local working tree; unrelated paths containing an `og` directory are not excluded. Runtime deployments that rely on server-side Open Graph images must retain/populate that directory locally.

## Runtime prerequisite and dotenv behavior

The Console route is registered only when the application successfully imports Flask (`HAS_FLASK=True`). The public `/api/status` response exposes `flask_enabled`; when it is `false`, the app is running its stdlib fallback and the `/console` route is not registered. Install the declared requirements in the active environment and restart the process before expecting the Console routes.

`config.py` loads the project-root `.env` at process startup. Editing `.env` while the server is already running does not update that process. `python-dotenv` does not override an already-present process environment variable by default, so a shell/service-level `CONSOLE_CONTROL=0` takes precedence over `.env` containing `CONSOLE_CONTROL=1`. Restart the actual service after changing configuration and inspect the environment of that service, not a different shell.
