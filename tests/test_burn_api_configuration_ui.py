from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]

def _env_values():
    values = {}
    for raw in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.split("#", 1)[0].strip()
    return values

def test_burn_api_sales_switch_is_explicit_and_fail_closed_in_example():
    values = _env_values()
    assert values["BURN_API_ENABLED"] == "0"
    assert values["BURN_API_MONTH_PRICE_USDT"] == "0.59"
    assert values["BURN_API_MONTH_DAYS"] == "30"
    assert values["BURN_API_MONTH_DAYS"] == "30"
    assert "BURN_API_KEY_PEPPER" not in values

def test_burn_api_hidden_one_time_credentials_are_not_forced_visible_by_css():
    css = (ROOT / "static/css/burn.css").read_text(encoding="utf-8")
    assert ".burn-api-card [hidden] { display: none !important; }" in css
    template = (ROOT / "templates/burn.html").read_text(encoding="utf-8")
    assert 'id="burn-api-issued-result" hidden' in template
    assert 'id="burn-api-recovery-result" hidden' in template
    assert 'id="burn-api-key-output"' in template
    assert 'id="burn-api-secret-output"' in template

def test_burn_api_management_actions_start_disabled_and_have_distinct_danger_zone():
    template = (ROOT / "templates/burn.html").read_text(encoding="utf-8")
    assert 'id="btn-burn-api-status" disabled' in template
    assert 'id="btn-burn-api-rotate" disabled' in template
    assert 'id="btn-burn-api-revoke" disabled' in template
    assert "Advanced actions" in template

def test_api_portal_explains_exact_operator_env_switch_and_price():
    env = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "BURN_API_ENABLED=0" in env
    assert "BURN_API_MONTH_PRICE_USDT=0.59" in env
    assert "BURN_API_KEY_PEPPER" in env
    assert "BURN_API_RATE_LIMIT_PEPPER" in env
    template = (ROOT / "templates/burn.html").read_text(encoding="utf-8")
    assert "BURN_API_ENABLED=1" in template
    assert "BURN_API_MONTH_PRICE_USDT" not in template
    assert "BURN_API_RATE_LIMIT_PEPPER" in template
    assert "project <code>.env</code>" in template
    assert "no second secrets file" in template
    assert 'class="burn-api-requirements" open' in template
    assert "The feature audit now uses the same readiness rules" in template


def test_catalog_returns_safe_operator_readiness_reasons(monkeypatch):
    import burn_public_api
    import config

    monkeypatch.setattr(config, "BURN_API_ENABLED", False)
    catalog = burn_public_api.public_catalog()
    assert catalog["available"] is False
    assert catalog["availability_reasons"] == ["sales_disabled"]

    monkeypatch.setattr(config, "BURN_API_ENABLED", True)
    monkeypatch.setattr(config, "BURN_API_KEY_PEPPER", "")
    monkeypatch.setattr(config, "BURN_API_MONTH_PRICE_USDT", "0")
    monkeypatch.setattr(config, "NCH_XPUB_ENABLED", True)
    monkeypatch.setattr(config, "NCH_ACCOUNT_XPUB", "xpub-test-account")
    monkeypatch.setattr(config, "NCH_XPUB_WALLET_ID", "privateness-treasury")
    monkeypatch.setattr(config, "NESS_EXPLORER_URLS", ["https://ness-explorer.example.test"])
    monkeypatch.setenv("NESS_XBTS_ORACLE_ENABLED", "1")
    monkeypatch.setenv("NESS_XBTS_PRICING_ACTIVATION_CONFIRMED", "1")
    monkeypatch.setattr(config, "BURN_API_MAX_DROP_MB", 2048)
    monkeypatch.setattr(config, "BURN_API_MONTHLY_BYTES_MB", 100)
    monkeypatch.delenv("MAX_CONTENT_LENGTH_MB", raising=False)
    catalog = burn_public_api.public_catalog()
    assert catalog["available"] is False
    assert set(catalog["availability_reasons"]) == {
        "key_pepper_missing", "rate_limit_pepper_missing_or_reused",
        "price_not_positive", "upload_limit_mismatch",
        "monthly_quota_below_drop_limit", "nch_price_unavailable",
    }


def test_catalog_keeps_nch_price_visible_while_sale_readiness_is_blocked(monkeypatch):
    import burn_public_api
    import config

    monkeypatch.setattr(config, "BURN_API_ENABLED", True)
    monkeypatch.setattr(config, "BURN_API_KEY_PEPPER", "")
    monkeypatch.setattr(config, "BURN_API_MONTH_PRICE_USDT", "20")
    monkeypatch.setattr(config, "NCH_XPUB_ENABLED", True)
    monkeypatch.setattr(config, "NCH_ACCOUNT_XPUB", "xpub-test-account")
    monkeypatch.setattr(config, "NCH_XPUB_WALLET_ID", "privateness-treasury")
    monkeypatch.setattr(config, "NESS_EXPLORER_URLS", ["https://ness-explorer.example.test"])
    monkeypatch.setenv("NESS_XBTS_ORACLE_ENABLED", "1")
    monkeypatch.setenv("NESS_XBTS_PRICING_ACTIVATION_CONFIRMED", "1")
    monkeypatch.setattr(
        "catalog_pricing.quote_catalog_prices",
        lambda product: {"quotes": {"month": {"status": "quoted", "amount_nch": "205400"}}},
    )

    catalog = burn_public_api.public_catalog()
    assert catalog["price_status"] == "quoted"
    assert catalog["price_nch"] == "205400"
    assert catalog["settlement_asset"] == "NCH"
    assert catalog["available"] is False
    assert "key_pepper_missing" in catalog["availability_reasons"]


def test_catalog_becomes_available_when_all_sale_prerequisites_are_met(monkeypatch):
    import burn_public_api
    import config

    monkeypatch.setattr(config, "BURN_API_ENABLED", True)
    monkeypatch.setattr(config, "BURN_API_KEY_PEPPER", "p" * 64)
    monkeypatch.setattr(config, "BURN_API_RATE_LIMIT_PEPPER", "r" * 64)
    monkeypatch.setattr(config, "BURN_API_MONTH_PRICE_USDT", "20")
    monkeypatch.setattr(config, "NCH_XPUB_ENABLED", True)
    monkeypatch.setattr(config, "NCH_ACCOUNT_XPUB", "xpub-test-account")
    monkeypatch.setattr(config, "NCH_XPUB_WALLET_ID", "privateness-treasury")
    monkeypatch.setattr(config, "NESS_EXPLORER_URLS", ["https://ness-explorer.example.test"])
    monkeypatch.setenv("NESS_XBTS_ORACLE_ENABLED", "1")
    monkeypatch.setenv("NESS_XBTS_PRICING_ACTIVATION_CONFIRMED", "1")
    monkeypatch.setattr("catalog_pricing.quote_catalog_prices", lambda product: {"quotes": {"month": {"status": "quoted", "amount_nch": "2050000"}}})
    monkeypatch.setattr(config, "BURN_API_MAX_DROP_MB", 1984)
    monkeypatch.setattr(config, "BURN_API_MONTHLY_BYTES_MB", 102400)
    monkeypatch.delenv("MAX_CONTENT_LENGTH_MB", raising=False)
    catalog = burn_public_api.public_catalog()
    assert catalog["available"] is True
    assert catalog["price_nch"] == "2050000"
    assert catalog["availability_reasons"] == []
    monkeypatch.setattr(config, "BURN_API_RATE_LIMIT_PEPPER", "p" * 64)
    catalog = burn_public_api.public_catalog()
    assert catalog["available"] is False
    assert "rate_limit_pepper_missing_or_reused" in catalog["availability_reasons"]


def test_checked_in_openapi_catalog_schema_matches_live_contract():
    import json
    import burn_public_api

    stored = json.loads((ROOT / "docs/NESS_BURN_PUBLIC_API_OPENAPI_3_1.json").read_text(encoding="utf-8"))
    live = burn_public_api._openapi_document()
    assert stored == live
    catalog_schema = live["components"]["schemas"]["BurnApiCatalog"]
    assert "availability_reasons" in catalog_schema["properties"]


def test_recovery_secret_and_bearer_key_have_separate_issue_panels():
    template = (ROOT / "templates/burn.html").read_text(encoding="utf-8")
    js = (ROOT / "static/js/burn.js").read_text(encoding="utf-8")
    assert template.index('id="burn-api-recovery-result"') < template.index('id="burn-api-purchase-panel"')
    assert 'id="burn-api-issued-result" hidden' in template
    assert 'id="burn-api-key-credential" hidden' in template
    assert '$("#burn-api-recovery-result").prop("hidden", false)' in js
    assert '$("#burn-api-issued-result").prop("hidden", !(data.api_key || data.keys_preserved))' in js


def test_burn_api_code_and_preflight_defaults_are_fail_closed():
    config = (ROOT / "config.py").read_text(encoding="utf-8")
    preflight = (ROOT / "scripts/production_preflight.py").read_text(encoding="utf-8")
    assert 'BURN_API_ENABLED = _env_bool("BURN_API_ENABLED", False)' in config
    assert 'burn_api_enabled = _bool(env.get("BURN_API_ENABLED"), False)' in preflight


def test_api_management_rotation_requires_fresh_active_license_check():
    js = (ROOT / "static/js/burn.js").read_text(encoding="utf-8")
    assert 'let burnApiLicenseIsActive = false;' in js
    assert '$("#btn-burn-api-rotate").prop("disabled", !ready || !burnApiLicenseIsActive || burnApiManagementBusy);' in js
    assert 'burnApiLicenseIsActive = data.status === "active" && Number.isFinite(expiryMs) && expiryMs > Date.now();' in js
    assert 'burnApiLicenseIsActive = false;' in js


def test_api_one_time_credentials_are_cleared_before_new_intent_and_after_revocation():
    js = (ROOT / "static/js/burn.js").read_text(encoding="utf-8")
    assert 'const burnApiClearOneTimeCredentials = () =>' in js
    assert '$("#burn-api-secret-output, #burn-api-key-output").val("");' in js
    assert 'burnApiClearOneTimeCredentials();' in js
    assert 'Sensitive credentials were cleared from this page.' in js


def test_api_management_actions_are_serialized_and_stale_keys_hidden_during_rotation():
    js = (ROOT / "static/js/burn.js").read_text(encoding="utf-8")
    assert "let burnApiManagementBusy = false;" in js
    assert 'if (burnApiManagementBusy) return;' in js
    assert '$("#burn-api-license-id, #burn-api-license-secret").prop("disabled", burnApiManagementBusy);' in js
    assert '$("#burn-api-key-output, #burn-api-secret-output").val("");' in js
    assert 'burnApiManagementBusy = false;' in js


def test_successful_payment_verification_unlocks_rotation_from_authoritative_expiry():
    js = (ROOT / "static/js/burn.js").read_text(encoding="utf-8")
    assert "const verifiedExpiry = data.expires_at ? Date.parse(data.expires_at) : NaN;" in js
    assert "burnApiLicenseIsActive = Number.isFinite(verifiedExpiry) && verifiedExpiry > Date.now();" in js
    assert 'burnApiUpdateManagementControls();' in js


def test_developer_platform_ui_explains_webhook_switch_and_sandbox_isolation():
    template = (ROOT / "templates/burn.html").read_text(encoding="utf-8")
    js = (ROOT / "static/js/burn.js").read_text(encoding="utf-8")
    assert 'data-webhooks-enabled=' in template
    assert 'const burnApiWebhooksEnabled = $("#burn-api-card").attr("data-webhooks-enabled") === "1";' in js
    assert '"#btn-burn-api-webhook-create").prop("disabled", !ready || !burnApiWebhooksEnabled || burnApiManagementBusy);' in js
    assert 'No NCH payment, paid license, real file upload or production Burn storage' in template


def test_openapi_is_generated_from_live_developer_platform_contract():
    import json
    import burn_public_api

    stored = json.loads((ROOT / "docs/NESS_BURN_PUBLIC_API_OPENAPI_3_1.json").read_text(encoding="utf-8"))
    assert stored == burn_public_api._openapi_document()
    assert "/api/burn/api/webhooks" in stored["paths"]
    assert "/api/v1/burn/sandbox/session" in stored["paths"]


def test_developer_platform_secondary_sections_are_collapsed_disclosures():
    template = (ROOT / "templates/burn.html").read_text(encoding="utf-8")
    css = (ROOT / "static/css/burn.css").read_text(encoding="utf-8")

    for section_class, heading_id in (
        ("burn-api-management", "burn-api-management-heading"),
        ("burn-api-analytics", "burn-api-analytics-heading"),
        ("burn-api-webhooks", "burn-api-webhooks-heading"),
        ("burn-api-sandbox", "burn-api-sandbox-heading"),
    ):
        match = re.search(
            rf'<details class="burn-api-disclosure burn-api-panel {section_class}">(.*?)</details>',
            template,
            re.S,
        )
        assert match, f"{section_class} must be a native disclosure section"
        block = match.group(1)
        assert block.lstrip().startswith('<summary class="burn-api-disclosure-summary">')
        assert f'id="{heading_id}"' in block
        assert ' open' not in match.group(0).split(">", 1)[0]

    # The purchase path stays visible; only secondary workspaces are folded away.
    assert '<section class="burn-api-panel burn-api-purchase"' in template
    assert 'id="btn-burn-api-intent"' in template
    assert ".burn-api-disclosure-summary:focus-visible" in css
    assert "@media (prefers-reduced-motion: reduce)" in css


def test_developer_platform_limits_and_operator_requirements_are_progressively_disclosed():
    template = (ROOT / "templates/burn.html").read_text(encoding="utf-8")
    assert '<details class="burn-api-disclosure burn-api-plan-details">' in template
    assert '<details class="burn-api-requirements" open>' in template
    assert "View setup requirements" in template
    assert 'id="burn-api-facts"' in template
    assert 'BURN_API_RATE_LIMIT_PEPPER' in template


def test_developer_platform_disclosures_keep_existing_runtime_hooks_and_unique_ids():
    template = (ROOT / "templates/burn.html").read_text(encoding="utf-8")
    ids = re.findall(r'\bid="([^"]+)"', template)
    assert len(ids) == len(set(ids)), "Burn template must not introduce duplicate DOM IDs"
    for hook_id in (
        "burn-api-card",
        "btn-burn-api-status",
        "btn-burn-api-load-analytics",
        "btn-burn-api-webhook-create",
        "btn-burn-api-webhook-refresh",
        "btn-burn-api-sandbox-session",
        "btn-revoke-burn-api-sandbox-key",
        "burn-api-status-output",
    ):
        assert f'id="{hook_id}"' in template


def test_developer_platform_styles_are_mobile_friendly_without_forced_open_panels():
    template = (ROOT / "templates/burn.html").read_text(encoding="utf-8")
    css = (ROOT / "static/css/burn.css").read_text(encoding="utf-8")
    assert '/static/css/burn.css?v=7' in template
    assert "@media (max-width: 560px)" in css
    assert ".burn-api-disclosure-summary" in css
    assert "details[open]" in css


def test_webhook_event_selector_matches_fieldset_dom_id():
    template = (ROOT / "templates/burn.html").read_text(encoding="utf-8")
    js = (ROOT / "static/js/burn.js").read_text(encoding="utf-8")
    assert '<fieldset class="burn-api-webhook-events" id="burn-api-webhook-events">' in template
    assert '$("#burn-api-webhook-events input:checked")' in js
