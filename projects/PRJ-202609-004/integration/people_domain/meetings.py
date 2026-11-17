"""Human-confirmed meeting minutes, decision follow-up and acceptance.

This uses the existing admin record store.  Legacy generic meeting requests
remain readable, but cannot be mistaken for confirmed minutes or decisions.
"""
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends
from pydantic import Field

from core.contracts import Command, Completion, Input
from core.store import Conflict, Missing, encoded
from core.record_evidence import RecordEvidence
from core.meeting_acknowledgements import MeetingAcknowledgements


class MeetingCreate(Input):
    key: str = Field(min_length=8, max_length=128)
    code: str = Field(pattern=r"^TEST-[A-Za-z0-9-]{1,30}$")
    title: str = Field(min_length=2, max_length=120)
    held_on: date
    chair: str = Field(min_length=2, max_length=80)
    agenda: str = Field(min_length=2, max_length=2000)
    synthetic: Literal[True]


class RealMeetingCreate(MeetingCreate):
    code: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")
    synthetic: Literal[False]


class MinutesConfirm(Command):
    minutes: str = Field(min_length=2, max_length=20000)
    note: str = Field(min_length=2, max_length=1000)
    confirmed: Literal[True]
    originals: list[UUID] = Field(default_factory=list, max_length=16)


class DecisionAdd(Command):
    title: str = Field(min_length=2, max_length=200)
    owner: str = Field(min_length=2, max_length=80)
    due: date
    acceptance_criteria: str = Field(min_length=2, max_length=1000)
    note: str = Field(min_length=2, max_length=1000)
    confirmed: Literal[True]


class DecisionProgress(Command):
    update: str = Field(min_length=2, max_length=2000)
    confirmed: Literal[True]


class DecisionAccept(Command):
    result: str = Field(min_length=2, max_length=2000)
    evidence_reference: str = Field(min_length=2, max_length=1000)
    confirmed: Literal[True]
    originals: list[UUID] = Field(default_factory=list, max_length=16)


class DecisionReopen(Command):
    reason: str = Field(min_length=2, max_length=1000)
    confirmed: Literal[True]


def _stamp(actor: str, action: str, **details) -> dict:
    return {"at": datetime.now(timezone.utc).isoformat(), "actor": actor,
            "action": action, **details}


class Meetings:
    reminder_source_type = "meeting"
    reminder_kind = "meeting_reminder"
    domain = "admin"

    def __init__(self, host, auth):
        self.host = host
        self.store, self.lock, self.today = host.admin, host.lock, host.today
        self.evidence = RecordEvidence(self.store, 'meeting', self.lock, self._upload_guard)
        self.router = APIRouter(dependencies=[Depends(auth.read)])
        body_type = RealMeetingCreate if host.admin.mode == "production" else MeetingCreate
        r = self.router

        @r.get("/api/admin/meetings")
        def list_meetings():
            return [row for row in host.admin.list("meeting")
                    if row["data"].get("meeting_schema") == 1]

        @r.post("/api/admin/meetings", dependencies=[Depends(auth.write)])
        def create(body: body_type, identity=Depends(auth.write)):
            data = body.model_dump(mode="json", exclude={"key", "synthetic"})
            data.update(meeting_schema=1, meeting_evidence_schema=1, originals=[],
                        status="draft", minutes=None, minutes_history=[], decisions=[],
                        history=[_stamp(identity["username"], "created")])
            with host.lock:
                existing = next((item for item in host.admin.list()
                                 if item["data"].get("code") == body.code), None)
                if existing:
                    if existing["kind"] != "meeting" or existing["data"].get("meeting_schema") != 1:
                        raise Conflict("会议编号已被其他行政事项使用，请换一个编号。")
                    if any(existing["data"].get(name) != data[name]
                           for name in ("code", "title", "held_on", "chair", "agenda")):
                        raise Conflict("这个会议编号对应其他内容，请换一个编号或打开原记录。")
                row = host.admin.create("meeting", data, body.key, dedupe=body.code)
                self._data(row)  # A reused code from an old generic request cannot masquerade as minutes.
                return row

        @r.get("/api/admin/meetings/{object_id}")
        def get(object_id: str):
            return self.meeting(object_id)

        @r.post("/api/admin/meetings/{object_id}/minutes", dependencies=[Depends(auth.write)])
        def confirm_minutes(object_id: str, body: MinutesConfirm, identity=Depends(auth.write)):
            def change(row, _db):
                data = self._data(row)
                if data["status"] != "draft":
                    raise Conflict("会议纪要已确认；如需更正，请先核对已有决议。")
                if date.fromisoformat(data["held_on"]) > host.today():
                    raise Conflict("会议日期尚未到，不能确认纪要。")
                stamp = _stamp(identity["username"], "minutes-confirmed", note=body.note)
                source = {}
                if data.get('meeting_evidence_schema') == 1:
                    source = {'evidence': self._snapshot(object_id, body.originals, _db)}
                    source['revision'] = 1
                minutes = {"text": body.minutes, "confirmed_by": identity["username"],
                           "confirmed_at": stamp["at"], "note": body.note, **source}
                retained = {}
                if source:
                    stamp.update(source_fingerprint=source['evidence']['fingerprint'],
                                 minutes_revision=1, minutes_fingerprint=self._fingerprint(minutes))
                    retained['minutes_history'] = [minutes]
                return {**data, "status": "confirmed",
                        "minutes": minutes, "history": [*data["history"], stamp], **retained}
            return self._change(object_id, body, "minutes-confirmed", change)

        @r.post("/api/admin/meetings/{object_id}/minutes/revise", dependencies=[Depends(auth.write)])
        def revise_minutes(object_id: str, body: MinutesConfirm, identity=Depends(auth.write)):
            def change(row, db):
                data = self._require_evidence_schema(row)
                if data['status'] != 'confirmed':
                    raise Conflict('请先确认原纪要；已归档会议需明确重新打开相关决议，不能直接覆盖。')
                if any(item['status'] == 'accepted' for item in data['decisions']):
                    raise Conflict('已有决议验收，请逐项明确重新打开后再更正纪要；不会自动撤销已确认结果。')
                self._check_evidence(row, db)
                previous = data['minutes']
                if body.minutes == previous['text']:
                    raise Conflict('纪要内容未改变；补充说明请保留原记录，不新造修订版次。')
                if len(data['minutes_history']) >= 40:
                    raise Conflict('纪要版本达到单记录上限，请保留历史并核对后续归档方案。')
                evidence = self._snapshot(object_id, body.originals, db)
                previous_hashes = {original['sha256'] for minutes in data['minutes_history']
                                   for original in minutes['evidence']['originals']}
                result_hashes = {item['sha256'] for decision in data['decisions']
                    for receipt in decision['history'] if receipt['action'] == 'decision-accepted'
                    for item in receipt['evidence']['originals']}
                if any(item['sha256'] in result_hashes for item in evidence['originals']):
                    raise Conflict('请另选更正后的纪要原件，不能用旧结果凭据代替纪要。')
                if not any(item['sha256'] not in previous_hashes and
                           datetime.fromisoformat(item['at']) >= datetime.fromisoformat(previous['confirmed_at'])
                           for item in evidence['originals']):
                    raise Conflict('请上传更正后的实际纪要原件，不能只改文字或重传相同字节。')
                revision = previous['revision'] + 1
                stamp = _stamp(identity['username'], 'minutes-revised', note=body.note,
                               minutes_revision=revision, previous_revision=previous['revision'])
                minutes = {'text': body.minutes, 'note': body.note, 'confirmed_by': identity['username'],
                           'confirmed_at': stamp['at'], 'revision': revision, 'evidence': evidence}
                stamp.update(source_fingerprint=evidence['fingerprint'],
                             minutes_fingerprint=self._fingerprint(minutes))
                decisions = []
                for decision in data['decisions']:
                    cycle = decision['evidence_round'] + 1
                    context = _stamp(identity['username'], 'minutes-revised', note=body.note,
                        at=stamp['at'], evidence_round=cycle, minutes_revision=revision,
                        previous_revision=previous['revision'], minutes_fingerprint=stamp['minutes_fingerprint'])
                    decisions.append({**decision, 'minutes_revision': revision, 'evidence_round': cycle,
                                      'history': [*decision['history'], context]})
                return {**data, 'minutes': minutes, 'minutes_history': [*data['minutes_history'], minutes],
                        'decisions': decisions, 'history': [*data['history'], stamp]}
            return self._change(object_id, body, 'minutes-revised', change)

        @r.post("/api/admin/meetings/{object_id}/decisions", dependencies=[Depends(auth.write)])
        def add_decision(object_id: str, body: DecisionAdd, identity=Depends(auth.write)):
            def change(row, _db):
                data = self._data(row)
                if data["status"] != "confirmed":
                    raise Conflict("请先确认会议纪要，再拆分决议；已归档会议需先重新打开。")
                decision = {"id": str(uuid4()), "title": body.title, "owner": body.owner,
                            "due": body.due.isoformat(), "acceptance_criteria": body.acceptance_criteria,
                            "status": "open", "progress": [], "accepted": None,
                            "history": [_stamp(identity["username"], "decision-added", note=body.note)]}
                if data.get('meeting_evidence_schema') == 1:
                    self._check_minutes(object_id, data, _db)
                    if len(data['decisions']) >= 60:
                        raise Conflict('决议达到单会议上限，请保留历史并核对拆分方案。')
                    decision.update(evidence_round=1, minutes_revision=data['minutes']['revision'])
                    decision['history'][0].update(evidence_round=1,
                        minutes_revision=data['minutes']['revision'],
                        minutes_fingerprint=self._fingerprint(data['minutes']))
                return {**data, "decisions": [*data["decisions"], decision],
                        "history": [*data["history"], _stamp(identity["username"], "decision-added",
                                                              decision_id=decision["id"], note=body.note)]}
            return self._change(object_id, body, "decision-added", change)

        @r.post("/api/admin/meetings/{object_id}/decisions/{decision_id}/progress", dependencies=[Depends(auth.write)])
        def progress(object_id: str, decision_id: str, body: DecisionProgress, identity=Depends(auth.write)):
            def update(data, decision, _db):
                if data["status"] != "confirmed" or decision["status"] != "open":
                    raise Conflict("这项决议当前不能继续登记进展，请核对状态。")
                stamp = _stamp(identity["username"], "progress-recorded", text=body.update)
                if data.get('meeting_evidence_schema') == 1:
                    self._check_minutes(object_id, data, _db)
                    stamp['evidence_round'] = decision['evidence_round']
                    stamp['minutes_revision'] = data['minutes']['revision']
                    stamp['minutes_fingerprint'] = self._fingerprint(data['minutes'])
                return {**decision, "progress": [*decision["progress"], stamp],
                        "history": [*decision["history"], stamp]}
            return self._decision_change(object_id, decision_id, body, "progress-recorded", identity["username"], update)

        @r.post("/api/admin/meetings/{object_id}/decisions/{decision_id}/accept", dependencies=[Depends(auth.write)])
        def accept(object_id: str, decision_id: str, body: DecisionAccept, identity=Depends(auth.write)):
            def update(data, decision, _db):
                if data["status"] != "confirmed" or decision["status"] != "open":
                    raise Conflict("这项决议当前不能验收，请核对状态。")
                if not decision["progress"]:
                    raise Conflict("请先登记实际进展，再核对结果并验收。")
                source = {}
                if data.get('meeting_evidence_schema') == 1:
                    self._check_evidence({'id': object_id, 'kind': 'meeting', 'data': data}, _db)
                    round_number = decision['evidence_round']
                    self._check_minutes(object_id, data, _db)
                    revision = data['minutes']['revision']
                    fingerprint = self._fingerprint(data['minutes'])
                    if (decision.get('minutes_revision') != revision or not any(
                            item.get('evidence_round') == round_number and
                            item.get('minutes_revision') == revision and
                            item.get('minutes_fingerprint') == fingerprint for item in decision['progress'])):
                        raise Conflict('更正或重开后请登记本轮实际进展，不能沿用旧纪要或上轮进展直接验收。')
                    evidence = self._snapshot(object_id, body.originals, _db)
                    minute_hashes = {original['sha256'] for minutes in data['minutes_history']
                                     for original in minutes['evidence']['originals']}
                    if any(item['sha256'] in minute_hashes for item in evidence['originals']):
                        raise Conflict('验收请另选实际结果凭据，不能用纪要原件代替办理结果。')
                    if round_number > 1:
                        reopened = next(item for item in reversed(decision['history'])
                                        if item['action'] in {'decision-reopened', 'minutes-revised'})
                        previous_hashes = {item['sha256'] for receipt in decision['history']
                            if receipt['action'] == 'decision-accepted'
                            for item in receipt['evidence']['originals']}
                        if not any(item['sha256'] not in previous_hashes and
                                   datetime.fromisoformat(item['at']) >= datetime.fromisoformat(reopened['at'])
                                   for item in evidence['originals']):
                            raise Conflict('请补充本轮实际结果凭据，不能仅引用上轮文件作为新结果。')
                    source = {'evidence': evidence, 'evidence_round': round_number,
                              'minutes_revision': revision, 'minutes_fingerprint': fingerprint}
                stamp = _stamp(identity["username"], "decision-accepted",
                               result=body.result, evidence_reference=body.evidence_reference, **source)
                return {**decision, "status": "accepted", "accepted": stamp,
                        "history": [*decision["history"], stamp]}
            return self._decision_change(object_id, decision_id, body, "decision-accepted", identity["username"], update)

        @r.post("/api/admin/meetings/{object_id}/decisions/{decision_id}/reopen", dependencies=[Depends(auth.write)])
        def reopen(object_id: str, decision_id: str, body: DecisionReopen, identity=Depends(auth.write)):
            def update(data, decision, _db):
                if decision["status"] != "accepted":
                    raise Conflict("只有已验收的决议可以重新打开。")
                stamp = _stamp(identity["username"], "decision-reopened", reason=body.reason)
                cycle = {}
                if data.get('meeting_evidence_schema') == 1:
                    cycle['evidence_round'] = decision['evidence_round'] + 1
                    cycle['minutes_revision'] = data['minutes']['revision']
                    stamp.update(cycle)
                return {**decision, "status": "open", "accepted": None,
                        "history": [*decision["history"], stamp], **cycle}
            return self._decision_change(object_id, decision_id, body, "decision-reopened", identity["username"], update)

        @r.post("/api/admin/meetings/{object_id}/archive", dependencies=[Depends(auth.write)])
        def archive(object_id: str, body: Completion, identity=Depends(auth.write)):
            def change(row, _db):
                data = self._data(row)
                if data["status"] != "confirmed" or not data["decisions"]:
                    raise Conflict("请先确认纪要并拆分决议，再归档会议。")
                if any(item["status"] != "accepted" for item in data["decisions"]):
                    raise Conflict("还有决议未验收；请逐项跟进并确认结果。")
                if data.get('meeting_evidence_schema') == 1:
                    self._check_evidence(row, _db)
                    if data.get('meeting_acknowledgement_schema') == 1:
                        self.acknowledgements.check(row, _db, require_closed=True)
                stamp = _stamp(identity["username"], "archived", note=body.note)
                return {**data, "status": "archived", "archive": stamp,
                        "history": [*data["history"], stamp]}
            return self._change(object_id, body, "archived", change)

        @r.get('/api/admin/meetings/{object_id}/archive.zip')
        def material_archive(object_id: str):
            from fastapi.responses import Response
            from core.archive_bundle import safe_id
            from core.meeting_archive import archive_meeting
            raw = archive_meeting(self, object_id)
            return Response(raw, media_type='application/zip', headers={
                'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
                'Content-Disposition': 'attachment; filename="meeting-' + safe_id(object_id) + '.zip"'})

        originals = APIRouter(prefix='/api/admin/meetings', dependencies=[Depends(auth.read)])
        self.evidence.routes(originals, auth)

        @originals.get('/{object_id}/originals')
        def list_originals(object_id: str):
            with self.store.connect() as db:
                row = self.evidence.owner(object_id, db)
                self._require_evidence_schema(row)
                return self.evidence.metadata(row, db)

        self.router.include_router(originals)
        self.acknowledgements = MeetingAcknowledgements(self, auth)

    def _require_evidence_schema(self, row):
        data = self._data(row)
        if data.get('meeting_evidence_schema') != 1:
            raise Conflict('旧会议没有原件核对记录，不能自动补造或冒充新版证据流程。')
        return data

    def _upload_guard(self, row, db):
        data = self._require_evidence_schema(row)
        if data['status'] == 'archived':
            raise Conflict('会议已归档，请先重新打开需更正的决议再补充原件。')

    def _snapshot(self, owner_id, refs, db):
        try:
            ids = self.evidence.check(owner_id, [str(ref) for ref in refs], db)
        except (TypeError, ValueError):
            raise Conflict('请选择实际原件，同一原件不需要重复选择。') from None
        row = self.evidence.owner(owner_id, db)
        if any(ref not in row['data'].get('originals', []) for ref in ids):
            raise Conflict('原件不在本会议附件中，请重新核对。')
        originals = [self.evidence.read(owner_id, ref, db)[0] for ref in ids]
        return {'originals': originals,
                'fingerprint': sha256(encoded(originals).encode('utf-8')).hexdigest(),
                'source_authenticity_verified': False,
                'professional_approval_verified': False}

    def _check_snapshot(self, owner_id, snapshot, db):
        try:
            refs = [item['id'] for item in snapshot['originals']]
        except (KeyError, TypeError):
            raise Conflict('原件确认依据缺失，请保留历史并重新核对。') from None
        current = self._snapshot(owner_id, refs, db)
        if current != snapshot:
            raise Conflict('原件与当时确认依据不同，请保留历史并重新核对。')

    @staticmethod
    def _fingerprint(value):
        return sha256(encoded(value).encode('utf-8')).hexdigest()

    def _check_minutes(self, owner_id, data, db):
        try:
            versions = data['minutes_history']
            if not isinstance(versions, list) or not 1 <= len(versions) <= 40 or data['minutes'] != versions[-1]:
                raise ValueError()
            for revision, minutes in enumerate(versions, 1):
                if type(minutes['revision']) is not int or minutes['revision'] != revision:
                    raise ValueError()
                self._check_snapshot(owner_id, minutes['evidence'], db)
                events = [event for event in data['history'] if event['action'] in {
                    'minutes-confirmed', 'minutes-revised'} and event.get('minutes_revision') == revision]
                if len(events) != 1:
                    raise ValueError()
                event = events[0]
                if (event['action'] != ('minutes-confirmed' if revision == 1 else 'minutes-revised') or
                        event['actor'] != minutes['confirmed_by'] or event['at'] != minutes['confirmed_at'] or
                        event['note'] != minutes['note'] or
                        event['source_fingerprint'] != minutes['evidence']['fingerprint'] or
                        event['minutes_fingerprint'] != self._fingerprint(minutes)):
                    raise ValueError()
        except (KeyError, TypeError, ValueError) as error:
            if isinstance(error, Conflict):
                raise
            raise Conflict('纪要版次、原件或确认历史无法对应，请保留历史并重新核对。') from None

    def _check_evidence(self, row, db):
        data = self._require_evidence_schema(row)
        self._snapshot(row['id'], data.get('originals'), db)
        self._check_minutes(row['id'], data, db)
        from core.meeting_archive_verify import validate_decisions
        def proof(snapshot):
            self._check_snapshot(row['id'], snapshot, db)
            return {item['sha256'] for item in snapshot['originals']}
        try:
            validate_decisions(data, proof, require_closed=data['status'] == 'archived')
        except (KeyError, TypeError, ValueError):
            raise Conflict('决议版次、逐轮进展与历史验收无法对应，请保留原记录并重新核对。') from None
        for decision in data['decisions']:
            receipts = [item for item in decision['history'] if item['action'] == 'decision-accepted']
            for receipt in receipts:
                self._check_snapshot(row['id'], receipt.get('evidence'), db)
                revision = receipt.get('minutes_revision')
                if (type(revision) is not int or not 1 <= revision <= len(data['minutes_history']) or
                        receipt.get('minutes_fingerprint') != self._fingerprint(data['minutes_history'][revision - 1]) or
                        not any(item.get('minutes_revision') == revision and
                                item.get('minutes_fingerprint') == receipt['minutes_fingerprint'] and
                                item.get('evidence_round') == receipt.get('evidence_round') and
                                item['at'] <= receipt['at'] for item in decision['progress'])):
                    raise Conflict('验收与当时纪要版次或办理进展不一致，请核对原决议。')
            if (decision['status'] == 'accepted' and
                    (not receipts or decision['accepted'] != receipts[-1])):
                raise Conflict('当前验收与保留历史不一致，请核对原决议。')
            if (decision['status'] == 'accepted' and
                    (decision['accepted'].get('evidence_round') != decision.get('evidence_round') or
                     decision['accepted'].get('minutes_revision') != data['minutes']['revision'] or
                     decision.get('minutes_revision') != data['minutes']['revision'])):
                raise Conflict('当前验收不属于本版纪要或本轮办理，请核对原决议。')
        if data.get('meeting_acknowledgement_schema') == 1:
            self.acknowledgements.check(row, db, require_closed=data['status'] == 'archived')

    def meeting(self, object_id: str) -> dict:
        row = self.host.admin.get(object_id)
        self._data(row)
        return row

    @staticmethod
    def _data(row: dict) -> dict:
        if row["kind"] != "meeting" or row["data"].get("meeting_schema") != 1:
            raise Missing("未找到会议决议记录；旧会议申请请从行政台账查看。")
        return row["data"]

    def _change(self, object_id, body, action, change):
        with self.host.lock:
            return self.host.admin.change(object_id, body.version, action, body.key,
                                          body.model_dump(mode="json"), change)

    def _decision_change(self, object_id, decision_id, body, action, actor, update):
        def change(row, _db):
            data = self._data(row)
            decisions = []
            found = False
            for decision in data["decisions"]:
                if decision["id"] == decision_id:
                    found = True
                    decision = update(data, decision, _db)
                decisions.append(decision)
            if not found:
                raise Missing("未找到这项决议，请刷新会议记录。")
            stamp = _stamp(actor, action, decision_id=decision_id)
            return {**data, "status": "confirmed" if action == "decision-reopened" else data["status"],
                    "decisions": decisions, "history": [*data["history"], stamp]}
        return self._change(object_id, body, action, change)

    def checks(self) -> list[dict]:
        result = []
        horizon = self.host.today().toordinal() + 30
        for row in self.host.admin.list("meeting"):
            data = row["data"]
            if data.get("meeting_schema") != 1:
                continue
            if data["status"] == "draft" and date.fromisoformat(data["held_on"]) <= self.host.today():
                result.append({"id": row["id"], "kind": "review", "due": data["held_on"],
                               "message": data["title"] + "：会议已到，请核对并确认纪要。"})
            elif data["status"] == "confirmed" and not data["decisions"]:
                result.append({"id": row["id"], "kind": "review",
                               "message": data["title"] + "：纪要已确认，请拆分逐项决议。"})
            elif data["status"] == "confirmed":
                for decision in data["decisions"]:
                    if decision["status"] == "open" and date.fromisoformat(decision["due"]).toordinal() <= horizon:
                        result.append({"id": row["id"], "kind": "due", "due": decision["due"],
                                       "message": data["title"] + " · " + decision["title"] + "：请跟进并核对结果。"})
                if all(decision["status"] == "accepted" for decision in data["decisions"]):
                    result.append({"id": row["id"], "kind": "review",
                                   "message": data["title"] + "：决议已逐项验收，请确认归档。"})
        return result

    def _insert(self, db, kind, data):
        ref = str(uuid4())
        db.execute("INSERT INTO records VALUES(?,?,?,?,NULL)", (ref, kind, 1, encoded(data)))
        self.store.event(db, ref, "created", 1)
        return self.store.get(ref, db)

    def _replace(self, db, row, data, action):
        db.execute("UPDATE records SET version=?,data=? WHERE id=?",
                   (row["version"] + 1, encoded(data), row["id"]))
        self.store.event(db, row["id"], action, row["version"] + 1)
        return self.store.get(row["id"], db)

    def reminder_sources(self, db):
        """Expose every open decision to the durable in-app reminder scanner."""
        sources = []
        china = timezone(timedelta(hours=8))
        for raw in db.execute("SELECT * FROM records WHERE kind='meeting' ORDER BY rowid DESC"):
            row = self.store.row(raw)
            data = row["data"]
            if data.get("meeting_schema") != 1:
                continue
            entries = [
                ("minutes", "核对并确认会议纪要", data["held_on"], data["status"] == "draft", data["status"]),
                ("split", "从纪要拆分逐项决议", data["held_on"],
                 data["status"] == "confirmed" and not data["decisions"], len(data["decisions"])),
            ]
            for decision in data["decisions"]:
                entries.append(("decision_" + decision["id"], "跟进决议：" + decision["title"],
                                decision["due"], decision["status"] == "open",
                                len(decision["history"])))
            accepted = [item["accepted"] for item in data["decisions"] if item["accepted"]]
            archive_due = (datetime.fromisoformat(max(item["at"] for item in accepted))
                           .astimezone(china).date().isoformat() if accepted else data["held_on"])
            entries.append(("archive", "核对逐项验收并归档会议", archive_due,
                            data["status"] == "confirmed" and bool(data["decisions"])
                            and len(accepted) == len(data["decisions"]),
                            [item["at"] for item in accepted]))
            steps = [{"key": key, "title": title} for key, title, *_ in entries]
            states = {key: {"due": due, "status": "pending" if pending else "done",
                            "history": [], "cycle": cycle}
                      for key, _title, due, pending, cycle in entries}
            sources.append({"id": row["id"], "data": {
                "title": data["title"], "status": "completed" if data["status"] == "archived" else "active",
                "definition": {"steps": steps}, "steps": states,
                "history": [{"action": "reopen"} for event in data["history"]
                            if event["action"] == "decision-reopened"],
            }})
        return sources
