"""Contract for the Android drawer paint defect isolated on device (border + radius on repeated controls)."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
CSS = (ROOT / "static/css/suite-nav.css").read_text(encoding="utf-8")
BLOCK = CSS[CSS.index("Drawer control paint hardening"): ]
CONTROLS = (".suite-link", ".suite-drawer-theme", ".ness-suite-tools button", ".suite-badge")


class DrawerPaintContract(unittest.TestCase):
    def test_controls_have_no_border_combined_with_radius(self):
        rule = re.search(r"((?:html \.suite-drawer [^,{]+,\s*)+html \.suite-drawer \.suite-badge)\s*\{\s*border:\s*0;\s*\}", BLOCK)
        self.assertIsNotNone(rule, "the border-removal rule for the drawer controls is missing")
        for control in CONTROLS:
            self.assertIn("html .suite-drawer " + control, rule.group(1))

    def test_override_outranks_every_earlier_border_rule(self):
        # Later stylesheets (ness-suite-runtime.css) use `.suite-drawer .ness-suite-tools button` (0,2,1);
        # the override must not depend on load order, so it carries an extra `html` type selector.
        self.assertNotRegex(BLOCK, r"(?m)^\.suite-drawer ")
        self.assertIn("html .suite-drawer .ness-suite-tools button", BLOCK)

    def test_icon_tiles_and_accessibility_focus_are_preserved(self):
        self.assertIn(".suite-icon-tile", CSS)
        self.assertRegex(CSS, r"\.suite-icon-tile\s*\{[^}]*border:\s*1px")
        self.assertIn(".suite-link:focus-visible", CSS)
        self.assertIn(".suite-drawer-theme:focus-visible", CSS)
        self.assertNotRegex(BLOCK, r"html \.suite-drawer \*\s*\{[^}]*border-radius\s*:")

    def test_tint_replaces_the_hairline_in_both_themes(self):
        self.assertIn('html[data-theme="light"] .suite-drawer { --suite-control-bg', BLOCK)
        self.assertIn("html .suite-drawer { --suite-control-bg", BLOCK)
        for hover in (".suite-link-ext:hover", ".suite-drawer-theme:hover", ".ness-suite-tools button:hover"):
            self.assertIn("html .suite-drawer " + hover, BLOCK)

    def test_mobile_link_padding_preserves_compact_geometry(self):
        mobile = re.search(r"@media \(max-width: 520px\) \{\s*html \.suite-drawer \.suite-link \{ padding: 12px 13px; \}\s*\}", BLOCK)
        self.assertIsNotNone(mobile, "mobile padding must compensate for the removed border")

    def test_archived_diagnostic_targets_the_actual_icon_tile_border(self):
        diagnostic = (ROOT / "docs/diagnostics/ness-diag.js").read_text(encoding="utf-8")
        self.assertIn(".suite-drawer .suite-icon-tile{border-width:0!important}", diagnostic)
        self.assertNotIn(".suite-drawer .suite-nav-icon{border-width:0!important}", diagnostic)

    def test_every_template_loads_the_new_stylesheet_version(self):
        for template in (ROOT / "templates").glob("*.html"):
            self.assertIn("/static/css/suite-nav.css?v=8", template.read_text(encoding="utf-8"), template.name)


if __name__ == "__main__":
    unittest.main()
