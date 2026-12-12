from pathlib import Path
import shutil
import subprocess
import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_payment_checkout_browser_runtime_contract():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is not installed in this environment")
    result = subprocess.run(
        [node, str(ROOT / "tests" / "test_payment_checkout_runtime.js")],
        cwd=ROOT, text=True, capture_output=True, check=False, timeout=15,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "19 passed" in result.stdout


def test_burn_active_drop_recovery_preserves_missing_e2e_key_state():
    js = (ROOT / "static" / "js" / "burn.js").read_text(encoding="utf-8")
    assert "link_key_missing: data.link_key_missing === true" in js
    assert "link_key_missing: saved.link_key_missing === true" in js
    assert 'var link = "";' in js
    assert 'if (link && link.indexOf("#k=") !== -1)' in js
    assert "else if (__burnLinkKey && path.indexOf(\"#k=\") === -1" not in js


def test_storage_and_burn_api_persist_txid_before_verify_click():
    storage = (ROOT / "static" / "js" / "storage.js").read_text(encoding="utf-8")
    burn = (ROOT / "static" / "js" / "burn.js").read_text(encoding="utf-8")
    assert storage.count("NessPaymentCheckout.saveTx(activePaymentCheckout, this.value)") >= 2
    assert 'off("input.paymentResume").on("input.paymentResume"' in burn
    assert 'NessPaymentCheckout.saveTx(burnApiCheckout, this.value)' in burn
