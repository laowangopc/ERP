"""Owner-controlled contract templates and standard clauses.

Library records are local, versioned source material.  Approval never signs a
contract, supplies legal advice, or silently changes an existing contract.
"""

from datetime import datetime, timezone
from hashlib import sha256
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field

from core.contracts import Command, Input
from core.store import Conflict, encoded


KIND = "legal-library"
SCHEMA = "legal-library/1"
MAX_ITEMS = 500


class LibraryFields(Input):
    title: str = Field(min_length=2, max_length=120)
    category: str = Field(min_length=2, max_length=80)
    scope: str = Field(min_length=2, max_length=500)
    conditions: list[str] = Field(min_length=1, max_length=12)
    body: str = Field(min_length=15, max_length=50000)
    source_note: str = Field(min_length=2, max_length=500)
    clause_ids: list[str] = Field(default_factory=list, max_length=20)


class CreateDraft(LibraryFields):
    code: str = Field(pattern=r"[A-Z0-9][A-Z0-9_-]{1,39}")
    item_type: Literal["template", "clause"]
    key: str = Field(min_length=8, max_length=128)
    synthetic: Literal[True]


class RealCreateDraft(CreateDraft):
    synthetic: Literal[False]


class ReviseDraft(LibraryFields):
    key: str = Field(min_length=8, max_length=128)
    synthetic: Literal[True]
    confirmed: Literal[True]


class RealReviseDraft(ReviseDraft):
    synthetic: Literal[False]


class EditDraft(LibraryFields):
    version: int = Field(ge=1)
    key: str = Field(min_length=8, max_length=128)
    synthetic: Literal[True]


class RealEditDraft(EditDraft):
    synthetic: Literal[False]


class Decision(Command):
    note: str = Field(min_length=2, max_length=500)
    confirmed: Literal[True]


def _now():
    return datetime.now(timezone.utc).isoformat()


def _fields(body):
    return body.model_dump(exclude={"code", "item_type", "version", "key", "synthetic", "confirmed"})


def _validate_fields(body, item_type, mode):
    if mode != "production" and not body.body.startswith("【测试资料】"):
        raise ValueError("测试环境的模板和条款正文必须以【测试资料】开头。")
    if item_type == "clause" and body.clause_ids:
        raise ValueError("标准条款不能再引用其他条款。")
    if len(set(body.clause_ids)) != len(body.clause_ids):
        raise ValueError("同一标准条款只能引用一次。")
    if any(not 2 <= len(condition.strip()) <= 200 for condition in body.conditions):
        raise ValueError("每条适用条件需为 2 至 200 字。")
    if sum(len(condition) for condition in body.conditions) > 1200:
        raise ValueError("适用条件过长，请拆分精简。")


class LegalLibrary:
    def __init__(self, legal, auth, *, mode="synthetic-only"):
        self.store = legal.store
        self.mode = mode
        DraftBody = RealCreateDraft if mode == "production" else CreateDraft
        ReviseBody = RealReviseDraft if mode == "production" else ReviseDraft
        EditBody = RealEditDraft if mode == "production" else EditDraft
        router = APIRouter(prefix="/api/legal/library", dependencies=[Depends(auth.read)])
        self.router = router

        @router.get("/items")
        def items(item_type: Literal["template", "clause"] | None = None,
                  status: Literal["draft", "active", "superseded", "retired"] | None = None):
            rows = self.store.list(KIND)
            return [self._summary(row) for row in rows
                    if (item_type is None or row["data"]["item_type"] == item_type)
                    and (status is None or row["data"]["status"] == status)]

        @router.post("/items")
        def create(body: DraftBody, actor: dict = Depends(auth.write)):
            _validate_fields(body, body.item_type, mode)
            data = self._draft_data(body, body.item_type, body.code, actor["username"], 1)

            def operation(db):
                rows = self._all(db)
                if len(rows) >= MAX_ITEMS:
                    raise Conflict("模板与条款库已达到容量上限，请先归档并规划迁移。")
                if any(r["data"]["item_type"] == body.item_type and r["data"]["code"] == body.code for r in rows):
                    raise Conflict("此编号已有记录，请打开现有版本修订，不要新建重号。")
                if body.item_type == "template":
                    self._linked_clauses(data, db, require_active=False)
                return self._insert(db, data)

            return self.store.command(body.key, ["legal-library-create", body.model_dump(mode="json")], operation)

        @router.get("/items/{object_id}")
        def item(object_id: str):
            return self._detail(self._get(object_id))

        @router.get("/items/{object_id}/lineage")
        def lineage(object_id: str):
            row = self._get(object_id)
            data = row["data"]
            return [self._summary(candidate) for candidate in self.store.list(KIND)
                    if candidate["data"]["item_type"] == data["item_type"]
                    and candidate["data"]["code"] == data["code"]][::-1]

        @router.post("/items/{object_id}/edit")
        def edit(object_id: str, body: EditBody, actor: dict = Depends(auth.write)):
            def change(current, db):
                self._require_kind(current)
                data = current["data"]
                if data["status"] != "draft":
                    raise Conflict("仅草稿可修改正文；已启用版本请创建新修订。")
                _validate_fields(body, data["item_type"], mode)
                updated = {**data, **_fields(body), "source_sha256": sha256(body.body.encode("utf-8")).hexdigest(),
                        "edited_by": actor["username"], "edited_at": _now()}
                if data["item_type"] == "template":
                    self._linked_clauses(updated, db, require_active=False)
                return updated

            return self.store.change(object_id, body.version, "library-draft-edited", body.key,
                                     body.model_dump(mode="json"), change)

        @router.post("/items/{object_id}/revisions")
        def revise(object_id: str, body: ReviseBody, actor: dict = Depends(auth.write)):
            def operation(db):
                previous = self._get(object_id, db)
                prior = previous["data"]
                if prior["status"] != "active":
                    raise Conflict("只能从当前启用版本创建修订草稿。")
                _validate_fields(body, prior["item_type"], mode)
                rows = self._all(db)
                if len(rows) >= MAX_ITEMS:
                    raise Conflict("模板与条款库已达到容量上限，请先归档并规划迁移。")
                same = [r for r in rows if r["data"]["item_type"] == prior["item_type"]
                        and r["data"]["code"] == prior["code"]]
                if any(r["data"]["status"] == "draft" for r in same):
                    raise Conflict("此编号已有待审修订草稿，请先处理原草稿。")
                revision = max(r["data"]["revision"] for r in same) + 1
                data = self._draft_data(body, prior["item_type"], prior["code"], actor["username"], revision,
                                        previous_id=object_id, previous_version=previous["version"])
                if prior["item_type"] == "template":
                    self._linked_clauses(data, db, require_active=False)
                return self._insert(db, data)

            return self.store.command(body.key, ["legal-library-revise", object_id, body.model_dump(mode="json")], operation)

        @router.post("/items/{object_id}/activate")
        def activate(object_id: str, body: Decision, actor: dict = Depends(auth.write)):
            def change(current, db):
                self._require_kind(current)
                data = current["data"]
                if data["status"] != "draft":
                    raise Conflict("只有草稿能启用；已启用版本请修订。")
                linked = self._linked_clauses(data, db, require_active=True)
                rows = self._all(db)
                active = [r for r in rows if r["id"] != object_id and r["data"]["item_type"] == data["item_type"]
                          and r["data"]["code"] == data["code"] and r["data"]["status"] == "active"]
                if data["previous_id"]:
                    prior = self._get(data["previous_id"], db)
                    if len(active) != 1 or active[0]["id"] != prior["id"] or prior["version"] != data["previous_version"]:
                        raise Conflict("上一版已变化，请重新核对修订来源。")
                    older = {**prior["data"], "status": "superseded", "replaced_by": object_id}
                    db.execute("UPDATE records SET version=?,data=? WHERE id=?",
                               (prior["version"] + 1, encoded(older), prior["id"]))
                    self.store.event(db, prior["id"], "library-superseded", prior["version"] + 1)
                elif active:
                    raise Conflict("此编号已有启用版本，请从现行版本创建修订。")
                return {**data, "status": "active", "linked_clause_versions": linked,
                        "approval": {"by": actor["username"], "at": _now(), "note": body.note,
                                     "source_sha256": data["source_sha256"]}}

            return self.store.change(object_id, body.version, "library-activated", body.key,
                                     body.model_dump(mode="json"), change)

        @router.post("/items/{object_id}/retire")
        def retire(object_id: str, body: Decision, actor: dict = Depends(auth.write)):
            def change(current, db):
                self._require_kind(current)
                if current["data"]["status"] != "active":
                    raise Conflict("只有现行启用版本可停用。")
                return {**current["data"], "status": "retired",
                        "retirement": {"by": actor["username"], "at": _now(), "note": body.note}}

            return self.store.change(object_id, body.version, "library-retired", body.key,
                                     body.model_dump(mode="json"), change)

        @router.get("/items/{object_id}/draft-text")
        def draft_text(object_id: str):
            with self.store.connect() as db:
                row = self._get(object_id, db)
                data = row["data"]
                if data["item_type"] != "template" or data["status"] != "active":
                    raise Conflict("仅现行启用的合同模板可供起草参考。")
                linked = self._linked_clauses(data, db, require_active=True)
                if linked != data.get("linked_clause_versions", []):
                    raise Conflict("引用的标准条款版本已变化，请修订并重新启用模板。")
                parts = [data["body"]]
                for link in linked:
                    clause = self._get(link["id"], db)
                    parts.append("\n\n【标准条款：" + clause["data"]["title"] + " · " + link["code"] + " 第 "
                                 + str(link["revision"]) + " 版】\n" + clause["data"]["body"])
                text = "".join(parts)
                if len(text) > 100000:
                    raise Conflict("模板及引用条款合计过长，请核对各原件后人工整理。")
                return {"schema": SCHEMA, "template_id": object_id, "text": text,
                        "source_sha256": sha256(text.encode("utf-8")).hexdigest(), "clause_versions": linked,
                        "notice": "仅供人工起草和原文核对；不会创建、签署、批准或发送合同。"}

    def _all(self, db):
        return [self.store.row(r) for r in db.execute("SELECT * FROM records WHERE kind=? ORDER BY rowid DESC", (KIND,))]

    def _get(self, object_id, db=None):
        row = self.store.get(object_id, db)
        self._require_kind(row)
        return row

    @staticmethod
    def _require_kind(row):
        if row["kind"] != KIND:
            raise HTTPException(404, "请选择模板或标准条款记录。")

    @staticmethod
    def _draft_data(body, item_type, code, actor, revision, previous_id=None, previous_version=None):
        fields = _fields(body)
        return {"schema": SCHEMA, "item_type": item_type, "code": code, "status": "draft",
                "revision": revision, **fields,
                "source_sha256": sha256(body.body.encode("utf-8")).hexdigest(),
                "previous_id": previous_id, "previous_version": previous_version,
                "created_by": actor, "created_at": _now(), "approval": None,
                "linked_clause_versions": [], "retirement": None}

    def _insert(self, db, data):
        object_id = str(uuid4())
        db.execute("INSERT INTO records VALUES(?,?,?,?,?)", (object_id, KIND, 1, encoded(data), None))
        self.store.event(db, object_id, "created", 1)
        return self.store.get(object_id, db)

    @staticmethod
    def _summary(row):
        data = row["data"]
        return {"id": row["id"], "kind": KIND, "version": row["version"],
                "item_type": data["item_type"], "code": data["code"], "title": data["title"],
                "category": data["category"], "status": data["status"], "revision": data["revision"],
                "previous_id": data["previous_id"], "created_at": data["created_at"],
                "approved_at": data.get("approval", {}).get("at") if data.get("approval") else None}

    def _detail(self, row):
        data = row["data"]
        result = dict(row)
        if data["item_type"] == "template":
            with self.store.connect() as db:
                linked = self._linked_clauses(data, db, require_active=False)
            result["linked_clauses"] = linked
            result["needs_review"] = data["status"] == "active" and linked != data.get("linked_clause_versions", [])
        return result

    def _linked_clauses(self, data, db, *, require_active):
        linked = []
        for object_id in data["clause_ids"]:
            row = self._get(object_id, db)
            clause = row["data"]
            if clause["item_type"] != "clause":
                raise Conflict("模板只能引用标准条款记录。")
            if require_active and clause["status"] != "active":
                raise Conflict("引用的标准条款已停用或被新版替代，请更新模板后重试。")
            linked.append({"id": object_id, "code": clause["code"], "title": clause["title"],
                           "revision": clause["revision"], "status": clause["status"],
                           "source_sha256": clause["source_sha256"]})
        return linked
