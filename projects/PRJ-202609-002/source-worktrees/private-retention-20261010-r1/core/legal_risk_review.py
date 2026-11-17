"""Local clause checks plus saved, source-grounded semantic annotations.

This is a traceable checklist, not a legal opinion. Preview and human handling
never call a model: separately requested annotations must already be saved,
current and grounded in the complete stored source. The owner must accept,
reject or defer every candidate; this route performs no business action.
"""

from bisect import bisect_left
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import re
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field

from core.contracts import Command, Input
from core.store import Conflict, Missing
from core.legal_document_archive_verify import risk_checklist


CHECKLIST_VERSION = "local-clause-checks/1"
MAX_CHECKS = 50

# These are deliberately phrased as review questions.  A hit is a cue to read
# the whole clause, never a claim that the contract is defective.
CHECKS = (
    ("payment", "付款与结算", "medium", r"付款|结算|payment|settlement", "核对付款触发条件、发票/验收前置和逾期后果。"),
    ("late-performance", "逾期与违约责任", "high", r"违约金|违约责任|逾期|滞纳|penalty|liquidated", "核对触发条件、计算基数、上限和双方责任是否对称。"),
    ("termination", "解除与终止", "high", r"解除|终止|termination|terminate", "核对通知方式、期限、解除条件及终止后的结算和资料返还。"),
    ("renewal", "续期与自动续约", "medium", r"自动续期|自动续约|续租|续签|renewal|renew", "核对续期触发、提前通知期限和不续约流程。"),
    ("confidentiality", "保密义务", "medium", r"保密|保密义务|confidential|non-disclosure", "核对保密范围、例外、期限和违约处理。"),
    ("personal-data", "个人信息与数据", "high", r"个人信息|敏感个人信息|数据处理|隐私|personal data|privacy", "核对处理目的、权限、保存期限、跨境和安全责任。"),
    ("liability", "赔偿与责任限制", "high", r"赔偿|赔付|责任限制|责任上限|indemn|liability", "核对责任范围、上限、例外和索赔程序。"),
    ("dispute", "争议解决", "high", r"争议|仲裁|诉讼|管辖|dispute|arbitration|jurisdiction", "核对适用法律、管辖/仲裁机构、地点和语言。"),
    ("intellectual-property", "知识产权", "medium", r"知识产权|著作权|专利|商标|许可|intellectual property|copyright", "核对成果归属、许可范围、交付物和第三方权利。"),
    ("acceptance-audit", "验收与审计", "medium", r"验收|审计|检查|audit|acceptance", "核对验收标准、期限、拒收/整改机制和审计边界。"),
)


class RiskDecision(Input):
    check_id: str = Field(pattern=r"[a-z][a-z0-9-]{1,40}")
    disposition: Literal["accepted", "rejected", "deferred"]
    note: str = Field(min_length=2, max_length=500)


class RiskReviewCommand(Command):
    confirmed: Literal[True]
    decisions: list[RiskDecision] = Field(default_factory=list, max_length=MAX_CHECKS)
    note: str = Field(min_length=2, max_length=500)


def _record_source(row):
    if row["kind"] != "contract":
        raise HTTPException(404, "请选择合同记录。")
    source = row["data"].get("source")
    digest = row["data"].get("source_sha256")
    if not isinstance(source, str) or not 15 <= len(source) <= 100_000 or not isinstance(digest, str):
        raise Conflict("合同正文缺失或不完整，不能生成审阅线索。")
    if sha256(source.encode("utf-8")).hexdigest() != digest:
        raise Conflict("合同正文校验未通过，请停止审阅并检查原件。")
    return source, digest


def build_review(source: str, digest: str) -> dict:
    checks = []
    newlines = [match.start() for match in re.finditer("\n", source)]
    for check_id, label, severity, expression, suggestion in CHECKS:
        matches = []
        seen_lines = set()
        for match in re.finditer(expression, source, flags=re.IGNORECASE):
            start, end = match.span()
            line = bisect_left(newlines, start) + 1
            if line in seen_lines:
                continue
            seen_lines.add(line)
            line_start = newlines[line - 2] + 1 if line > 1 else 0
            line_end = newlines[line - 1] if line <= len(newlines) else len(source)
            quote_start = max(line_start, start - 48)
            quote_end = min(line_end, end + 64)
            quote = source[quote_start:quote_end].replace("\r", "").strip()
            if quote_start > line_start:
                quote = "…" + quote
            if quote_end < line_end:
                quote += "…"
            matches.append({"quote": quote, "line": line, "start": start, "end": end})
            if len(matches) == 5:
                break
        checks.append({
            "id": check_id,
            "label": label,
            "severity": severity,
            "status": "candidate" if matches else "not-found",
            "evidence": matches,
            "question": suggestion,
            "note": "文本命中仅代表待核对线索，不是法律结论；请打开原件阅读完整条款。",
        })
    candidate_count = sum(item["status"] == "candidate" for item in checks)
    return {
        "schema": "contract-risk-review/1",
        "checklist_version": CHECKLIST_VERSION,
        "source_sha256": digest,
        "checks": checks,
        "candidate_count": candidate_count,
        "message": "已生成本地审阅线索。未命中不代表不存在风险，命中也不代表条款有问题。",
        "data_boundary": "仅扫描本地已保存合同正文；不调用模型、不发送云端、不修改合同字段。",
    }


class LegalRiskReview:
    def __init__(self, legal, auth, *, mode="synthetic-only"):
        self.legal = legal
        self.router = APIRouter(prefix="/api/legal", dependencies=[Depends(auth.read)])
        Body = RiskReviewCommand

        @self.router.get("/records/{object_id}/risk-review")
        def preview(object_id: str):
            row = legal.store.get(object_id)
            source, digest = _record_source(row)
            current = row["data"].get("risk_review")
            stale = bool(current and current.get("source_sha256") != digest)
            blocked = False
            try:
                review = self.build(row, source, digest)
            except (ValueError, TypeError, KeyError, AttributeError):
                review = build_review(source, digest)
                blocked = True
            if 'semantic_review' in row['data']:
                model = row['data']['semantic_review']
                review['model_status'] = {key: model.get(key) for key in
                    ('id', 'state', 'model', 'requested', 'completed_at', 'failure')} if isinstance(model, dict) else {'state':'unavailable'}
                review['model_status']['blocked'] = blocked
            stale = stale or blocked
            if current and 'semantic_review' in row['data']:
                stale = stale or current.get('semantic_review') != review.get('semantic_review')
            if current and not stale:
                review["decisions"] = current.get("decisions", [])
                review["reviewed"] = current.get("reviewed")
                review["status"] = current.get("status", "pending")
            else:
                review["decisions"] = []
                review["reviewed"] = None
                review["status"] = "pending"
            review["stale"] = stale
            return review

        @self.router.post("/records/{object_id}/risk-review", dependencies=[Depends(auth.write)])
        def submit(object_id: str, body: Body, actor=Depends(auth.write)):
            def change(current, db):
                source, digest = _record_source(current)
                if self.legal.document_versions.ledger(current)['signed']:
                    raise Conflict('当前文稿已有核对的签署文件，请建立新版本后继续审阅；原记录保留。')
                try:
                    review = self.build(current, source, digest)
                except (ValueError, TypeError, KeyError, AttributeError):
                    raise Conflict('模型意见尚未就绪或依据已变化，请先完成处理，或明确转为人工审阅。') from None
                candidates = {item["id"] for item in review["checks"] if item["status"] == "candidate"}
                decisions = [item.model_dump(mode="json") for item in body.decisions]
                ids = [item["check_id"] for item in decisions]
                if len(ids) != len(set(ids)) or set(ids) != candidates:
                    raise Conflict("请逐项处理所有命中的审阅线索，不能遗漏或添加未知项目。")
                if any(item["disposition"] == "deferred" for item in decisions):
                    status = "pending"
                else:
                    status = "reviewed"
                stamp = datetime.now(timezone.utc).isoformat()
                stored = {**review, "decisions": decisions, "status": status,
                          "reviewed": {"by": actor["username"], "at": stamp, "note": body.note}}
                updated = {**current["data"], "risk_review": stored}
                if 'semantic_review' in current['data'] and current['data'].get('risk_review') is not None:
                    history = current['data'].get('semantic_risk_review_history', [])
                    if type(history) is not list:
                        raise Conflict('旧审阅意见需要核对，请保留原记录。')
                    updated['semantic_risk_review_history'] = [*deepcopy(history), deepcopy(current['data']['risk_review'])]
                return updated
            return legal.store.change(object_id, body.version, "legal.risk_reviewed", body.key,
                                      body.model_dump(mode="json"), change)

    @staticmethod
    def build(row, source, digest):
        return (risk_checklist(source, digest, context=row) if 'semantic_review' in row['data']
                else build_review(source, digest))


__all__ = ["LegalRiskReview", "RiskReviewCommand", "RiskDecision", "build_review"]
