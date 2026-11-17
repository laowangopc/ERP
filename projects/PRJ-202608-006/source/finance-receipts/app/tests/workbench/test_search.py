"""Search HTTP coverage mapped to reports/stage0/SEARCH-TEST-CASES.md.

TC-SEARCH-001: approved metadata and real issuer/date/month lookup.
TC-SEARCH-002: authentication, session expiry, safe failures and response headers.
TC-SEARCH-003: encoded, fixed-size pagination and supported page range.
TC-SEARCH-004/007: real confirmation, subsequent editing and rebuilt results.
TC-SEARCH-005: unavailable state and corrupt-index business isolation.
TC-SEARCH-006: blank, ambiguous, control-character and HTML/URL inputs.
TC-SEARCH-007: no business, queue or application-log writes on a search GET.
TC-SEARCH-008 is exercised by the separate real-browser suite.
"""

from html.parser import HTMLParser
import re
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from finance_receipts.archive.index import PrivateReceiptIndex
from finance_receipts.persistence.models import AuditEvent, Job, Receipt, ReceiptSource
from support import FIELDS


@pytest.fixture
def search_index(monkeypatch):
    fake = SimpleNamespace(items=(), status="ready", has_next=False, calls=[])

    def search_page(index, query, *, page=1, page_size=25):
        fake.calls.append((query, page, page_size))
        return SimpleNamespace(items=fake.items, status=fake.status, page=page, page_size=page_size, has_next=fake.has_next)

    monkeypatch.setattr(PrivateReceiptIndex, "search_page", search_page, raising=False)
    return fake


def indexed(**overrides):
    return SimpleNamespace(**{
        "receipt_id": str(uuid4()), "issue_date": "2026-08-25", "issuer_name": "合成开票方",
        "document_kind": "ordinary_invoice", "expense_category_candidate": "office", "period": "2026-08",
        **overrides,
    })


def assert_private_response(response):
    assert response.headers.get("cache-control") == "no-store"
    assert response.headers.get("referrer-policy") == "no-referrer"


class SearchControls(HTMLParser):
    def __init__(self, body):
        super().__init__()
        self.query_value = None
        self.links = []
        self.feed(body)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "input" and attrs.get("name") == "q":
            self.query_value = attrs.get("value")
        if tag == "a" and attrs.get("href", "").startswith("/search?"):
            self.links.append(attrs["href"])


@pytest.mark.parametrize("target", ["/search", "/search?q=x&page=00", "/search?q=a&q=b", "/search?unexpected=secret"])
def test_search_authentication_precedes_parameter_validation(wb, search_index, target):
    response = wb.client.get(target)
    assert response.status_code == 401
    assert "登录已失效" in response.text
    assert search_index.calls == []
    assert_private_response(response)


def test_search_expired_session_cannot_query_index(wb, search_index):
    wb.login()
    wb.clock.value += 1801
    response = wb.client.get("/search?q=合成开票方")
    assert response.status_code == 401
    assert search_index.calls == []
    assert_private_response(response)


@pytest.mark.parametrize("target", ["/search", "/search?q=", "/search?q=%20%20"])
def test_search_initial_blank_has_guidance_and_does_not_access_index(wb, search_index, target):
    wb.login()
    response = wb.client.get(target)
    assert response.status_code == 200
    assert "查找已归档票据" in response.text and "归档搜索" in response.text
    assert 'href="/search" aria-current="page"' in response.text
    assert "完整开票方名称" in response.text and "开票日期" in response.text and "归档月份" in response.text
    assert "没有找到匹配票据" not in response.text
    assert "刚确认或修改的票据可能需要稍等片刻再查找。" in response.text
    assert search_index.calls == []
    assert_private_response(response)


@pytest.mark.parametrize("params", [
    [("q", "a"), ("q", "b")], [("page", "1"), ("page", "1")],
    {"q": "a", "extra": "x"}, {"q": "a", "page_size": "100"},
    {"q": "a", "page": "0"}, {"q": "a", "page": "01"},
    {"q": "a", "page": "+1"}, {"q": "a", "page": " 1"},
    {"q": "a", "page": "1 "}, {"q": "a", "page": "1.0"},
    {"q": "a", "page": "-1"}, {"q": "a", "page": "١"},
    {"q": "a", "page": "100001"}, {"q": "a", "page": "9" * 256},
    {"q": "x" * 257}, {"q": "a\nb"}, {"q": "a\x00b"},
    {"q": "a\x7fb"}, {"q": "a\u202eb"}, {"q": "a\u200bb"},
    {"q": "", "page": "2"},
])
def test_search_rejects_noncanonical_or_ambiguous_parameters(wb, search_index, params):
    wb.login()
    response = wb.client.get("/search?" + urlencode(params))
    assert response.status_code == 422
    assert "请检查搜索条件后重试" in response.text
    assert search_index.calls == []
    assert_private_response(response)


def test_search_displays_only_approved_metadata_and_safe_receipt_link(wb, search_index):
    receipt = indexed(issuer_name='<script>alert("receipt-name")</script>')
    search_index.items = (receipt,)
    wb.login()
    response = wb.client.get("/search", params={"q": "合成开票方"})
    assert response.status_code == 200
    assert search_index.calls == [("合成开票方", 1, 25)]
    assert response.text.count("data-search-result") == 1
    assert '&lt;script&gt;' in response.text and receipt.issuer_name not in response.text
    assert "2026-08-25" in response.text and "2026-08" in response.text
    assert "普通发票" in response.text and "办公" in response.text
    assert f'href="/receipts/{receipt.receipt_id}"' in response.text
    for excluded in ("ordinary_invoice", "expense_category_candidate", "发票号码", "总金额", "识别原文全文"):
        assert excluded not in response.text
    assert_private_response(response)


def test_search_preserves_query_in_form_and_encoded_pagination_links(wb, search_index):
    query = ' 开票方 "引号" & <script> OR * '
    search_index.items = (indexed(),)
    search_index.has_next = True
    wb.login()
    response = wb.client.get("/search", params={"q": query, "page": "2"})
    assert response.status_code == 200
    assert search_index.calls == [(query, 2, 25)]
    controls = SearchControls(response.text)
    assert controls.query_value == query
    assert sorted(parse_qs(urlsplit(url).query)["page"][0] for url in controls.links) == ["1", "3"]
    assert all(parse_qs(urlsplit(url).query)["q"] == [query] for url in controls.links)
    assert "&amp;page=" in response.text and "<script> OR" not in response.text
    assert "第 2 页" in response.text and "共" not in response.text


@pytest.mark.parametrize("page,has_next,expected_pages", [(1, False, []), (1, True, ["2"]), (100000, True, ["99999"])])
def test_search_pagination_stays_inside_supported_page_range(wb, search_index, page, has_next, expected_pages):
    wb.login()
    search_index.has_next = has_next
    response = wb.client.get("/search", params={"q": "开票方", "page": str(page)})
    assert response.status_code == 200
    controls = SearchControls(response.text)
    assert [parse_qs(urlsplit(url).query)["page"][0] for url in controls.links] == expected_pages


@pytest.mark.parametrize("status,items,expected,excluded", [
    ("ready", (), "没有找到匹配票据", "搜索暂时不可用"),
    ("updating", (), "搜索结果正在更新", "没有找到匹配票据"),
    ("updating", (indexed(),), "搜索结果正在更新", "没有找到匹配票据"),
    ("unavailable", (), "搜索暂时不可用", "没有找到匹配票据"),
])
def test_search_distinguishes_empty_updating_and_unavailable(wb, search_index, status, items, expected, excluded):
    search_index.status, search_index.items = status, items
    wb.login()
    response = wb.client.get("/search?q=开票方")
    assert response.status_code == 200
    assert expected in response.text and excluded not in response.text
    assert "刚确认或修改的票据可能需要稍等片刻再查找。" in response.text
    assert response.text.count("data-search-result") == len(items)
    assert_private_response(response)


def test_search_fails_friendly_with_private_headers_without_reflecting_errors(wb, monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError("synthetic-private-query raw_database_key=do-not-display")
    monkeypatch.setattr(PrivateReceiptIndex, "search_page", fail, raising=False)
    wb.login()
    response = wb.client.get("/search?q=synthetic-private-query")
    assert response.status_code == 503
    assert "搜索暂时不可用" in response.text
    assert "synthetic-private-query" not in response.text and "raw_database_key" not in response.text
    assert_private_response(response)


def test_search_constructor_failure_is_unavailable_not_a_query_error(wb, monkeypatch):
    def fail(*args, **kwargs):
        raise ValueError("synthetic-private-index-path invalid data root")
    monkeypatch.setattr(PrivateReceiptIndex, "__init__", fail)
    wb.login()
    response = wb.client.get("/search?q=synthetic-private-query")
    assert response.status_code == 503
    assert "搜索暂时不可用" in response.text and "请检查搜索条件" not in response.text
    assert "synthetic-private-query" not in response.text and "synthetic-private-index-path" not in response.text
    assert_private_response(response)


@pytest.mark.parametrize("method,target,headers,expected", [
    ("POST", "/search", {}, 405),
    ("GET", "/search/", {}, 307),
    ("GET", "/search?q=x", {"host": "evil.invalid"}, 400),
])
def test_all_search_responses_include_privacy_headers(wb, method, target, headers, expected):
    response = wb.client.request(method, target, headers=headers)
    assert response.status_code == expected
    assert_private_response(response)


def test_search_never_writes_business_records_or_queries_log_text(wb, search_index, caplog):
    wb.accept()
    wb.login()
    def snapshot():
        with Session(wb.engine) as session:
            return {model.__tablename__: session.execute(select(model.__table__).order_by(model.id)).all()
                    for model in (Receipt, ReceiptSource, Job, AuditEvent)}
    before = snapshot()
    query = "synthetic-private-search-marker"
    response = wb.client.get("/search", params={"q": query})
    assert response.status_code == 200
    assert snapshot() == before
    application_messages = [record.getMessage() for record in caplog.records if record.name.startswith("finance_receipts")]
    assert all(query not in message for message in application_messages)


def test_tc_search_001_real_index_finds_confirmed_supplier_date_and_period(wb):
    receipt_id, _ = wb.review()
    wb.login()
    assert wb.confirm(receipt_id).status_code == 303
    PrivateReceiptIndex(wb.engine, wb.root).rebuild()
    for query in (FIELDS["issuer_name"], FIELDS["issue_date"], "2026-08"):
        response = wb.client.get("/search", params={"q": query})
        assert response.status_code == 200
        assert response.text.count("data-search-result") == 1
        assert f'href="/receipts/{receipt_id}"' in response.text
        assert FIELDS["issuer_name"] in response.text
        assert FIELDS["invoice_number"] not in response.text
        assert_private_response(response)


def test_tc_search_004_007_real_edit_withdraws_old_hit_until_confirmed_and_rebuilt(wb):
    receipt_id, _ = wb.review()
    wb.login()
    assert wb.confirm(receipt_id).status_code == 303
    index = PrivateReceiptIndex(wb.engine, wb.root)
    index.rebuild()
    renamed = "另一家合成开票方"
    assert wb.client.post(f"/receipts/{receipt_id}/edit", data=wb.form(receipt_id, issuer_name=renamed)).status_code == 303
    stale = wb.client.get("/search", params={"q": FIELDS["issuer_name"]})
    assert stale.status_code == 200 and "搜索结果正在更新" in stale.text
    assert stale.text.count("data-search-result") == 0
    confirmation = wb.client.get(f"/receipts/{receipt_id}/confirm")
    snapshot = re.search(r'name="association_snapshot" value="([^"]+)"', confirmation.text).group(1)
    assert wb.confirm(receipt_id, issuer_name=renamed, association_snapshot=snapshot).status_code == 303
    index.rebuild()
    refreshed = wb.client.get("/search", params={"q": renamed})
    assert refreshed.status_code == 200 and refreshed.text.count("data-search-result") == 1
    assert renamed in refreshed.text
    assert "搜索结果正在更新" not in refreshed.text


def test_tc_search_005_real_corrupt_index_does_not_rebuild_enqueue_or_block_archive(wb, monkeypatch):
    from finance_receipts.jobs.queue import JobQueue
    receipt_id, _ = wb.review()
    wb.login()
    assert wb.confirm(receipt_id).status_code == 303
    index = PrivateReceiptIndex(wb.engine, wb.root)
    index.rebuild()
    index.path.write_bytes(b"synthetic-broken-index")
    def forbidden_write(*args, **kwargs):
        raise AssertionError("search GET must not schedule or rebuild derived data")
    monkeypatch.setattr(PrivateReceiptIndex, "rebuild", forbidden_write)
    monkeypatch.setattr(JobQueue, "enqueue_index_refresh", forbidden_write)
    response = wb.client.get("/search", params={"q": FIELDS["issuer_name"]})
    assert response.status_code == 200 and "搜索暂时不可用" in response.text
    assert index.path.read_bytes() == b"synthetic-broken-index"
    assert wb.client.get("/archive/2026-08/preview").json()["is_valid"]
    assert_private_response(response)
