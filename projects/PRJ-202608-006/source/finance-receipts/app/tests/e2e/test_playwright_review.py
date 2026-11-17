"""Real Chromium, test-owned dynamic listener and native user forms."""
from pathlib import Path
import pytest
from playwright.sync_api import sync_playwright, expect
from browser_support import server
from support import FIELDS


@pytest.fixture
def browser_page(tmp_path):
    with server(tmp_path / "server") as (url, info), sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        context.tracing.start(screenshots=True, snapshots=True)
        page = context.new_page()
        page.on("dialog", lambda dialog: dialog.accept())
        yield page, url, info, tmp_path
        page.screenshot(path=str(tmp_path / "final.png"), full_page=True)
        context.tracing.stop(path=str(tmp_path / "trace.zip"))
        context.close()
        browser.close()


def sign_in(page, url, rid):
    page.goto(url + "/login")
    page.locator('[name="username"]').fill("admin")
    page.locator('[name="password"]').fill("correct")
    page.get_by_role("button").click()
    page.goto(url + f"/receipts/{rid}")
    expect(page.get_by_role("heading", name="复核票据信息")).to_be_visible()


def test_browser_partial_draft_native_save_confirmation_and_month_preview(browser_page):
    page, url, info, root = browser_page
    rid = info["receipt_id"]
    sign_in(page, url, rid)
    expect(page.locator('[name="document_kind"]')).to_have_value("")
    expect(page.locator('[name="total_yuan"]')).to_have_value("")
    expect(page.locator('[name="currency"]')).to_be_editable()
    # Save an incomplete candidate using native form submission; no guessing.
    previous_version = int(page.locator('[name="row_version"]').input_value())
    page.get_by_role("button", name="保存修改并重新复核").click()
    expect(page.locator('[name="row_version"]')).to_have_value(str(previous_version + 1))
    for key, value in FIELDS.items():
        if key == "schema_version":
            continue
        control = page.locator(f'[name="{key.replace("_fen","_yuan")}"]')
        if key in {"document_kind","currency","expense_category_candidate"}:
            control.select_option(value)
        elif key.endswith("_fen"):
            control.fill(f"{value//100}.{value%100:02d}")
        else:
            control.fill(str(value))
    page.get_by_role("button", name="保存修改并重新复核").click()
    page.get_by_role("link", name="进入确认页面").click()
    expect(page.locator('[name="archive_period"]')).to_have_value("")
    page.locator('[name="archive_period"]').fill("2026-08")
    page.locator('[name="confirm_password"]').fill("wrong")
    with page.expect_response(lambda response: response.request.method == "POST") as response:
        page.get_by_role("button", name="确认票据并按所选月份归档").click()
    assert response.value.status == 403
    page.goto(url + f"/receipts/{rid}/confirm")
    page.locator('[name="archive_period"]').fill("2026-08")
    page.locator('[name="confirm_password"]').fill("correct")
    page.get_by_role("button", name="确认票据并按所选月份归档").click()
    expect(page.get_by_text("已归档至 2026-08")).to_be_visible()
    preview = page.request.get(url + "/archive/2026-08/preview").json()
    assert preview["is_valid"] and preview["items"][0]["receipt_id"] == rid


def test_browser_session_csrf_stale_page_and_blocking_preview(browser_page):
    page, url, info, root = browser_page
    rid = info["receipt_id"]
    assert page.request.post(url + f"/receipts/{rid}/confirm", form={}).status == 401
    sign_in(page, url, rid)
    preview = page.request.get(url + "/archive/2026-08/preview").json()
    assert not preview["is_valid"] and any(item["code"] == "UNCONFIRMED" for item in preview["blockers"])
    form = {**{key: str(value) for key, value in FIELDS.items()}, "row_version": page.locator('[name="row_version"]').input_value(), "csrf_token": "forged", "confirm_password": "correct", "archive_intent": "archive", "archive_period": "2026-08"}
    assert page.request.post(url + f"/receipts/{rid}/confirm", form=form).status == 403
    form["csrf_token"] = page.locator('[name="csrf_token"]').input_value()
    assert page.request.post(url + f"/receipts/{rid}/edit", form=form, max_redirects=0).status == 303
    assert page.request.post(url + f"/receipts/{rid}/confirm", form=form).status == 409
    (root / "server/clock.txt").write_text("2000001801", encoding="utf-8")
    assert page.request.post(url + f"/receipts/{rid}/confirm", form=form).status == 401
    assert page.request.post(url + "/archive/2026-08/build", form=form).status == 401


@pytest.mark.parametrize("width", [1280, 390])
def test_browser_all_recognition_issues_readable_on_edit_and_confirmation(browser_page, width):
    page, url, info, root = browser_page
    page.set_viewport_size({"width": width, "height": 900})
    rid = info["receipt_id"]
    sign_in(page, url, rid)
    section = page.get_by_role("region", name="需核对的识别问题")
    expect(section).to_be_visible()
    issues = section.locator("[data-review-issue]")
    # Three absent fields each need one action, followed by missing issuer and
    # a kind conflict. Their original duplicate confidence facts remain stored.
    expect(issues).to_have_count(5)
    edit_text = issues.all_text_contents()
    assert all("下一步：" in item for item in edit_text)
    expect(section).to_contain_text("币种")
    expect(section).to_contain_text("总金额")
    expect(section).to_contain_text("开票方")
    expect(section).to_contain_text("不代表你保存后的信息仍有错误")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.screenshot(path=str(root / f"issues-edit-{width}.png"), full_page=True)
    page.get_by_role("link", name="进入确认页面").click()
    expect(page.get_by_role("heading", name="确认票据信息")).to_be_visible()
    confirmation = page.get_by_role("region", name="需核对的识别问题")
    expect(confirmation.locator("[data-review-issue]")).to_have_count(5)
    assert confirmation.locator("[data-review-issue]").all_text_contents() == edit_text
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.screenshot(path=str(root / f"issues-confirm-{width}.png"), full_page=True)


@pytest.mark.parametrize("width", [1280, 390])
def test_rui06_legacy_score_reminders_are_separate_and_readable(browser_page, width):
    """Read a legacy persisted candidate; no model or production data involved."""
    import json
    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from finance_receipts.persistence.database import create_engine_for_root
    from finance_receipts.persistence.models import FieldCandidate

    page, url, info, root = browser_page
    rid = info["receipt_id"]
    engine = create_engine_for_root(root / "server" / "data")
    try:
        with Session(engine) as session:
            candidate = session.scalar(select(FieldCandidate).where(FieldCandidate.receipt_id == rid))
            metadata = json.loads(candidate.confidence_json)
            metadata["field_confidence"].pop("issue_date", None)
            metadata["validation_errors"].extend([
                "critical_confidence_below_0.90:issue_date",
                "ocr_page_confidence_below_0.90:1",
            ])
            candidate.confidence_json = json.dumps(metadata)
            session.commit()
    finally:
        engine.dispose()
    page.set_viewport_size({"width": width, "height": 900})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    sign_in(page, url, rid)
    for name in ("edit", "confirm"):
        if name == "confirm":
            page.get_by_role("link", name="进入确认页面").click()
        expect(page.locator("[data-review-issue]")).to_have_count(5)
        reminders = page.locator(".review-reminders")
        expect(reminders).to_be_visible()
        expect(reminders.locator("[data-review-notice]")).to_have_count(2)
        expect(reminders).to_contain_text("未提供评分")
        expect(reminders).not_to_contain_text("低于 90%")
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        page.screenshot(path=str(root / f"reminders-{name}-{width}.png"), full_page=True)
        reminders.locator("summary").click()
        expect(reminders.locator("[data-review-notice]").first).not_to_be_visible()
        reminders.locator("summary").click()
        expect(reminders.locator("[data-review-notice]").first).to_be_visible()
    assert not errors
