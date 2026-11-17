"""Small, explicit read-only tool boundary for the four function agents.

No model-supplied arguments reach a business service.  Finance receipt inbox
metadata is obtained through a separate, bounded read-only child-process
projection; the agent never opens the receipt database or reads originals.
"""

from collections import Counter
import sqlite3
from uuid import UUID

from agents.workflow_guide import choose_focus, guide_case
from agents.workflow_history import guide_history
from agents.receipt_inbox import ReceiptInboxGateway
from core.finance_account_summary import finance_account_summary
from core.finance_planning_snapshot import planning_snapshot
from core.finance_forecast_summary import funds_forecast_summary
from core.recruitment_summary import recruitment_summary
from core.payroll_summary import payroll_summary
from core.reimbursement_summary import reimbursement_summary
from core.purchase_summary import purchase_summary
from core.admin_stock_checks import admin_stock_checks
from core.purchase_followup import PurchaseFollowup
from core.store import Missing
from core.workflow_recurring import WorkflowSchedules


DOMAINS = frozenset({"finance", "legal", "people", "admin"})
FOCUSES = frozenset({"next", "missing", "blockers", "progress", "history"})


class ReadTools:
    def __init__(self, legal, people, cashbook, workflows, reminders=None, receipt_inbox=None, funds_forecast=None):
        self.legal = legal
        self.people = people
        self.cashbook = cashbook
        self.workflows = workflows
        self.reminders = reminders
        self.receipt_inbox = receipt_inbox
        self.funds_forecast_service = funds_forecast

    def funds_forecast(self, start_period=None, months=6) -> dict:
        """Arguments come only from owner text or the fixed token-tool default, never model output."""
        return funds_forecast_summary(self.funds_forecast_service,start_period,months)

    def finance_account_summary(self) -> dict:
        """Use finance's native original checks; expose only bounded counts."""
        return finance_account_summary(self.cashbook)

    def reimbursement_summary(self, period=None) -> dict:
        """Only owner-parsed period and native evidence-checked local balances."""
        return reimbursement_summary(self.cashbook, period)

    def purchase_summary(self, period=None) -> dict:
        """Owner-parsed first-plan month; never model-supplied source arguments."""
        return purchase_summary(self.people,self.cashbook,period)

    def recruitment_summary(self) -> dict:
        """Current native stages and follow-up dates, never candidate details."""
        return recruitment_summary(self.people)

    def payroll_summary(self) -> dict:
        """Native preparation/statement checks; no wages, people or originals in the result."""
        return payroll_summary(self.people)

    def recurring_summary(self, domain: str) -> dict:
        if domain not in DOMAINS:
            raise Missing('没有找到该职能，请重新选择。')
        result = {'tool': domain+'.recurring_summary', 'domain': domain,
                  'mode': 'deterministic-read-only', 'mutated': False,
                  'requires_human_confirmation': True,
                  'coverage': '只核对本职能周期规则、期次状态和积压数量；不生成期次、不开始办理、不复制材料。',
                  'data_boundary': '已进入办理或已略过不代表业务完成；本人仍需打开周期办理页核对规则、负责人、本期对象和材料。'}
        engine = self.workflows.get(domain) if isinstance(self.workflows, dict) else None
        if engine is None:
            return {**result, 'available': False, 'summary': None, 'items': [], 'omitted_rules': 0,
                    'message': '周期办理摘要暂不可读取，请打开本职能周期办理页核对；摘要缺失不表示没有事项。'}
        return {**result, 'available': True, **WorkflowSchedules(engine).summary()}

    def attention(self, domain: str, limit: int = 50) -> dict:
        """Expose the durable local follow-up queue without scanning or writes."""
        if domain not in DOMAINS:
            raise Missing("没有找到该职能，请重新选择。")
        if not isinstance(limit, int) or not 1 <= limit <= 200:
            raise ValueError("提醒队列大小须在 1 到 200 之间。")
        if self.reminders is None:
            items = []
        else:
            items = self.reminders.attention(domain, limit)
        return {"tool": domain + ".attention", "domain": domain,
                "mode": "deterministic-read-only", "mutated": False,
                "items": items, "requires_human_confirmation": True,
                "coverage": "读取已经产生的站内提醒及其触发原因、下一步和未读状态；不扫描、不创建通知、不代办。"}

    def checks(self, domain: str) -> dict:
        if domain not in DOMAINS:
            raise Missing("没有找到该职能，请重新选择。")
        if domain == "legal":
            items = self.legal.checks()
        elif domain == "people":
            items = self.people.people_checks()
        elif domain == "admin":
            stock_checks = admin_stock_checks(self.people)
            # A missing or wrong-identity source must not be recreated by a
            # Store.connect() used by an older administrative read helper.
            if not stock_checks['available']:
                return {"tool": "admin.review_checks", "domain": "admin", "mode": "deterministic-read-only",
                        "mutated": False, "available": False, "items": stock_checks['items'],
                        "message": stock_checks['message'], "requires_human_confirmation": True,
                        "coverage": "耗材待办暂不能完整核对，请打开耗材库存检查；不能据此认定没有事项。"}
            items = stock_checks['items'] + self.people.admin_checks()
        else:
            items = self._finance_checks()
        if domain in {'admin', 'finance'}:
            native_ids, purchases = self._purchase_checks()
            if domain == 'admin':
                items = [row for row in items if row['id'] not in native_ids] + purchases
            else:
                items += [row for row in purchases if row['step'] == 'financial']
        return {"tool": domain + ".review_checks", "domain": domain,
                "mode": "deterministic-read-only", "mutated": False,
                "items": items,
                "coverage": ("核对往来、报销、月度交接及采购财务待办；票据仍需到独立票据工作台核对。"
                             if domain == "finance" else
                             "核对本职能台账、耗材补货和盘点，以及采购当前待办；只是只读提示，不代为批准、下单、付款或归档。"
                             if domain == "admin" else "仅核对本职能当前台账。")}

    def time_summary(self) -> dict:
        """Expose the bounded annual people-time ledger projection.

        The native service owns date overlap and quantity aggregation.  This
        boundary deliberately passes no employee id/year arguments from a
        model and returns only the service's identifier-free agent projection.
        """
        service = getattr(self.people, "time_requests", None)
        summary = getattr(service, "agent_summary", None)
        if not callable(summary):
            return {
                "tool": "people.time_summary", "domain": "people",
                "mode": "deterministic-read-only", "mutated": False,
                "available": False, "employee_count": 0,
                "items": [], "totals": {},
                "requires_human_confirmation": True,
                "coverage": "人事年度事项摘要尚未接入，请打开人力工作台逐项核对。",
                "data_boundary": "不可用不代表没有人事事项；不得据此推断假额、考勤或工资结果。",
            }
        return summary()

    def legal_obligation_summary(self) -> dict:
        """Expose the legal obligation aggregate without record identifiers."""
        service = getattr(self.legal, "milestones", None)
        summary = getattr(service, "agent_summary", None)
        if not callable(summary):
            return {
                "tool": "legal.obligation_summary", "domain": "legal",
                "mode": "deterministic-read-only", "mutated": False,
                "available": False, "contract_count": 0, "obligation_count": 0,
                "items": [], "requires_human_confirmation": True,
                "coverage": "合同履约汇总尚未接入，请打开合同法务工作台逐项核对。",
                "data_boundary": "汇总不可用不代表没有合同义务；请以合同原文和履约清单为准。",
            }
        return summary()

    def spending_analysis(self) -> dict:
        """Expose a bounded current-month cash-plan analysis.

        The finance planning service already provides the deterministic
        projection used by the finance workbench.  The agent boundary must
        not leak its source/commitment/issue identifiers or raw entry rows,
        so this method deliberately returns only owner-facing aggregates.
        It never calls a command endpoint and never mutates the cashbook.
        """
        period = self.cashbook.today().strftime("%Y-%m")
        planning = getattr(self.cashbook, "planning", None)
        overview = getattr(planning, "overview", None)
        if not callable(overview):
            return {
                "tool": "finance.spending_analysis", "domain": "finance",
                "mode": "deterministic-read-only", "mutated": False,
                "available": False, "period": period,
                "message": "月度费用分析暂不可用，请打开财务工作台核对收付款和计划。",
                "requires_human_confirmation": True,
                "coverage": "只读取当前月份的计划、已确认收付款和预算差异；不创建记录、不修改归类、不执行付款。",
                "data_boundary": "这不是银行实时余额、会计利润、税务结论或自动付款建议。",
            }

        try:
            with planning_snapshot(self.cashbook) as (native,db):
                report = native.overview(period, db)
        except (sqlite3.Error,OSError,ValueError,KeyError,TypeError,AttributeError,ArithmeticError):
            return self._bound_spending_analysis(period,None)
        return self._bound_spending_analysis(period, report)

    def spending_metrics(self) -> dict:
        """Expose a bounded recent cash-management trend.

        The range is selected by the server (six calendar months ending in
        the finance service's current date); callers and models cannot supply
        arbitrary periods or identifiers.  The returned projection remains
        cash-basis and read-only.
        """
        period = self.cashbook.today()
        end = period.strftime("%Y-%m")
        end_index = period.year * 12 + period.month - 1
        start_index = end_index - 5
        start = f"{start_index // 12:04d}-{start_index % 12 + 1:02d}"
        planning = getattr(self.cashbook, "planning", None)
        metrics = getattr(planning, "metrics", None)
        if not callable(metrics):
            return {
                "tool": "finance.spending_metrics", "domain": "finance",
                "mode": "deterministic-read-only", "mutated": False,
                "available": False, "start_period": start, "end_period": end,
                "rows": [], "totals": {},
                "message": "多月经营费用指标暂不可用，请打开财务工作台逐月核对。",
                "requires_human_confirmation": True,
                "coverage": "只读取最近六个月已确认收付款、经营归类、预算偏差和异常计数。",
                "data_boundary": "这不是权责发生制、会计利润、税务结论或银行实时余额。",
            }
        try:
            with planning_snapshot(self.cashbook) as (native,db):
                report = native.metrics(start, end, db)
        except (sqlite3.Error,OSError,ValueError,KeyError,TypeError,AttributeError,ArithmeticError):
            return self._bound_spending_metrics(None)
        return self._bound_spending_metrics(report)

    def receipt_search(self) -> dict:
        """Read the independent receipt inbox through its safe projection."""
        if self.receipt_inbox is None or not callable(getattr(self.receipt_inbox, "search", None)):
            return ReceiptInboxGateway._unavailable(
                "票据收件箱尚未接入职能工作台，请打开独立票据工作台核对。"
            )
        return self.receipt_inbox.search()

    def receipt_adjustments(self) -> dict:
        """Read red-letter/void relation metadata through the child process."""
        if (self.receipt_inbox is None
                or not callable(getattr(self.receipt_inbox, "adjustment_summary", None))):
            return ReceiptInboxGateway._adjustments_unavailable(
                "红字/作废关系尚未接入职能工作台，请打开独立票据工作台核对。"
            )
        return self.receipt_inbox.adjustment_summary()

    def receipt_knowledge_search(self, query: str) -> dict:
        """Expose only the receipt gateway's ephemeral metadata projection."""
        if (self.receipt_inbox is None
                or not callable(getattr(self.receipt_inbox, "knowledge_search", None))):
            return {
                "mode": "receipt-metadata-local-retrieval",
                "available": False,
                "results": [],
                "skipped": 0,
                "answer": "票据元数据检索尚未接入职能工作台，请打开独立票据工作台核对。",
                "receipt_summary": {},
                "data_boundary": "未接入不代表没有票据；请以独立票据工作台为准。",
            }
        return self.receipt_inbox.knowledge_search(query)

    @staticmethod
    def _bound_spending_analysis(period: str, report: dict) -> dict:
        """Strip identifiers and source rows from a planning overview."""
        if not isinstance(report, dict):
            return {
                "tool": "finance.spending_analysis", "domain": "finance",
                "mode": "deterministic-read-only", "mutated": False,
                "available": False, "period": period,
                "message": "月度费用分析没有足够的可核对数据，请打开财务工作台复核。",
                "requires_human_confirmation": True,
                "coverage": "只读取当前月份的计划、已确认收付款和预算差异；不创建记录、不修改归类、不执行付款。",
                "data_boundary": "这不是银行实时余额、会计利润、税务结论或自动付款建议。",
            }

        def money(value):
            return None if value is None else str(value)[:40]

        actual_source = report.get("actual") if isinstance(report.get("actual"), dict) else {}
        actual = {key: money(actual_source.get(key)) for key in (
            "gross_inflow", "refund_out", "net_inflow", "gross_outflow",
            "refund_in", "net_outflow", "net_cashflow")}

        plan_source = report.get("plan") if isinstance(report.get("plan"), dict) else None
        plan_data = plan_source.get("data") if plan_source else None
        plan = None
        if isinstance(plan_data, dict):
            lines = plan_data.get("lines")
            plan = {
                "present": True,
                "approval_status": str((plan_data.get("approval") or {}).get("status", "draft"))[:30],
                "planned_inflow": money(plan_data.get("planned_inflow")),
                "planned_outflow": money(plan_data.get("planned_outflow")),
                "line_count": len(lines) if isinstance(lines, list) else 0,
            }

        breakdown = []
        for row in report.get("breakdown", []) if isinstance(report.get("breakdown"), list) else []:
            if not isinstance(row, dict):
                continue
            breakdown.append({key: (str(row.get(key, ""))[:160] if key in {"category", "category_label", "cost_center"}
                                    else money(row.get(key)))
                              for key in ("category", "category_label", "cost_center", "planned", "gross",
                                          "refund", "actual", "committed", "projected_use", "difference",
                                          "available_after_commitment")})
            if len(breakdown) >= 50:
                break

        issues = []
        for row in report.get("issues", []) if isinstance(report.get("issues"), list) else []:
            if not isinstance(row, dict):
                continue
            issues.append({
                "kind": str(row.get("kind", ""))[:80],
                "category": str(row.get("category", ""))[:80] if row.get("category") is not None else None,
                "cost_center": str(row.get("cost_center", ""))[:160] if row.get("cost_center") is not None else None,
                "message": str(row.get("message", "需人工核对"))[:240],
                "amount": money(row.get("amount")),
                "case_status": str(row.get("case_status", ""))[:40] if row.get("case_status") is not None else None,
            })
            if len(issues) >= 50:
                break

        warnings = []
        for row in report.get("budget_warnings", []) if isinstance(report.get("budget_warnings"), list) else []:
            if not isinstance(row, dict):
                continue
            warnings.append({
                "kind": str(row.get("kind", ""))[:80],
                "category": str(row.get("category", ""))[:80],
                "cost_center": str(row.get("cost_center", ""))[:160],
                "amount": money(row.get("amount")),
            })
            if len(warnings) >= 50:
                break

        entries = report.get("entries") if isinstance(report.get("entries"), list) else []
        classification_counts = Counter(
            str(item.get("classification", "unknown"))[:40]
            for item in entries if isinstance(item, dict)
        )
        commitment_source = report.get("commitments") if isinstance(report.get("commitments"), dict) else {}
        commitment_items = commitment_source.get("items")
        commitment_summary = {
            key: commitment_source.get(key)
            for key in ("total", "due_in_month", "overdue", "due_by_end", "undated_purchase",
                        "needs_review_count", "budget_unassigned_count", "budget_stale_count",
                        "budget_released_count")
            if key in commitment_source
        }
        for key in ("total", "due_in_month", "overdue", "due_by_end", "undated_purchase"):
            if key in commitment_summary:
                commitment_summary[key] = money(commitment_summary[key])
        commitment_summary["item_count"] = len(commitment_items) if isinstance(commitment_items, list) else 0

        return {
            "tool": "finance.spending_analysis", "domain": "finance",
            "mode": "deterministic-read-only", "mutated": False,
            "available": True, "period": period, "plan": plan, "actual": actual,
            "variance": report.get("variance") if isinstance(report.get("variance"), dict) else None,
            "planned_other_outflow": money(report.get("planned_other_outflow")),
            "breakdown": breakdown, "issues": issues, "budget_warnings": warnings,
            "entry_summary": {"count": len(entries), "classifications": dict(classification_counts)},
            "commitment_summary": commitment_summary,
            "evidence_counts": {"entries": len(entries), "breakdown": len(breakdown),
                                 "issues": len(issues), "budget_warnings": len(warnings)},
            "requires_human_confirmation": True,
            "coverage": "只读取当前月份的计划、已确认收付款和预算差异；不创建记录、不修改归类、不执行付款。",
            "data_boundary": "仅统计有有效原件的已确认收付款；是否属于经营费用、归属和计划均由本人核对。这不是银行实时余额、会计利润、税务结论或自动付款建议。",
        }

    @staticmethod
    def _bound_spending_metrics(report: dict) -> dict:
        """Remove internal identifiers from the multi-month metrics view."""
        if not isinstance(report, dict):
            return {
                "tool": "finance.spending_metrics", "domain": "finance",
                "mode": "deterministic-read-only", "mutated": False,
                "available": False, "rows": [], "totals": {},
                "message": "多月经营费用指标没有足够的可核对数据，请打开财务工作台复核。",
                "requires_human_confirmation": True,
                "coverage": "只读取最近六个月已确认收付款、经营归类、预算偏差和异常计数。",
                "data_boundary": "这不是权责发生制、会计利润、税务结论或银行实时余额。",
            }

        def text(value, limit=80):
            return None if value is None else str(value)[:limit]

        rows = []
        for source in report.get("rows", []) if isinstance(report.get("rows"), list) else []:
            if not isinstance(source, dict):
                continue
            top = []
            for category in source.get("top_categories", []) if isinstance(source.get("top_categories"), list) else []:
                if not isinstance(category, dict):
                    continue
                top.append({key: text(category.get(key), 120) for key in (
                    "category", "category_label", "cost_center", "actual", "planned", "difference")})
                if len(top) >= 5:
                    break
            rows.append({
                "period": text(source.get("period"), 20),
                "actual": {key: text((source.get("actual") or {}).get(key), 40) for key in (
                    "gross_inflow", "refund_out", "net_inflow", "gross_outflow",
                    "refund_in", "net_outflow", "net_cashflow")},
                "operating_net_outflow": text(source.get("operating_net_outflow"), 40),
                "non_operating_net_outflow": text(source.get("non_operating_net_outflow"), 40),
                "unclassified_net_outflow": text(source.get("unclassified_net_outflow"), 40),
                "planned_inflow": text(source.get("planned_inflow"), 40),
                "planned_outflow": text(source.get("planned_outflow"), 40),
                "variance": {key: text((source.get("variance") or {}).get(key), 40)
                             for key in ("inflow", "outflow", "net_cashflow")}
                    if source.get("variance") is not None else None,
                "category_count": source.get("category_count", 0),
                "top_categories": top,
                "issue_count": source.get("issue_count", 0),
                "open_issue_count": source.get("open_issue_count", 0),
                "budget_warning_count": source.get("budget_warning_count", 0),
                "plan_approval_status": text(source.get("plan_approval_status"), 30),
            })
            if len(rows) >= 24:
                break
        totals = report.get("totals") if isinstance(report.get("totals"), dict) else {}
        total_keys = ("gross_inflow", "refund_out", "net_inflow", "gross_outflow",
                      "refund_in", "net_outflow", "net_cashflow", "operating_net_outflow",
                      "non_operating_net_outflow", "unclassified_net_outflow",
                      "planned_outflow", "planned_inflow")
        return {
            "tool": "finance.spending_metrics", "domain": "finance",
            "mode": "deterministic-read-only", "mutated": False,
            "available": True,
            "start_period": text(report.get("start_period"), 20),
            "end_period": text(report.get("end_period"), 20),
            "period_count": report.get("period_count", len(rows)),
            "rows": rows,
            "totals": {key: text(totals.get(key), 40) for key in total_keys if key in totals},
            "requires_human_confirmation": True,
            "coverage": "只读取最近六个月已确认收付款、经营归类、预算偏差和异常计数；不创建记录、不修改归类、不执行付款。",
            "data_boundary": report.get("data_boundary") or
                "这不是权责发生制、会计利润、税务结论或银行实时余额。",
        }

    def _purchase_checks(self):
        # This is an observation only: never call Reminders.scan or emit notices.
        adapter = PurchaseFollowup(self.people)
        with self.people.lock, self.people.admin.connect() as db:
            sources = adapter.reminder_sources(db)
        native_ids = {row['id'] for row in sources}
        checks = []
        for row in sources:
            data = row['data']
            if data['status'] in {'completed', 'cancelled'}:
                continue
            for step in data['definition']['steps']:
                current = data['steps'][step['key']]
                if current['status'] == 'pending':
                    checks.append({'id': row['id'], 'kind': 'purchase', 'step': step['key'],
                        'due': current['due'], 'message': data['title'] + '：' + step['title']})
                    break
        return native_ids, checks

    def workflow_status(self, domain: str, case_id: str, question: str,
                        focus: str | None = None) -> dict:
        if domain not in DOMAINS:
            raise Missing("没有找到该职能，请重新选择。")
        try:
            if str(UUID(case_id)) != case_id:
                raise ValueError()
        except (TypeError, ValueError, AttributeError):
            raise Missing("没有找到这条办理记录，请重新选择。") from None
        if focus is not None and focus not in FOCUSES:
            raise ValueError("请重新选择要核对的问题。")
        if choose_focus(question, focus) == 'history':
            return {"tool": domain + ".workflow_history", "domain": domain,
                    "mode": "deterministic-read-only", "mutated": False,
                    "case_id": case_id, "guidance": guide_history(self.workflows[domain], case_id)}
        row = self.workflows[domain].case(case_id)
        return {"tool": domain + ".workflow_status", "domain": domain,
                "mode": "deterministic-read-only", "mutated": False,
                "case_id": case_id, "guidance": guide_case(row, question, focus)}

    def _finance_checks(self) -> list[dict]:
        result = []
        with self.cashbook.lock, self.cashbook.store.connect() as db:
            for source_type, service in (("obligation", self.cashbook.obligations),
                                         ("reimbursement", self.cashbook.reimbursements),
                                         ("handover", self.cashbook.handovers)):
                for row in service.reminder_sources(db):
                    data = row["data"]
                    if data["status"] in {"completed", "cancelled"}:
                        continue
                    pending = []
                    for step in data["definition"]["steps"]:
                        current = data["steps"][step["key"]]
                        if current["status"] != "pending":
                            continue
                        pending.append((step["title"], current["due"]))
                    if pending:
                        names = "、".join(name for name, _ in pending[:3])
                        if len(pending) > 3:
                            names += f"等 {len(pending)} 项"
                        result.append({"id": row["id"], "kind": source_type,
                                       "due": min(due for _, due in pending),
                                       "message": data["title"] + "：" + names})
                        if len(result) >= 200:
                            return result
        return result


__all__ = ["ReadTools"]
