"""Versioned HR policy excerpts and source-grounded material lookup.

Policies are operator-entered records of already approved sources. This module
does not approve policy, interpret labor law, calculate entitlements or send
personnel material to a model.
"""

from datetime import date
from hashlib import sha256
from unicodedata import normalize
import re
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends
from pydantic import Field, model_validator

from core.contracts import Command, Input
from core.record_evidence import RecordEvidence, unpack_original
from core.store import Conflict, Missing, encoded


class Clause(Input):
    heading: str = Field(min_length=2, max_length=80)
    text: str = Field(min_length=10, max_length=1200)
    keywords: list[str] = Field(min_length=1, max_length=12)
    materials: list[str] = Field(default_factory=list, max_length=12)

    @model_validator(mode="after")
    def bounded_lists(self):
        for item in self.keywords:
            if not 2 <= len(item) <= 30 or "\n" in item or "\r" in item:
                raise ValueError("请为每条制度内容填写简短的查找词。")
        for item in self.materials:
            if not 2 <= len(item) <= 80 or "\n" in item or "\r" in item:
                raise ValueError("材料名称应为简短单行文字。")
        if len(set(self.keywords)) != len(self.keywords) or len(set(self.materials)) != len(self.materials):
            raise ValueError("同一条制度内容中有重复的查找词或材料。")
        return self


class PolicyDraft(Input):
    key: str = Field(min_length=8, max_length=128)
    code: str = Field(pattern=r"^TEST-[A-Za-z0-9-]{1,30}$")
    revision: int = Field(ge=1, le=999)
    title: str = Field(min_length=2, max_length=120)
    source_reference: str = Field(min_length=2, max_length=240)
    effective_on: date
    expires_on: date | None = None
    clauses: list[Clause] = Field(min_length=1, max_length=20)
    synthetic: Literal[True]

    @model_validator(mode="after")
    def dates(self):
        if self.expires_on is not None and self.expires_on < self.effective_on:
            raise ValueError("结束日期不能早于生效日期。")
        if sum(len(item.text) for item in self.clauses) > 12000:
            raise ValueError("制度摘录过长，请按主题拆分。")
        return self


class RealPolicyDraft(PolicyDraft):
    code: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")
    synthetic: Literal[False]

    @model_validator(mode="after")
    def production_code(self):
        if self.code.upper().startswith("TEST-"):
            raise ValueError("正式制度编号不能使用测试编号。")
        return self


class Activate(Command):
    approval_reference: str = Field(min_length=2, max_length=240)
    confirmed: Literal[True]


class Retire(Command):
    reason: str = Field(min_length=2, max_length=500)
    confirmed: Literal[True]


class Question(Input):
    question: str = Field(min_length=2, max_length=200)


class ClauseSource(Input):
    clause: int = Field(ge=1, le=20)
    original_id: UUID
    locator: str = Field(min_length=2, max_length=160)


class SourceReview(Command):
    clauses: list[ClauseSource] = Field(min_length=1, max_length=20)
    confirmed: Literal[True]


# This is intentionally a small, local vocabulary rather than an LLM or a
# legal thesaurus.  It makes common employee phrasing find the same approved
# clause while keeping the final answer grounded in the stored source text.
QUERY_ALIASES = {
    '休假': '请假', '请休假': '请假', '病假': '请假', '事假': '请假',
    '年假': '请假', '调休': '请假', '加班工时': '加班', '补卡': '考勤',
    '打卡': '考勤', '迟到早退': '考勤', '入职材料': '入职', '离职材料': '离职',
}
QUERY_SEPARATORS = re.compile(r'[，。！？；：、,.!?;:\s\r\n/\\|（）()【】\[\]<>《》“”"\']+')


def query_terms(question: str) -> list[str]:
    """Return deterministic query variants without sending question text out."""
    original = normalize('NFKC', question).casefold().strip()
    value = original
    alias_terms = [target for source, target in QUERY_ALIASES.items() if source in original]
    for source, target in QUERY_ALIASES.items():
        value = value.replace(source, f' {target} ')
    pieces = [item for item in QUERY_SEPARATORS.split(value) if item]
    terms = []
    for item in alias_terms + pieces + [value.replace(' ', '')]:
        item = item.strip()
        if len(item) >= 2 and item not in terms:
            terms.append(item)
    return terms


class Policies:
    kind = "hr_policy"

    def __init__(self, service, auth):
        self.store, self.lock, self.today = service.people, service.lock, service.today
        self.files = RecordEvidence(self.store, self.kind, self.lock, self.upload_guard)
        Body = RealPolicyDraft if self.store.mode == "production" else PolicyDraft
        router = self.router = APIRouter(prefix="/api/people/policies", dependencies=[Depends(auth.read)])

        @router.get("")
        def list_policies():
            return self.store.list(self.kind)

        @router.get("/{policy_id}")
        def get_policy(policy_id: str):
            return self.get(policy_id)

        @router.get('/{policy_id}/sources')
        def sources(policy_id: str):
            with self.lock, self.store.connect() as db:
                row = self.get(policy_id, db)
                return {'record': row, 'originals': self.files.metadata(row, db),
                        'source_check': self.source_check(row, db)}

        @router.post('/{policy_id}/sources', dependencies=[Depends(auth.write)])
        def review_sources(policy_id: str, body: SourceReview, identity=Depends(auth.write)):
            def change(row, db):
                self.upload_guard(row, db)
                if sorted(item.clause for item in body.clauses) != list(range(1, len(row['data']['clauses']) + 1)):
                    raise ValueError('请为每条制度摘录选择原件并填写页码或位置，不要重复条号。')
                reviewed = []
                for item in sorted(body.clauses, key=lambda entry: entry.clause):
                    meta, raw = self.files.read(policy_id, str(item.original_id), db)
                    clause = row['data']['clauses'][item.clause - 1]
                    method = 'human-compared'
                    if meta['mime'].startswith('text/plain'):
                        text = raw.decode('utf-8-sig').replace('\r\n', '\n')
                        if (clause['text'].replace('\r\n', '\n') not in text
                                or any(name not in text for name in clause['materials'])):
                            raise Conflict('摘录或材料名称未在所选文本原件中找到，请对照原件重新登记。')
                        method = 'exact-text-and-human'
                    reviewed.append({'clause': item.clause, 'locator': item.locator,
                        'original': {key: meta[key] for key in ('id', 'filename', 'mime', 'size', 'sha256')},
                        'clause_sha256': sha256(encoded(clause).encode()).hexdigest(),
                        'method': method, 'actor': identity['username'], 'on': self.today().isoformat()})
                return {**row['data'], 'source_reviews': reviewed}
            with self.lock:
                return self.store.change(policy_id, body.version, 'sources.reviewed', body.key,
                                         body.model_dump(mode='json'), change)

        @router.post("", dependencies=[Depends(auth.write)])
        def create(body: Body, identity=Depends(auth.write)):
            content = body.model_dump(mode="json", exclude={"key", "synthetic"})
            data = {**content, "status": "draft", "entered_by": identity["username"],
                    "entered_on": self.today().isoformat(), "approval_reference": None,
                    "approved_by": None, "approved_on": None, "retired_reason": None,
                    "originals": [], "source_reviews": []}
            dedupe = "hr-policy:" + body.code + ":" + str(body.revision)

            def operation(db):
                prior = db.execute("SELECT * FROM records WHERE dedupe=?", (dedupe,)).fetchone()
                if prior:
                    row = self.store.row(prior)
                    if any(row["data"].get(field) != value for field, value in content.items()):
                        raise Conflict("该制度编号和版本已登记，请核对后更换版本。")
                    return row
                object_id = str(uuid4())
                db.execute("INSERT INTO records VALUES(?,?,?,?,?)",
                           (object_id, self.kind, 1, encoded(data), dedupe))
                self.store.event(db, object_id, "created", 1)
                return self.store.get(object_id, db)

            with self.lock:
                return self.store.command(body.key, ["create", self.kind, body.model_dump(mode="json")], operation)

        @router.post("/{policy_id}/activate", dependencies=[Depends(auth.write)])
        def activate(policy_id: str, body: Activate, identity=Depends(auth.write)):
            def operation(db):
                row = self.get(policy_id, db)
                if row["version"] != body.version or row["data"]["status"] != "draft":
                    raise Conflict("制度状态已变化，请刷新后核对。")
                data = row["data"]
                source = self.source_check(row, db)
                if not source['ready']:
                    raise Conflict(source['problems'][0])
                if date.fromisoformat(data["effective_on"]) > self.today():
                    raise Conflict("制度尚未生效，请到生效日再启用，避免当前版本提前失效。")
                if data["expires_on"] and date.fromisoformat(data["expires_on"]) < self.today():
                    raise Conflict("制度已过截止日，不能启用；请登记新的有效版本。")
                same_code = [self.store.row(raw) for raw in db.execute(
                    "SELECT * FROM records WHERE kind=?", (self.kind,))]
                same_code = [other for other in same_code if other["data"]["code"] == data["code"]]
                if any(other["id"] != policy_id and other["data"]["revision"] > data["revision"]
                       and other["data"]["status"] in {"active", "superseded", "retired"}
                       for other in same_code):
                    raise Conflict("该制度已有更新的已启用版本，请先核对版本。")
                for other in same_code:
                    if other["id"] != policy_id and other["data"]["status"] == "active":
                        if other["data"]["revision"] >= data["revision"]:
                            raise Conflict("当前启用版本不早于此版本，请核对版本。")
                        updated = {**other["data"], "status": "superseded"}
                        db.execute("UPDATE records SET version=?,data=? WHERE id=?",
                                   (other["version"] + 1, encoded(updated), other["id"]))
                        self.store.event(db, other["id"], "superseded", other["version"] + 1)
                updated = {**data, "status": "active", "approval_reference": body.approval_reference,
                           "approved_by": identity["username"], "approved_on": self.today().isoformat()}
                db.execute("UPDATE records SET version=?,data=? WHERE id=?",
                           (row["version"] + 1, encoded(updated), policy_id))
                self.store.event(db, policy_id, "activated", row["version"] + 1)
                return self.store.get(policy_id, db)

            with self.lock:
                return self.store.command(body.key, ["activate", policy_id, body.model_dump()], operation)

        @router.post("/{policy_id}/retire", dependencies=[Depends(auth.write)])
        def retire(policy_id: str, body: Retire):
            def change(row, _db):
                if row["kind"] != self.kind:
                    raise Missing("没有找到这条制度记录，请刷新列表。")
                if row["data"]["status"] != "active":
                    raise Conflict("制度状态已变化，请刷新后核对。")
                return {**row["data"], "status": "retired", "retired_reason": body.reason}
            with self.lock:
                return self.store.change(policy_id, body.version, "retired", body.key,
                                         body.model_dump(), change)

        @router.post("/ask")
        def ask(body: Question):
            return self.ask(body.question)

        self.files.routes(router, auth)

    def upload_guard(self, row, _db):
        if row['kind'] != self.kind:
            raise Missing('没有找到这条制度记录，请刷新列表。')
        if row['data']['status'] != 'draft':
            raise Conflict('已启用的制度原件不能直接修改，请登记并核对新版本。')

    def source_check(self, row, db=None, *, reader=None):
        if db is None and reader is None:
            with self.lock, self.store.connect() as connection:
                return self.source_check(row, connection)
        reviews = row['data'].get('source_reviews', [])
        if (not isinstance(reviews, list) or not reviews
                or any(not isinstance(item, dict) or type(item.get('clause')) is not int for item in reviews)
                or sorted(item.get('clause', 0) for item in reviews) != list(range(1, len(row['data']['clauses']) + 1))):
            return {'ready': False, 'problems': ['请上传制度原件，并逐条登记摘录与原件的核对位置。']}
        try:
            for review in reviews:
                if (set(review) != {'clause', 'locator', 'original', 'clause_sha256', 'method', 'actor', 'on'}
                        or review['method'] not in {'exact-text-and-human', 'human-compared'}
                        or not isinstance(review['locator'], str) or not 2 <= len(review['locator']) <= 160):
                    raise ValueError()
                ref = review['original']
                if set(ref) != {'id', 'filename', 'mime', 'size', 'sha256'}:
                    raise ValueError()
                original = reader(ref['id']) if reader else self.store.get(ref['id'], db)
                meta, _ = unpack_original(original, row['id'], self.files.kind)
                if (ref['id'] not in row['data'].get('originals', [])
                        or any(meta[key] != value for key, value in ref.items())
                        or review['clause_sha256'] != sha256(encoded(row['data']['clauses'][review['clause'] - 1]).encode()).hexdigest()):
                    raise Conflict('制度摘录或原件已变化，请登记新版本并重新核对。')
        except (Conflict, Missing, KeyError, TypeError, ValueError) as error:
            return {'ready': False, 'problems': [str(error) if isinstance(error, (Conflict, Missing))
                                               else '制度原件核对记录不完整，请登记新版本并重新核对。']}
        return {'ready': True, 'problems': []}

    def citation(self, row, clause_number):
        data = row['data']
        if not 1 <= clause_number <= len(data['clauses']):
            raise Missing('没有找到这条制度内容，请重新选择。')
        clause = data['clauses'][clause_number - 1]
        review = next(item for item in data['source_reviews'] if item['clause'] == clause_number)
        return {'policy_id': row['id'], 'policy_version': row['version'], 'code': data['code'],
                'revision': data['revision'], 'title': data['title'], 'effective_on': data['effective_on'],
                'source_reference': data['source_reference'], 'approval_reference': data['approval_reference'],
                'clause': clause_number, 'heading': clause['heading'], 'text': clause['text'],
                'text_sha256': sha256(clause['text'].encode()).hexdigest(), 'materials': clause['materials'],
                'source': review}

    def is_current(self, row):
        data, day = row['data'], self.today().isoformat()
        return (data['status'] == 'active' and data['effective_on'] <= day
                and (not data['expires_on'] or data['expires_on'] >= day))

    def get(self, policy_id, db=None):
        row = self.store.get(policy_id, db)
        if row["kind"] != self.kind:
            raise Missing("没有找到这条制度记录，请刷新列表。")
        return row

    def ask(self, question):
        needle = normalize('NFKC', question).casefold()
        terms = query_terms(question)
        found = []
        current, unavailable = [], []
        with self.lock, self.store.connect() as db:
            for raw in db.execute('SELECT * FROM records WHERE kind=?', (self.kind,)):
                row = self.store.row(raw)
                if not self.is_current(row):
                    continue
                check = self.source_check(row, db)
                if not check['ready']:
                    unavailable.append(row['id'])
                    continue
                current.append(row)
                for index, clause in enumerate(row['data']['clauses'], 1):
                    searchable = ' '.join([clause['heading'], clause['text'], *clause['keywords'], *clause['materials']]).casefold()
                    hits = [word for word in clause['keywords'] if word.casefold() in needle]
                    variant_hits = [term for term in terms if term in searchable]
                    if not hits and not variant_hits:
                        continue
                    reasons = sorted(set(hits + variant_hits), key=lambda item: (-len(item), item))
                    found.append({**self.citation(row, index), 'score': sum(len(word) for word in reasons),
                                  'matched_terms': reasons[:8]})
        found.sort(key=lambda item: (-item["score"], item["code"], -item["revision"], item["clause"]))
        if unavailable and not current:
            return {'status': 'source_unavailable', 'matches': [], 'policies': unavailable}
        return {"status": "found" if found else "no_match" if current else "no_policy",
                "matches": found[:5]}


__all__ = ["Policies"]
