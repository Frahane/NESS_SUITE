#!/usr/bin/env bash
# One atomic operational cycle: local authenticated backup, offsite replication,
# byte-level remote verification, then local retention pruning.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
python scripts/backup_database.py backup
python scripts/backup_offsite.py sync-latest
python scripts/backup_database.py prune --retain-days 30
