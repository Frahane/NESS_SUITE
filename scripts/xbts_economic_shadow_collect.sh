#!/usr/bin/env bash
# 72-hour, read-only XBTS on-chain market observation loop.
# No order, transfer, wallet change or product-price mutation is performed.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON_BIN="${PYTHON_BIN:-python}"
INTERVAL_SECONDS="${NESS_XBTS_SHADOW_INTERVAL_SECONDS:-900}"
DURATION_SECONDS="${NESS_XBTS_SHADOW_DURATION_SECONDS:-259200}"
ASSET="${NESS_XBTS_SHADOW_ASSET:-NCH}"
PRICE_USDT="${NESS_XBTS_SHADOW_PRICE_USDT:-5.00}"
BUFFER_BPS="${NESS_XBTS_EXECUTION_BUFFER_BPS:-250}"
STATE_DIR="${NESS_XBTS_SHADOW_DIR:-$HOME/.local/share/ness-suite}"
SHADOW_FILE="$STATE_DIR/xbts-economic-shadow.jsonl"

case "$ASSET" in NCH|NESS) ;; *) echo "NESS_XBTS_SHADOW_ASSET must be NCH or NESS" >&2; exit 2 ;; esac
case "$INTERVAL_SECONDS" in ''|*[!0-9]*) echo "Invalid shadow interval" >&2; exit 2 ;; esac
case "$DURATION_SECONDS" in ''|*[!0-9]*) echo "Invalid shadow duration" >&2; exit 2 ;; esac
if [ "$INTERVAL_SECONDS" -lt 60 ] || [ "$DURATION_SECONDS" -lt 3600 ]; then
  echo "Shadow interval must be >=60s and duration >=3600s" >&2
  exit 2
fi

mkdir -p "$STATE_DIR"
START_EPOCH="$(date +%s)"
END_EPOCH=$((START_EPOCH + DURATION_SECONDS))
SAMPLE=0

printf 'NESS SUITE XBTS shadow collection\nAsset: %s\nUSDT catalogue price: %s\nBuffer: %s bps\nInterval: %ss\nDuration: %ss\nOutput: %s\n' \
  "$ASSET" "$PRICE_USDT" "$BUFFER_BPS" "$INTERVAL_SECONDS" "$DURATION_SECONDS" "$SHADOW_FILE"
printf 'Read-only: no orders, transfers or price changes. Stop with Ctrl+C.\n'

while [ "$(date +%s)" -lt "$END_EPOCH" ]; do
  SAMPLE=$((SAMPLE + 1))
  printf '[%s] Sample %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$SAMPLE"
  if ! "$PYTHON_BIN" "$ROOT/scripts/xbts_economic_probe.py" \
      --asset "$ASSET" --price-usdt "$PRICE_USDT" --buffer-bps "$BUFFER_BPS" \
      --shadow-jsonl "$SHADOW_FILE" >/dev/null; then
    printf '[%s] Observation unavailable; failure record retained if the probe reached the logger.\n' \
      "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >&2
  fi
  NOW="$(date +%s)"
  [ "$NOW" -ge "$END_EPOCH" ] && break
  REMAINING=$((END_EPOCH - NOW))
  SLEEP_FOR="$INTERVAL_SECONDS"
  [ "$REMAINING" -lt "$SLEEP_FOR" ] && SLEEP_FOR="$REMAINING"
  sleep "$SLEEP_FOR"
done

printf 'Shadow collection ended. Samples attempted: %s\n' "$SAMPLE"
printf 'Append-only observations: %s\n' "$SHADOW_FILE"
