"""Read-only bridge from the existing bank statement workflow into ERP.

The finance workspace remains the owner of imported CSVs, row decisions and
their immutable history.  This adapter only projects that evidence into the
ERP tenant and joins confirmed cash rows to ERP native cash journals.  It does
not copy, mutate, close or reopen a bank batch, so old imports and reports
remain the source of truth.
"""
from copy import deepcopy
from decimal import Decimal
import unicodedata

from core.store import Conflict, Missing
from .cash_sources import CASH_DOCUMENTS
from .repository import day
from .upstream_rules import ZERO, money


class BankReconciliation:
    """Expose bank reconciliation evidence as an ERP report source."""

    def _bank_source(self):
        finance = getattr(self, "finance_service", None)
        bank = getattr(finance, "bank", None) if finance is not None else None
        if finance is None or bank is None:
            return None, None
        if finance.store.mode != self.store.mode:
            raise Conflict("银行流水工作区与业务账套不一致，请先核对工作区。")
        return finance, bank

    @staticmethod
    def _tenant_cash(entry, tenant):
        return entry["data"].get("office_tenant_id", tenant) == tenant

    @staticmethod
    def _reference_key(value):
        return "".join(c for c in unicodedata.normalize("NFKC", str(value or "")).upper() if c.isalnum())

    def bank_reconciliation_summary(self, date_from, date_to):
        """Return a bounded, tenant-scoped projection of bank evidence.

        The source module already validates CSV originals and match
        fingerprints.  Calling ``detail`` here deliberately reuses that check;
        a changed original is reported as a problem and is never silently
        counted as a clean reconciliation.
        """
        date_from, date_to = day(date_from), day(date_to)
        if date_from > date_to:
            raise Conflict("银行对账日期范围不正确，请重新选择起止日期。")
        finance, bank = self._bank_source()
        if finance is None:
            return {
                "available": False,
                "date_from": date_from,
                "date_to": date_to,
                "basis": "当前业务账套未连接银行流水工作区；不推断已对账或未对账金额。",
                "batches": [],
                "rows": [],
                "erp_links": [],
                "metrics": {"imported": money(ZERO), "matched": money(ZERO),
                             "pending": money(ZERO), "excluded": money(ZERO),
                             "unscoped": money(ZERO), "unlinked": money(ZERO),
                             "duplicate_reference_count": 0,
                             "duplicate_reference_row_count": 0,
                             "closed_batches": 0, "open_batches": 0},
            }

        # The finance store has its own audit head and must be read separately
        # from the ERP transaction.  No attached-store write is performed.
        # This projection only reads imported bank evidence and existing
        # matches.  A writer transaction here can deadlock the period-source
        # reader, which already holds the ERP coordination transaction, so
        # keep the bridge strictly read-only.
        with finance.store.readonly() as fdb:
            raw_batches = [finance.store.row(raw) for raw in fdb.execute(
                "SELECT * FROM records WHERE kind=? ORDER BY rowid", ("bank_import",)
            ).fetchall()]
            batches, rows = [], []
            entry_ids = set()
            totals = {"imported": ZERO, "matched": ZERO, "pending": ZERO,
                      "excluded": ZERO, "unscoped": ZERO, "unlinked": ZERO,
                      "duplicate_reference_count": ZERO,
                      "duplicate_reference_row_count": ZERO}
            closed_batches = open_batches = 0
            cash_facts = {}
            reference_index = {}
            for batch in raw_batches:
                data = batch["data"]
                selected = []
                for row_id in data.get("row_ids", []):
                    row = bank.row(row_id, fdb)
                    fact = row["data"].get("facts", {})
                    occurred = fact.get("occurred_on", "")
                    if not date_from <= occurred <= date_to:
                        continue
                    selected.append(row)
                if not selected:
                    continue
                try:
                    checked = bank.detail(batch["id"], fdb)
                except (Conflict, Missing, ValueError) as error:
                    checked = {"problems": [str(error)], "closed_current": False,
                               "fingerprint": None, "totals": {}, "rows": []}
                if data.get("status") == "closed":
                    closed_batches += 1
                else:
                    open_batches += 1
                batch_view = {
                    "id": batch["id"], "version": batch["version"],
                    "account": data.get("account"), "filename": data.get("filename"),
                    "status": data.get("status"),
                    "closed_current": bool(checked.get("closed_current")),
                    "fingerprint": checked.get("fingerprint"),
                    "original_ids": list(data.get("originals", [])),
                    "history_count": len(data.get("history", [])),
                    "problems": list(checked.get("problems", [])),
                    "row_count": len(selected),
                }
                batches.append(batch_view)
                for row in selected:
                    d = row["data"]; facts = deepcopy(d["facts"])
                    amount = Decimal(facts["amount"])
                    reference_key = self._reference_key(facts.get("reference"))
                    if reference_key:
                        reference_index.setdefault(
                            (facts.get("account"), facts.get("occurred_on"), reference_key), []
                        ).append({"id": row["id"], "batch_id": batch["id"]})
                    matches = bank.matches(d)
                    allocations = []
                    scope = "tenant_or_unassigned"
                    for match in matches:
                        try:
                            cash = finance.entry(match["entry_id"], fdb)
                        except (Conflict, Missing):
                            scope = "source_missing"
                            allocations.append({**deepcopy(match), "source_problem": "原收付款记录缺失"})
                            continue
                        if not self._tenant_cash(cash, self.tenant):
                            scope = "out_of_tenant"
                            allocations.append({**deepcopy(match), "source_problem": "原收付款属于其他工作区"})
                            continue
                        entry_ids.add(cash["id"])
                        cash_facts[cash["id"]] = deepcopy(cash["data"].get("facts", {}))
                        allocations.append({**deepcopy(match), "cash": {
                            "id": cash["id"], "version": cash["version"],
                            "status": cash["data"].get("status"),
                            "facts": deepcopy(cash["data"].get("facts", {})),
                        }})
                    matched = sum((Decimal(x["amount"]) for x in matches), ZERO)
                    remaining = amount - matched
                    if scope != "tenant_or_unassigned":
                        totals["unscoped"] += amount
                    else:
                        totals["imported"] += amount
                        if d.get("status") == "excluded":
                            totals["excluded"] += amount
                        else:
                            totals["matched"] += matched
                            totals["pending"] += remaining
                    rows.append({
                        "id": row["id"], "version": row["version"],
                        "batch_id": batch["id"], "number": d.get("number"),
                        "facts": facts, "status": d.get("status"),
                        "scope": scope, "amount": money(amount),
                        "matched": money(matched), "remaining": money(remaining),
                        "allocations": allocations,
                        "original_batch_ids": list(data.get("originals", [])),
                        "history_count": len(d.get("history", [])),
                        "duplicate_reference_ids": [],
                    })

            # A normalized reference may occur in more than one imported row.
            # Keep every row and its history, but surface the collision so a
            # reviewer can confirm whether it is a legitimate split or a
            # duplicate bank fact before close.  This is diagnostic only; no
            # match or source record is changed here.
            rows_by_id = {row["id"]: row for row in rows}
            duplicate_reference_groups = []
            for (account, occurred_on, reference_key), refs in reference_index.items():
                ids = sorted({ref["id"] for ref in refs})
                if len(ids) < 2:
                    continue
                batch_ids = sorted({ref["batch_id"] for ref in refs})
                group = {"account": account, "occurred_on": occurred_on,
                         "reference_key": reference_key, "row_ids": ids,
                         "batch_ids": batch_ids}
                duplicate_reference_groups.append(group)
                for row_id in ids:
                    if row_id in rows_by_id:
                        rows_by_id[row_id]["duplicate_reference_ids"] = [
                            value for value in ids if value != row_id
                        ]
            totals["duplicate_reference_count"] = Decimal(len(duplicate_reference_groups))
            totals["duplicate_reference_row_count"] = Decimal(sum(
                len(group["row_ids"]) for group in duplicate_reference_groups
            ))

            # ERP records are the accounting side of the same cash source.  A
            # current tenant sees only its own native journals/links; inactive
            # history is kept in the returned record version and status.  The
            # payment-family documents are matched by the saved bank reference
            # plus account/date, so a bank match without a registered ERP
            # payment remains visible as an unlinked exception.
            erp_links = []
            linkable = tuple(CASH_DOCUMENTS) + ("payment", "purchase_advance", "asset_repair_payment", "sale_collection", "sale_advance", "payroll_settlement", "expense_settlement")
            linked_cash_ids = set()
            for kind in linkable:
                for row in self.rows(kind):
                    data = row["data"]
                    native_id = data.get("native_cash_id")
                    candidates = [native_id] if native_id in entry_ids else []
                    if not candidates and kind not in CASH_DOCUMENTS:
                        saved = data.get("bank_reference") or data.get("bank_reference_key")
                        account = data.get("bank_account")
                        posting = data.get("posting_date")
                        candidates = [cash_id for cash_id, facts in cash_facts.items()
                                      if account == facts.get("account")
                                      and posting == facts.get("occurred_on")
                                      and self._reference_key(saved) == self._reference_key(facts.get("reference"))]
                    for cash_id in candidates:
                        linked_cash_ids.add(cash_id)
                        erp_links.append({
                            "id": row["id"], "version": row["version"],
                            "kind": kind, "code": data.get("code"),
                            "status": data.get("status"),
                            "native_cash_id": cash_id,
                            "posting_date": data.get("posting_date"),
                            "history_count": len(data.get("history", [])),
                        })
            for cash_id in sorted(entry_ids - linked_cash_ids):
                totals["unlinked"] += Decimal(cash_facts[cash_id].get("amount", "0"))

        return {
            "available": True,
            "date_from": date_from,
            "date_to": date_to,
            "basis": "沿用银行流水原文件、逐笔匹配/排除历史和 ERP 原资金凭证；其他工作区记录不计入当前账套。",
            "batches": batches,
            "rows": rows,
            "duplicate_reference_groups": duplicate_reference_groups,
            "erp_links": sorted(erp_links, key=lambda x: (x.get("posting_date") or "", x["id"])),
            "metrics": {k: money(v) for k, v in totals.items()
                         if k not in {"duplicate_reference_count", "duplicate_reference_row_count"}} | {
                "duplicate_reference_count": int(totals["duplicate_reference_count"]),
                "duplicate_reference_row_count": int(totals["duplicate_reference_row_count"]),
                "closed_batches": closed_batches,
                "open_batches": open_batches,
            },
        }
