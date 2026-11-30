"""Input-contract tests: the Account xPub alone is the production requirement."""
import importlib.util
import io
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "validate_nch_xpub_script", ROOT / "scripts" / "validate_nch_xpub.py"
)
VALIDATOR = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(VALIDATOR)


def test_standard_validator_requires_only_account_xpub(monkeypatch, capsys):
    monkeypatch.setattr(VALIDATOR.sys, "argv", ["validate_nch_xpub.py", "--stdin"])
    monkeypatch.setattr(VALIDATOR.sys, "stdin", io.StringIO("account-xpub\n"))
    monkeypatch.setattr(VALIDATOR, "validate_wallet_vectors", lambda account, expected: ["a0", "a1", "a2"])

    assert VALIDATOR.main() == 0
    output = capsys.readouterr().out
    assert "Account xPub derives /0/0, /0/1 and /0/2" in output


def test_standard_validator_rejects_extra_branch_lines(monkeypatch, capsys):
    monkeypatch.setattr(VALIDATOR.sys, "argv", ["validate_nch_xpub.py", "--stdin"])
    monkeypatch.setattr(VALIDATOR.sys, "stdin", io.StringIO("account-xpub\nreceive-xpub\nchange-xpub\n"))

    assert VALIDATOR.main() == 2
    assert "FAIL CLOSED: key input was interrupted or incomplete." in capsys.readouterr().err


def test_optional_branch_mode_checks_full_hierarchy(monkeypatch, capsys):
    monkeypatch.setattr(VALIDATOR.sys, "argv", ["validate_nch_xpub.py", "--stdin-with-branches"])
    monkeypatch.setattr(VALIDATOR.sys, "stdin", io.StringIO("account-xpub\nreceive-xpub\nchange-xpub\n"))
    calls = []

    def validate(account, receive, change, expected):
        calls.append((account, receive, change))
        return ["a0", "a1", "a2"]

    monkeypatch.setattr(VALIDATOR, "validate_wallet_hierarchy", validate)
    assert VALIDATOR.main() == 0
    assert calls == [("account-xpub", "receive-xpub", "change-xpub")]
    assert "derives both supplied branch xPubs exactly" in capsys.readouterr().out
