# NESS Burn Developer API — Termux `.env` configuration (M5.3.1.66)

The core Burn Developer API requires two stable, independent HMAC peppers. In M5.3.1.66 both are read directly from the existing project `.env`; no `NESS_PRIVATE_ENV_FILE` or second secrets file is needed for Burn.

```dotenv
BURN_API_ENABLED=1
BURN_API_KEY_PEPPER=<existing-64-hex-character-value>
BURN_API_RATE_LIMIT_PEPPER=<existing-independent-64-hex-character-value>
```

Each pepper must represent at least 32 random bytes. A 64-character hexadecimal string represents 32 bytes. The two values must be different. Preserve the original API pepper exactly after a license or API key has been issued; changing it invalidates stored HMAC digests. Keep the rate-limit pepper stable during normal operation to avoid resetting pseudonymous limiter buckets.

The loader precedence is: non-empty shell/process value, project `.env`, then legacy private-file fallback. Blank shell placeholders do not shadow `.env`. If `NESS_PRIVATE_ENV_FILE` is missing or invalid for an unrelated Voice/Web Push feature, it no longer blocks Burn API when the two Burn peppers are loaded and all Burn sale prerequisites pass.

Other secrets remain in the app-private file, including Web Push private keys, TURN/shared relay secrets, SFU credentials and backup encryption material. This exception applies only to the two Burn API peppers.

**Termux security:** if the project is under `/storage/emulated/0/NESS_SUITE`, the `.env` is in Android shared storage and may be readable by other applications with the relevant storage permission. Do not send it to support, upload it, screenshot it, sync it to an untrusted location or include it in release archives. The real `.env` is excluded from the NESS SUITE ZIP.

After changing values, restart NESS SUITE. The already-running Python process does not reload `.env` automatically. No deployment CLI or second configuration wizard is required.
