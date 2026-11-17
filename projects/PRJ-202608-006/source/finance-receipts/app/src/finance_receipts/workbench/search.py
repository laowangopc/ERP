"""Strict, read-only search-page projection over the private archived index."""

from dataclasses import dataclass
import re
import unicodedata
from urllib.parse import quote, urlencode

from finance_receipts.archive.index import PrivateReceiptIndex
from finance_receipts.workbench.service import CATEGORIES, KINDS


SEARCH_PAGE_SIZE = 25
MAX_SEARCH_PAGE = 100000


@dataclass(frozen=True)
class SearchParameters:
    query: str
    page: int


def parse_search_parameters(query_params) -> SearchParameters:
    """Called only after browser authentication; never accept ambiguous inputs."""
    pairs = query_params.multi_items()
    keys = [key for key, _ in pairs]
    if len(keys) != len(set(keys)) or set(keys) - {"q", "page"}:
        raise ValueError("invalid search parameters")
    supplied = dict(pairs)
    query = supplied.get("q", "")
    page_text = supplied.get("page", "1")
    if len(query) > 256 or any(unicodedata.category(character).startswith("C") for character in query):
        raise ValueError("invalid search query")
    if re.fullmatch(r"[1-9][0-9]{0,5}", page_text) is None:
        raise ValueError("invalid search page")
    page = int(page_text)
    if page > MAX_SEARCH_PAGE or (not query.strip() and page != 1):
        raise ValueError("invalid search page")
    return SearchParameters(query, page)


def _page_url(query: str, page: int) -> str:
    return "/search?" + urlencode({"q": query, "page": page})


def search_view(engine, data_root, parameters: SearchParameters) -> dict:
    """Only project backend-verified metadata; do not rebuild or enqueue work."""
    query, page = parameters.query, parameters.page
    if not query.strip():
        return dict(query=query, page=1, status="initial", items=(), previous_url=None, next_url=None)
    found = PrivateReceiptIndex(engine, data_root).search_page(query, page=page, page_size=SEARCH_PAGE_SIZE)
    status = found.status if found.status in {"ready", "updating", "unavailable"} else "unavailable"
    items = tuple(
        dict(
            issuer_name=row.issuer_name or "开票方待核对",
            issue_date=row.issue_date,
            document_kind=KINDS.get(row.document_kind, "待核对"),
            expense_category=CATEGORIES.get(row.expense_category_candidate, "待核对"),
            period=row.period,
            receipt_url="/receipts/" + quote(row.receipt_id, safe=""),
        )
        for row in found.items
    ) if status != "unavailable" else ()
    return dict(
        query=query, page=page, status=status, items=items,
        previous_url=_page_url(query, page-1) if page > 1 else None,
        next_url=_page_url(query, page+1) if found.has_next and page < MAX_SEARCH_PAGE and status != "unavailable" else None,
    )
