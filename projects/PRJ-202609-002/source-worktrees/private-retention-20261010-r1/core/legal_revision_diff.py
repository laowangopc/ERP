"""Bounded local comparison between successive contract versions.

The comparison is evidence oriented with both lines and numbered source clauses. It does not
decide whether a change is acceptable, does not generate replacement wording,
and never sends contract text to a model or external service.  A person must
record a disposition against the exact current/previous source hashes before a
revision review is considered handled.
"""

from datetime import datetime, timezone
from difflib import SequenceMatcher
from hashlib import sha256
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field

from core.contracts import Command
from core.legal_clause_diff import SCHEMA as CLAUSE_SCHEMA, build_clause_comparison, project_reviews
from core.store import Conflict, Missing
from core.store import encoded


DIFF_SCHEMA = "contract-revision-diff/1"
MAX_HUNKS = 80
MAX_LINES_PER_SIDE = 16
MAX_LINE_CHARS = 360
MAX_COMPARE_LINES = 2000

STAGES = {
    "draft": "草稿",
    "active": "已确认",
    "completed": "已办结",
    "archived": "已归档",
    "superseded": "已被替代",
}


class RevisionReviewCommand(Command):
    confirmed: Literal[True]
    comparison_fingerprint: str = Field(pattern=r"[a-f0-9]{64}")
    disposition: Literal["accepted", "rejected", "deferred"]
    note: str = Field(min_length=2, max_length=500)


def _source(row):
    if row["kind"] != "contract":
        raise HTTPException(404, "请选择合同记录。")
    source = row["data"].get("source")
    digest = row["data"].get("source_sha256")
    if not isinstance(source, str) or not 15 <= len(source) <= 100_000 or not isinstance(digest, str):
        raise Conflict("合同正文缺失或不完整，不能比较版本。")
    actual = sha256(source.encode("utf-8")).hexdigest()
    if actual != digest:
        raise Conflict("合同正文校验未通过，请停止比较并检查原件。")
    return source, digest


def _meta(row):
    source, digest = _source(row)
    return {
        "id": row["id"],
        "version": row["version"],
        "status": row["data"].get("status"),
        "stage": STAGES.get(row["data"].get("status"), "未知"),
        "source_sha256": digest,
        "line_count": len(source.splitlines()),
    }


def _bounded_lines(lines):
    clipped = []
    clipped_chars = False
    for line in lines[:MAX_LINES_PER_SIDE]:
        value = line.replace("\r", "")
        clipped_chars = clipped_chars or len(value) > MAX_LINE_CHARS
        clipped.append(value[:MAX_LINE_CHARS] + ("…" if len(value) > MAX_LINE_CHARS else ""))
    omitted = max(0, len(lines) - len(clipped))
    return clipped, omitted, clipped_chars


def build_diff(previous, current):
    """Build a bounded comparison and a fingerprint for human confirmation."""
    previous_source, _ = _source(previous)
    current_source, _ = _source(current)
    old_lines = previous_source.splitlines()
    new_lines = current_source.splitlines()
    meta = {"previous": _meta(previous), "current": _meta(current)}
    if max(len(old_lines), len(new_lines)) > MAX_COMPARE_LINES:
        return {
            "schema": DIFF_SCHEMA,
            "available": False,
            **meta,
            "reason": "合同正文行数较多，暂不能自动逐行比较；请下载两份原件人工核对。",
            "data_boundary": "本次未执行自动比较，也未调用模型或外部服务。",
        }
    matcher = SequenceMatcher(None, old_lines, new_lines, autojunk=True)
    hunks = []
    truncated = False
    for tag, old_start, old_end, new_start, new_end in matcher.get_opcodes():
        if tag == "equal":
            continue
        if len(hunks) >= MAX_HUNKS:
            truncated = True
            break
        old_values, old_omitted, old_clipped = _bounded_lines(old_lines[old_start:old_end])
        new_values, new_omitted, new_clipped = _bounded_lines(new_lines[new_start:new_end])
        truncated = truncated or bool(old_omitted or new_omitted or old_clipped or new_clipped)
        hunks.append({
            "kind": "added" if tag == "insert" else "removed" if tag == "delete" else "changed",
            "old_start": old_start + 1,
            "old_count": old_end - old_start,
            "new_start": new_start + 1,
            "new_count": new_end - new_start,
            "old_lines": old_values,
            "new_lines": new_values,
            "old_omitted": old_omitted,
            "new_omitted": new_omitted,
        })
    # The record version changes when the human review itself is stored.  The
    # comparison fingerprint must therefore bind to the two source identities
    # and hashes, not to the enclosing record's mutable audit version.
    fingerprint_payload = {
        "schema": DIFF_SCHEMA,
        "previous": {"id": meta["previous"]["id"], "source_sha256": meta["previous"]["source_sha256"]},
        "current": {"id": meta["current"]["id"], "source_sha256": meta["current"]["source_sha256"]},
        "hunks": hunks,
        "truncated": truncated,
    }
    fingerprint = sha256(encoded(fingerprint_payload).encode("utf-8")).hexdigest()
    return {
        "schema": DIFF_SCHEMA,
        "available": True,
        **meta,
        "hunks": hunks,
        "change_count": len(hunks),
        "truncated": truncated,
        "comparison_fingerprint": fingerprint,
        "clause_comparison": build_clause_comparison(previous_source, current_source, previous["id"], current["id"]),
        "message": "仅显示前后版本的部分文字差异；请分别打开两份原件判断条款含义。",
        "data_boundary": "仅比较本地已保存正文；不生成修订文本、不作法律结论、不调用模型或外部服务。",
    }


class LegalRevisionDiff:
    def __init__(self, legal, auth, *, mode="synthetic-only"):
        self.legal = legal
        self.router = APIRouter(prefix="/api/legal", dependencies=[Depends(auth.read)])
        Body = RevisionReviewCommand

        def resolve(object_id, current=None, db=None):
            current = current or legal.store.get(object_id, db)
            previous_id = current["data"].get("previous_id")
            if not previous_id:
                return current, {
                    "schema": DIFF_SCHEMA,
                    "available": False,
                    "reason": "当前合同没有登记上一版，暂时没有可比较的版本。",
                    "current": _meta(current),
                    "data_boundary": "仅比较本地已保存正文；不生成修订文本、不作法律结论。",
                }
            try:
                previous = legal.store.get(previous_id, db)
            except Missing:
                return current, {
                    "schema": DIFF_SCHEMA,
                    "available": False,
                    "reason": "登记的上一版已不存在，不能静默忽略版本链。",
                    "current": _meta(current),
                    "data_boundary": "仅比较本地已保存正文；不生成修订文本、不作法律结论。",
                }
            result = build_diff(previous, current)
            if result.get("clause_comparison"):
                result["clause_comparison"] = project_reviews(result["clause_comparison"],
                                                             current["data"].get("clause_revision_review"))
            return current, result

        def writable(current):
            if current["data"].get("status") not in {"draft", "active"}:
                raise Conflict("这份合同当前只供查看，不能新增审阅意见；请先按办理流程核对合同状态。")

        @self.router.get("/records/{object_id}/revision-diff")
        def preview(object_id: str):
            current, result = resolve(object_id)
            stored = current["data"].get("revision_review")
            comparison = result.get("clause_comparison", {})
            fresh = (stored and stored.get("comparison_fingerprint") == result.get("comparison_fingerprint")
                     and stored.get("clause_decision_fingerprint") == comparison.get("decision_fingerprint"))
            if result.get("available") and fresh:
                result["reviewed"] = stored.get("reviewed")
                result["status"] = stored.get("status", "pending")
            else:
                result["reviewed"] = None
                result["status"] = "pending"
            result["historical_review"] = stored.get("reviewed") if stored and not fresh else None
            return result

        @self.router.post("/records/{object_id}/revision-diff/clauses/{change_id}/review", dependencies=[Depends(auth.write)])
        def submit_clause(object_id: str, change_id: str, body: Body, actor=Depends(auth.write)):
            def change(current, db):
                writable(current)
                _, result = resolve(object_id, current=current, db=db)
                comparison = result.get("clause_comparison")
                if not comparison or not comparison["available"]:
                    raise Conflict((comparison or result).get("reason") or "请先打开两份原件完整核对。")
                if body.comparison_fingerprint != comparison["comparison_fingerprint"]:
                    raise Conflict("版本内容已变化，请刷新后重新核对本项。")
                selected = next((c for c in comparison["changes"] if c["id"] == change_id), None)
                if selected is None:
                    raise Conflict("这处变更已不属于当前比较，请刷新后重新选择。")
                old = current["data"].get("clause_revision_review") or {}
                matches = (old.get("schema") == CLAUSE_SCHEMA and all(old.get(k) == comparison[k] for k in
                           ("comparison_fingerprint", "previous_source_sha256", "current_source_sha256")))
                prior = list(old.get("prior_comparisons", []))
                if old and not matches:
                    prior.append({k: v for k, v in old.items() if k != "prior_comparisons"})
                decisions = dict(old.get("decisions", {})) if matches else {}
                history = list(decisions.get(change_id, {}).get("history", []))
                if len(history) >= 1000 or len(prior) >= 1000:
                    raise Conflict("本项历史记录较多，请先归档审阅记录后再继续。")
                entry = {"label": selected["label"], "disposition": body.disposition, "note": body.note,
                         "by": actor["username"], "at": datetime.now(timezone.utc).isoformat()}
                decisions[change_id] = {**entry, "history": [*history, entry]}
                stored = {"schema": CLAUSE_SCHEMA, "comparison_fingerprint": comparison["comparison_fingerprint"],
                          "previous_source_sha256": comparison["previous_source_sha256"],
                          "current_source_sha256": comparison["current_source_sha256"],
                          "decisions": decisions, "prior_comparisons": prior}
                return {**current["data"], "clause_revision_review": stored}
            return legal.store.change(object_id, body.version, "legal.revision_clause_reviewed", body.key,
                                      {**body.model_dump(mode="json"), "change_id": change_id}, change)

        @self.router.post("/records/{object_id}/revision-diff/review", dependencies=[Depends(auth.write)])
        def submit(object_id: str, body: Body, actor=Depends(auth.write)):
            def change(current, db):
                writable(current)
                _current, result = resolve(object_id, current=current, db=db)
                if not result.get("available"):
                    raise Conflict(result.get("reason", "没有可比较的上一版。"))
                if body.comparison_fingerprint != result["comparison_fingerprint"]:
                    raise Conflict("版本内容已变化，请刷新后重新比较。")
                clauses = result.get("clause_comparison", {})
                if body.disposition == "accepted" and not clauses.get("all_accepted"):
                    raise Conflict("还有变更未接受。请逐项核对并保存意见，再作出总体处理。")
                stamp = datetime.now(timezone.utc).isoformat()
                reviewed = {
                    "schema": DIFF_SCHEMA,
                    "comparison_fingerprint": result["comparison_fingerprint"],
                    "previous_source_sha256": result["previous"]["source_sha256"],
                    "current_source_sha256": result["current"]["source_sha256"],
                    "clause_decision_fingerprint": clauses.get("decision_fingerprint"),
                    "status": "reviewed" if body.disposition != "deferred" and clauses.get("all_handled") else "pending",
                    "reviewed": {"by": actor["username"], "at": stamp, "note": body.note,
                                 "disposition": body.disposition},
                }
                return {**current["data"], "revision_review": reviewed}
            return legal.store.change(object_id, body.version, "legal.revision_reviewed", body.key,
                                      body.model_dump(mode="json"), change)


__all__ = ["LegalRevisionDiff", "RevisionReviewCommand", "build_diff"]
