"""Regression checks that Outreach & Prospects screens match El Grande's dashboard layout and theme."""
from pathlib import Path
import unittest

from webui import theme

WEBUI_DIR = Path(__file__).resolve().parent.parent / "webui"
LEGACY_DARK_COLORS = ("#101512", "#164c48", "#1a2521", "#0f1917", "#111a16", "#23322c")


class OutreachThemeTests(unittest.TestCase):
    def test_shared_theme_matches_el_grande_dashboard_shell(self):
        for token in ("#000000", "#00beb6", "#00a9a2", "#008f8b", "#c9031e", ".dashboard-layout", ".sidebar-brand"):
            self.assertIn(token, theme.EL_GRANDE_CSS)
        shell = theme.shell_open("prospects", "Business prospects")
        self.assertIn("dashboard-layout", shell)
        self.assertIn("sidebar-brand", shell)
        self.assertIn("/brand/logo.png", shell)
        self.assertIn("<strong>EL GRANDE</strong>", shell)
        self.assertIn('href="/prospects" class="active"', shell)

    def test_static_webui_pages_use_el_grande_sidebar_shell_and_drop_legacy_dark_styles(self):
        for name in ("outreach.html", "index.html", "terminal.html"):
            content = (WEBUI_DIR / name).read_text(encoding="utf-8")
            self.assertIn("/el-grande-theme.css", content, name)
            self.assertIn("dashboard-layout", content, name)
            self.assertIn("/brand/logo.png", content, name)
            self.assertIn("#000000", content, name)
            self.assertIn("EL GRANDE", content, name)
            for legacy in LEGACY_DARK_COLORS:
                self.assertNotIn(legacy, content, f"{name} still contains {legacy}")

    def test_python_webui_modules_use_el_grande_shell_and_drop_legacy_dark_styles(self):
        for name in ("prospects.py", "dialer.py"):
            content = (WEBUI_DIR / name).read_text(encoding="utf-8")
            self.assertIn("webui.theme", content, name)
            self.assertIn("shell_open", content, name)
            self.assertIn("#000000", content, name)
            for legacy in LEGACY_DARK_COLORS:
                self.assertNotIn(legacy, content, f"{name} still contains {legacy}")


if __name__ == "__main__":
    unittest.main()
