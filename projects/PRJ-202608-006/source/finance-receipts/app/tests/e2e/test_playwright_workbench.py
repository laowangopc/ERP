"""WB09 native delivery and TC-SEARCH-008 browser search over synthetic core truth."""
from hashlib import sha256
import json
import zipfile
from pathlib import Path
import pytest
from playwright.sync_api import sync_playwright, expect
from browser_support import server
from support import sample

@pytest.mark.parametrize("width",[1280,390])
def test_wb09_real_workbench_upload_to_delivery(tmp_path,width):
    with server(tmp_path/"server") as (url,info), sync_playwright() as playwright:
        browser=playwright.chromium.launch(headless=True)
        context=browser.new_context(viewport={"width":width,"height":900},accept_downloads=True)
        context.tracing.start(screenshots=True,snapshots=True)
        page=context.new_page()
        issues=[]
        requests=[]
        page.on("pageerror",lambda error:issues.append(str(error)))
        page.on("console",lambda msg:issues.append(msg.text) if msg.type=="error" else None)
        page.on("request",lambda request:requests.append(request.url))
        page.on("dialog",lambda dialog:dialog.accept())
        def capture(name):
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            page.screenshot(path=str(tmp_path/f"{name}-{width}.png"),full_page=True)
        try:
            page.goto(url+"/login")
            page.get_by_label("用户名").fill("admin")
            page.get_by_label("密码",exact=True).fill("correct")
            page.get_by_role("button",name="登录",exact=True).click()
            expect(page.get_by_role("heading",name="票据收件箱")).to_be_visible()
            capture("inbox")
            picker=page.get_by_role("button",name="选择票据文件",exact=True)
            expect(picker).to_be_visible()
            picker.focus()
            assert picker.evaluate("(el)=>getComputedStyle(el).outlineStyle")!="none"
            page.locator("#file").set_input_files(str(sample("S01")))
            page.get_by_role("button",name="上传票据",exact=True).click()
            page.get_by_role("button",name="手动填写",exact=True).click()
            expect(page.get_by_role("heading",name="复核票据信息")).to_be_visible()
            expect(page.locator(".original-page")).to_be_visible()
            expect(page.get_by_role("link",name="放大查看原件",exact=True)).to_be_visible()
            if width==390:
                assert page.locator(".original-viewport").bounding_box()["height"]<=300
            with page.expect_popup() as popup:
                page.get_by_role("link",name="放大查看原件",exact=True).click()
            popup.value.wait_for_load_state()
            assert popup.value.url.startswith(url+"/receipts/")
            popup.value.close()
            expect(page.locator('[name="total_yuan"]')).to_have_value("")
            capture("review-blank")
            page.locator('[name="document_kind"]').select_option("ordinary_invoice")
            page.locator('[name="expense_category_candidate"]').select_option("office")
            page.locator('[name="issuer_name"]').fill("合成票据测试供应商")
            page.locator('[name="invoice_number"]').fill("WB-S01")
            page.locator('[name="issue_date"]').fill("2026-09-01")
            page.locator('[name="currency"]').select_option("CNY")
            page.locator('[name="subtotal_yuan"]').fill("10.00")
            page.locator('[name="tax_yuan"]').fill("1.30")
            page.locator('[name="total_yuan"]').fill("11.30")
            page.get_by_role("button",name="保存修改并重新复核",exact=True).click()
            expect(page.get_by_text("修改已保存，请重新核对后确认",exact=True)).to_be_visible()
            capture("review")
            page.get_by_role("link",name="进入确认页面",exact=True).click()
            expect(page.locator('[name="archive_period"]')).to_have_value("")
            page.locator('[name="archive_period"]').fill("2026-09")
            page.locator('[name="confirm_password"]').fill("correct")
            page.get_by_role("button",name="确认票据并按所选月份归档",exact=True).click()
            page.get_by_role("link",name="查看本月交付",exact=True).click()
            expect(page.get_by_role("heading",name="2026-09 · 1 张已确认票据")).to_be_visible()
            expect(page.get_by_text("合成票据测试供应商",exact=True)).to_be_visible()
            expect(page.get_by_text("WB-S01",exact=False)).to_be_visible()
            capture("monthly")
            page.locator('[name="confirm_password"]').fill("correct")
            page.get_by_role("button",name="生成交付包",exact=True).click()
            with page.expect_download() as event:
                page.get_by_role("link",name="下载 2026-09 交付包",exact=True).click()
            event.value.save_as(tmp_path/"delivery.zip")
            with zipfile.ZipFile(tmp_path/"delivery.zip") as delivery:
                manifest=json.loads(delivery.read("manifest.json"))
                assert len(manifest["items"])==1
                for item in manifest["items"]:
                    assert sha256(delivery.read(item["relative_evidence_path"])).hexdigest()==item["original_sha256"]
            page.get_by_role("link",name="收件箱",exact=True).click()
            page.locator("#file").set_input_files(str(sample("S26")))
            page.get_by_role("button",name="上传票据",exact=True).click()
            expect(page.get_by_role("button",name="确认重复并关闭",exact=True)).to_be_visible()
            capture("duplicate-held")
            page.get_by_role("button",name="确认重复并关闭",exact=True).click()
            expect(page.get_by_role("button",name="确认重复并关闭",exact=True)).to_have_count(0)
            expect(page.get_by_role("heading",name="还没有需要显示的票据",exact=True)).to_be_visible()
            page.get_by_role("link",name="全部",exact=True).click()
            expect(page.get_by_text("重复文件已关闭",exact=True)).to_be_visible()
            capture("duplicate-closed")
            page.goto(url+"/monthly?period=2026-09")
            expect(page.get_by_role("heading",name="2026-09 · 1 张已确认票据")).to_be_visible()
            page.get_by_role("link",name="操作记录",exact=True).click()
            expect(page.get_by_role("heading",name="操作记录")).to_be_visible()
            duplicate_activity=page.locator(".activity-item").filter(has=page.locator(".activity-row strong",has_text="已关闭重复文件"))
            expect(duplicate_activity.locator(".activity-row strong")).to_be_visible()
            expect(duplicate_activity.get_by_role("link",name="查看票据",exact=True)).to_be_visible()
            assert not issues
            assert all(request.startswith(url+"/") for request in requests)
        finally:
            (tmp_path/"browser-evidence.json").write_text(json.dumps({"width":width,"issues":issues,"requests":requests},ensure_ascii=False,indent=2),encoding="utf-8")
            context.tracing.stop(path=str(tmp_path/"trace.zip"))
            context.close()
            browser.close()


@pytest.mark.parametrize("width", [1280, 390])
def test_search008_real_browser_private_archive_search(tmp_path, width):
    """Real Chromium over 26 synthetic records prepared by actual core services."""
    from urllib.parse import parse_qs, urlsplit

    with server(tmp_path / "server", mode="serve-search") as (url, info), sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width":width, "height":900})
        context.tracing.start(screenshots=True, snapshots=True)
        page = context.new_page()
        errors, requests, search_headers = [], [], []
        page.on("pageerror", lambda error:errors.append(str(error)))
        page.on("console", lambda message:errors.append(message.text) if message.type == "error" else None)
        context.on("request", lambda request:requests.append(request.url))

        def record_headers(response):
            if urlsplit(response.url).path == "/search":
                search_headers.append({"status":response.status, "headers":response.headers})

        page.on("response", record_headers)

        def capture(name):
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            page.screenshot(path=str(tmp_path / f"search-{name}-{width}.png"), full_page=True)

        def result_links():
            return page.get_by_role("link", name="查看票据", exact=True)

        def hrefs():
            return result_links().evaluate_all("links => links.map(link => link.getAttribute('href'))")

        try:
            page.goto(url + "/login")
            page.get_by_label("用户名").fill("admin")
            page.get_by_label("密码", exact=True).fill("correct")
            page.get_by_role("button", name="登录", exact=True).click()
            page.get_by_role("link", name="归档搜索", exact=True).click()
            expect(page.get_by_role("heading", name="查找已归档票据", exact=True)).to_be_visible()
            search_input = page.get_by_label("搜索已归档票据", exact=True)
            expect(search_input).to_have_value("")
            expect(result_links()).to_have_count(0)
            expect(page.get_by_role("heading", name="从已归档票据中查找", exact=True)).to_be_visible()
            search_input.focus()
            assert search_input.evaluate("el => getComputedStyle(el).outlineStyle") != "none"
            capture("initial")

            search_input.fill(info["search_keyword"])
            page.get_by_role("button", name="查找票据", exact=True).click()
            expect(result_links()).to_have_count(25)
            expect(page.get_by_role("link", name="下一页", exact=True)).to_be_visible()
            first_page = hrefs()
            assert len(set(first_page)) == 25
            assert parse_qs(urlsplit(page.url).query)["q"] == [info["search_keyword"]]
            expect(search_input).to_have_value(info["search_keyword"])
            for excluded in ("TC-SEARCH-008-", "11.30", "Synthetic OCR"):
                assert excluded not in page.locator("main").inner_text()
            capture("first-page")

            page.get_by_role("link", name="下一页", exact=True).click()
            expect(result_links()).to_have_count(1)
            expect(page.get_by_role("link", name="上一页", exact=True)).to_be_visible()
            expect(page.get_by_role("link", name="下一页", exact=True)).to_have_count(0)
            second_page = hrefs()
            assert not set(first_page).intersection(second_page)
            assert set(first_page + second_page) == {f"/receipts/{receipt_id}" for receipt_id in info["search_receipt_ids"]}
            assert parse_qs(urlsplit(page.url).query)["q"] == [info["search_keyword"]]
            assert parse_qs(urlsplit(page.url).query)["page"] == ["2"]
            capture("second-page")

            page.get_by_role("link", name="上一页", exact=True).click()
            expect(result_links()).to_have_count(25)
            assert hrefs() == first_page
            selected = first_page[0]
            result_links().first.click()
            expect(page).to_have_url(url + selected)
            expect(page.get_by_role("heading", name="复核票据信息", exact=True)).to_be_visible()
            expect(page.locator(".original-page")).to_be_visible()
            capture("original")
            page.go_back()
            expect(result_links()).to_have_count(25)
            assert hrefs() == first_page
            expect(search_input).to_have_value(info["search_keyword"])

            search_input.fill("不存在的合成归档供应商")
            page.get_by_role("button", name="查找票据", exact=True).click()
            expect(result_links()).to_have_count(0)
            expect(page.get_by_role("heading", name="没有找到匹配票据", exact=True)).to_be_visible()
            expect(search_input).to_have_value("不存在的合成归档供应商")
            expect(page.get_by_role("button", name="查找票据", exact=True)).to_be_visible()
            capture("empty")
            search_input.fill(info["search_keyword"])
            search_input.press("Enter")
            expect(result_links()).to_have_count(25)

            assert not errors
            assert all(request.startswith(url + "/") for request in requests)
            assert len(search_headers) >= 6
            for response in search_headers:
                assert response["status"] == 200
                assert "no-store" in response["headers"].get("cache-control", "")
                assert response["headers"].get("referrer-policy") == "no-referrer"
            server_log = (tmp_path / "server/server.log").read_text(encoding="utf-8")
            assert info["search_keyword"] not in server_log and "/search?q=" not in server_log
            index_path = tmp_path / "server/data/private_index.sqlite"
            assert sha256(index_path.read_bytes()).hexdigest() == info["search_index_sha256"]
            assert index_path.stat().st_mtime_ns == info["search_index_mtime_ns"]
        finally:
            (tmp_path / "search-browser-evidence.json").write_text(json.dumps({
                "case":"TC-SEARCH-008", "width":width,
                "data":"26 synthetic receipts confirmed through core services; explicit fixture index rebuild",
                "errors":errors, "requests":requests, "search_responses":search_headers,
            }, ensure_ascii=False, indent=2), encoding="utf-8")
            context.tracing.stop(path=str(tmp_path / "search-trace.zip"))
            context.close()
            browser.close()
