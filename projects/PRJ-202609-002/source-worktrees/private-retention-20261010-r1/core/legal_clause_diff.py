"""Deterministic source alignment, not a semantic or legal equivalence decision."""
from bisect import bisect_right
from difflib import SequenceMatcher
from hashlib import sha256
import re
import unicodedata

from core.store import encoded

SCHEMA = "contract-clause-comparison/1"
MAX_CHANGES = 100
MAX_EXCERPT = 2000
HEADING = re.compile(
    r"^[ \t]*(?:第(?P<cn>[零〇一二三四五六七八九十百千\d０-９]+)条"
    r"|(?:Article|Clause)[ \t]+(?P<en>\d+(?:\.\d+)*)(?=[ \t:：.]|$)"
    r"|(?P<num>\d+(?:\.\d+)*)(?:[.)、．:：]|[ \t]+))", re.IGNORECASE)


def digest(value):
    return sha256(encoded(value).encode("utf-8")).hexdigest()


def _number(value):
    value = unicodedata.normalize("NFKC", value)
    if re.fullmatch(r"\d+(?:\.\d+)*", value):
        parts = value.split(".")
        if len(parts) > 4 or any(int(x) > 9999 for x in parts):
            return None
        return ".".join(str(int(x)) for x in parts)
    digits = dict(zip("零〇一二三四五六七八九", (0, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9)))
    units = {"十": 10, "百": 100, "千": 1000}
    total, pending, last_unit = 0, None, 10000
    for ch in value:
        if ch in digits:
            if pending not in (None, 0):
                return None
            pending = digits[ch]
        elif ch in units:
            unit = units[ch]
            if unit >= last_unit:
                return None
            total += (pending if pending is not None else 1) * unit
            pending, last_unit = None, unit
        else:
            return None
    return str(total + (pending or 0)) if value else None


def _lines(source):
    values = source.splitlines(keepends=True)
    starts, offset = [], 0
    for line in values:
        starts.append(offset)
        offset += len(line)
    return values, starts


def _sections(source):
    lines, starts = _lines(source)
    headings = []
    for line, offset in zip(lines, starts):
        match = HEADING.match(line.rstrip("\r\n"))
        if match:
            number = _number(next(x for x in match.groups() if x is not None))
            if number is None:
                return None
            headings.append(("article:" + number, offset, line.strip()))
    if not headings or len({x[0] for x in headings}) != len(headings):
        return None
    if headings[0][1]:
        headings.insert(0, ("preamble", 0, "前言"))
    return [{"key": key, "start": start,
             "end": headings[i + 1][1] if i + 1 < len(headings) else len(source), "label": label}
            for i, (key, start, label) in enumerate(headings)]


def _location(source, start, end):
    if start == end:
        return None
    _, starts = _lines(source)
    text = source[start:end]
    return {"char_start": start, "char_end": end,
            "line_start": bisect_right(starts, start), "line_end": bisect_right(starts, end - 1),
            "sha256": sha256(text.encode("utf-8")).hexdigest(),
            "excerpt": text[:MAX_EXCERPT] + ("…" if len(text) > MAX_EXCERPT else ""),
            "truncated": len(text) > MAX_EXCERPT}


def build_clause_comparison(previous_source, current_source, previous_id, current_id):
    identity = {"schema": SCHEMA, "previous_id": previous_id, "current_id": current_id,
                "previous_source_sha256": sha256(previous_source.encode("utf-8")).hexdigest(),
                "current_source_sha256": sha256(current_source.encode("utf-8")).hexdigest()}
    old, new = _sections(previous_source), _sections(current_source)
    changes = []
    mode = "numbered_clauses" if old is not None and new is not None else "source_fragments"
    if mode == "numbered_clauses":
        old_map, new_map = {s["key"]: s for s in old}, {s["key"]: s for s in new}
        common = set(old_map) & set(new_map)
        old_order = [s["key"] for s in old if s["key"] in common]
        new_order = [s["key"] for s in new if s["key"] in common]
        stable = set()
        matcher = SequenceMatcher(None, old_order, new_order, autojunk=False)
        for tag, a, b, _, _ in matcher.get_opcodes():
            if tag == "equal":
                stable.update(old_order[a:b])
        for key in [s["key"] for s in new] + [s["key"] for s in old if s["key"] not in new_map]:
            before, after = old_map.get(key), new_map.get(key)
            moved = key in common and key not in stable
            changed = bool(before and after and previous_source[before["start"]:before["end"]]
                           != current_source[after["start"]:after["end"]])
            if before and after and not changed and not moved:
                continue
            changes.append({"kind": "added" if before is None else "removed" if after is None
                            else "changed" if changed else "moved", "moved": moved,
                            "key": key, "label": (after or before)["label"],
                            "previous": _location(previous_source, before["start"], before["end"]) if before else None,
                            "current": _location(current_source, after["start"], after["end"]) if after else None})
        notice = "按正文中唯一编号对应条款；编号相同不代表法律含义相同，请对照完整原件。"
    else:
        old_lines, old_starts = _lines(previous_source)
        new_lines, new_starts = _lines(current_source)
        old_starts.append(len(previous_source)); new_starts.append(len(current_source))
        matcher = SequenceMatcher(None, old_lines, new_lines, autojunk=False)
        for tag, a, b, c, d in matcher.get_opcodes():
            if tag == "equal":
                continue
            changes.append({"kind": "added" if tag == "insert" else "removed" if tag == "delete" else "changed",
                            "moved": False, "key": None, "label": f"正文变更 {len(changes) + 1}",
                            "previous": _location(previous_source, old_starts[a], old_starts[b]),
                            "current": _location(current_source, new_starts[c], new_starts[d])})
        notice = "正文没有可靠的唯一条款编号，以下按原文变化片段核对，不自动判断条款对应关系。"
    for change in changes:
        change["id"] = digest({**identity, "mode": mode, "change": change})
    fingerprint = digest({**identity, "mode": mode, "changes": [c["id"] for c in changes]})
    available = len(changes) <= MAX_CHANGES
    return {**identity, "mode": mode, "available": available, "notice": notice,
            "comparison_fingerprint": fingerprint, "change_count": len(changes),
            "changes": changes if available else [],
            "reason": None if available else "变更数量较多，不能只核对部分后接受版本；请下载两份原件完整人工复核。"}


def project_reviews(comparison, stored):
    """Only exact current comparison opinions count; retain historical records."""
    matches = bool(stored and stored.get("schema") == SCHEMA
                   and all(stored.get(k) == comparison[k] for k in
                           ("comparison_fingerprint", "previous_source_sha256", "current_source_sha256")))
    decisions = stored.get("decisions", {}) if matches else {}
    decisions = decisions if isinstance(decisions, dict) else {}
    identities = {c["id"] for c in comparison["changes"]}
    valid = {k: v for k, v in decisions.items() if k in identities
             and isinstance(v, dict) and v.get("disposition") in {"accepted", "rejected", "deferred"}
             and isinstance(v.get("note"), str) and 2 <= len(v["note"].strip()) <= 500
             and isinstance(v.get("by"), str) and bool(v["by"].strip())
             and isinstance(v.get("at"), str) and bool(v["at"])
             and isinstance(v.get("history"), list) and bool(v["history"])
             and v["history"][-1] == {k: item for k, item in v.items() if k != "history"}}
    projected = []
    for change in comparison["changes"]:
        opinion = valid.get(change["id"])
        projected.append({**change, "reviewed": {k: v for k, v in opinion.items() if k != "history"} if opinion else None,
                          "history": opinion.get("history", []) if opinion else []})
    reviewed_count = sum(v["disposition"] != "deferred" for v in valid.values())
    all_handled = comparison["available"] and reviewed_count == comparison["change_count"]
    all_accepted = all_handled and all(v["disposition"] == "accepted" for v in valid.values())
    older = list(stored.get("prior_comparisons", [])) if stored else []
    if stored and not matches:
        older.append({k: v for k, v in stored.items() if k != "prior_comparisons"})
    return {**comparison, "changes": projected, "stale": bool(stored and not matches),
            "reviewed_count": reviewed_count, "opinion_count": len(valid), "all_handled": all_handled,
            "all_accepted": all_accepted, "decision_fingerprint": digest(valid),
            "prior_comparison_count": len(older), "prior_reviews": older}
