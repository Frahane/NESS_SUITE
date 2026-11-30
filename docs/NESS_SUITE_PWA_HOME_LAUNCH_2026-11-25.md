# NESS SUITE PWA — Home launch target (2026-11-25)

## Decision

The installable NESS SUITE application must open the universal workspace Home,
not the NESS Voice service. The manifest therefore uses:

- `id: /voip` — intentionally retained as the existing installed-app identity.
- `start_url: /suite` — the Home page and universal service launcher.
- `scope: /` — keeps all suite services inside the installed application.

The manifest ID is deliberately not changed to `/suite`: changing it could make
browsers treat the app as a different install and create duplicate app entries.
The start URL is independent of that stable identity.

## Routing invariants

- `/suite` is the install launch page.
- `/voip` remains the NESS Voice service route.
- `static/service-worker.js` keeps `APP_URL = '/voip'` so incoming-call notifications
  open Voice directly instead of Home.
- Service-event notification routes remain service-specific.
- `/` continues to serve the existing TempMail product; it is not repurposed as Home.

## Manifest cache behavior

`/manifest.webmanifest` now returns `Cache-Control: no-cache, must-revalidate`
so installed browsers can revalidate the manifest and observe the updated launch
target. The service worker retains its own lifecycle and does not redirect Voice
notifications to Home.

## Existing installations

A browser may retain installation metadata until it refreshes the installed app's
manifest. After deploying this build, open NESS SUITE while online and allow the
browser to update the app metadata. If the existing Android shortcut continues
to launch `/voip`, remove that installed shortcut/app and install NESS SUITE again
from `/suite`. Do not clear browser storage or site data: that could erase the
local NESS Voice identity and other service state.

## Security and regression boundaries

No payment, xPub, Voice identity, call-history, service-worker event, notification
validation, database schema, or service route was changed by this adjustment.
The only routing behavior changed is the PWA manifest launch target.
