#!/usr/bin/env bash
# NESS Suite — VPS deploy (interactive, production-oriented)
# Usage: sudo bash scripts/deploy-vps.sh
#        or: bash scripts/deploy-vps.sh  (will re-exec with sudo if needed)
set -euo pipefail

# ── constants ─────────────────────────────────────────────────────────────
APP_NAME="ness-suite"
DEFAULT_APP_USER="ness"
DEFAULT_INSTALL_DIR="/opt/ness-suite"
DEFAULT_HTTP_PORT="5000"
MIN_PYTHON="3.10"

# ── colours ───────────────────────────────────────────────────────────────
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

# ── root ──────────────────────────────────────────────────────────────────
need_root() {
  if [[ "${EUID}" -ne 0 ]]; then
    info "Re-running with sudo…"
    exec sudo -E bash "$0" "$@"
  fi
}

# ── helpers ───────────────────────────────────────────────────────────────
ask() {
  # ask VAR "prompt" "default"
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
  # ask_yn VAR "prompt" "Y|N"
  local __var="$1" __prompt="$2" __def="${3:-Y}" __ans
  read -r -p "$(printf '%s [%s]: ' "$__prompt" "$__def")" __ans || true
  __ans="${__ans:-$__def}"
  case "${__ans,,}" in
    y|yes) printf -v "$__var" '1' ;;
    *)     printf -v "$__var" '0' ;;
  esac
}

have() { command -v "$1" >/dev/null 2>&1; }

require_cmd() {
  have "$1" || die "Missing required command: $1"
}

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
    if python_ok "$c"; then
      echo "$c"
      return 0
    fi
  done
  return 1
}

# ── banner ────────────────────────────────────────────────────────────────
banner() {
  cat <<EOF

${C_BOLD}NESS Suite — VPS deployment${C_RST}
${C_DIM}Production layout · systemd · optional nginx · fail-closed secrets${C_RST}

EOF
}

# ── detect source tree ────────────────────────────────────────────────────
find_source() {
  local here
  here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
  if [[ -f "$here/app.py" && -f "$here/config.py" ]]; then
    echo "$here"
    return 0
  fi
  if [[ -f "./app.py" && -f "./config.py" ]]; then
    pwd
    return 0
  fi
  return 1
}

# ── main ──────────────────────────────────────────────────────────────────
main() {
  need_root "$@"
  banner

  require_cmd systemctl
  require_cmd useradd
  require_cmd install

  local SRC
  SRC="$(find_source)" || die "Run from NESS_SUITE tree (need app.py + config.py)."
  ok "Source: $SRC"

  local PY
  PY="$(detect_python)" || die "Python ${MIN_PYTHON}+ required."
  "$PY" "$SRC/scripts/deployment_source_audit.py" --root "$SRC" || die "Deployment source audit found sensitive files or key material. Remove them before copying."
  ok "Deployment source tree contains no detected private credentials"
  ok "Python: $PY ($("$PY" --version 2>&1))"

  # ── interactive config ──────────────────────────────────────────────────
  echo
  info "Install paths & identity"
  local APP_USER INSTALL_DIR BACKUP_DIR HTTP_BIND HTTP_PORT DOMAIN
  ask APP_USER "System user for the service" "$DEFAULT_APP_USER"
  [[ "$APP_USER" =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] || die "Invalid system username."
  ask INSTALL_DIR "Install directory" "$DEFAULT_INSTALL_DIR"
  [[ "$INSTALL_DIR" == /* && "$INSTALL_DIR" != *[[:space:]]* ]] || die "Install directory must be absolute and contain no whitespace."
  [[ "$INSTALL_DIR" != /home/* && "$INSTALL_DIR" != /root/* ]] || die "System service install path must not be under a protected home directory; use /opt or /srv."
  ask BACKUP_DIR "Encrypted backup directory (must be a separate mounted volume)" "/var/backups/ness-suite"
  [[ "$BACKUP_DIR" == /* && "$BACKUP_DIR" != *[[:space:]]* && "$BACKUP_DIR" != "$INSTALL_DIR" && "$BACKUP_DIR" != "$INSTALL_DIR"/* ]] || die "Backup directory must be absolute, space-free and outside the application installation."
  local BACKUP_REMOTE RCLONE_CONFIG
  ask BACKUP_REMOTE "Off-host rclone destination (remote:path; mandatory)" "ness-offsite:ness-suite/production"
  [[ "$BACKUP_REMOTE" =~ ^[A-Za-z0-9_-]+:[A-Za-z0-9._/-]{1,512}$ && "$BACKUP_REMOTE" != *..* && "$BACKUP_REMOTE" != *//* ]] || die "Use a valid non-traversing rclone remote:path."
  ask RCLONE_CONFIG "Private rclone config file (mode 600)" "/etc/ness-suite/rclone.conf"
  [[ "$RCLONE_CONFIG" == /* && "$RCLONE_CONFIG" != *[[:space:]]* && "$RCLONE_CONFIG" != "$INSTALL_DIR"/* && "$RCLONE_CONFIG" != /home/* && "$RCLONE_CONFIG" != /root/* && -f "$RCLONE_CONFIG" && ! -L "$RCLONE_CONFIG" ]] || die "An existing absolute, non-symlink rclone config outside protected home/install trees is required."
  [[ "$(stat -c '%a' "$RCLONE_CONFIG")" == "600" ]] || die "Rclone config must have exact mode 0600."
  ask HTTP_BIND "HTTP bind address (production requires 127.0.0.1 behind TLS proxy)" "127.0.0.1"
  [[ "$HTTP_BIND" == "127.0.0.1" ]] || die "Production WSGI must bind to 127.0.0.1 behind the trusted reverse proxy."
  ask HTTP_PORT "HTTP port" "$DEFAULT_HTTP_PORT"
  [[ "$HTTP_PORT" =~ ^[0-9]{1,5}$ && "$HTTP_PORT" -ge 1024 && "$HTTP_PORT" -le 65535 ]] || die "HTTP_PORT must be between 1024 and 65535."
  ask DOMAIN "Public HTTPS hostname (required for production)" ""
  [[ ${#DOMAIN} -le 253 && "$DOMAIN" =~ ^([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}$ ]] || die "A valid DNS hostname is required for production."

  echo
  info "Mail / SMTP"
  local MAIL_DOMAIN SMTP_PORT SMTP_FALLBACK
  ask MAIL_DOMAIN "MAIL_DOMAIN (must have public MX/A records)" "${DOMAIN:-example.com}"
  [[ ${#MAIL_DOMAIN} -le 253 && "$MAIL_DOMAIN" =~ ^([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}$ ]] || die "A valid MAIL_DOMAIN hostname is required."
  ask SMTP_PORT "Preferred SMTP port (25 needs root/CAP_NET_BIND_SERVICE)" "25"
  [[ "$SMTP_PORT" =~ ^[0-9]{1,5}$ && "$SMTP_PORT" -ge 1 && "$SMTP_PORT" -le 65535 ]] || die "Invalid SMTP_PORT."
  ask SMTP_FALLBACK "SMTP fallback port" "2525"
  [[ "$SMTP_FALLBACK" =~ ^[0-9]{1,5}$ && "$SMTP_FALLBACK" -ge 1024 && "$SMTP_FALLBACK" -le 65535 ]] || die "Invalid SMTP fallback port."
  [[ "$SMTP_PORT" == "25" || "$SMTP_PORT" -ge 1024 ]] || die "Non-root SMTP port must be at least 1024."
  local SMTP_FORWARD
  ask_yn SMTP_FORWARD "Does your provider forward public TCP/25 to the fallback port when direct :25 bind is unavailable?" "N"

  echo
  info "Payments (PrivateNess / NCH)"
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
  ask EXPLORERS "NESS_EXPLORER_URLS (comma-separated)" \
    "https://ness-explorer.magnetosphere.net,https://explorer.privateness.network"

  echo
  info "Optional EmerSSH / Emercoin RPC (leave empty to skip)"
  local EMC_URL EMC_USER EMC_PASS
  ask EMC_URL "EMERCOIN_RPC_URL" ""
  if [[ -n "$EMC_URL" ]]; then
    ask EMC_USER "EMERCOIN_RPC_USER" ""
    ask_secret EMC_PASS "EMERCOIN_RPC_PASS"
  else
    EMC_USER=""; EMC_PASS=""
  fi

  local WITH_NGINX WITH_UFW WITH_SMTP_CAP TLS_EMAIL TLS_EXTERNAL_READY ALLOW_DEGRADED
  ask_yn WITH_NGINX "Install nginx reverse-proxy and obtain a Let's Encrypt certificate now?" "Y"
  if [[ "$WITH_NGINX" == "1" ]]; then
    ask TLS_EMAIL "Let's Encrypt renewal contact email" ""
    [[ "$TLS_EMAIL" == *"@"* && "$TLS_EMAIL" != *$'\n'* ]] || die "A valid contact email is required for certificate issuance."
    TLS_EXTERNAL_READY=0
  else
    ask_yn TLS_EXTERNAL_READY "Is a local reverse proxy already serving valid public HTTPS, forwarding to this loopback port and overwriting X-Forwarded-* headers?" "N"
    [[ "$TLS_EXTERNAL_READY" == "1" ]] || die "A verified local HTTPS reverse proxy is mandatory; refusing an HTTP-only production deployment."
  fi
  ask_yn ALLOW_DEGRADED "Allow a limited production rollout when optional FCM/APNs/TURN/Web Push providers are not configured?" "N"
  ask_yn WITH_UFW "Configure UFW allow 80/443 (and 25 if SMTP)?" "N"
  ask_yn WITH_SMTP_CAP "Grant CAP_NET_BIND_SERVICE to Python for public SMTP port 25?" "Y"
  if [[ "$SMTP_FORWARD" != "1" && "$WITH_SMTP_CAP" != "1" ]]; then die "Public MX requires TCP/25. Grant the bind capability or configure a verified provider port-forward."; fi

  echo
  info "Summary"
  cat <<EOF
  user          : $APP_USER
  install       : $INSTALL_DIR
  bind          : ${HTTP_BIND}:${HTTP_PORT}
  domain        : ${DOMAIN:-(none)}
  mail domain   : $MAIL_DOMAIN
  smtp          : $SMTP_PORT / fallback $SMTP_FALLBACK
  treasury      : ${NCH_ADDR:0:8}…
  explorers     : $EXPLORERS
  offsite backup: $BACKUP_REMOTE
  emercoin rpc  : ${EMC_URL:-(disabled)}
  nginx         : $WITH_NGINX
  ufw           : $WITH_UFW
EOF
  local CONFIRM
  ask_yn CONFIRM "Proceed?" "Y"
  [[ "$CONFIRM" == "1" ]] || die "Aborted."

  # ── packages ────────────────────────────────────────────────────────────
  info "Installing OS packages…"
  if have apt-get; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq
    apt-get install -y -qq python3-venv python3-pip curl ca-certificates rclone \
      >/dev/null
    if [[ "$WITH_NGINX" == "1" ]]; then
      apt-get install -y -qq nginx certbot python3-certbot-nginx >/dev/null \
        || die "nginx + certbot plugin installation failed; TLS setup cannot be skipped."
    fi
  elif have dnf; then
    dnf install -y python3 python3-pip curl ca-certificates rclone >/dev/null
    if [[ "$WITH_NGINX" == "1" ]]; then
      dnf install -y nginx certbot python3-certbot-nginx >/dev/null \
        || die "nginx + certbot plugin installation failed; TLS setup cannot be skipped."
    fi
  else
    warn "Unknown package manager — ensure python3-venv is available."
  fi
  require_cmd rclone
  ok "Base packages (including rclone offsite replication)"

  # ── user ────────────────────────────────────────────────────────────────
  if ! id "$APP_USER" >/dev/null 2>&1; then
    useradd --system --home-dir "$INSTALL_DIR" --create-home \
      --shell /usr/sbin/nologin "$APP_USER"
    ok "Created system user $APP_USER"
  else
    ok "User $APP_USER exists"
  fi

  # ── copy tree ───────────────────────────────────────────────────────────
  info "Installing application into $INSTALL_DIR…"
  mkdir -p "$INSTALL_DIR"
  # rsync-like copy without venv/db/data
  if have rsync; then
    rsync -a --checksum --delete \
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
      --exclude '.env' \
      --exclude '.env.*' \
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
    # Safe fallback copy: remove stale managed code, never touch deployment
    # .env files, databases, or persistent data directories.
    find "$INSTALL_DIR" -maxdepth 1 -type f -name '*.py' -delete
    for item in README.md requirements.txt templates static scripts docs; do
      rm -rf "$INSTALL_DIR/$item"
    done
    rm -f "$INSTALL_DIR/README.md" "$INSTALL_DIR/requirements.txt"
    for item in "$SRC"/*.py "$SRC"/README.md "$SRC"/requirements.txt \
                "$SRC"/templates "$SRC"/static "$SRC"/scripts "$SRC"/docs; do
      [[ -e "$item" ]] || continue
      [[ "$(basename "$item")" == "app_flat_backup.py" ]] && continue
      rm -rf "$INSTALL_DIR/$(basename "$item")"
      cp -a "$item" "$INSTALL_DIR/$(basename "$item")"
    done
  fi

  mkdir -p "$INSTALL_DIR/data" "$INSTALL_DIR/burn_data" "$INSTALL_DIR/storage_data"
  ok "Files installed"

  # ── venv + deps ────────────────────────────────────────────────────────
  info "Python venv + requirements…"
  if [[ ! -d "$INSTALL_DIR/.venv" ]]; then
    "$PY" -m venv "$INSTALL_DIR/.venv"
  fi
  # shellcheck disable=SC1091
  source "$INSTALL_DIR/.venv/bin/activate"
  pip install --upgrade pip wheel -q
  pip install -r "$INSTALL_DIR/requirements.txt" -q
  deactivate
  ok "Dependencies installed"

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
    warn ".env already exists — writing ${ENV_FILE}.new (existing secrets are preserved)"
    ENV_FILE="${ENV_FILE}.new"
    ENV_PENDING=1
  fi
  if [[ "$ENV_WRITE" == "0" ]]; then
    mapfile -t _BACKUP_ENV < <("$INSTALL_DIR/.venv/bin/python" -c 'from dotenv import dotenv_values; import sys; d=dotenv_values(sys.argv[1]); print(d.get("NESS_BACKUP_DIR", "")); print(d.get("NESS_BACKUP_OFFSITE_REMOTE", "")); print(d.get("NESS_RCLONE_CONFIG", ""))' "$INSTALL_DIR/.env")
    [[ "${#_BACKUP_ENV[@]}" -eq 3 ]] || die "Reviewed .env backup configuration could not be parsed."
    BACKUP_DIR="${_BACKUP_ENV[0]}"; BACKUP_REMOTE="${_BACKUP_ENV[1]}"; RCLONE_CONFIG="${_BACKUP_ENV[2]}"
    [[ "$BACKUP_DIR" == /* && "$BACKUP_DIR" != "$INSTALL_DIR" && "$BACKUP_DIR" != "$INSTALL_DIR"/* ]] || die "Reviewed .env has an invalid NESS_BACKUP_DIR."
    [[ "$BACKUP_REMOTE" =~ ^[A-Za-z0-9_-]+:[A-Za-z0-9._/-]{1,512}$ && "$BACKUP_REMOTE" != *..* && "$BACKUP_REMOTE" != *//* ]] || die "Reviewed .env has an invalid offsite target."
    [[ "$RCLONE_CONFIG" == /* && "$RCLONE_CONFIG" != "$INSTALL_DIR"/* && "$RCLONE_CONFIG" != /home/* && "$RCLONE_CONFIG" != /root/* && -f "$RCLONE_CONFIG" && ! -L "$RCLONE_CONFIG" && "$(stat -c '%a' "$RCLONE_CONFIG")" == "600" ]] || die "Reviewed .env has an invalid or exposed rclone config."
  fi
  umask 077
  local NESS_BACKUP_ENCRYPTION_KEY=""
  if [[ "$ENV_WRITE" == "1" ]]; then
    ask_secret NESS_BACKUP_ENCRYPTION_KEY "External NESS_BACKUP_ENCRYPTION_KEY (32 random bytes, base64url; keep a second copy off this VPS)"
    printf '%s' "$NESS_BACKUP_ENCRYPTION_KEY" | "$PY" -c 'import base64,re,sys; v=sys.stdin.read().strip(); assert re.fullmatch(r"[A-Za-z0-9_-]{43}",v) and len(base64.urlsafe_b64decode(v+"="))==32 and base64.urlsafe_b64encode(base64.urlsafe_b64decode(v+"=")).decode().rstrip("=")==v, "invalid 32-byte base64url key"' \
      || die "A valid externally backed-up 32-byte base64url backup key is mandatory."
    local BACKUP_KEY_ESCROWED
    ask_yn BACKUP_KEY_ESCROWED "Have you stored this backup key in an independent offline/password-manager vault?" "N"
    [[ "$BACKUP_KEY_ESCROWED" == "1" ]] || die "Backup key escrow must be confirmed before generating production configuration."
  cat > "$ENV_FILE" <<EOF
# Generated by scripts/deploy-vps.sh — $(date -u +%Y-%m-%dT%H:%MZ)
# Permissions should be 600, owner $APP_USER

NESS_ENV=production
NESS_PUBLIC_TLS_TERMINATED=1
NESS_SMTP_EXTERNAL_PORT_FORWARD=$SMTP_FORWARD
NESS_PRODUCTION_ALLOW_DEGRADED=$ALLOW_DEGRADED
NESS_BACKUP_DIR=$BACKUP_DIR
NESS_BACKUP_ENCRYPTION_KEY=$NESS_BACKUP_ENCRYPTION_KEY
NESS_BACKUP_SCHEDULER_ENABLED=1
NESS_BACKUP_OFFSITE_REMOTE=$BACKUP_REMOTE
NESS_RCLONE_CONFIG=$RCLONE_CONFIG
PUBLIC_BASE_URL=https://$DOMAIN
MAIL_DOMAIN=$MAIL_DOMAIN
HTTP_HOST=$HTTP_BIND
HTTP_PORT=$HTTP_PORT
SMTP_HOST=0.0.0.0
SMTP_PORT=$SMTP_PORT
SMTP_FALLBACK_PORT=$SMTP_FALLBACK
DB_PATH=$INSTALL_DIR/data/ness_suite.db
BURN_UNLOCK_LOCK_PATH=$INSTALL_DIR/data/burn_unlock_locks.json

NCH_XPUB_ENABLED=$USE_XPUB
NCH_XPUB_WALLET_ID=privateness-treasury
NCH_ACCOUNT_XPUB=$NCH_ACCOUNT_XPUB
NCH_PAYMENT_ADDRESS=$NCH_ADDR
NESS_EXPLORER_URLS=$EXPLORERS
PAYMENT_TX_MAX_AGE_SEC=1800
EXPLORER_TIMEOUT_SEC=12
PAYMENT_MIN_CONFIRMATIONS=6
TRUSTED_PROXIES=127.0.0.1,::1

# Never enable on a public host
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
  # If we wrote .env.new, remember; else .env
  if [[ "$ENV_PENDING" == "1" ]]; then
    warn "Review and merge $ENV_FILE into $INSTALL_DIR/.env, then rerun with NESS_DEPLOY_REUSE_ENV=1."
  elif [[ "$ENV_WRITE" == "1" ]]; then
    ok "Wrote $ENV_FILE"
  else
    ok "Existing .env retained unchanged."
  fi
  chown -R "$APP_USER:$APP_USER" "$INSTALL_DIR"
  chmod 700 "$INSTALL_DIR"
  chmod 600 "$INSTALL_DIR/.env" 2>/dev/null || true
  chmod 600 "$INSTALL_DIR/.env.new" 2>/dev/null || true
  # data dirs writable; backups must live on a separate mounted device.
  chmod 700 "$INSTALL_DIR/data" "$INSTALL_DIR/burn_data" "$INSTALL_DIR/storage_data"
  mkdir -p "$BACKUP_DIR"
  chmod 700 "$BACKUP_DIR"
  chown "$APP_USER:$APP_USER" "$BACKUP_DIR"
  chown "$APP_USER:$APP_USER" "$RCLONE_CONFIG"
  chmod 600 "$RCLONE_CONFIG"
  [[ "$(stat -c '%d' "$BACKUP_DIR")" != "$(stat -c '%d' "$INSTALL_DIR/data")" ]] \
    || die "Backup directory is on the same filesystem as live data. Mount a separate backup volume; refusing single-disk backup."
  [[ "$ENV_PENDING" == "0" ]] || die "Reviewed environment merge required before production service creation."

  # Port 25 privilege is granted only by the systemd ambient capability below;
  # never mutate the venv Python interpreter with setcap.

  # ── systemd ─────────────────────────────────────────────────────────────
  info "systemd unit…"
  cat > "/etc/systemd/system/${APP_NAME}.service" <<EOF
[Unit]
Description=NESS Suite (TempMail · Burn · Pay · Storage · EmerSSH)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$APP_USER
Group=$APP_USER
WorkingDirectory=$INSTALL_DIR
Environment=PATH=$INSTALL_DIR/.venv/bin:/usr/bin
Environment=NESS_ENV=production
ExecStart=$INSTALL_DIR/.venv/bin/python scripts/serve.py
Restart=on-failure
RestartSec=3
# Hardening
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=$INSTALL_DIR/data $INSTALL_DIR/burn_data $INSTALL_DIR/storage_data
UMask=0077
LimitNOFILE=65536
TasksMax=256
# Allow bind low ports only through the process capability configured below.
AmbientCapabilities=
CapabilityBoundingSet=
LockPersonality=true
RestrictRealtime=true
RestrictSUIDSGID=true
SystemCallArchitectures=native

[Install]
WantedBy=multi-user.target
EOF

  cat > "/etc/systemd/system/${APP_NAME}-backup.service" <<EOF
[Unit]
Description=NESS Suite encrypted SQLite backup
After=${APP_NAME}.service
Requires=${APP_NAME}.service

[Service]
Type=oneshot
User=$APP_USER
Group=$APP_USER
WorkingDirectory=$INSTALL_DIR
Environment=PATH=$INSTALL_DIR/.venv/bin:/usr/bin
Environment=NESS_ENV=production
ExecStart=$INSTALL_DIR/scripts/backup_cycle.sh
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadOnlyPaths=$INSTALL_DIR/data
ReadWritePaths=$BACKUP_DIR
UMask=0077
LockPersonality=true
RestrictRealtime=true
RestrictSUIDSGID=true
SystemCallArchitectures=native
EOF

  cat > "/etc/systemd/system/${APP_NAME}-backup.timer" <<EOF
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

  # If CAP was granted, widen bounding set slightly for bind
  if [[ "$WITH_SMTP_CAP" == "1" ]]; then
    sed -i 's/^CapabilityBoundingSet=.*/CapabilityBoundingSet=CAP_NET_BIND_SERVICE/' \
      "/etc/systemd/system/${APP_NAME}.service"
    sed -i 's/^AmbientCapabilities=.*/AmbientCapabilities=CAP_NET_BIND_SERVICE/' \
      "/etc/systemd/system/${APP_NAME}.service"
  fi

  systemctl daemon-reload
  systemctl enable "${APP_NAME}.service" >/dev/null
  systemctl enable "${APP_NAME}-backup.timer" >/dev/null

  # Open ingress before certbot's HTTP-01 challenge. We never enable UFW
  # automatically; this only adds explicit allow rules when requested.
  if [[ "$WITH_UFW" == "1" ]] && have ufw; then
    ufw allow OpenSSH >/dev/null 2>&1 || ufw allow 22/tcp >/dev/null 2>&1 || true
    ufw allow 80/tcp >/dev/null 2>&1 || true
    ufw allow 443/tcp >/dev/null 2>&1 || true
    ufw allow "${SMTP_PORT}/tcp" >/dev/null 2>&1 || true
    if [[ "$SMTP_FORWARD" == "1" ]]; then
      ufw allow "${SMTP_FALLBACK}/tcp" >/dev/null 2>&1 || true
    fi
    warn "UFW allow rules added. Firewall activation remains an explicit operator action."
  fi

  # ── nginx + mandatory public TLS ────────────────────────────────────────
  if [[ "$WITH_NGINX" == "1" && -n "$DOMAIN" && -d /etc/nginx ]]; then
    info "nginx site…"
    local NGINX_SITE="/etc/nginx/sites-available/${APP_NAME}.conf"
    cat > "$NGINX_SITE" <<EOF
# NESS Suite — reverse proxy
# TLS: certbot --nginx -d $DOMAIN
server {
    listen 80;
    listen [::]:80;
    server_name $DOMAIN;

    client_max_body_size 700m;

    add_header X-Frame-Options DENY always;
    add_header X-Content-Type-Options nosniff always;
    add_header Referrer-Policy no-referrer always;

    location / {
        proxy_pass http://${HTTP_BIND}:${HTTP_PORT};
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$remote_addr;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_read_timeout 120s;
    }
}
EOF
    if [[ -d /etc/nginx/sites-enabled ]]; then
      ln -sfn "$NGINX_SITE" "/etc/nginx/sites-enabled/${APP_NAME}.conf"
    fi
    nginx -t || die "nginx configuration is invalid; refusing to start the application."
    systemctl reload nginx
    require_cmd certbot
    certbot --nginx --non-interactive --agree-tos --redirect \
      --email "$TLS_EMAIL" -d "$DOMAIN" \
      || die "Let's Encrypt certificate issuance failed; NESS SUITE remains stopped."
    nginx -t || die "nginx configuration failed after certbot changes."
    systemctl reload nginx
    require_cmd openssl
    [[ -r "/etc/letsencrypt/live/$DOMAIN/fullchain.pem" && -r "/etc/letsencrypt/live/$DOMAIN/privkey.pem" ]] \
      || die "TLS certificate/key are missing after certbot."
    openssl x509 -in "/etc/letsencrypt/live/$DOMAIN/fullchain.pem" -noout -checkhost "$DOMAIN" -checkend 86400 \
      || die "TLS certificate is invalid, mismatched, or expires within 24 hours."
    ok "nginx HTTPS certificate validated for $DOMAIN"
  fi

  # The reverse proxy must exist before the WSGI listener is started. A live
  # public HTTPS readiness probe below is the final deployment gate.
  systemctl restart "${APP_NAME}.service"
  sleep 1
  if systemctl is-active --quiet "${APP_NAME}.service"; then
    ok "Service ${APP_NAME} is active"
  else
    systemctl status "${APP_NAME}.service" --no-pager || true
    die "Service failed to start — journalctl -u ${APP_NAME} -n 80"
  fi
  systemctl start "${APP_NAME}-backup.service" || {
    systemctl stop "${APP_NAME}.service" || true
    die "Initial encrypted backup failed. Application stopped; inspect backup volume, key and database permissions."
  }
  systemctl start "${APP_NAME}-backup.timer"
  ok "Initial encrypted backup completed; daily backup timer enabled"
  local READY=0
  for _ in $(seq 1 30); do
    if curl --fail --silent --show-error --max-time 5 "https://$DOMAIN/health/ready" >/dev/null 2>&1; then
      READY=1
      break
    fi
    sleep 1
  done
  if [[ "$READY" != "1" ]]; then
    systemctl stop "${APP_NAME}.service" || true
    die "Public HTTPS readiness failed. Service stopped; verify DNS, certificate, proxy headers, SMTP and application journal."
  fi
  ok "Public HTTPS /health/ready verified"

  # ── final ───────────────────────────────────────────────────────────────
  echo
  ok "Deployment complete"
  cat <<EOF

${C_BOLD}Next steps${C_RST}
  • Logs:     journalctl -u ${APP_NAME} -f
  • Status:   systemctl status ${APP_NAME}
  • Config:   ${INSTALL_DIR}/.env   (chmod 600)
  • DB:       ${INSTALL_DIR}/data/ness_suite.db
  • Backups:  $BACKUP_DIR (separate volume; AES-256-GCM)
  • Offsite:  $BACKUP_REMOTE (rclone --immutable + download verification)
  • Rclone:   $RCLONE_CONFIG (0600, owned by $APP_USER)
  • Backup:   systemctl status ${APP_NAME}-backup.timer

${C_BOLD}Mail (public MX)${C_RST}
  • A/AAAA → this host
  • MX ${MAIL_DOMAIN} → host (priority 10)
  • Inbound TCP ${SMTP_PORT} open; process must bind it
  • Until MX is live, test with: swaks --to you@${MAIL_DOMAIN} --server 127.0.0.1:${SMTP_FALLBACK}

${C_BOLD}Security checklist${C_RST}
  • FLASK_DEBUG must stay off
  • TRUSTED_PROXIES only includes your real reverse proxy
  • Keep the NCH Account xPub private to the server (public derivation key; privacy-sensitive)
  • Legacy mode, when selected, uses one shared address and is not xPub settlement
  • SSH Access NVS needs Emercoin RPC only if you use Activate on-chain
  • Back up ${INSTALL_DIR}/data and ${INSTALL_DIR}/.env

EOF
}

main "$@"
