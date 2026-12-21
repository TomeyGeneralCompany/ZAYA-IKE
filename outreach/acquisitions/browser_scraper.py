"""Optional real-browser (Playwright / Chromium) brokerage page renderer with automatic graceful fallback.

Renders JavaScript-heavy business brokerage & real estate pages (BizBuySell, BizQuest, LoopNet,
Crexi) when Playwright + a local Chromium/Chrome browser is installed, extracting full visible DOM
text, links, and embedded broker contact forms. Never crashes if Playwright is unavailable.
"""

from __future__ import annotations

import os
import shutil
from typing import Any

from core.logbook import get_logger

log = get_logger(__name__)


def browser_available() -> bool:
    """Return True if playwright is importable in this runtime."""
    try:
        import playwright.sync_api  # noqa: F401
        return True
    except Exception:
        return False


def _system_browser_executable() -> str | None:
    for cand in (
        os.environ.get("ACQ_BROWSER_PATH", "").strip(),
        shutil.which("chromium"),
        shutil.which("chromium-browser"),
        shutil.which("google-chrome"),
        shutil.which("microsoft-edge"),
        "/usr/bin/chromium",
        "/usr/bin/google-chrome",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    ):
        if cand and os.path.isfile(cand):
            return cand
    return None


def fetch_rendered_html(url: str, *, timeout_ms: int = 18000) -> dict[str, Any] | None:
    """Fetch fully rendered HTML + visible text from a JS-heavy brokerage listing URL."""
    if not browser_available():
        return None
    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        return None

    exe = _system_browser_executable()
    try:
        with sync_playwright() as p:
            launch_kwargs: dict[str, Any] = {
                "headless": True,
                "args": ["--disable-blink-features=AutomationControlled", "--no-sandbox"],
            }
            if exe:
                launch_kwargs["executable_path"] = exe
            browser = p.chromium.launch(**launch_kwargs)
            try:
                ctx = browser.new_context(
                    user_agent=(
                        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                    ),
                    viewport={"width": 1366, "height": 900},
                )
                page = ctx.new_page()
                page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                page.wait_for_timeout(1800)
                raw_html = page.content()
                title = page.title() or ""
                visible_text = page.inner_text("body") if page.locator("body").count() else ""
                has_form = page.locator("form").count() > 0
                return {
                    "html": raw_html,
                    "title": title.strip(),
                    "text": visible_text.strip(),
                    "has_form": has_form,
                    "final_url": page.url,
                }
            finally:
                browser.close()
    except Exception as exc:
        log.debug("Headless browser render skipped for %s: %s", url, exc)
        return None
