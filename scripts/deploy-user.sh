#!/usr/bin/env bash
# NESS Suite — user-space deploy (no root required)
# Target: restricted VPS account e.g. /home/debian
# Usage: bash scripts/deploy-user.sh
set -euo pipefail

APP_NAME="ness-suite"
DEFAULT_DIR="${HOME}/ness-suite"
DEFAULT_HTTP_PORT="5000"
MIN_PYTHON="3.10"

if [[ -t 1 ]]; then
  C_RST='\033[0m'; C_DIM='\033[2m'; C_BOLD='\033[1m'
  C_OK='\033[32m'; C_WARN='\033[33m'; C_ERR='\033[31m'; C_INFO='\033[36m'
else
  C_RST=; C_DIM=; C_BOLD=; C_OK=; C_WARN=; C_ERR=; C_INFO=
fi
ok()   { printf "${C_OK}✓${C_RST} %s\n" "$*"; }
warn() { printf "${C_WARN}!${C_RST} %s\n" "$*"; }
err()  { printf "${C_ERR}✗${C_RST} %s\n" "$*" >&2; }
info() { printf "${C_INFO}→${C_RST} %s\n" "$*"; }
die()  { err "$*"; exit 1; }

ask() {
  local __var="$1" __prompt="$2" __def="${3-}" __ans
  if [[ -n "$__def" ]]; then
    read -r -p "$(printf '%s [%s]: ' "$__prompt" "$__def")" __ans || true
    __ans="${__ans:-$__def}"
  else
    read -r -p "$(printf '%s: ' "$__prompt")" __ans || true
  fi
  printf -v "$__var" '%s' "$__ans"
}

ask_secret() {
  local __var="$1" __prompt="$2" __ans
  read -r -s -p "$(printf '%s: ' "$__prompt")" __ans || true
  echo
  printf -v "$__var" '%s' "$__ans"
}

ask_yn() {
  local __var="$1" __prompt="$2" __def="${3:-Y}" __ans
  read -r -p "$(printf '%s [%s]: ' "$__prompt" "$__def")" __ans || true
  __ans="${__ans:-$__def}"
  case "${__ans,,}" in y|yes) printf -v "$__var" '1' ;; *) printf -v "$__var" '0' ;; esac
}

have() { command -v "$1" >/dev/null 2>&1; }

python_ok() {
  local py="$1" ver
  have "$py" || return 1
  ver="$("$py" -c 'import sys; print("%d.%d"%sys.version_info[:2])' 2>/dev/null || true)"
  [[ -n "$ver" ]] || return 1
  printf '%s\n%s\n' "$MIN_PYTHON" "$ver" | sort -V | head -1 | grep -qx "$MIN_PYTHON"
}

detect_python() {
  local c
  for c in python3.13 python3.12 python3.11 python3.10 python3; do
    python_ok "$c" && { echo "$c"; return 0; }
  done
  return 1
}

find_source() {
  local here
  here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
  [[ -f "$here/app.py" && -f "$here/config.py" ]] && { echo "$here"; return 0; }
  [[ -f "./app.py" && -f "./config.py" ]] && { pwd; return 0; }
  return 1
}

port_free() {
  local p="$1"
  if have ss; then
    ! ss -ltn 2>/dev/null | grep -qE ":${p}\\s"
  elif have netstat; then
    ! netstat -ltn 2>/dev/null | grep -qE ":${p}\\s"
  else
    return 0
  fi
}

write_user_backup_units() {
  local unit_dir="$1" install_dir="$2" backup_dir="$3"
  mkdir -p "$unit_dir"
  cat > "${unit_dir}/${APP_NAME}-backup.service" <<EOF
[Unit]
Description=NESS Suite encrypted SQLite backup
After=${APP_NAME}.service
Requires=${APP_NAME}.service

[Service]
Type=oneshot
WorkingDirectory=${install_dir}
Environment=PATH=${install_dir}/.venv/bin:/usr/bin
Environment=NESS_ENV=production
ExecStart=${install_dir}/scripts/backup_cycle.sh
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=read-only
ReadOnlyPaths=${install_dir}/data
ReadWritePaths=${backup_dir}
UMask=0077
LimitNOFILE=4096
LockPersonality=true
RestrictRealtime=true
RestrictSUIDSGID=true
SystemCallArchitectures=native
EOF
  cat > "${unit_dir}/${APP_NAME}-backup.timer" <<EOF
[Unit]
Description=Daily NESS Suite encrypted backup schedule

[Timer]
OnCalendar=*-*-* 02:30:00
RandomizedDelaySec=15m
Persistent=true
Unit=${APP_NAME}-backup.service

[Install]
WantedBy=timers.target
EOF
}

write_user_unit() {
  local unit_dir="$1" install_dir="$2" http_port="$3"
  mkdir -p "$unit_dir"
  cat > "${unit_dir}/${APP_NAME}.service" <<EOF
[Unit]
Description=NESS Suite (user service)
After=default.target

[Service]
Type=simple
WorkingDirectory=${install_dir}
Environment=PATH=${install_dir}/.venv/bin:/usr/bin
Environment=NESS_ENV=production
ExecStart=${install_dir}/.venv/bin/python scripts/serve.py
Restart=on-failure
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=read-only
ReadWritePaths=${install_dir}/data ${install_dir}/burn_data ${install_dir}/storage_data
UMask=0077
LimitNOFILE=65536
TasksMax=256
LockPersonality=true
RestrictRealtime=true
RestrictSUIDSGID=true
SystemCallArchitectures=native

[Install]
WantedBy=default.target
EOF
}

main() {
  if [[ "${EUID}" -eq 0 ]]; then
    warn "You are root. Prefer scripts/deploy-vps.sh for system install."
    warn "Continuing in user-style under /root is possible but not recommended."
  fi

  cat <<EOF

${C_BOLD}NESS Suite — user deploy (no root)${C_RST}
${C_DIM}Installs under your home · no systemd system unit · SMTP :25 unavailable${C_RST}

EOF

  local SRC PY
  SRC="$(find_source)" || die "Run from NESS_SUITE tree (need app.py + config.py)."
  ok "Source: $SRC"
  PY="$(detect_python)" || die "Python ${MIN_PYTHON}+ required (no root to install it)."
  ok "Python: $PY ($("$PY" --version 2>&1))"
  "$PY" "$SRC/scripts/deployment_source_audit.py" --root "$SRC" || die "Deployment source audit found sensitive files or key material. Remove them before copying."
  ok "Deployment source tree contains no detected private credentials"

  local INSTALL_DIR BACKUP_DIR HTTP_BIND HTTP_PORT MAIL_DOMAIN DOMAIN SMTP_FORWARD TLS_EXTERNAL_READY ALLOW_DEGRADED
  ask INSTALL_DIR "Install directory" "$DEFAULT_DIR"
  [[ "$INSTALL_DIR" == /* && "$INSTALL_DIR" != *[[:space:]]* ]] || die "Install directory must be absolute and contain no whitespace."
  ask BACKUP_DIR "Encrypted backup directory (must be on a separate mounted volume)" "$HOME/ness-suite-backups"
  [[ "$BACKUP_DIR" == /* && "$BACKUP_DIR" != *[[:space:]]* && "$BACKUP_DIR" != "$INSTALL_DIR" && "$BACKUP_DIR" != "$INSTALL_DIR"/* ]] || die "Backup directory must be absolute, space-free and outside the application installation."
  local BACKUP_REMOTE RCLONE_CONFIG
  if [[ "${NESS_DEPLOY_REUSE_ENV:-0}" != "1" ]]; then
    ask BACKUP_REMOTE "Off-host rclone destination (remote:path; mandatory)" "ness-offsite:ness-suite/production"
    ask RCLONE_CONFIG "Private rclone config file (mode 600, owned by this account)" "$HOME/.config/rclone/rclone.conf"
  else
    BACKUP_REMOTE=""; RCLONE_CONFIG=""
  fi
  ask HTTP_BIND "HTTP bind (production requires loopback behind a TLS proxy)" "127.0.0.1"
  [[ "$HTTP_BIND" == "127.0.0.1" ]] || die "Production WSGI must bind to 127.0.0.1 behind the trusted TLS proxy."
  ask HTTP_PORT "HTTP port (>1024 without root)" "$DEFAULT_HTTP_PORT"
  [[ "$HTTP_PORT" -gt 1024 ]] 2>/dev/null || die "Use an unprivileged HTTP port above 1024."
  ask DOMAIN "Public HTTPS hostname (required for production)" ""
  [[ ${#DOMAIN} -le 253 && "$DOMAIN" =~ ^([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}$ ]] || die "A valid DNS hostname is required."
  ask MAIL_DOMAIN "MAIL_DOMAIN (must have public MX/A records)" "$DOMAIN"
  [[ ${#MAIL_DOMAIN} -le 253 && "$MAIL_DOMAIN" =~ ^([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}$ ]] || die "A valid MAIL_DOMAIN hostname is required."
  ask_yn TLS_EXTERNAL_READY "Is a local reverse proxy already serving valid public HTTPS, forwarding to 127.0.0.1:$HTTP_PORT and overwriting X-Forwarded-* headers?" "N"
  [[ "$TLS_EXTERNAL_READY" == "1" ]] || die "User-space deployment requires a preconfigured same-host HTTPS reverse proxy. Direct public HTTP is forbidden."
  ask_yn ALLOW_DEGRADED "Allow a limited production rollout when optional FCM/APNs/TURN/Web Push providers are not configured?" "N"
  ask_yn SMTP_FORWARD "Does your provider forward public TCP/25 to this account's TCP/2525?" "N"
  [[ "$SMTP_FORWARD" == "1" ]] || die "No-root deployment cannot bind public TCP/25. Configure provider SMTP forwarding before production deployment."

  local USE_XPUB NCH_ADDR NCH_ACCOUNT_XPUB EXPLORERS
  ask_yn USE_XPUB "Enable unique BIP44 xPub deposit addresses (mandatory for production)?" "Y"
  [[ "$USE_XPUB" == "1" ]] || die "Production payments require unique xPub-derived deposit addresses; legacy shared-address mode is not accepted."
  if [[ "$USE_XPUB" == "1" ]]; then
    # Collect the minimum required public key only after dependency install,
    # immediately before validation and protected .env generation.
    NCH_ADDR=""
  else
    warn "Legacy shared-address mode selected. This is not unique-address settlement."
    ask NCH_ADDR "NCH_PAYMENT_ADDRESS (legacy treasury)" ""
    [[ -n "$NCH_ADDR" ]] || die "NCH_PAYMENT_ADDRESS is required in legacy mode."
    NCH_ACCOUNT_XPUB=""
  fi
  ask EXPLORERS "NESS_EXPLORER_URLS" \
    "https://ness-explorer.magnetosphere.net,https://explorer.privateness.network"

  local EMC_URL EMC_USER EMC_PASS
  ask EMC_URL "EMERCOIN_RPC_URL (optional)" ""
  if [[ -n "$EMC_URL" ]]; then
    ask EMC_USER "EMERCOIN_RPC_USER" ""
    ask_secret EMC_PASS "EMERCOIN_RPC_PASS"
  else
    EMC_USER=""; EMC_PASS=""
  fi

  local USE_SYSTEMD_USER START_NOW
  ask_yn USE_SYSTEMD_USER "Enable systemd --user app + encrypted-backup timer (required for production)?" "Y"
  [[ "$USE_SYSTEMD_USER" == "1" ]] || die "Production user deployment requires a managed systemd --user service and daily backup timer."
  have systemctl || die "systemctl is required for a managed production service and backup timer."
  systemctl --user show-environment >/dev/null 2>&1 || die "systemd --user manager is unavailable for this account."
  have loginctl || die "loginctl is required to verify persistent systemd --user operation."
  LINGER_STATE="$(loginctl show-user "$USER" -p Linger --value 2>/dev/null || true)"
  [[ "$LINGER_STATE" == "yes" ]] || die "Enable lingering first: sudo loginctl enable-linger $USER. A user timer without lingering is not production-safe."
  ask_yn START_NOW "Start the app and pass public readiness now?" "Y"
  [[ "$START_NOW" == "1" ]] || die "Production deployment requires immediate startup and public readiness verification."

  if ! port_free "$HTTP_PORT"; then
    warn "Port $HTTP_PORT looks busy — choose another if start fails."
  fi

  local CONFIRM
  ask_yn CONFIRM "Proceed installing into $INSTALL_DIR?" "Y"
  [[ "$CONFIRM" == "1" ]] || die "Aborted."

  # ── copy ────────────────────────────────────────────────────────────────
  info "Installing into $INSTALL_DIR…"
  mkdir -p "$INSTALL_DIR"
  if have rsync; then
    rsync -a --checksum \
      --exclude '.git/' \
      --exclude '.venv/' \
      --exclude '__pycache__/' \
      --exclude '*.db' \
      --exclude 'burn_data/' \
      --exclude 'storage_data/' \
      --exclude 'data/' \
      --exclude 'instance/' \
      --exclude 'console_state.json' \
      --exclude 'burn_unlock_locks.json' \
      --exclude 'static/og/' \
      --exclude 'app_flat_backup.py' \
      --exclude '.pytest_cache/' \
      --exclude '.env' --exclude '.env.*' \
      --exclude '*.pem' --exclude '*.key' --exclude '*.p8' \
      --exclude '*.p12' --exclude '*.pfx' --exclude '*.jks' --exclude '*.keystore' \
      --exclude '*.mobileprovision' --exclude '*.provisionprofile' \
      --exclude '*.cer' --exclude '*.crt' --exclude '*.der' --exclude '*.csr' \
      --exclude 'google-services.json' --exclude 'GoogleService-Info.plist' \
      --exclude '*service-account*.json' --exclude '*service_account*.json' \
      --exclude 'firebase-adminsdk*.json' --exclude 'credentials.json' --exclude 'token.json' \
      --exclude '*token*.json' --exclude '*client-secret*.json' --exclude '*client_secret*.json' \
      --exclude '.npmrc' --exclude '.pypirc' --exclude '.netrc' --exclude '.git-credentials' --exclude 'rclone.conf' \
      --exclude '.aws/' --exclude '.azure/' --exclude '.gcloud/' --exclude '.kube/' \
      --exclude '.ssh/' --exclude '.gnupg/' --exclude '.secrets/' --exclude '.credentials/' \
      --exclude '.firebase/' --exclude '.terraform/' --exclude '.direnv/' \
      --exclude 'uploads/' --exclude 'tmp_uploads/' --exclude 'private_data/' --exclude 'data_private/' \
      --exclude 'flask_session/' --exclude 'cache/' --exclude 'logs/' \
      --exclude '*.sqlite' --exclude '*.sqlite3' --exclude '*.sqlite-*' --exclude '*.sqlite3-*' \
      --exclude '*.db-*' --exclude '*.wal' --exclude '*.shm' --exclude '*.nessbak' \
      "$SRC/" "$INSTALL_DIR/"
  else
    # Copy every root Python module, including payment_intents/nch_xpub and
    # their supporting modules. Remove stale code, never overwrite secrets/data.
    find "$INSTALL_DIR" -maxdepth 1 -type f -name '*.py' -delete
    for item in "$SRC"/*.py; do
      [[ -e "$item" ]] || continue
      [[ "$(basename "$item")" == "app_flat_backup.py" ]] && continue
      rm -f "$INSTALL_DIR/$(basename "$item")"
      cp -a "$item" "$INSTALL_DIR/$(basename "$item")"
    done
    for item in README.md requirements.txt .env.example templates static scripts docs; do
      if [[ -e "$SRC/$item" ]]; then
        rm -rf "$INSTALL_DIR/$item"
        cp -a "$SRC/$item" "$INSTALL_DIR/$item"
      fi
    done
  fi
  mkdir -p "$INSTALL_DIR/data" "$INSTALL_DIR/burn_data" "$INSTALL_DIR/storage_data"
  chmod 700 "$INSTALL_DIR/data" "$INSTALL_DIR/burn_data" "$INSTALL_DIR/storage_data"
  ok "Files in place"

  # ── venv ────────────────────────────────────────────────────────────────
  info "venv + pip…"
  if [[ ! -d "$INSTALL_DIR/.venv" ]]; then
    "$PY" -m venv "$INSTALL_DIR/.venv"
  fi
  # shellcheck disable=SC1091
  source "$INSTALL_DIR/.venv/bin/activate"
  pip install --upgrade pip wheel -q
  pip install -r "$INSTALL_DIR/requirements.txt" -q
  deactivate
  ok "Dependencies ready"

  if [[ "$USE_XPUB" == "1" ]]; then
    ask_secret NCH_ACCOUNT_XPUB "Account xPub (depth 3)"
    [[ -n "$NCH_ACCOUNT_XPUB" ]] || die "Account xPub is required."
    info "Validating Account xPub derivation against all three wallet receive-address vectors"
    printf '%s\n' "$NCH_ACCOUNT_XPUB" \
      | "$INSTALL_DIR/.venv/bin/python" "$INSTALL_DIR/scripts/validate_nch_xpub.py" --stdin \
      || die "xPub validation failed. Refusing to generate a production configuration."
  fi

  # ── .env ────────────────────────────────────────────────────────────────
  local ENV_FILE="$INSTALL_DIR/.env" ENV_WRITE=1 ENV_PENDING=0
  if [[ -f "$ENV_FILE" && "${NESS_DEPLOY_REUSE_ENV:-0}" == "1" ]]; then
    ENV_WRITE=0
    ok "Reusing the already reviewed .env without modifying it"
  elif [[ -f "$ENV_FILE" ]]; then
    warn ".env exists — writing ${ENV_FILE}.new only; existing secrets are preserved"
    ENV_FILE="${ENV_FILE}.new"
    ENV_PENDING=1
  fi
  if [[ "$ENV_WRITE" == "0" ]]; then
    mapfile -t _BACKUP_ENV < <("$INSTALL_DIR/.venv/bin/python" -c 'from dotenv import dotenv_values; import sys; d=dotenv_values(sys.argv[1]); print(d.get("NESS_BACKUP_DIR", "")); print(d.get("NESS_BACKUP_OFFSITE_REMOTE", "")); print(d.get("NESS_RCLONE_CONFIG", ""))' "$INSTALL_DIR/.env")
    [[ "${#_BACKUP_ENV[@]}" -eq 3 ]] || die "Reviewed .env backup configuration could not be parsed."
    BACKUP_DIR="${_BACKUP_ENV[0]}"; BACKUP_REMOTE="${_BACKUP_ENV[1]}"; RCLONE_CONFIG="${_BACKUP_ENV[2]}"
    [[ "$BACKUP_DIR" == /* && "$BACKUP_DIR" != "$INSTALL_DIR" && "$BACKUP_DIR" != "$INSTALL_DIR"/* ]] || die "Reviewed .env has an invalid NESS_BACKUP_DIR."
    [[ "$BACKUP_REMOTE" =~ ^[A-Za-z0-9_-]+:[A-Za-z0-9._/-]{1,512}$ && "$BACKUP_REMOTE" != *..* && "$BACKUP_REMOTE" != *//* ]] || die "Reviewed .env has an invalid offsite target."
    [[ "$RCLONE_CONFIG" == /* && -f "$RCLONE_CONFIG" && ! -L "$RCLONE_CONFIG" && "$(stat -c '%a' "$RCLONE_CONFIG")" == "600" && "$(stat -c '%u' "$RCLONE_CONFIG")" == "$EUID" ]] || die "Reviewed .env has an invalid or exposed rclone config."
  fi
  [[ "$BACKUP_REMOTE" =~ ^[A-Za-z0-9_-]+:[A-Za-z0-9._/-]{1,512}$ && "$BACKUP_REMOTE" != *..* && "$BACKUP_REMOTE" != *//* ]] || die "A valid off-host rclone target is mandatory."
  [[ "$RCLONE_CONFIG" == /* && "$RCLONE_CONFIG" != *[[:space:]]* && -f "$RCLONE_CONFIG" && ! -L "$RCLONE_CONFIG" ]] || die "A valid absolute, non-symlink rclone config is mandatory."
  [[ "$(stat -c '%a' "$RCLONE_CONFIG")" == "600" && "$(stat -c '%u' "$RCLONE_CONFIG")" == "$EUID" ]] || die "Rclone config must be owned by this account with exact mode 0600."
  have rclone || die "rclone is required for mandatory off-host encrypted backup replication."
  umask 077
  local NESS_BACKUP_ENCRYPTION_KEY=""
  if [[ "$ENV_WRITE" == "1" ]]; then
    ask_secret NESS_BACKUP_ENCRYPTION_KEY "External NESS_BACKUP_ENCRYPTION_KEY (32 random bytes, base64url; keep a second copy off this host)"
    printf '%s' "$NESS_BACKUP_ENCRYPTION_KEY" | "$PY" -c 'import base64,re,sys; v=sys.stdin.read().strip(); assert re.fullmatch(r"[A-Za-z0-9_-]{43}",v) and len(base64.urlsafe_b64decode(v+"="))==32 and base64.urlsafe_b64encode(base64.urlsafe_b64decode(v+"=")).decode().rstrip("=")==v, "invalid 32-byte base64url key"' \
      || die "A valid externally backed-up 32-byte base64url backup key is mandatory."
    local BACKUP_KEY_ESCROWED
    ask_yn BACKUP_KEY_ESCROWED "Have you stored this backup key in an independent offline/password-manager vault?" "N"
    [[ "$BACKUP_KEY_ESCROWED" == "1" ]] || die "Backup key escrow must be confirmed before generating production configuration."
  cat > "$ENV_FILE" <<EOF
# User deploy — $(date -u +%Y-%m-%dT%H:%MZ)
# No root: SMTP binds local port 2525; provider must forward public MX TCP/25.

NESS_ENV=production
NESS_PUBLIC_TLS_TERMINATED=1
NESS_SMTP_EXTERNAL_PORT_FORWARD=1
NESS_PRODUCTION_ALLOW_DEGRADED=$ALLOW_DEGRADED
NESS_BACKUP_DIR=$BACKUP_DIR
NESS_BACKUP_ENCRYPTION_KEY=$NESS_BACKUP_ENCRYPTION_KEY
NESS_BACKUP_SCHEDULER_ENABLED=$USE_SYSTEMD_USER
NESS_BACKUP_OFFSITE_REMOTE=$BACKUP_REMOTE
NESS_RCLONE_CONFIG=$RCLONE_CONFIG
PUBLIC_BASE_URL=https://$DOMAIN
MAIL_DOMAIN=$MAIL_DOMAIN
HTTP_HOST=$HTTP_BIND
HTTP_PORT=$HTTP_PORT
SMTP_HOST=127.0.0.1
SMTP_PORT=2525
SMTP_FALLBACK_PORT=2525
DB_PATH=$INSTALL_DIR/data/ness_suite.db
BURN_UNLOCK_LOCK_PATH=$INSTALL_DIR/data/burn_unlock_locks.json

NCH_XPUB_ENABLED=$USE_XPUB
NCH_XPUB_WALLET_ID=privateness-treasury
NCH_ACCOUNT_XPUB=$NCH_ACCOUNT_XPUB
NCH_PAYMENT_ADDRESS=$NCH_ADDR
NESS_EXPLORER_URLS=$EXPLORERS
PAYMENT_TX_MAX_AGE_SEC=1800
EXPLORER_TIMEOUT_SEC=12
PAYMENT_MIN_CONFIRMATIONS=1
TRUSTED_PROXIES=127.0.0.1,::1

FLASK_DEBUG=0

BURN_STORAGE_DIR=$INSTALL_DIR/burn_data
STORAGE_DIR=$INSTALL_DIR/storage_data
CONSOLE_STATE_PATH=$INSTALL_DIR/data/console_state.json

EMERCOIN_RPC_URL=$EMC_URL
EMERCOIN_RPC_USER=$EMC_USER
EMERCOIN_RPC_PASS=$EMC_PASS
SSH_ALLOW_LOCAL_ACTIVATE=0
EOF
  fi
  unset NCH_ACCOUNT_XPUB
  chmod 600 "$ENV_FILE" 2>/dev/null || true
  mkdir -p "$BACKUP_DIR"
  chmod 700 "$BACKUP_DIR"
  [[ "$(stat -c '%d' "$BACKUP_DIR")" != "$(stat -c '%d' "$INSTALL_DIR/data")" ]] \
    || die "Backup directory is on the same filesystem as live data. Mount a separate backup volume; refusing single-disk backup."
  if [[ "$ENV_PENDING" == "1" ]]; then
    warn "Review and merge $ENV_FILE into $INSTALL_DIR/.env, then rerun with NESS_DEPLOY_REUSE_ENV=1."
  elif [[ "$ENV_WRITE" == "1" ]]; then
    ok "Wrote $ENV_FILE (mode 600)"
  else
    ok "Existing .env retained unchanged."
  fi
  [[ "$ENV_PENDING" == "0" ]] || die "Reviewed environment merge required before production service creation."

  # ── helper scripts ──────────────────────────────────────────────────────
  cat > "$INSTALL_DIR/start.sh" <<EOF
#!/usr/bin/env bash
set -euo pipefail
cd "$INSTALL_DIR"
# Do not source .env as shell code. The Python preflight and config layer
# parse it with python-dotenv; this preserves special characters safely.
export NESS_ENV=production
exec .venv/bin/python scripts/serve.py
EOF
  chmod +x "$INSTALL_DIR/start.sh"

  cat > "$INSTALL_DIR/stop.sh" <<EOF
#!/usr/bin/env bash
# Stop process listening on configured HTTP port or matching app.py
PORT=\$(grep -E '^HTTP_PORT=' "$INSTALL_DIR/.env" 2>/dev/null | cut -d= -f2 | tr -d '[:space:]')
PORT=\${PORT:-5000}
if command -v fuser >/dev/null 2>&1; then
  fuser -k "\${PORT}/tcp" 2>/dev/null || true
fi
pkill -f "$INSTALL_DIR/.venv/bin/python app.py" 2>/dev/null || true
echo "Stop signal sent."
EOF
  chmod +x "$INSTALL_DIR/stop.sh"
  ok "start.sh / stop.sh"

  # ── systemd --user ───────────────────────────────────────────────────────
  if [[ "$USE_SYSTEMD_USER" == "1" ]] && have systemctl; then
    local UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
    write_user_unit "$UNIT_DIR" "$INSTALL_DIR" "$HTTP_PORT"
    write_user_backup_units "$UNIT_DIR" "$INSTALL_DIR" "$BACKUP_DIR"
    systemctl --user daemon-reload
    systemctl --user enable "${APP_NAME}.service"
    systemctl --user enable "${APP_NAME}-backup.timer"
    ok "Managed app service and daily encrypted-backup timer enabled"
    info "The administrator must enable lingering once: sudo loginctl enable-linger $USER"
  else
    die "Managed systemd --user app and backup timer are mandatory for production."
  fi

  # ── start ───────────────────────────────────────────────────────────────
  if [[ "$START_NOW" == "1" ]]; then
    if [[ "$USE_SYSTEMD_USER" == "1" ]]; then
      systemctl --user restart "${APP_NAME}.service" 2>/dev/null || true
      sleep 1
      if systemctl --user is-active --quiet "${APP_NAME}.service" 2>/dev/null; then
        ok "Service running (systemd --user)"
        if ! systemctl --user start "${APP_NAME}-backup.service"; then
          systemctl --user stop "${APP_NAME}.service" 2>/dev/null || true
          die "Initial encrypted local+offsite backup failed; application stopped."
        fi
        systemctl --user start "${APP_NAME}-backup.timer"
        ok "Initial encrypted backup completed; daily backup timer enabled"
      else
        systemctl --user status "${APP_NAME}.service" --no-pager 2>/dev/null || true
        die "Managed application service did not become active; refusing a partial production deployment."
      fi
    else
      if have tmux; then
        tmux has-session -t "$APP_NAME" 2>/dev/null && tmux kill-session -t "$APP_NAME" || true
        tmux new-session -d -s "$APP_NAME" "$INSTALL_DIR/start.sh"
        ok "Started in tmux session '$APP_NAME' (tmux attach -t $APP_NAME)"
      elif have screen; then
        screen -S "$APP_NAME" -dm bash "$INSTALL_DIR/start.sh"
        ok "Started in screen '$APP_NAME'"
      else
        nohup "$INSTALL_DIR/start.sh" >"$INSTALL_DIR/data/ness.log" 2>&1 &
        ok "Started with nohup (log: $INSTALL_DIR/data/ness.log)"
      fi
    fi
  fi

  if [[ "$START_NOW" == "1" ]]; then
    have curl || die "curl is required for the public HTTPS readiness gate."
    local READY=0
    for _ in $(seq 1 30); do
      if curl --fail --silent --show-error --max-time 5 "https://$DOMAIN/health/ready" >/dev/null 2>&1; then
        READY=1
        break
      fi
      sleep 1
    done
    if [[ "$READY" != "1" ]]; then
      if [[ "$USE_SYSTEMD_USER" == "1" ]]; then
        systemctl --user stop "${APP_NAME}.service" 2>/dev/null || true
      else
        pkill -f "$INSTALL_DIR/.venv/bin/python scripts/serve.py" 2>/dev/null || true
      fi
      die "Public HTTPS readiness failed. The service was stopped; verify proxy, DNS, SMTP and logs."
    fi
    ok "Public HTTPS /health/ready verified"
  fi

  echo
  ok "User deploy complete"
  cat <<EOF

${C_BOLD}Paths${C_RST}
  App:     $INSTALL_DIR
  Env:     $INSTALL_DIR/.env
  DB:      $INSTALL_DIR/data/ness_suite.db
  Start:   $INSTALL_DIR/start.sh
  Stop:    $INSTALL_DIR/stop.sh

${C_BOLD}Limits without root${C_RST}
  • No bind on port 25 → SMTP uses 2525 (local tests only, not public MX)
  • A same-host HTTPS reverse proxy is mandatory; WSGI binds loopback and is never exposed directly
  • systemd lingering verified: the app and encrypted backup timer persist across logout
  • Offsite backup destination: $BACKUP_REMOTE (rclone byte-verification required)

${C_BOLD}Useful commands${C_RST}
  curl -s http://127.0.0.1:${HTTP_PORT}/ | head
  systemctl --user status ${APP_NAME}     # if unit enabled
  journalctl --user -u ${APP_NAME} -f
  tmux attach -t ${APP_NAME}

EOF
}

main "$@"
