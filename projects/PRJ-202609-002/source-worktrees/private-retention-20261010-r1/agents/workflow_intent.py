"""Deterministic same-host fallback for choosing an enabled SOP template.

The optional local model remains the richer advisor.  This matcher is the
safe fallback used when that model is unavailable: it only inspects template
metadata already loaded by the workbench, never reads a case or source file,
and never creates a workflow.  Ambiguous or weak matches deliberately return
manual clarification instead of guessing.
"""

from __future__ import annotations

import re


_HINTS = {
    "finance": {
        "B-01": ("票据", "发票", "归档", "报票"),
        "B-02": ("月度", "月包", "交接", "代账", "补件", "签收"),
        "B-03": ("报销", "费用", "差旅"),
        "B-04": ("收付款", "应收", "应付", "流水", "往来", "结算", "回款"),
    },
    "legal": {
        "B-05": ("合同审查", "合同审核", "定稿", "条款", "合同意见"),
        "B-06": ("签署", "履约", "续约", "终止", "里程碑"),
    },
    "people": {
        "B-07": ("入职", "新员工", "录用", "到岗"),
        "B-08": ("转正", "调岗", "任职", "续签", "变更"),
        "B-09": ("离职", "离岗", "交接", "停用账号"),
    },
    "admin": {
        "B-10": ("采购", "买东西", "供应商", "到货", "验收"),
        "B-11": ("资产", "盘点", "维修", "报废", "领用", "归还"),
        "B-12": ("证照", "租赁", "订阅", "续期", "到期"),
        "B-13": ("会议", "纪要", "决议", "参会"),
        "B-14": ("用印", "盖章", "印章", "文件归档", "借阅"),
    },
}


def _text(row: dict) -> str:
    definition = row.get("data", {}).get("definition", {})
    pieces = [definition.get("code", ""), definition.get("name", ""), definition.get("purpose", "")]
    pieces.extend(step.get("title", "") for step in definition.get("steps", []))
    pieces.extend(step.get("instructions", "") for step in definition.get("steps", []))
    return " ".join(str(piece).casefold() for piece in pieces if piece)


def _ngrams(question: str) -> set[str]:
    compact = re.sub(r"\s+", "", question.casefold())
    # Only use short phrases; this prevents a long user sentence from
    # accidentally becoming an exact template key.
    return {compact[index:index + size] for size in (2, 3, 4)
            for index in range(max(0, len(compact) - size + 1))}


def _preview(definition: dict) -> dict:
    """Expose bounded template metadata for human preflight only.

    Material values, attachments, subjects, and case identifiers are never
    included.  The preview is deliberately a checklist, not a generated
    filing or a promise that any material is present.
    """
    return {
        "purpose": str(definition.get("purpose", ""))[:1200],
        "materials": [
            {
                "key": str(material.get("key", "")),
                "label": str(material.get("label", "")),
                "kind": str(material.get("kind", "text")),
                "required": bool(material.get("required", True)),
                "choices": [str(choice) for choice in material.get("choices", [])[:12]],
            }
            for material in definition.get("materials", [])[:40]
        ],
        "steps": [
            {
                "key": str(step.get("key", "")),
                "title": str(step.get("title", "")),
                "optional": bool(step.get("optional", False)),
                "due_days": step.get("due_days", 7),
            }
            for step in definition.get("steps", [])[:40]
        ],
    }


def suggest(domain: str, question: str, templates: list[dict]) -> dict:
    """Return a human-checkable template suggestion without mutating state."""
    if domain not in _HINTS:
        raise ValueError("助手不存在。")
    active = [row for row in templates if row.get("data", {}).get("status") == "active"]
    boundary = "仅使用已启用流程模板的名称、用途和步骤进行本机规则匹配；没有读取业务原件，也没有建立办理记录。"
    base = {
        "mode": "deterministic-template-match",
        "match": None,
        "candidates": [],
        "needs_clarification": True,
        "requires_human_confirmation": True,
        "proposed": False,
        "mutated": False,
        "data_boundary": boundary,
    }
    if not active:
        return {**base, "message": "当前职能没有已启用流程模板，请先在流程办理页启用模板。"}

    question_text = question.casefold().strip()
    ngrams = _ngrams(question_text)
    scored: list[tuple[int, int, dict]] = []
    for row in active:
        definition = row["data"]["definition"]
        text = _text(row)
        code = str(definition.get("code", ""))
        score = 0
        # Test and customer templates commonly extend the canonical SOP code
        # (for example ``B-10-CUSTOM``).  Keep the canonical hints while
        # avoiding any inference from retired or unknown templates.
        hint_phrases: tuple[str, ...] = tuple(
            phrase
            for canonical, phrases in _HINTS[domain].items()
            if code == canonical or code.startswith(f"{canonical}-")
            for phrase in phrases
        )
        # A domain reference phrase is stronger than generic word overlap.
        for phrase in hint_phrases:
            if phrase.casefold() in question_text and phrase.casefold() in text:
                score += 5
        for phrase in hint_phrases:
            if phrase.casefold() in question_text and phrase.casefold() not in text:
                # Custom template names often omit the reference code but use
                # the same business phrase. Keep this weak and bounded.
                score += 1
        score += sum(1 for token in ngrams if token in text and len(token) >= 2)
        scored.append((score, len(text), row))
    scored.sort(key=lambda item: (-item[0], item[1], item[2]["id"]))
    best = scored[0]
    second = scored[1][0] if len(scored) > 1 else 0
    # Return only a small, bounded set of human-selectable candidates when a
    # question is weak or tied.  This turns a failed guess into an actionable
    # clarification while keeping the matcher advisory and case-free.
    candidates = [
        {
            "template_id": row["id"],
            "name": row["data"]["definition"]["name"],
            "revision": row["data"]["revision"],
            "preview": _preview(row["data"]["definition"]),
        }
        for score, _length, row in scored[:3]
        if score > 0
    ]
    if best[0] < 2 or (len(scored) > 1 and best[0] <= second):
        return {
            **base,
            "candidates": candidates,
            "clarification_question": "你想办理哪一类事项？请从候选模板中选择，并核对适用范围。",
            "message": "规则匹配不够明确，请从候选模板中选择并核对适用范围。",
        }
    definition = best[2]["data"]["definition"]
    selected = {
        "template_id": best[2]["id"], "name": definition["name"],
        "revision": best[2]["data"]["revision"], "preview": _preview(definition),
    }
    return {**base,
            "match": selected,
            "candidates": candidates,
            "needs_clarification": False,
            "message": "已按本机规则找到一个可能适用的流程；请核对模板和办理对象，再生成待确认建议。"}


__all__ = ["suggest"]
