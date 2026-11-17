"""Bounded read-only bridge from the finance receipt inbox to the agent.

The bridge talks only to the finance child process' existing Harness read API.
It never opens the receipt database, reads an original, sends a search query
from a model, or returns receipt IDs.  Missing credentials, a stopped child,
an unexpected response, or a malformed projection all fail closed.
"""

from __future__ import annotations

from collections import Counter
from datetime import date
from pathlib import Path
import json
import re
from urllib.parse import urlsplit

import httpx


class ReceiptInboxUnavailable(RuntimeError):
    """The independent receipt workbench cannot provide a safe projection."""


_PERIOD = re.compile(r"\d{4}-(?:0[1-9]|1[0-2])\Z")
_HOST = re.compile(r"127\.0\.0\.1:[1-9]\d{0,4}\Z")
_MAX_TOKEN_BYTES = 512
_MAX_ITEMS = 50
_RELATION_TYPES = frozenset({"RED_LETTER", "VOID"})


def _is_iso_date(value: object) -> bool:
    if not isinstance(value, str) or len(value) != 10:
        return False
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _origin(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("finance receipt origin must be a loopback HTTP origin")
    parsed = urlsplit(value)
    try:
        port = parsed.port
    except ValueError:
        port = None
    if (parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not port
            or not 1024 <= port <= 65535 or value != f"http://127.0.0.1:{port}"):
        raise ValueError("finance receipt origin must be a loopback HTTP origin")
    return value


def _regular_file(path: Path) -> None:
    info = path.lstat()
    if (not path.is_file() or path.is_symlink()
            or getattr(info, "st_file_attributes", 0) & 0x400
            or info.st_nlink != 1):
        raise ReceiptInboxUnavailable()


class ReceiptInboxGateway:
    """Read a redacted, current pending-inbox projection from the child."""

    def __init__(self, origin: str, credential_path: str | Path, *, transport=None,
                 harness_host: str = "127.0.0.1:8765"):
        self.origin = _origin(origin)
        self.credential_path = Path(credential_path).absolute()
        if not isinstance(harness_host, str) or not _HOST.fullmatch(harness_host):
            raise ValueError("finance Harness host must be a loopback host and port")
        self.harness_host = harness_host
        self.transport = transport

    def _token(self) -> str:
        path = self.credential_path
        try:
            _regular_file(path)
            if path.stat().st_size > 16 * 1024:
                raise ReceiptInboxUnavailable()
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError, TypeError, json.JSONDecodeError) as exc:
            raise ReceiptInboxUnavailable() from exc
        token = data.get("harness-api-token") if isinstance(data, dict) else None
        if (not isinstance(token, str) or not 32 <= len(token) <= _MAX_TOKEN_BYTES
                or any(ord(char) < 33 or ord(char) > 126 for char in token)):
            raise ReceiptInboxUnavailable()
        return token

    @staticmethod
    def _unavailable(message="票据收件箱暂不可读取，请打开票据工作台核对。") -> dict:
        return {
            "tool": "finance.receipt.search",
            "domain": "finance",
            "mode": "deterministic-read-only",
            "mutated": False,
            "available": False,
            "items": [],
            "summary": {"pending_count": 0, "returned_count": 0},
            "message": message,
            "requires_human_confirmation": True,
            "coverage": "只读取独立票据收件箱的待人工核对摘要；不读取原件、不展示票据内部 ID、不确认或归档。",
            "data_boundary": "收件箱未返回不代表没有票据；请以独立票据工作台的当前页面和原件为准。",
        }

    @staticmethod
    def _adjustments_unavailable(message="红字/作废关系暂不可读取，请打开票据工作台核对。") -> dict:
        return {
            "tool": "finance.receipt.adjustments",
            "domain": "finance",
            "mode": "deterministic-read-only",
            "mutated": False,
            "available": False,
            "items": [],
            "summary": {
                "total_count": 0,
                "returned_count": 0,
                "stale_count": 0,
                "by_relation_type": {},
                "original_total": None,
                "adjustment_total": None,
            },
            "truncated": False,
            "message": message,
            "requires_human_confirmation": True,
            "coverage": "只读取红字/作废发票关系的脱敏摘要；不返回票据内部 ID、原件、理由、OCR 或写入能力。",
            "data_boundary": "关系摘要不可用不代表没有红字或作废票；请以独立票据工作台和原件为准。",
        }

    @staticmethod
    def _amount(total_fen):
        if total_fen is None:
            return None
        if type(total_fen) is not int or not 0 <= total_fen <= 10**12:
            raise ReceiptInboxUnavailable()
        return f"{total_fen // 100}.{total_fen % 100:02d}"

    def _bound(self, payload: object) -> dict:
        if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
            raise ReceiptInboxUnavailable()
        total = payload.get("total")
        if type(total) is not int or not 0 <= total <= 100000:
            raise ReceiptInboxUnavailable()
        source_items = payload["items"]
        if len(source_items) > _MAX_ITEMS:
            raise ReceiptInboxUnavailable()
        items = []
        periods = Counter()
        categories = Counter()
        kinds = Counter()
        total_fen = 0
        amount_count = 0
        for row in source_items:
            if not isinstance(row, dict):
                raise ReceiptInboxUnavailable()
            # Validate the opaque ID but deliberately do not copy it across the
            # agent boundary.  The owner can open the workbench to inspect it.
            receipt_id = row.get("receipt_id")
            if not isinstance(receipt_id, str) or not re.fullmatch(
                    r"[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}",
                    receipt_id, re.IGNORECASE):
                raise ReceiptInboxUnavailable()
            period = row.get("period")
            if period is not None and (not isinstance(period, str) or not _PERIOD.fullmatch(period)):
                raise ReceiptInboxUnavailable()
            kind = row.get("document_kind")
            category = row.get("expense_category_candidate")
            currency = row.get("currency")
            for value in (kind, category):
                if value is not None and (not isinstance(value, str) or not value or len(value) > 80):
                    raise ReceiptInboxUnavailable()
            if currency is not None and (not isinstance(currency, str) or currency not in {"CNY", "人民币"}):
                raise ReceiptInboxUnavailable()
            amount = self._amount(row.get("total_fen"))
            if row.get("total_fen") is not None:
                total_fen += row["total_fen"]
                amount_count += 1
            if period:
                periods[period] += 1
            if category:
                categories[category] += 1
            if kind:
                kinds[kind] += 1
            items.append({"period": period, "document_kind": kind,
                          "expense_category_candidate": category,
                          "currency": currency, "amount": amount})
        return {
            "tool": "finance.receipt.search",
            "domain": "finance",
            "mode": "deterministic-read-only",
            "mutated": False,
            "available": True,
            "items": items,
            "summary": {
                "pending_count": total,
                "returned_count": len(items),
                "periods": dict(periods),
                "categories": dict(categories),
                "document_kinds": dict(kinds),
                "amount_total": self._amount(total_fen) if amount_count else None,
                "amount_count": amount_count,
            },
            "requires_human_confirmation": True,
            "coverage": "只读取独立票据收件箱的待人工核对摘要；不读取原件、不展示票据内部 ID、不确认或归档。",
            "data_boundary": "金额和分类来自当前待核候选，不是已确认记账或税务结论；请在独立票据工作台对照原件。",
        }

    def search(self) -> dict:
        """Return a bounded inbox projection; never accept a model query."""
        try:
            token = self._token()
            headers = {
                "Authorization": "Bearer " + token,
                # The pinned Harness route uses this explicit loopback host
                # fence even when the child listens on a dedicated backend port.
                "Host": self.harness_host,
                "Accept": "application/json",
            }
            options = {
                "base_url": self.origin,
                "headers": headers,
                "timeout": 2,
                "trust_env": False,
                "follow_redirects": False,
            }
            if self.transport is not None:
                options["transport"] = self.transport
            with httpx.Client(**options) as client:
                response = client.get("/api/v1/harness/list_pending_reviews",
                                      params={"state": "REVIEW_REQUIRED", "page": 1,
                                              "page_size": _MAX_ITEMS})
            if response.status_code != 200 or response.headers.get("content-type", "").split(";", 1)[0] != "application/json":
                return self._unavailable()
            return self._bound(response.json())
        except (ReceiptInboxUnavailable, httpx.HTTPError, UnicodeError,
                ValueError, TypeError, KeyError, json.JSONDecodeError):
            return self._unavailable()

    def adjustment_summary(self) -> dict:
        """Read red-letter/void relation metadata without receipt identifiers."""
        try:
            token = self._token()
            headers = {
                "Authorization": "Bearer " + token,
                "Host": self.harness_host,
                "Accept": "application/json",
            }
            options = {
                "base_url": self.origin,
                "headers": headers,
                "timeout": 2,
                "trust_env": False,
                "follow_redirects": False,
            }
            if self.transport is not None:
                options["transport"] = self.transport
            with httpx.Client(**options) as client:
                response = client.get("/api/v1/harness/list_adjustment_summary")
            if (response.status_code != 200
                    or response.headers.get("content-type", "").split(";", 1)[0]
                    != "application/json"):
                return self._adjustments_unavailable()
            return self._bound_adjustments(response.json())
        except (ReceiptInboxUnavailable, httpx.HTTPError, UnicodeError,
                ValueError, TypeError, KeyError, json.JSONDecodeError):
            return self._adjustments_unavailable()

    def _bound_adjustments(self, payload: object) -> dict:
        if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
            raise ReceiptInboxUnavailable()
        source_items = payload["items"]
        if len(source_items) > _MAX_ITEMS or type(payload.get("truncated")) is not bool:
            raise ReceiptInboxUnavailable()
        source_summary = payload.get("summary")
        if not isinstance(source_summary, dict):
            raise ReceiptInboxUnavailable()

        def count(value):
            if type(value) is not int or not 0 <= value <= 100000:
                raise ReceiptInboxUnavailable()
            return value

        total_count = count(source_summary.get("total_count"))
        returned_count = count(source_summary.get("returned_count"))
        stale_count = count(source_summary.get("stale_count"))
        if returned_count != len(source_items) or stale_count > returned_count:
            raise ReceiptInboxUnavailable()
        type_counts = source_summary.get("by_relation_type")
        if not isinstance(type_counts, dict) or set(type_counts) - _RELATION_TYPES:
            raise ReceiptInboxUnavailable()
        normalized_types = {key: count(value) for key, value in type_counts.items()}
        if sum(normalized_types.values()) != returned_count:
            raise ReceiptInboxUnavailable()

        items = []
        totals = {"original_total": 0, "adjustment_total": 0}
        amount_counts = {"original_total": 0, "adjustment_total": 0}
        for row in source_items:
            if not isinstance(row, dict):
                raise ReceiptInboxUnavailable()
            relation_type = row.get("relation_type")
            label = row.get("relation_label")
            effective_on = row.get("effective_on")
            stale = row.get("stale")
            if (relation_type not in _RELATION_TYPES or not isinstance(label, str)
                    or not 1 <= len(label) <= 80 or not _is_iso_date(effective_on)
                    or type(stale) is not bool):
                raise ReceiptInboxUnavailable()
            public = {
                "relation_type": relation_type,
                "relation_label": label,
                "effective_on": effective_on,
                "stale": stale,
            }
            for source_key, public_key in (
                ("original_total_fen", "original_amount"),
                ("adjustment_total_fen", "adjustment_amount"),
            ):
                fen = row.get(source_key)
                if fen is not None and (type(fen) is not int or not 0 <= fen <= 10**12):
                    raise ReceiptInboxUnavailable()
                public[public_key] = self._amount(fen)
                if fen is not None:
                    bucket = "original_total" if source_key.startswith("original") else "adjustment_total"
                    totals[bucket] += fen
                    amount_counts[bucket] += 1
            items.append(public)

        if source_summary.get("original_total_fen") != (totals["original_total"] if amount_counts["original_total"] else 0):
            raise ReceiptInboxUnavailable()
        if source_summary.get("adjustment_total_fen") != (totals["adjustment_total"] if amount_counts["adjustment_total"] else 0):
            raise ReceiptInboxUnavailable()
        return {
            "tool": "finance.receipt.adjustments",
            "domain": "finance",
            "mode": "deterministic-read-only",
            "mutated": False,
            "available": True,
            "items": items,
            "summary": {
                "total_count": total_count,
                "returned_count": returned_count,
                "stale_count": stale_count,
                "by_relation_type": normalized_types,
                "original_total": self._amount(totals["original_total"]) if amount_counts["original_total"] else None,
                "adjustment_total": self._amount(totals["adjustment_total"]) if amount_counts["adjustment_total"] else None,
            },
            "truncated": payload["truncated"],
            "requires_human_confirmation": True,
            "coverage": "只读取红字/作废发票关系的脱敏摘要；不返回票据内部 ID、原件、理由、OCR 或写入能力。",
            "data_boundary": "这是内部核对关系摘要，不判断税务效力、会计处理或发票真伪；请在独立票据工作台逐张对照原票和调整票。",
        }

    def knowledge_search(self, query: str) -> dict:
        """Project the current safe inbox snapshot into metadata-only search hits.

        This is intentionally an ephemeral adapter, not a second receipt index:
        the child workbench remains the source of truth and the agent never
        stores an original, OCR text, or receipt identifier.  Receipt-related
        words select the bounded snapshot; other queries are matched only
        against the already-approved public fields in that snapshot.
        """
        if not isinstance(query, str):
            raise ValueError("receipt knowledge query must be text")
        query = " ".join(query.split())[:300]
        if len(query) < 2:
            raise ValueError("receipt knowledge query is too short")
        snapshot = self.search()
        if not snapshot.get("available"):
            return {
                "mode": "receipt-metadata-local-retrieval",
                "available": False,
                "results": [],
                "skipped": 0,
                "answer": snapshot.get("message", "票据收件箱元数据暂不可读取。"),
                "receipt_summary": snapshot.get("summary", {}),
                "data_boundary": snapshot.get(
                    "data_boundary", "收件箱未返回不代表没有票据；请以独立票据工作台为准。"),
            }

        folded = query.casefold()
        receipt_hint = any(word in query for word in ("票据", "发票", "收件箱", "待核", "归档"))
        hits = []
        for index, row in enumerate(snapshot.get("items", [])[:_MAX_ITEMS], start=1):
            public = " ".join(str(row.get(key) or "") for key in (
                "period", "document_kind", "expense_category_candidate", "currency", "amount"))
            if not receipt_hint and folded not in public.casefold():
                continue
            labels = [
                f"期间 {row['period']}" if row.get("period") else "期间待核",
                f"类型 {row['document_kind']}" if row.get("document_kind") else "类型待核",
                f"费用候选 {row['expense_category_candidate']}"
                if row.get("expense_category_candidate") else "费用候选待核",
                f"币种 {row['currency']}" if row.get("currency") else "币种待核",
                f"金额 {row['amount']}" if row.get("amount") else "金额待核",
            ]
            hits.append({
                "title": f"待核票据摘要 {index}",
                "excerpt": "；".join(labels),
                "citation": f"票据工作台/待核摘要/{index}",
                "status": "待人工核对",
                "version": "当前收件箱快照",
                "as_of": row.get("period") or "当前",
                "source_kind": "receipt_inbox_metadata",
            })
        return {
            "mode": "receipt-metadata-local-retrieval",
            "available": True,
            "results": hits[:5],
            "skipped": max(0, len(snapshot.get("items", [])) - len(hits)),
            "answer": ("找到当前收件箱的元数据摘要；请回到独立票据工作台核对原件。"
                       if hits else "没有找到匹配的票据元数据摘要；这不代表没有票据。"),
            "receipt_summary": snapshot.get("summary", {}),
            "data_boundary": (
                "仅将当前待人工核对摘要作为临时知识检索结果；不保存、不展示票据内部 ID、原件、OCR 文本或路径，"
                "不是已确认记账或税务结论。"),
        }


__all__ = ["ReceiptInboxGateway", "ReceiptInboxUnavailable"]
