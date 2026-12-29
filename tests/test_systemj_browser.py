"""Playwright E2E tests for SystemJ customer preview & SaaS admin dashboard."""

from __future__ import annotations

import json
import threading
import os
from pathlib import Path

import pytest
from werkzeug.serving import make_server

from app import create_app

ROOT = Path(__file__).resolve().parent.parent
TEST_PW = "StrongOwnerPass!2026"
SHOTS = ROOT / "output" / "screenshots"


class _Server:
    def __init__(self, flask_app):
        self.server = make_server("127.0.0.1", 0, flask_app, threaded=True)
        self.port = self.server.server_port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def __enter__(self) -> "_Server":
        self.thread.start()
        return self

    def __exit__(self, *args) -> None:
        self.server.shutdown()
        self.thread.join(timeout=5)


@pytest.fixture
def live_systemj(tmp_path: Path):
    flask_app = create_app(
        {
            "ADMIN_PASSWORD": TEST_PW,
            "PUBLIC_URL": "https://systemj-mallick-jewellers-amta.vercel.app",
            "LOCAL_DB": str(tmp_path / "browser.sqlite3"),
            "CAMPAIGN_ID": "browser-test",
            "VERCEL": None,
            "UPSTASH_REDIS_REST_URL": None,
            "UPSTASH_REDIS_REST_TOKEN": None,
            "COOKIE_SECURE": "false",
            "RATE_LIMIT_PREVIEW_MAX": "200",
            "RATE_LIMIT_EVENT_MAX": "200",
            "RATE_LIMIT_LOGIN_MAX": "50",
        }
    )

    @flask_app.get("/__fixture__/google-review")
    def fixture_google():
        return "<html><body><h1>Fixture Google Review</h1></body></html>"

    with _Server(flask_app) as srv:
        fixture_url = (
            f"{srv.url}/__fixture__/google-review"
            "#lrd=0x3a02837934df5729:0x767a026ad910f4cb,3,,,,"
        )
        flask_app.extensions["brand"]["review_url"] = fixture_url
        yield srv, fixture_url


@pytest.fixture(scope="module")
def browser():
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as p:
        try:
            b = p.chromium.launch(headless=True, executable_path=os.getenv("CHROMIUM_PATH"))
        except Exception as exc:
            pytest.skip(f"Chromium unavailable: {exc}")
        yield b
        b.close()


def _admin_login_and_activate(page, base_url: str) -> None:
    page.goto(f"{base_url}/admin", wait_until="networkidle")
    page.locator("#password").fill(TEST_PW)
    page.locator('button[type="submit"]').click()
    page.locator("#power-toggle-btn").wait_for(state="visible")
    if page.locator("#power-toggle-btn").get_attribute("data-next") == "on":
        page.locator("#power-toggle-btn").click()
        page.wait_for_function("() => document.getElementById('power-toggle-btn').dataset.next === 'off'")


def test_admin_flow_metrics_qr_inventory_and_responsiveness(live_systemj, browser) -> None:
    srv, _ = live_systemj
    SHOTS.mkdir(parents=True, exist_ok=True)
    ctx = browser.new_context(viewport={"width": 1280, "height": 840})
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

    _admin_login_and_activate(page, srv.url)
    assert page.locator("#qr-img").is_visible()
    assert page.locator("#download-png-btn").is_visible()
    assert page.locator("#download-svg-btn").is_visible()
    assert page.locator("#customer-url-input").input_value() == "https://systemj-mallick-jewellers-amta.vercel.app/r"

    assert page.locator("#exhausted-banner").is_hidden()
    page.locator(".promotions summary").click()
    assert page.locator(".promo-list article").count() == 170
    page.locator("#promo-search").fill("amta-copy-170")
    assert page.locator(".promo-list article:visible").count() == 1
    page.locator(".promotions summary").click()

    # Add a custom neutral starter from UI
    page.locator("#new-en").fill("I stopped by Mallick Jewellers while visiting Amta.")
    page.locator("#new-bn").fill("আমি আমতায় এসে মল্লিক জুয়েলার্সে এসেছিলাম।")
    page.locator('#add-starter-form button[type="submit"]').click()
    page.locator("#add-msg.is-ok").wait_for(state="visible")

    # Save desktop screenshot
    page.screenshot(path=str(SHOTS / "admin-desktop-1280.png"), full_page=True)

    # Check mobile width has zero horizontal overflow
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("() => document.documentElement.scrollWidth > window.innerWidth") is False
    page.screenshot(path=str(SHOTS / "admin-mobile-390.png"), full_page=True)

    # Logout ends session cleanly
    page.locator('form[action="/admin/logout"] button').click()
    page.wait_for_url(lambda u: "/admin/login" in u)
    assert errors == [], f"Unexpected browser/CSP errors: {errors}"
    ctx.close()


@pytest.mark.parametrize("width,height", [(320, 568), (375, 667), (390, 844), (1920, 1080)])
def test_customer_responsive_above_fold_cta(live_systemj, browser, width: int, height: int) -> None:
    srv, _ = live_systemj
    SHOTS.mkdir(parents=True, exist_ok=True)
    ctx_adm = browser.new_context()
    p_adm = ctx_adm.new_page()
    _admin_login_and_activate(p_adm, srv.url)
    ctx_adm.close()

    ctx = browser.new_context(viewport={"width": width, "height": height}, locale="en-IN")
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

    page.goto(f"{srv.url}/r", wait_until="networkidle")
    page.wait_for_function("() => !document.getElementById('draft-text').disabled")

    assert page.evaluate("() => document.documentElement.scrollWidth > window.innerWidth") is False
    assert page.locator("#draft-text").input_value() == ""
    assert page.locator("#copy-btn").is_disabled()

    # Primary Copy & Continue CTA visible above the fold on 375x667, 390x844, 1920x1080
    if height >= 640:
        box = page.locator("#copy-btn").bounding_box()
        assert box is not None and (box["y"] + box["height"]) <= height

    if width == 390:
        page.screenshot(path=str(SHOTS / "customer-en-390.png"))

    assert errors == [], f"Unexpected customer browser errors: {errors}"
    ctx.close()


def test_customer_bengali_refresh_edit_clipboard_success_and_failure(live_systemj, browser) -> None:
    srv, fixture_url = live_systemj
    SHOTS.mkdir(parents=True, exist_ok=True)
    ctx_adm = browser.new_context()
    p_adm = ctx_adm.new_page()
    _admin_login_and_activate(p_adm, srv.url)
    p_adm.locator("#new-en").fill("My visit to Mallick Jewellers in Amta.")
    p_adm.locator("#new-bn").fill("আমতায় মল্লিক জুয়েলার্সে আমার অভিজ্ঞতা।")
    p_adm.locator('#add-starter-form button[type="submit"]').click()
    p_adm.locator("#add-msg.is-ok").wait_for(state="visible")
    ctx_adm.close()

    # 1. Bengali detection + refresh persistence + language switch + real clipboard copy & redirect
    ctx = browser.new_context(
        viewport={"width": 320, "height": 568},
        locale="bn-IN",
        permissions=["clipboard-read", "clipboard-write"],
    )
    page = ctx.new_page()
    page.goto(f"{srv.url}/r", wait_until="networkidle")
    page.wait_for_function("() => !document.getElementById('draft-text').disabled")

    assert page.locator("html").get_attribute("lang") == "bn"
    bn_starter = page.locator("#draft-text").input_value()
    assert "মল্লিক জুয়েলার্স" in bn_starter
    page.screenshot(path=str(SHOTS / "customer-bn-320.png"))

    # Toggle BN -> EN translates the same bilingual starter
    page.locator("#lang-toggle").click()
    assert page.locator("html").get_attribute("lang") == "en"
    assert page.locator("#page-title").inner_text() == "Share your review"
    assert page.locator("#draft-text").input_value() != bn_starter
    assert "Amta" in page.locator("#draft-text").input_value()

    # Edit text & refresh — edits persist without consuming another starter
    custom = bn_starter + " Very clear display."
    page.locator("#draft-text").fill(custom)
    page.reload(wait_until="networkidle")
    page.wait_for_function("() => !document.getElementById('draft-text').disabled")
    assert page.locator("#draft-text").input_value() == custom

    # Copy & Continue writes exact edited text and navigates through /go preserving #lrd fragment
    page.locator("#copy-btn").click()
    page.wait_for_url(lambda u: "__fixture__/google-review" in u, timeout=5000)
    assert page.url == fixture_url
    assert page.evaluate("() => navigator.clipboard.readText()") == custom
    ctx.close()

    # 2. Clipboard failure keeps preview visible, selects text, shows instructions, NEVER redirects
    ctx_fail = browser.new_context(viewport={"width": 390, "height": 844}, locale="en-IN")
    p_fail = ctx_fail.new_page()
    p_fail.add_init_script(
        """(() => {
            if (window.Clipboard && Clipboard.prototype) {
                Clipboard.prototype.writeText = async () => { throw new Error('denied'); };
            }
        })();"""
    )
    p_fail.goto(f"{srv.url}/r", wait_until="networkidle")
    p_fail.wait_for_function("() => !document.getElementById('draft-text').disabled")
    val = p_fail.locator("#draft-text").input_value() + " Edited."
    p_fail.locator("#draft-text").fill(val)
    p_fail.locator("#copy-btn").click()

    p_fail.locator("#notice-banner.is-error").wait_for(state="visible")
    assert p_fail.url.startswith(srv.url + "/r")
    assert p_fail.locator("#draft-text").input_value() == val
    sel_len = p_fail.evaluate(
        "() => { const t = document.getElementById('draft-text'); return t.selectionEnd - t.selectionStart; }"
    )
    assert sel_len == len(val)
    assert p_fail.locator("#direct-link").inner_text() == "Continue to Google"
    ctx_fail.close()
