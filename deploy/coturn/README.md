# NESS Voice — production TURN relay deployment

This deployment provides the media relay used by the **optional monthly IP-privacy subscription** for 1:1 calls. Normal 1:1 calls remain free and use direct ICE connectivity where possible. The subscription switches a call to relay-only ICE so the participants do not receive each other's public IP candidates.

This guide deploys Coturn on a Linux VPS. It is not a Termux service. The NESS SUITE Flask application may run on Termux or a separate VPS; its TURN URLs, public relay-IP allowlist and shared secret must match this server.

## 1. Prerequisites

You need:

- A Linux VPS with a stable public IPv4 address. Add IPv6 only when it is fully firewalled and tested.
- A DNS record such as `turn.example.net` pointing to the public relay address.
- Administrative access to the VPS and its cloud firewall.
- A valid TLS certificate if you intend to offer `turns:` (recommended for networks that block ordinary UDP/TCP TURN).
- A protected NESS SUITE private environment file on the application host.

Do not use a shared or dynamically changing relay address. `NESS_VOIP_TURN_RELAY_IPS` must contain the exact public IP addresses emitted by Coturn's relay candidates.

## 2. Install Coturn

On Debian/Ubuntu:

```bash
sudo apt update
sudo apt install -y coturn
sudo install -d -o turnserver -g turnserver -m 0750 /var/log/turnserver
sudo cp deploy/coturn/turnserver.conf.example /etc/turnserver.conf
sudo chmod 0640 /etc/turnserver.conf
```

If the package on your distribution creates a different service account, use that account consistently for the log directory and the service unit. Do not run Coturn as root unless the distribution package requires it for port binding and has been reviewed.

## 3. Configure the listener and relay addresses

Edit `/etc/turnserver.conf`.

For a VPS with its public address directly assigned to the network interface, replace both placeholders with that public IP:

```ini
listening-ip=YOUR_PUBLIC_IP
relay-ip=YOUR_PUBLIC_IP
listening-port=3478
```

If the VPS is behind 1:1 NAT, use the private interface address for `listening-ip` and `relay-ip`, then add the public/private mapping:

```ini
listening-ip=YOUR_PRIVATE_INTERFACE_IP
relay-ip=YOUR_PRIVATE_INTERFACE_IP
external-ip=YOUR_PUBLIC_IP/YOUR_PRIVATE_INTERFACE_IP
```

Keep the hardened peer-deny ranges, TLS version restrictions, `no-cli`, bounded relay range, quotas, and bandwidth limits from `turnserver.conf.example`. Do not add `allowed-peer-ip` exceptions; those can override peer-deny protections.

Configure the realm and server name with your real hostname:

```ini
realm=ness.voice
server-name=turn.example.net
```

For TLS, install a valid certificate and uncomment/configure:

```ini
tls-listening-port=5349
cert=/etc/letsencrypt/live/turn.example.net/fullchain.pem
pkey=/etc/letsencrypt/live/turn.example.net/privkey.pem
```

## 4. Generate and install the shared TURN REST secret

Generate an independent secret on a trusted shell. Do not reuse the VAPID, push-storage, NCH, database, backup, or SFU credentials:

```bash
openssl rand -hex 32
```

Copy the output into `static-auth-secret=` in `/etc/turnserver.conf`.

On the **NESS SUITE application host**, place the exact same value in the app-private secret file referenced by `NESS_PRIVATE_ENV_FILE`:

```dotenv
NESS_VOIP_TURN_SECRET=THE_SAME_64_HEX_CHARACTER_VALUE
```

Protect the private secret file and its directory:

```bash
chmod 700 "$HOME/.config/ness-suite/secrets"
chmod 600 "$HOME/.config/ness-suite/secrets/ness-suite-secrets.env"
```

The `.env` project file may keep `NESS_VOIP_TURN_SECRET=` blank. The application and the Coturn configuration auditor load the protected value from `NESS_PRIVATE_ENV_FILE`. An explicitly exported process variable still takes precedence.

## 5. Configure NESS SUITE

On the application host, set the real values in its project `.env`:

```dotenv
NESS_VOIP_IP_MASKING_ENABLED=1
NESS_VOIP_IP_MASKING_SUBSCRIPTION_PRICE_USDT=1.50
NESS_VOIP_IP_MASKING_SUBSCRIPTION_DAYS=30
NESS_VOIP_IP_MASKING_SUBSCRIPTION_SALES_ENABLED=1
NESS_VOIP_IP_MASKING_SUBSCRIPTION_PAYMENT_BINDING_CONFIRMED=1
NESS_VOIP_IP_MASKING_CREDIT_SECONDS_PER_MINUTE=0

NESS_VOIP_TURN_URLS=turn:turn.example.net:3478?transport=udp,turn:turn.example.net:3478?transport=tcp,turns:turn.example.net:5349?transport=tcp
NESS_VOIP_TURN_RELAY_IPS=YOUR_PUBLIC_IP
NESS_VOIP_TURN_CREDENTIAL_TTL_SEC=3600
NESS_VOIP_TURN_CREDENTIAL_RENEW_BEFORE_SEC=180
NESS_VOIP_TURN_RELAY_GUARDRAILS_CONFIRMED=0
```

Replace the hostname and public IP. If TLS is not configured, remove the `turns:` URI; the auditor will warn that TURN transport is not TLS-protected. Never copy the example hostname or placeholder IP into production.

The monthly catalogue is USDT-denominated. Each new payment intent calculates the NCH amount from the current direct XBTS buyer book, using `XBTSX.USDT` (`1.3.5589`). The 1:1 call itself is not billed by the minute. The caller's active monthly privacy subscription is snapshotted into each relay call. Direct calls continue to be free.

## 6. Firewall

Allow only the ports configured for this deployment. With the example above, a typical UFW policy is:

```bash
sudo ufw allow 3478/udp
sudo ufw allow 3478/tcp
sudo ufw allow 5349/tcp
sudo ufw allow 49152:65535/udp
sudo ufw allow 49152:65535/tcp
```

Apply equivalent rules in the VPS provider's firewall/security group. Do not expose Coturn's administrative CLI. Keep management access restricted to SSH from trusted operator addresses.

## 7. Start Coturn and verify the static configuration

Start the distribution service after reviewing its unit and log configuration:

```bash
sudo systemctl enable --now coturn
sudo systemctl status coturn --no-pager
sudo ss -lunp | grep -E ':(3478|49152|65535)\\b'
sudo ss -ltnp | grep -E ':(3478|5349)\\b'
```

From the NESS SUITE project root on the application host, run:

```bash
python scripts/check_voip_coturn_config.py \
  --env-file .env \
  --turnserver-conf /etc/turnserver.conf
```

The static audit must pass. It verifies URL syntax, matching TURN secret, public relay-IP pinning, TLS material (when `turns:` is configured), peer-deny ranges, port bounds, quotas and bandwidth limits. It does **not** prove public DNS, NAT, firewall reachability, the running daemon's effective options, or a real browser media path.

## 8. Real-device qualification before opening paid IP privacy

Test from at least two unrelated networks (for example, mobile data and a different Wi-Fi):

1. Confirm the `turn.example.net` DNS answer resolves to the expected public relay address.
2. Confirm a normal call still uses the free direct path when possible.
3. Purchase/activate a monthly privacy entitlement using a real, low-value NCH transaction on a unique xPub-derived payment address.
4. Start a privacy-protected call. Verify that ICE selects a `relay` candidate pair and that the other participant does not receive the caller's public host/server-reflexive address.
5. Test both call directions, background/foreground transitions, network changes, ICE restart, credential renewal and call termination.
6. Verify that a call cannot use relay mode without a current subscription and that an expired/revoked entitlement is rejected for new calls.
7. Confirm Coturn quotas, bandwidth caps, relay port restrictions, monitoring and log rotation on the actual host.

Only after all checks pass should the operator set:

```dotenv
NESS_VOIP_TURN_RELAY_GUARDRAILS_CONFIRMED=1
```

Restart the NESS SUITE app, refresh Voice status, and re-run the production preflight. The privacy subscription purchase control becomes available only when the server reports all commercial, XBTS, TURN, relay-IP and guardrail gates ready.

## 9. Recovery and limitations

- If the secret changes, update Coturn and NESS SUITE together, then restart both. Existing temporary TURN credentials may stop working; plan the change between calls.
- TURN REST credentials are time-limited bearer credentials. Flask cannot revoke an already issued static-secret credential immediately; their remaining lifetime is bounded by `NESS_VOIP_TURN_CREDENTIAL_TTL_SEC`.
- A monthly subscription controls the caller's right to request relay mode; it does not make the call itself paid.
- IP privacy protects the participants from receiving one another's public IP candidates. It does not hide IP metadata from the access network, VPS provider, Coturn operator, or other infrastructure required to carry the traffic.
- Group conference audio is a separate SFU deployment and is not enabled by this guide.
