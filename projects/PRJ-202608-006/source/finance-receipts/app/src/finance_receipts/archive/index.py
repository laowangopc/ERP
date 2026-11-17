"""Disposable, private FTS5 index of the approved confirmed-field subset."""

from dataclasses import dataclass,astuple
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import time
import unicodedata
import uuid

from pydantic import ValidationError
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from finance_receipts.domain.enums import ReceiptState
from finance_receipts.domain.schemas import ReceiptFields
from finance_receipts.persistence.models import LedgerEntry, Receipt, ReviewVersion


_CREATE_FTS = """CREATE VIRTUAL TABLE confirmed_receipts USING fts5(
  receipt_id UNINDEXED, issue_date, issuer_name, document_kind,
  expense_category_candidate, period, tokenize='unicode61'
)"""

_COLUMNS = ("receipt_id", "issue_date", "issuer_name", "document_kind", "expense_category_candidate", "period")
_SEARCH_VM_BUDGET = 1_000_000
_SEARCH_SECONDS = 1.0
_CURRENT_FROM = """FROM truth.receipts r
 JOIN truth.ledger_entries l ON l.receipt_id=r.id
 JOIN truth.review_versions v ON v.receipt_id=r.id AND v.revision=l.confirmed_revision"""
_CURRENT_MATCH = """r.id=f.receipt_id AND r.state='CONFIRMED' AND v.decision='CONFIRMED'
 AND l.confirmed_revision=(SELECT max(latest.revision) FROM truth.review_versions latest WHERE latest.receipt_id=r.id)
 AND f.issue_date=COALESCE(CASE WHEN json_valid(v.fields_json) THEN json_extract(v.fields_json,'$.issue_date') END,'')
 AND f.issuer_name=COALESCE(CASE WHEN json_valid(v.fields_json) THEN json_extract(v.fields_json,'$.issuer_name') END,'')
 AND f.expense_category_candidate=COALESCE(CASE WHEN json_valid(v.fields_json) THEN json_extract(v.fields_json,'$.expense_category_candidate') END,'')
 AND f.document_kind=l.document_kind AND f.period=l.period
 AND """ + " AND ".join(f"typeof(f.{column})='text'" for column in _COLUMNS)


@dataclass(frozen=True)
class IndexedReceipt:
    receipt_id: str
    issue_date: str
    issuer_name: str
    document_kind: str
    expense_category_candidate: str
    period: str


@dataclass(frozen=True)
class IndexSearchPage:
    items: tuple[IndexedReceipt, ...]
    page: int
    page_size: int
    has_next: bool
    status: str


class PrivateReceiptIndex:
    def __init__(self, engine: Engine, data_root: Path) -> None:
        self.engine = engine
        self.data_root = _private_root(data_root)
        self.path = self.data_root / "private_index.sqlite"

    def rebuild(self, *, fence=None) -> None:
        temporary = self.data_root / f".private_index.{uuid.uuid4().hex}.building"
        try:
            built_digest=self._build_database(temporary)
            if os.path.lexists(self.path) and _is_reparse(self.path):
                raise OSError("private index target is a reparse point")
            if fence is None:
                os.replace(temporary, self.path)
            else:
                from finance_receipts.jobs.fencing import require_job_fence
                from finance_receipts.persistence.uow import begin_immediate
                with Session(self.engine) as session:
                    begin_immediate(session)
                    job=require_job_fence(session,fence)
                    if (job.operation!='INDEX' or job.idempotency_key!=f'private-index:INDEX:{built_digest}:derived'
                            or self.content_digest()!=built_digest):
                        raise ValueError('derived index input changed before publication')
                    require_job_fence(session,fence)
                    os.replace(temporary,self.path)
                    session.commit()
        finally:
            if os.path.lexists(temporary) and not _is_reparse(temporary):
                try:
                    temporary.unlink()
                except OSError:
                    pass

    def _build_database(self, target: Path) -> str:
        rows = self._confirmed_rows()
        with closing(sqlite3.connect(target)) as connection:
            connection.execute(_CREATE_FTS)
            connection.executemany(
                "INSERT INTO confirmed_receipts "
                "(receipt_id, issue_date, issuer_name, document_kind, "
                "expense_category_candidate, period) VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (
                        row.receipt_id,
                        row.issue_date,
                        row.issuer_name,
                        row.document_kind,
                        row.expense_category_candidate,
                        row.period,
                    )
                    for row in rows
                ],
            )
            connection.commit()
        return _rows_digest(tuple(astuple(row) for row in rows))

    def content_digest(self) -> str:
        return _rows_digest(tuple(astuple(row) for row in self._confirmed_rows()))

    def matches(self, digest: str) -> bool:
        if not self.path.is_file() or _is_reparse(self.path):
            return False
        try:
            with closing(sqlite3.connect(self.path.as_uri()+'?mode=ro',uri=True)) as connection:
                if connection.execute('PRAGMA integrity_check').fetchall()!=[('ok',)]:
                    return False
                rows=connection.execute('SELECT receipt_id,issue_date,issuer_name,document_kind,expense_category_candidate,period '
                    'FROM confirmed_receipts ORDER BY receipt_id').fetchall()
                return _rows_digest(rows)==digest
        except (OSError,sqlite3.Error):
            return False

    def _confirmed_rows(self) -> tuple[IndexedReceipt, ...]:
        rows: list[IndexedReceipt] = []
        with Session(self.engine) as session:
            latest_revision = (
                select(func.max(ReviewVersion.revision))
                .where(ReviewVersion.receipt_id == Receipt.id)
                .correlate(Receipt)
                .scalar_subquery()
            )
            statements = session.execute(
                select(LedgerEntry, ReviewVersion)
                .join(Receipt, Receipt.id == LedgerEntry.receipt_id)
                .join(
                    ReviewVersion,
                    (ReviewVersion.receipt_id == LedgerEntry.receipt_id)
                    & (ReviewVersion.revision == LedgerEntry.confirmed_revision),
                )
                .where(
                    Receipt.state == ReceiptState.CONFIRMED.value,
                    ReviewVersion.decision == ReceiptState.CONFIRMED.value,
                    LedgerEntry.confirmed_revision == latest_revision,
                )
                .order_by(LedgerEntry.receipt_id)
            ).all()
            for ledger, review in statements:
                try:
                    fields = ReceiptFields.model_validate_json(
                        review.fields_json, strict=True
                    )
                except (TypeError, ValueError, ValidationError):
                    continue
                rows.append(
                    IndexedReceipt(
                        receipt_id=ledger.receipt_id,
                        issue_date=fields.issue_date.isoformat() if fields.issue_date else "",
                        issuer_name=fields.issuer_name or "",
                        document_kind=ledger.document_kind,
                        expense_category_candidate=fields.expense_category_candidate or "",
                        period=ledger.period,
                    )
                )
            session.rollback()
        return tuple(rows)

    def search(self, query: str) -> tuple[IndexedReceipt, ...]:
        """Compatibility API; use search_page for continuation and availability."""
        return self.search_page(query, page_size=100).items

    def search_page(self, query: str, *, page: int = 1, page_size: int = 25) -> IndexSearchPage:
        if (not isinstance(query, str) or not query.strip() or len(query) > 256
                or any(unicodedata.category(char) in {"Cc", "Cf"} for char in query)):
            raise ValueError("search query must be non-empty bounded plain text")
        if type(page) is not int or not 1 <= page <= 100000:
            raise ValueError("invalid search page")
        if type(page_size) is not int or not 1 <= page_size <= 100:
            raise ValueError("invalid search page size")
        unavailable = IndexSearchPage((), page, page_size, False, "unavailable")
        phrase = '"' + query.strip().replace('"', '""') + '"'
        try:
            truth = Path(self.engine.url.database or "")
            identity = self._search_identity(truth)
            if _SEARCH_VM_BUDGET <= 0:
                return unavailable
            with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=0.1)) as connection:
                started = time.monotonic()
                steps = 0

                def budget() -> int:
                    nonlocal steps
                    steps += 1000
                    return int(steps > _SEARCH_VM_BUDGET or time.monotonic() - started > _SEARCH_SECONDS)

                connection.set_progress_handler(budget, 1000)
                connection.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 1_048_576)
                connection.execute("PRAGMA trusted_schema=OFF")
                connection.execute("ATTACH DATABASE ? AS truth", (truth.as_uri() + "?mode=ro",))
                connection.execute("PRAGMA query_only=ON")
                connection.execute("BEGIN")
                schema = connection.execute("SELECT type,sql FROM sqlite_master WHERE name='confirmed_receipts'").fetchone()
                if (schema is None or schema[0] != "table"
                        or " ".join(schema[1].split()) != " ".join(_CREATE_FTS.split())
                        or tuple(row[1] for row in connection.execute("PRAGMA table_info(confirmed_receipts)").fetchmany(7)) != _COLUMNS):
                    return unavailable
                # Cached values alone do not authenticate damaged FTS postings:
                # a corrupt inverted term can otherwise produce a false match.
                # Keep this read-only table check inside the same query budget.
                if connection.execute("PRAGMA integrity_check('confirmed_receipts')").fetchmany(2) != [("ok",)]:
                    return unavailable
                # A single truth snapshot, all six fields checked before SQL pagination.
                # DISTINCT removes duplicate cache entries without losing valid page slots.
                columns = ",".join("f." + name for name in _COLUMNS)
                found = connection.execute(
                    f"SELECT DISTINCT {columns},v.fields_json FROM confirmed_receipts f "
                    f"JOIN truth.receipts r ON r.id=f.receipt_id "
                    f"JOIN truth.ledger_entries l ON l.receipt_id=r.id "
                    f"JOIN truth.review_versions v ON v.receipt_id=r.id AND v.revision=l.confirmed_revision "
                    f"WHERE confirmed_receipts MATCH ? AND {_CURRENT_MATCH} "
                    "ORDER BY f.receipt_id LIMIT ? OFFSET ?",
                    (phrase, page_size + 1, (page - 1) * page_size),
                ).fetchmany(page_size + 1)
                stale = connection.execute(
                    "SELECT EXISTS(SELECT 1 FROM confirmed_receipts f WHERE confirmed_receipts MATCH ? "
                    f"AND NOT EXISTS(SELECT 1 {_CURRENT_FROM} WHERE {_CURRENT_MATCH}))", (phrase,),
                ).fetchone()[0]
                items = tuple(_checked_search_row(row) for row in found)
                if self._search_identity(truth) != identity:
                    return unavailable
                return IndexSearchPage(items[:page_size], page, page_size, len(items) > page_size,
                                       "updating" if stale else "ready")
        except (OSError, sqlite3.Error, ValueError, TypeError):
            return unavailable

    def _search_identity(self, truth: Path) -> tuple:
        if _private_root(self.data_root) != self.data_root or truth.parent != self.data_root:
            raise ValueError("search paths are not controlled")
        for ancestor in (self.data_root, *self.data_root.parents):
            if _is_reparse(ancestor):
                raise ValueError("search ancestor is a reparse point")
        paths = (self.data_root, self.path, truth)
        identities = []
        for path in paths:
            if _is_reparse(path) or (path != self.data_root and not path.is_file()):
                raise ValueError("search file is not ordinary")
            stat = path.stat()
            if path != self.data_root and stat.st_nlink != 1:
                raise ValueError("search file has multiple links")
            identities.append((stat.st_dev, stat.st_ino))
        return tuple(identities)


def _checked_search_row(row) -> IndexedReceipt:
    fields = ReceiptFields.model_validate_json(row[6], strict=True)
    expected = IndexedReceipt(row[0], fields.issue_date.isoformat() if fields.issue_date else "",
                              fields.issuer_name or "", row[3], fields.expense_category_candidate or "", row[5])
    if (any(type(value) is not str for value in row[:6]) or astuple(expected) != tuple(row[:6])
            or str(uuid.UUID(row[0])) != row[0]
            or row[3] not in ReceiptFields.model_fields["document_kind"].annotation.__args__
            or re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", row[5]) is None):
        raise ValueError("search row disagrees with confirmed truth")
    return expected


def _rows_digest(rows) -> str:
    return sha256(json.dumps(rows,ensure_ascii=False,separators=(',',':')).encode('utf-8')).hexdigest()


def _private_root(data_root: Path) -> Path:
    root = Path(data_root)
    if not root.is_absolute():
        raise ValueError("data root must be absolute")
    if not root.exists() or not root.is_dir() or _is_reparse(root):
        raise ValueError("data root must be a controlled directory")
    resolved = root.resolve(strict=True)
    if resolved != root:
        raise ValueError("data root must be canonical")
    return resolved


def _is_reparse(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        if hasattr(path, "is_junction") and path.is_junction():
            return True
        return bool(getattr(path.lstat(), "st_file_attributes", 0) & 0x400)
    except OSError:
        return True
