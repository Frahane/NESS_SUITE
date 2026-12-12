from __future__ import annotations

from scripts.ness_feature_audit import audit
from burn_api_readiness import evaluate_burn_api_readiness


def _ready_settings():
    return {
        "BURN_API_ENABLED": "1",
        "BURN_API_MONTH_PRICE_USDT": "20",
        "BURN_API_MONTH_DAYS": "30",
        "BURN_API_KEY_PEPPER": "K" * 64,
        "BURN_API_RATE_LIMIT_PEPPER": "R" * 64,
        "BURN_API_MONTHLY_BYTES_MB": "102400",
        "BURN_API_MAX_DROP_MB": "1984",
        "MAX_CONTENT_LENGTH_MB": "2048",
        "BURN_MAX_MB_MONTH": "51200",
        "NESS_XBTS_ORACLE_ENABLED": "1",
        "NESS_XBTS_PRICING_ACTIVATION_CONFIRMED": "1",
        "NCH_XPUB_ENABLED": "1",
        "NCH_ACCOUNT_XPUB": "xpub-test-account",
        "NCH_XPUB_WALLET_ID": "privateness-treasury",
        "NESS_EXPLORER_URLS": "https://ness-explorer.example.test",
    }


def test_burn_api_readiness_is_complete_for_valid_static_checkout_configuration():
    result = evaluate_burn_api_readiness(_ready_settings(), month_plan_max_size_mb=51200)
    assert result == {"enabled": True, "ready": True, "blockers": []}


def test_burn_api_switch_alone_does_not_open_sales_and_returns_all_blockers():
    result = evaluate_burn_api_readiness({
        "BURN_API_ENABLED": "1",
        "MAX_CONTENT_LENGTH_MB": "64",
        "BURN_API_MAX_DROP_MB": "1984",
        "BURN_API_MONTHLY_BYTES_MB": "0",
    })
    assert result["ready"] is False
    assert {
        "key_pepper_missing",
        "rate_limit_pepper_missing_or_reused",
        "price_not_positive",
        "pricing_oracle_disabled",
        "pricing_activation_unconfirmed",
        "upload_limit_mismatch",
        "monthly_quota_below_drop_limit",
        "treasury_xpub_missing",
    }.issubset(set(result["blockers"]))


def test_burn_api_reused_peppers_are_rejected_even_when_both_are_long_enough():
    settings = _ready_settings()
    settings["BURN_API_RATE_LIMIT_PEPPER"] = settings["BURN_API_KEY_PEPPER"]
    result = evaluate_burn_api_readiness(settings)
    assert "rate_limit_pepper_missing_or_reused" in result["blockers"]
    assert result["ready"] is False


def test_burn_api_dotenv_peppers_are_independent_of_unrelated_private_env_errors():
    settings = _ready_settings() | {"NESS_PRIVATE_ENV_ERROR": "private_env_permissions_invalid"}
    result = evaluate_burn_api_readiness(settings)
    assert result["blockers"] == []
    assert result["ready"] is True


def test_feature_audit_uses_the_same_burn_api_readiness_gate():
    settings = _ready_settings()
    settings["BURN_API_RATE_LIMIT_PEPPER"] = settings["BURN_API_KEY_PEPPER"]
    settings["NCH_XPUB_ENABLED"] = "0"
    settings["NCH_PAYMENT_ADDRESS"] = ""

    # audit() may probe unrelated features; only the Burn row is asserted.
    report = audit(settings)
    burn = next(item for item in report["features"] if item["feature"] == "Burn Developer API")
    expected = evaluate_burn_api_readiness(settings, month_plan_max_size_mb=51200)
    assert burn["status"] == "BLOCKED"
    assert burn["availability_reasons"] == expected["blockers"]
    assert "rate_limit_pepper_missing_or_reused" in burn["detail"]
    assert "treasury_address_missing" in burn["availability_reasons"]


def test_burn_api_readiness_rejects_explorer_urls_that_are_not_origins():
    settings = _ready_settings()
    settings["NESS_EXPLORER_URLS"] = "https://ness-explorer.example.test/api/v1"
    result = evaluate_burn_api_readiness(settings)
    assert "chain_explorer_https_invalid" in result["blockers"]
    assert result["ready"] is False


def test_burn_api_readiness_works_with_both_peppers_in_project_dotenv_only(tmp_path):
    from private_env import load_application_environment

    settings = _ready_settings()
    project = tmp_path / "NESS_SUITE" / ".env"
    project.parent.mkdir()
    settings["NESS_PRIVATE_ENV_FILE"] = "/this/path/does/not/exist"
    project.write_text(
        "\n".join(f"{key}={value}" for key, value in settings.items()) + "\n",
        encoding="utf-8",
    )
    runtime = {}
    load_application_environment(project, environ=runtime)

    assert runtime["NESS_PRIVATE_ENV_ERROR"] == "private_env_file_invalid"
    assert runtime["BURN_API_KEY_PEPPER"] == settings["BURN_API_KEY_PEPPER"]
    assert runtime["BURN_API_RATE_LIMIT_PEPPER"] == settings["BURN_API_RATE_LIMIT_PEPPER"]
    result = evaluate_burn_api_readiness(runtime, month_plan_max_size_mb=51200)
    assert result == {"enabled": True, "ready": True, "blockers": []}
