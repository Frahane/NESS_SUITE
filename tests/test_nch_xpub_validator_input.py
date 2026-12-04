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
    monkeypatch.setattr(VALIDATOR, "xpub_backend_status", lambda: {"ready": True})
    monkeypatch.setattr(VALIDATOR.sys, "argv", ["validate_nch_xpub.py", "--stdin"])
    monkeypatch.setattr(VALIDATOR.sys, "stdin", io.StringIO("account-xpub\n"))
    monkeypatch.setattr(VALIDATOR, "validate_wallet_vectors", lambda account, expected: ["a0", "a1", "a2"])

    assert VALIDATOR.main() == 0
    output = capsys.readouterr().out
    assert "Account xPub derives /0/0, /0/1 and /0/2" in output


def test_standard_validator_rejects_extra_branch_lines(monkeypatch, capsys):
    monkeypatch.setattr(VALIDATOR, "xpub_backend_status", lambda: {"ready": True})
    monkeypatch.setattr(VALIDATOR.sys, "argv", ["validate_nch_xpub.py", "--stdin"])
    monkeypatch.setattr(VALIDATOR.sys, "stdin", io.StringIO("account-xpub\nreceive-xpub\nchange-xpub\n"))

    assert VALIDATOR.main() == 2
    assert "FAIL CLOSED: key input was interrupted or incomplete." in capsys.readouterr().err


def test_optional_branch_mode_checks_full_hierarchy(monkeypatch, capsys):
    monkeypatch.setattr(VALIDATOR, "xpub_backend_status", lambda: {"ready": True})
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


def test_interactive_validator_defaults_to_account_only_without_branch_prompt(monkeypatch, capsys):
    class TTYInput(io.StringIO):
        def isatty(self):
            return True

    monkeypatch.setattr(VALIDATOR, "xpub_backend_status", lambda: {"ready": True})
    monkeypatch.setattr(VALIDATOR.sys, "argv", ["validate_nch_xpub.py"])
    monkeypatch.setattr(VALIDATOR.sys, "stdin", TTYInput(""))
    monkeypatch.setattr(VALIDATOR.config, "NCH_ACCOUNT_XPUB", "account-from-env")
    calls = []
    monkeypatch.setattr(VALIDATOR, "validate_wallet_vectors", lambda account, expected: calls.append(account) or ["a0", "a1", "a2"])
    assert VALIDATOR.main() == 0
    assert calls == ["account-from-env"]
    output = capsys.readouterr().out
    assert "Account xPub loaded from private .env" in output
    assert "PASS: Account xPub derives /0/0" in output


def test_keyboard_interrupt_is_a_clean_cancel(monkeypatch, capsys):
    class InterruptInput(io.StringIO):
        def isatty(self):
            return True

        def readline(self, *args, **kwargs):
            raise KeyboardInterrupt

    monkeypatch.setattr(VALIDATOR, "xpub_backend_status", lambda: {"ready": True})
    monkeypatch.setattr(VALIDATOR.sys, "argv", ["validate_nch_xpub.py"])
    monkeypatch.setattr(VALIDATOR.sys, "stdin", InterruptInput(""))
    monkeypatch.setattr(VALIDATOR.config, "NCH_ACCOUNT_XPUB", "")
    assert VALIDATOR.main() == 130
    assert "CANCELLED:" in capsys.readouterr().err
