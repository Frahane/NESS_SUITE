from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def test_legacy_strict_genesis_dotenv_override_is_retired_for_runtime():
    env = os.environ.copy()
    env["NCH_PAYMENT_CHAIN_IDENTITY_MODE"] = "strict-genesis"
    result = subprocess.run(
        [sys.executable, "-c", "import config; print(config.NCH_PAYMENT_CHAIN_IDENTITY_MODE)"],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        timeout=10,
        check=True,
    )
    assert result.stdout.strip().splitlines()[-1] == "source-bound"
    assert "Legacy strict-genesis mode is retired" in result.stdout
