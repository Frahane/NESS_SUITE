from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_all_service_pages_link_to_the_nch_market_with_the_console_xbts_logo():
    pages = (
        "index.html", "burn.html", "storage.html", "ssh.html",
        "wormhole.html", "wormhole_dpo.html", "wormhole_offline.html", "voip.html",
        "suite.html", "invoice.html",
    )
    for page in pages:
        text = (ROOT / "templates" / page).read_text(encoding="utf-8")
        assert "partials/_xbts-market-link.html" in text
        assert "xbts-market-link.css" in text
    partial = (ROOT / "templates" / "partials" / "_xbts-market-link.html").read_text(encoding="utf-8")
    assert "/static/img/logos/xbts.png" in partial
    assert "https://ex.xbts.io/market/XBTSX.NCH_USDT" in partial
    assert "Already hold NCH? Pay directly" in partial


def test_burn_api_monthly_nch_amount_uses_positive_green_treatment():
    css = (ROOT / "static/css/burn.css").read_text(encoding="utf-8")
    assert ".burn-api-price {" in css
    rule = css.split(".burn-api-price {", 1)[1].split("}", 1)[0]
    assert "var(--success" in rule


def test_group_creation_makes_capacity_a_primary_required_choice():
    html = (ROOT / "templates/voip.html").read_text(encoding="utf-8")
    js = (ROOT / "static/js/voip-conferences.js").read_text(encoding="utf-8")
    assert "conference-capacity-options" in html
    assert 'aria-required="true"' in html
    assert 'name="conference-capacity"' in html
    assert "input[name=\"conference-capacity\"]:checked" in js
    assert html.index("conference-capacity-options") < html.index('id="conference-create-button"')
    optional = html.split('<details class="conference-optional-settings">', 1)[1].split("</details>", 1)[0]
    assert "Room name" in optional
    assert "conference-capacity" not in optional


def test_group_report_feature_is_not_present_in_the_user_interface():
    html = (ROOT / "templates/voip.html").read_text(encoding="utf-8")
    js = (ROOT / "static/js/voip-conferences.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/voip-conferences.css").read_text(encoding="utf-8")
    assert "conference-report-panel" not in html
    assert "conference-moderation-reports" not in html
    assert "conference-report-form" not in css
    assert "Submit report" not in html
    assert "refreshReports" not in js
    assert "submitReport" not in js
    assert 'actionButton("Report"' not in js
