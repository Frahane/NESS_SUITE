from __future__ import annotations

import builtins
from pathlib import Path

import pytest

import private_env

ROOT = Path(__file__).resolve().parents[1]


def test_xbts_requirements_include_shared_dotenv_loader_dependency():
    requirements = (ROOT / "requirements-xbts-oracle.txt").read_text(encoding="utf-8")
    assert "python-dotenv>=1.0.0" in requirements
    assert "websockets>=12,<17" in requirements


def test_private_env_reports_actionable_error_when_dotenv_is_missing(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("NESS_TEST_VALUE=present\n", encoding="utf-8")
    original_import = builtins.__import__

    def without_dotenv(name, *args, **kwargs):
        if name == "dotenv":
            raise ModuleNotFoundError("No module named 'dotenv'", name="dotenv")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", without_dotenv)
    with pytest.raises(RuntimeError, match="python_dotenv_missing.*requirements-xbts-oracle"):
        private_env.load_application_environment(env_file, environ={})
