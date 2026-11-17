"""Explicit supplement references. Registration never determines legal effect."""
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import re
from typing import Literal

from pydantic import Field

from core.contracts import Command
from core.store import Conflict, Missing, encoded

SCHEMA = "contract-base-reference/1"
CONFIRMED_STATES = {"active", "completed", "archived", "superseded"}


class BaseContractReview(Command):
    confirmed: Literal[True]
    base_version: int = Field(ge=1)
    base_source_sha256: str = Field(pattern=r"[a-f0-9]{64}")
    note: str = Field(min_length=2, max_length=500)


def valid_fields(value):
    return (isinstance(value, dict) and all(isinstance(value.get(name), str) and value[name].strip()
            for name in ("title", "party", "amount", "due", "obligation")))


def base_identifier(data):
    if not isinstance(data, dict):
        raise Conflict("合同登记资料不完整，请保留原件并核对记录。")
    if not any(name in data for name in ("base_contract_id", "base_contract_snapshot", "base_contract_history")):
        return None
    value = data.get("base_contract_id")
    if not isinstance(value, str) or not value.strip() or len(value) > 80:
        raise Conflict("原合同关联资料不完整，请保留原件并核对记录，暂不继续办理。")
    return value


def source_valid(row):
    data = row.get("data")
    if not isinstance(data, dict):
        raise Conflict("合同登记资料不完整，请保留原件并核对记录。")
    source = data.get("source")
    if (row["kind"] != "contract" or not isinstance(source, str) or not 15 <= len(source) <= 100_000
            or sha256(source.encode("utf-8")).hexdigest() != data.get("source_sha256")):
        raise Conflict("合同原文资料不完整，请先对照原件核对，暂不登记关联。")
    status = data.get("status")
    if not isinstance(status, str) or status not in {"draft", *CONFIRMED_STATES}:
        raise Conflict("合同办理状态需要核对，请保留原件并检查登记记录。")
    if status in CONFIRMED_STATES and not valid_fields(data.get("fields")):
        raise Conflict("合同核对信息不完整，请先对照原件核对，暂不登记关联。")


def snapshot(parent):
    source_valid(parent)
    data = parent["data"]
    fields, review = data.get("fields"), data.get("review")
    if (data.get("status") not in CONFIRMED_STATES or not valid_fields(fields)
            or not isinstance(review, dict) or review.get("method") != "human-confirmed"):
        raise Conflict("请先核对原合同信息；未确认的草稿不能作为补充协议的关联依据。")
    return {"schema": SCHEMA, "id": parent["id"], "version": parent["version"],
            "status": data["status"], "source_sha256": data["source_sha256"], "fields": deepcopy(fields)}


def valid_saved(value, base_id):
    return (isinstance(value, dict) and value.get("schema") == SCHEMA and value.get("id") == base_id
            and type(value.get("version")) is int and value["version"] >= 1
            and isinstance(value.get("status"), str) and value["status"] in CONFIRMED_STATES
            and valid_fields(value.get("fields"))
            and isinstance(value.get("source_sha256"), str)
            and re.fullmatch(r"[a-f0-9]{64}", value["source_sha256"]) is not None)


def valid_history(value, base_id):
    if not isinstance(value, list) or len(value) > 1000:
        return False
    for entry in value:
        if (not isinstance(entry, dict) or not isinstance(entry.get("contract_id"), str)
                or not entry["contract_id"] or not isinstance(entry.get("by"), str) or not entry["by"].strip()
                or not isinstance(entry.get("note"), str) or not 2 <= len(entry["note"]) <= 500
                or not isinstance(entry.get("at"), str)
                or not valid_saved(entry.get("before"), base_id) or not valid_saved(entry.get("after"), base_id)):
            return False
        try:
            if datetime.fromisoformat(entry["at"].replace("Z", "+00:00")).tzinfo is None:
                return False
        except ValueError:
            return False
    return True


def intake_context(store, previous, base_id):
    if previous is not None and base_id is not None:
        raise Conflict("请选择替换版本或新增补充协议中的一种，不能同时登记两种关系。")
    if base_id is not None:
        parent = store.get(base_id)
        if parent["kind"] != "contract":
            raise Conflict("请选择原合同记录，不要选择原件或其他资料。")
        return {"base_contract_id": base_id, "base_contract_snapshot": snapshot(parent), "base_contract_history": []}
    previous_base = base_identifier(previous["data"]) if previous else None
    if previous_base is not None:
        data = previous["data"]
        if not valid_saved(data.get("base_contract_snapshot"), data["base_contract_id"]):
            raise Conflict("上一版的关联资料需要核对，请先打开原合同与协议检查。")
        if not valid_history(data.get("base_contract_history", []), previous_base):
            raise Conflict("关联历史资料需要核对，请保留原件并检查记录。")
        return {name: deepcopy(data.get(name, [])) for name in
                ("base_contract_id", "base_contract_snapshot", "base_contract_history")}
    return {}


def scoped_dedupe(original_key, context):
    if not context.get("base_contract_id"):
        return original_key
    return "supplement:" + sha256(encoded([SCHEMA, context["base_contract_id"], original_key]).encode("utf-8")).hexdigest()


def validate_confirmation(store, data, db):
    base_id = base_identifier(data)
    if base_id is None:
        return
    saved = data.get("base_contract_snapshot")
    if (not valid_saved(saved, base_id) or not valid_history(data.get("base_contract_history", []), base_id)
            or snapshot(store.get(base_id, db)) != saved):
        raise Conflict("原合同记录已变化，请先打开原合同并重新核对关联，再确认补充协议信息。")


def base_view(store, row, db):
    base_id = base_identifier(row["data"])
    if base_id is None:
        return None
    saved = row["data"].get("base_contract_snapshot")
    problems = []
    latest = None
    try:
        source_valid(row)
        latest = snapshot(store.get(base_id, db))
    except (Conflict, Missing):
        problems.append("关联原件或合同记录需要核对，请保留原资料并检查原合同。")
    if not valid_saved(saved, base_id):
        problems.append("此前关联资料不完整，请对照原合同和协议重新核对。")
    elif latest is not None and saved != latest:
        problems.append("原合同记录已变化，请对照原件重新核对本协议的关联。")
    history_ok = valid_history(row["data"].get("base_contract_history", []), base_id)
    if not history_ok:
        problems.append("此前关联历史资料需要核对，原记录保留，暂不继续登记关联意见。")
    return {"id": base_id, "title": (latest or {}).get("fields", {}).get("title", "原关联合同"),
            "saved_snapshot": deepcopy(saved), "current_snapshot": latest,
            "current": not problems, "problems": problems,
            "reviewable": latest is not None and valid_saved(saved, base_id) and history_ok
                          and row["data"].get("status") in ("draft", "active")}


def related_contracts(store, row, db):
    if row["kind"] != "contract":
        raise Conflict("请选择合同记录查看关联协议。")
    base_id = base_identifier(row["data"])
    children = []
    for raw in db.execute("SELECT * FROM records WHERE kind='contract' ORDER BY rowid"):
        child = store.row(raw)
        if isinstance(child["data"], dict) and child["data"].get("base_contract_id") == row["id"]:
            view = base_view(store, child, db)
            fields = child["data"].get("fields")
            fields = fields if isinstance(fields, dict) else {}
            children.append({"id": child["id"], "title": fields.get("title") or "待核对的补充协议",
                             "status": child["data"].get("status"), "association_current": view["current"]})
    return {"kind": "supplement" if base_id is not None else "contract",
            "base_contract": base_view(store, row, db), "supplements": children,
            "history": deepcopy(row["data"].get("base_contract_history", [])),
            "history_valid": valid_history(row["data"].get("base_contract_history", []), base_id),
            "boundary": "仅登记经本人核对的资料关联，原合同与补充协议分别保留；不认定法律效力或代替实际签署。"}


def recheck_base(store, row, body, actor, db):
    source_valid(row)
    data = row["data"]
    if data.get("status") not in {"draft", "active"}:
        raise Conflict("本协议当前只供查看，不能新增关联核对意见；请按办理流程核对状态。")
    base_id = base_identifier(data)
    if base_id is None:
        raise Conflict("这条合同没有登记补充协议关系，不能新增关联核对意见。")
    latest = snapshot(store.get(base_id, db))
    if (body.base_version, body.base_source_sha256) != (latest["version"], latest["source_sha256"]):
        raise Conflict("原合同资料已变化，请重新打开原件核对后保存。")
    history = data.get("base_contract_history", [])
    if not valid_history(history, base_id) or not valid_saved(data.get("base_contract_snapshot"), base_id):
        raise Conflict("关联历史资料需要核对，请保留原件并检查记录。")
    if len(history) >= 1000:
        raise Conflict("关联核对历史较多，请先归档历史资料后再继续；旧记录不会删除。")
    entry = {"contract_id": row["id"], "by": actor["username"], "at": datetime.now(timezone.utc).isoformat(),
             "note": body.note, "before": deepcopy(data["base_contract_snapshot"]), "after": deepcopy(latest)}
    return {**data, "base_contract_snapshot": latest, "base_contract_history": [*history, entry]}
