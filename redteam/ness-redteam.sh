#!/usr/bin/env bash
# =============================================================================
# NESS RED TEAM — self-pentest launcher
#
# Boots a REAL NESS Suite instance (clean throwaway database, real code — no
# mocks, no stubs) and runs the attack engine against it over HTTP, then tears
# the instance down. Also attaches to an already-running instance with --target.
#
# Pure bash so it runs on Linux, macOS, BSD and Windows Git Bash. No PowerShell.
#
# Acronyms: HTTP = HyperText Transfer Protocol; DB = Database;
#           PID = Process Identifier; TLS = Transport Layer Security.
#
# Usage:
#   ./ness-redteam.sh                 # boot a clean instance and attack it
#   ./ness-redteam.sh --aggressive    # include intrusive tests (big upload)
#   ./ness-redteam.sh --target URL    # attack an already-running suite, don't boot
#   ./ness-redteam.sh --port 5190     # choose the boot port
#   ./ness-redteam.sh --keep          # leave the booted instance running
# =============================================================================
set -u

HERE="$(cd "$(dirname "$0")" && pwd)"
SUITE="${NESS_SUITE_DIR:-$(cd "$HERE/.." && pwd)}"   # redteam/ lives inside the suite; override with NESS_SUITE_DIR or --suite
ENGINE="$HERE/engine"
OUT="$HERE/out"

TARGET=""
PORT="5190"
AGGR=""
KEEP=""
PYBIN="${PYTHON:-}"

while [ $# -gt 0 ]; do
  case "$1" in
    --target) TARGET="$2"; shift 2;;
    --port)   PORT="$2";   shift 2;;
    --aggressive) AGGR="--aggressive"; shift;;
    --keep)   KEEP="1";    shift;;
    --python) PYBIN="$2";  shift 2;;
    --suite)  SUITE="$2";  shift 2;;
    -h|--help) grep '^#' "$0" | sed 's/^# \{0,1\}//'; exit 0;;
    *) echo "unknown arg: $1" >&2; exit 2;;
  esac
done

# -- pick a python interpreter -------------------------------------------------
pick_python() {
  if [ -n "$PYBIN" ]; then echo "$PYBIN"; return; fi
  for c in python3 python; do
    if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys;raise SystemExit(0 if sys.version_info>=(3,8) else 1)' 2>/dev/null; then
      echo "$c"; return
    fi
  done
  echo ""
}
PY="$(pick_python)"
[ -z "$PY" ] && { echo "[redteam] Python 3.8+ not found. Set --python or PYTHON=." >&2; exit 1; }

mkdir -p "$OUT"

# -- attach mode: do not boot anything ----------------------------------------
if [ -n "$TARGET" ]; then
  echo "[redteam] attaching to running target: $TARGET"
  "$PY" "$ENGINE/run.py" --target "$TARGET" $AGGR
  exit $?
fi

# -- boot mode: start the REAL suite on a throwaway DB -------------------------
SCRATCH="$(mktemp -d "${TMPDIR:-/tmp}/ness_rt.XXXXXX")"
PIDFILE="$SCRATCH/server.pid"
LOG="$SCRATCH/server.log"
cleanup() {
  if [ -z "$KEEP" ] && [ -f "$PIDFILE" ]; then
    kill "$(cat "$PIDFILE")" 2>/dev/null
    sleep 1; kill -9 "$(cat "$PIDFILE")" 2>/dev/null
  fi
  [ -z "$KEEP" ] && rm -rf "$SCRATCH" 2>/dev/null
}
trap cleanup EXIT INT TERM

echo "[redteam] booting a clean NESS Suite on 127.0.0.1:$PORT (scratch DB, real code)"
mkdir -p "$SCRATCH/burn" "$SCRATCH/storage"

# Minimal isolated environment. Paid checkout stays fail-closed (no xPub) — the
# engine tests that it fails closed rather than exercising real spends.
export DB_PATH="$SCRATCH/rt.db"
export BURN_STORAGE_DIR="$SCRATCH/burn"
export STORAGE_DIR="$SCRATCH/storage"
export HTTP_HOST="127.0.0.1"
export HTTP_PORT="$PORT"
export SMTP_PORT="52599"
export SMTP_FALLBACK_PORT="52600"
export MAIL_DOMAIN="redteam.local"
export NCH_XPUB_ENABLED="1"
export NCH_XPUB_WALLET_ID="redteam-scratch"
export CONSOLE_CONTROL="0"
export CONSOLE_PUBLIC_PROBES="0"
export FLASK_DEBUG="0"

( cd "$SUITE" && exec "$PY" app.py ) >"$LOG" 2>&1 &
echo $! > "$PIDFILE"

# wait for liveness
UP=""
for i in $(seq 1 40); do
  sleep 0.5
  code="$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/api/status" 2>/dev/null)"
  if [ "$code" = "200" ]; then UP="1"; break; fi
done
if [ -z "$UP" ]; then
  echo "[redteam] suite did not come up — last log lines:" >&2
  tail -20 "$LOG" >&2
  exit 1
fi

"$PY" "$ENGINE/run.py" --target "http://127.0.0.1:$PORT" $AGGR
RC=$?
[ -n "$KEEP" ] && echo "[redteam] --keep set: suite still running (pid $(cat "$PIDFILE")), scratch at $SCRATCH"
exit $RC
