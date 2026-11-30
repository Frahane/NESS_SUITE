# NESS SUITE — CSP, Device Settings, Install Detection and Home Alignment

## Root cause

The `/voip` response sets a deliberately strict Content-Security-Policy: `style-src 'self' https://fonts.googleapis.com` and does not allow inline styles. The shared `ness-suite-runtime.js` previously created a `<style>` element at runtime (`injectStyles()`), containing all styles for the Device Control Center and drawer controls. The browser correctly rejected that stylesheet under the `/voip` CSP. JavaScript still created the controls and modal, so the result was functional DOM with nearly unstyled browser-default presentation. This was not primarily a broken click handler or missing DOM.

The same anti-pattern is fragile on any other project with a restrictive `style-src` policy. The correct fix is to put UI styles in same-origin external CSS assets, not weaken the Content-Security-Policy with `unsafe-inline`.

## Changes

- Moved Device Control Center and shared runtime styles into `static/css/ness-suite-runtime.css`.
- Removed runtime `<style>` injection.
- Replaced the storage-warning inline style with a semantic CSS class.
- Removed inline display styling from the Data Poisoner guide overlay and styled it externally.
- Added an explicit 36×36 icon tile around each navigation SVG; the SVG itself is now a centered 20×20 glyph.
- Removed the Home header's left padding used to dodge the fixed burger button; the header now reserves vertical space, keeping Home aligned to the actual left content edge. The theme toggle remains independently pinned to the top-right.
- Added shared installed-display-mode detection for `standalone`, `fullscreen`, `minimal-ui`, iOS `navigator.standalone`, and Android TWA referrers. The shared Install controls are hidden while the app is running in an installed context, and after `appinstalled`/an accepted native prompt in the current page.
- Preserved the existing manifest identity and `/voip` start URL to avoid silently changing the installed PWA identity/launch route in this UI-only fix.
- Removed a runtime inline color-scheme style mutation; the color scheme is now declared in the external stylesheet.

## Browser limitation

There is no standard cross-platform web API that lets an ordinary browser tab query whether the PWA is installed elsewhere on the OS. Reliable detection is available when the page is actually running in an installed display mode, plus the `appinstalled` event in the current browser lifecycle. In a normal browser tab on platforms without a related-app association API, an already-installed but currently unopened PWA cannot always be detected. The UI therefore hides Install when installed app context is confirmed; it does not pretend to know an OS-wide state that the browser does not expose.

## Validation

Static checks cover external stylesheet links, removal of runtime style injection, CSP compatibility, Home alignment, SVG tile geometry and installed-mode detection. Physical Android 10 validation is still required for visual acceptance, especially Chrome's standalone launch and iOS-specific presentation.
