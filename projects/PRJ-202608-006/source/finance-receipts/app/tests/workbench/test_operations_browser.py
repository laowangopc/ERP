"""FC-OPS-009: real Chromium over a loopback synthetic core at 1280/390px."""
import pytest
from playwright.sync_api import sync_playwright, expect

from browser_support import server


@pytest.mark.parametrize("width", [1280, 390])
def test_ops009_operations_real_browser(tmp_path, width):
    with server(tmp_path / "server") as (url, _info), sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": width, "height": 1000})
        context.tracing.start(screenshots=True, snapshots=True)
        page = context.new_page()
        errors, requests = [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("request", lambda request: requests.append(request.url))
        try:
            page.goto(url + "/login")
            page.get_by_label("用户名").fill("admin")
            page.get_by_label("密码", exact=True).fill("correct")
            page.get_by_role("button", name="登录", exact=True).click()
            page.get_by_role("link", name="运行与备份", exact=True).click()
            expect(page.get_by_role("heading", name="运行与备份", exact=True)).to_be_visible()
            expect(page.get_by_role("button", name="立即备份", exact=True)).to_be_disabled()
            assert page.get_by_role("button", name="立即备份", exact=True).evaluate("el => Number(getComputedStyle(el).opacity)") <= .55
            expect(page.get_by_label("管理员密码", exact=True)).to_be_disabled()
            expect(page.get_by_text("尚无备份记录", exact=True)).to_be_visible()
            nav = page.get_by_role("navigation", name="主要导航")
            expect(nav.get_by_role("link")).to_have_count(5)
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            assert not errors
            assert all(request.startswith(url + "/") for request in requests)
            response = page.request.get(url + "/operations")
            assert response.headers["cache-control"] == "no-store"
            assert response.headers["referrer-policy"] == "no-referrer"
            page.screenshot(path=str(tmp_path / f"operations-{width}.png"), full_page=True)
        finally:
            context.tracing.stop(path=str(tmp_path / "operations-trace.zip"))
            context.close()
            browser.close()
