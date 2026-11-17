"""Domain-local, case-scoped conversation history for SOP guidance.

Only the owning domain stores questions and answers.  Every response is based on
the current workflow projection; saved replies become visibly stale when its
source state changes.  No model, cross-domain read or business write is used.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from core.store import Conflict, Missing, Store, encoded
from agents.workflow_guide import choose_focus, guide_case
from agents.workflow_history import BOUNDARY as HISTORY_BOUNDARY, history_bundle


MAX_TURNS = 30
DATA_BOUNDARY = "这条对话保存在内网中心主机的当前职能资料中；没有发送云端，也没有修改办理记录。"
FOLLOWUP_QUESTIONS = frozenset({"那现在呢", "现在呢", "那接下来呢", "还有呢", "继续", "还有什么", "现在怎么样"})


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _source_token(case: dict) -> str:
    """Bind an answer to current workflow *and* linked business observations."""
    basis = {
        "case_version": case["version"],
        "status": case["data"]["status"],
        "steps": case["data"]["steps"],
        "applicability": case["applicability"],
        "ready_steps": case["ready_steps"],
        "missing_materials": case["missing_materials"],
        "step_checks": case["step_checks"],
        "business_check": case.get("business_check"),
    }
    if case.get('policy_check'):
        basis['policy_check'] = case['policy_check']
    if case.get('binding_check'):
        basis['binding_check'] = case['binding_check']
    if case.get('incident_check'):
        basis['incident_check'] = case['incident_check']
    return sha256(encoded(basis).encode("utf-8")).hexdigest()


def _plan(case: dict) -> list[dict]:
    return [
        {
            "key": step["key"],
            "title": step["title"],
            "status": case["data"]["steps"][step["key"]]["status"],
            "applicability": case["applicability"][step["key"]],
            "blockers": case["step_checks"][step["key"]],
        }
        for step in case["data"]["definition"]["steps"]
    ]


class AgentConversations:
    def __init__(self, root: Path, domain: str, workflows, *, mode: str):
        self.domain = domain
        self.workflows = workflows
        self.store = Store(Path(root) / domain / "agent-conversations", domain,
                           mode=mode, namespace="agent_conversation")

    def _stored(self, conversation_id: str) -> dict:
        row = self.store.get(conversation_id)
        if row["kind"] != "agent_conversation":
            raise Missing("没有找到这条对话，请重新选择。")
        return row

    def _case(self, case_id: str) -> dict:
        return self.workflows.case(case_id)

    def _present(self, row: dict, case: dict, history=None, history_token=None) -> dict:
        token = _source_token(case) if history is None else None
        if history_token is None and any(turn['focus'] == 'history' for turn in row['data']['turns']):
            _, _, history_token = history_bundle(self.workflows, case['id'])
        result = deepcopy(row)
        result["case"] = {"id": case["id"], "title": case["data"]["title"],
                          "status": case["data"]["status"], "version": case["version"]}
        result["plan"] = _plan(case) if history is None else []
        result["missing_materials"] = [field["label"] for field in case["missing_materials"]] if history is None else []
        result["data_boundary"] = DATA_BOUNDARY if history is None else HISTORY_BOUNDARY
        if history is not None:
            result['current_plan_available'] = False
            result['historical_only'] = True
            result['current_native_validated'] = False
        if case.get('incident_check'):
            result['incident_check'] = deepcopy(case['incident_check'])
        for turn in result["data"]["turns"]:
            expected = history_token if turn['focus'] == 'history' else token
            turn["needs_recheck"] = expected is None or turn["source_token"] != expected
            del turn["source_token"]
        return result

    def start(self, case_id: str, key: str) -> dict:
        case = self._case(case_id)
        row = self.store.create("agent_conversation", {"case_id": case_id, "turns": []}, key)
        return self._present(row, case)

    def list(self, case_id: str) -> list[dict]:
        self._case(case_id)
        return [
            {"id": row["id"], "case_id": case_id, "version": row["version"],
             "turn_count": len(row["data"]["turns"]),
             "last_at": row["data"]["turns"][-1]["at"] if row["data"]["turns"] else None}
            for row in self.store.list("agent_conversation")
            if row["data"]["case_id"] == case_id
        ]

    def get(self, conversation_id: str) -> dict:
        row = self._stored(conversation_id)
        if row['data']['turns'] and row['data']['turns'][-1]['focus'] == 'history':
            case, history, token = history_bundle(self.workflows, row['data']['case_id'])
            return self._present(row, case, history, token)
        return self._present(row, self._case(row["data"]["case_id"]))

    def turn_result(self, conversation_id: str, version: int, key: str,
                    question: str, focus: str | None, *, guard=None) -> dict:
        """Read an exact original command receipt; never execute or expose its raw result."""
        if not isinstance(key, str) or not 8 <= len(key) <= 128:
            raise ValueError("请重新选择对话后核对。")
        fingerprint = sha256(encoded([conversation_id, version, "turn.added",
                                     [question, focus]]).encode("utf-8")).hexdigest()
        turn_id = None
        with self.store.connect() as db:
            if guard is not None:
                guard()
            identity = self.domain + (":production" if self.store.mode == "production" else "") + ":agent_conversation"
            identities = [row[0] for row in db.execute("SELECT domain FROM identity")]
            if identities != [identity]:
                raise Conflict("这条对话的归属需要重新核对。")
            stored = self.store.get(conversation_id, db)
            if stored["kind"] != "agent_conversation":
                raise Missing("没有找到这条对话，请重新选择。")
            command = db.execute("SELECT fingerprint,result FROM commands WHERE key=?", (key,)).fetchone()
            if command is not None:
                if command["fingerprint"] != fingerprint:
                    raise Conflict("上一轮请求与这次核对的内容不一致，请重新选择对话。")
                saved = __import__("json").loads(command["result"])
                if saved.get("id") != conversation_id or saved.get("kind") != "agent_conversation" or saved.get("data", {}).get("case_id") != stored["data"]["case_id"]:
                    raise Conflict("上一轮回执与所选对话不一致，请重新核对。")
                turns = saved.get("data", {}).get("turns", [])
                if not turns or turns[-1].get("question") != question:
                    raise Conflict("上一轮回执不完整，请重新核对对话。")
                turn_id = turns[-1]["id"]
            if guard is not None:
                guard()
        current = self.get(conversation_id)
        if turn_id is not None and not any(turn["id"] == turn_id for turn in current["data"]["turns"]):
            raise Conflict("上一轮答复已不在当前对话中，请重新核对。")
        if guard is not None:
            guard()
        return {"state": "saved" if turn_id is not None else "not_observed",
                "turn_id": turn_id, "conversation": current, "mutated": False}

    def answer(self, conversation_id: str, version: int, key: str,
               question: str, focus: str | None, *, guard=None) -> dict:
        saved = self._stored(conversation_id)
        inherited = None
        if focus is None and choose_focus(question, None) == "clarify":
            normalized = question.strip().strip("？?。！!，, ")
            if normalized in FOLLOWUP_QUESTIONS and saved["data"]["turns"]:
                previous = saved["data"]["turns"][-1]["focus"]
                if previous != "clarify":
                    inherited = previous
        if choose_focus(question, focus or inherited) == 'history':
            case, guided, token = history_bundle(self.workflows, saved['data']['case_id'])
        else:
            case = self._case(saved["data"]["case_id"])
            guided = guide_case(case, question, focus or inherited)
            token = _source_token(case)

        def add_turn(current, _db):
            data = deepcopy(current["data"])
            if len(data["turns"]) >= MAX_TURNS:
                raise Conflict("这次对话已满，请新开一次对话继续。")
            data["turns"].append({
                "id": str(uuid4()), "at": _now(), "question": question,
                "focus": guided["focus"], "answer": guided["answer"],
                "evidence": guided["evidence"], "next_steps": guided["next_steps"],
                "case_version": case["version"], "source_token": token,
            })
            if guided['focus'] == 'history':
                data['turns'][-1].update(history_summary=guided['history_summary'],
                    historical_only=True, current_native_validated=False,
                    professional_approval_verified=False, source_authenticity_verified=False)
            return data

        row = self.store.change(conversation_id, version, "turn.added", key,
                                [question, focus], add_turn, guard=guard)
        return self.get(row['id'])


__all__ = ["AgentConversations", "MAX_TURNS"]
