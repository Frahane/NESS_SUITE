from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "xbts_economic_probe.py"
SPEC = importlib.util.spec_from_file_location("ness_xbts_economic_probe_test", SCRIPT)
assert SPEC and SPEC.loader
PROBE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PROBE)


def test_probe_loads_project_env_but_preserves_exported_shell_values(tmp_path: Path):
    (tmp_path / ".env").write_text(
        "NESS_XBTS_ORACLE_ENABLED=1\n"
        "NESS_XBTS_LAUNCH_BOOTSTRAP_ENABLED=1\n"
        "NESS_XBTS_LAUNCH_MAX_CATALOG_USDT=20\n"
        "EXPORTED_VALUE=from-dotenv\n",
        encoding="utf-8",
    )
    environment = {"EXPORTED_VALUE": "from-shell"}

    PROBE.load_probe_environment(tmp_path, environ=environment)

    assert environment["NESS_XBTS_ORACLE_ENABLED"] == "1"
    assert environment["NESS_XBTS_LAUNCH_BOOTSTRAP_ENABLED"] == "1"
    assert environment["NESS_XBTS_LAUNCH_MAX_CATALOG_USDT"] == "20"
    assert environment["EXPORTED_VALUE"] == "from-shell"
