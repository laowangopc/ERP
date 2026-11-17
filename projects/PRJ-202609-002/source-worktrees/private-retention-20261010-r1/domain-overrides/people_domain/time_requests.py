"""Locally recorded leave, overtime and attendance-correction requests.

This native kernel retains dates, quantities, evidence and follow-up history;
the account-bound ERP adapter supplies employee scope and approval authority.
Statutory leave calculation, payroll and time clocks remain separate rules.
"""

from copy import deepcopy
from datetime import date
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from pydantic import Field, model_validator

from core.contracts import Command, Input
from core.archive_bundle import ArchiveBundle, suffix, without_bytes
from core.record_evidence import RecordEvidence, unpack_original
from core.store import Conflict, Missing, encoded
from core import people_authority as office_access
from people_domain.time_policy import PolicyAcknowledgement, TimePolicyEvidence


class TimeRequest(Input):
    key: str = Field(min_length=8, max_length=128)
    code: str = Field(pattern=r"^TEST-[A-Za-z0-9-]{1,30}$")
    employee_id: UUID
    category: Literal["leave", "overtime", "attendance_correction"]
    starts_on: date
    ends_on: date
    quantity: Decimal = Field(ge=0, max_digits=8, decimal_places=2)
    unit: Literal["days", "hours", "none"]
    request_reference: str = Field(min_length=2, max_length=200)
    note: str = Field(min_length=2, max_length=500)
    synthetic: Literal[True]

    @model_validator(mode="after")
    def shape(self):
        if self.ends_on < self.starts_on:
            raise ValueError("结束日期不能早于开始日期。")
        if self.category == "attendance_correction":
            if self.starts_on != self.ends_on or self.quantity != 0 or self.unit != "none":
                raise ValueError("考勤更正只登记单日事实，不计算时长。")
        elif self.quantity <= 0 or self.unit != ("days" if self.category == "leave" else "hours"):
            raise ValueError("请按请假天数或加班小时数登记申请数量。")
        return self


class RealTimeRequest(TimeRequest):
    code: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")
    synthetic: Literal[False]


class Decision(PolicyAcknowledgement):
    outcome: Literal["approved", "rejected"]
    reference: str = Field(min_length=2, max_length=200)
    note: str = Field(min_length=2, max_length=500)
    confirmed: Literal[True]


class ActualResult(PolicyAcknowledgement):
    occurred_on: date
    actual_quantity: Decimal | None = Field(default=None, ge=0, max_digits=8, decimal_places=2)
    reference: str = Field(min_length=2, max_length=200)
    note: str = Field(min_length=2, max_length=500)
    confirmed: Literal[True]


class ActualCorrection(PolicyAcknowledgement):
    """Correct a recorded actual quantity without rewriting the original event.

    The caller must echo the currently stored quantity.  This makes a stale
    correction fail closed instead of silently overwriting a newer fact.
    """

    occurred_on: date
    previous_actual_quantity: Decimal = Field(ge=0, max_digits=8, decimal_places=2)
    actual_quantity: Decimal = Field(ge=0, max_digits=8, decimal_places=2)
    reference: str = Field(min_length=2, max_length=200)
    note: str = Field(min_length=2, max_length=500)
    confirmed: Literal[True]


class CancelRequest(Command):
    reason: str = Field(min_length=2, max_length=500)
    confirmed: Literal[True]


class ReopenRequest(Command):
    reason: str = Field(min_length=2, max_length=500)
    confirmed: Literal[True]


class TimeRequests:
    kind = "time_request"
    domain = "people"
    reminder_kind = "time_request_reminder"
    reminder_source_type = "time_request"

    def __init__(self, service, auth):
        self.service, self.store, self.lock = service, service.people, service.lock
        self.today = service.today
        self.files = RecordEvidence(self.store, self.kind, self.lock, self.upload_guard)
        self.policy_evidence = TimePolicyEvidence(self, service.policies)
        Body = RealTimeRequest if self.store.mode == "production" else TimeRequest
        router = self.router = APIRouter(prefix="/api/people/time-requests", dependencies=[Depends(auth.read)])

        @router.get("")
        def records():
            return self.store.list(self.kind)

        @router.get("/summary/{employee_id}/{year}")
        def summary(employee_id: str, year: int):
            with self.lock, self.store.connect() as db:
                employee = self._employee(employee_id, db)
                return self._summary(employee, self._employee_rows(employee_id, db), year)

        @router.get("/conflicts/{employee_id}")
        def conflicts(employee_id: str):
            with self.lock, self.store.connect() as db:
                employee = self._employee(employee_id, db)
                rows = self._employee_rows(employee_id, db)
                return {
                    "tool": "people.time_request_conflicts",
                    "domain": "people",
                    "mode": "deterministic-read-only",
                    "mutated": False,
                    "employee": self._employee_summary(employee),
                    "conflicts": self._overlaps(rows),
                    "requires_human_confirmation": True,
                    "data_boundary": "仅提示同一员工事项日期可能重叠；不判断是否合法、不计算假额、不自动取消或阻断办理。",
                }

        @router.get("/{request_id}")
        def record(request_id: str):
            return self.get(request_id)

        @router.post("", dependencies=[Depends(auth.write)])
        def create(body: Body, identity=Depends(auth.write)):
            data = body.model_dump(mode="json", exclude={"key", "synthetic"})
            data["employee_id"] = str(body.employee_id)
            data.update(status="requested", originals=[], policy_links=[], policy_reviews={},
                        history=[self._event("requested", identity["username"],
                        self.today(), body.note, reference=body.request_reference)])
            dedupe = "time-request:" + body.code

            def operation(db):
                scoped=office_access.before("time-create",None,db,data)
                if scoped is not None:data.update(scoped)
                employee = self._employee(data["employee_id"], db)
                if employee["data"]["status"] != "active":
                    raise Conflict("员工尚未在职或已进入离职办理，请先核对员工状态。")
                if body.starts_on < date.fromisoformat(employee["data"]["start"]):
                    raise Conflict("申请日期不能早于员工入职日期。")
                prior = db.execute("SELECT * FROM records WHERE dedupe=?", (dedupe,)).fetchone()
                if prior:
                    row = self.store.row(prior)
                    office_access.before("time-reuse",row,db)
                    if any(row["data"].get(field) != data[field] for field in
                           ("code", "employee_id", "category", "starts_on", "ends_on", "quantity",
                            "unit", "request_reference", "note")):
                        raise Conflict("事项编号已用于另一条申请，请核对后更换。")
                    return row
                return self._insert(db, self.kind, data, dedupe)

            with self.lock:
                return self.store.command(body.key, ["create", self.kind, body.model_dump(mode="json"), dedupe], operation,guard=office_access.guard())

        @router.post("/{request_id}/decision", dependencies=[Depends(auth.write)])
        def decide(request_id: str, body: Decision, identity=Depends(auth.write)):
            def change(row, db):
                data = self._editable(row, "requested")
                review = self.policy_confirmation(row, body, 'decision', identity['username'], db)
                data["status"] = body.outcome
                data["history"].append(self._event(body.outcome, identity["username"], self.today(),
                                                   body.note, reference=body.reference, policy_review=review))
                if review:
                    data.setdefault('policy_reviews', {})['decision'] = review
                self.policy_evidence.guard(self.policy_evidence.inspect({**row, 'data': data}, db), body, 'decision')
                return data
            return self._change(request_id, body, "time-request.decision", change)

        @router.post("/{request_id}/actual", dependencies=[Depends(auth.write)])
        def actual(request_id: str, body: ActualResult, identity=Depends(auth.write)):
            def change(row, db):
                data = self._editable(row, "approved")
                if not date.fromisoformat(data["ends_on"]) <= body.occurred_on <= self.today():
                    raise Conflict("实际结果日期不能早于事项结束日期或晚于今天。")
                if data['category'] == 'attendance_correction':
                    if body.actual_quantity not in (None, Decimal('0')):
                        raise Conflict('考勤更正不记录时长，实际数量必须为 0。')
                    actual_quantity = Decimal('0')
                else:
                    if body.actual_quantity is None:
                        # Keep older API clients replayable while recording a
                        # normalized actual quantity for all new completions.
                        actual_quantity = Decimal(str(data['quantity']))
                    elif body.actual_quantity <= 0:
                        raise Conflict('请填写大于 0 的实际请假天数或加班小时数。')
                    else:
                        actual_quantity = body.actual_quantity
                review = self.policy_confirmation(row, body, 'actual', identity['username'], db)
                data["status"] = "recorded"
                data['actual_quantity'] = self._decimal_text(actual_quantity)
                data["history"].append(self._event("recorded", identity["username"], body.occurred_on,
                                                   body.note, reference=body.reference,
                                                   actual_quantity=data['actual_quantity'], policy_review=review))
                if review:
                    data.setdefault('policy_reviews', {})['actual'] = review
                self.policy_evidence.guard(self.policy_evidence.inspect({**row, 'data': data}, db), body, 'actual')
                return data
            return self._change(request_id, body, "time-request.actual", change)

        @router.post("/{request_id}/actual-correction", dependencies=[Depends(auth.write)])
        def actual_correction(request_id: str, body: ActualCorrection, identity=Depends(auth.write)):
            def change(row, db):
                data = self._editable(row, "recorded")
                if not date.fromisoformat(data["ends_on"]) <= body.occurred_on <= self.today():
                    raise Conflict("实际结果日期不能早于事项结束日期或晚于今天。")
                current_source = data.get("actual_quantity", data.get("quantity"))
                try:
                    current_quantity = Decimal(str(current_source))
                except (ArithmeticError, TypeError, ValueError) as error:
                    raise Conflict("原实际数量记录不完整，请保留历史并联系维护人员核对。") from error
                if body.previous_actual_quantity != current_quantity:
                    raise Conflict("实际数量已变化，请刷新后以当前值为基础更正。")
                if data['category'] == 'attendance_correction':
                    if body.previous_actual_quantity != Decimal('0') or body.actual_quantity != Decimal('0'):
                        raise Conflict('考勤更正不记录时长，实际数量必须为 0。')
                elif body.actual_quantity <= 0:
                    raise Conflict('请填写大于 0 的实际请假天数或加班小时数。')
                review = self.policy_confirmation(row, body, 'actual', identity['username'], db)
                data['actual_quantity'] = self._decimal_text(body.actual_quantity)
                data["history"].append(self._event(
                    "actual.corrected", identity["username"], self.today(), body.note,
                    occurred_on=body.occurred_on.isoformat(), reference=body.reference,
                    previous_actual_quantity=self._decimal_text(current_quantity),
                    actual_quantity=data['actual_quantity'], policy_review=review))
                if review:
                    data.setdefault('policy_reviews', {})['actual'] = review
                self.policy_evidence.guard(self.policy_evidence.inspect({**row, 'data': data}, db), body, 'actual')
                return data
            return self._change(request_id, body, "time-request.actual-correction", change)

        @router.post("/{request_id}/cancel", dependencies=[Depends(auth.write)])
        def cancel(request_id: str, body: CancelRequest, identity=Depends(auth.write)):
            def change(row, _db):
                data = self._editable(row, "requested", "approved")
                previous_status = data["status"]
                data["status"] = "cancelled"
                data["history"].append(self._event("cancelled", identity["username"], self.today(), body.reason,
                                                   previous_status=previous_status))
                return data
            return self._change(request_id, body, "time-request.cancelled", change)

        @router.post("/{request_id}/reopen", dependencies=[Depends(auth.write)])
        def reopen(request_id: str, body: ReopenRequest, identity=Depends(auth.write)):
            def change(row, _db):
                data = self._editable(row, "cancelled")
                cancellation = next((event for event in reversed(data.get("history", []))
                                     if event.get("action") == "cancelled"), None)
                previous_status = cancellation.get("previous_status") if cancellation else None
                if previous_status not in {"requested", "approved"}:
                    raise Conflict("历史取消记录没有可验证的原状态，不能自动重开；请人工新建事项。")
                data["status"] = previous_status
                data["history"].append(self._event("reopened", identity["username"], self.today(), body.reason,
                                                   previous_status="cancelled", restored_status=previous_status))
                return data
            return self._change(request_id, body, "time-request.reopened", change)

        self.policy_evidence.routes(router, auth)
        self.files.routes(router, auth)

        @router.get('/{request_id}/export')
        def export(request_id: str):
            with self.lock, self.store.connect() as db:
                row = self.get(request_id, db)
                originals = [self.store.get(meta['id'], db) for meta in self.files.metadata(row, db)]
                for original in originals:
                    unpack_original(original, request_id, self.files.kind)
                payload = {'format': 'people-time-request/1', 'domain': 'people', 'record': row,
                    'events': self.events(request_id, db), 'originals': originals,
                    'policy_snapshot': self.policy_evidence.snapshot(row, db),
                    'policy_check': self.policy_evidence.inspect(row, db)}
                return {'payload': payload, 'sha256': sha256(encoded(payload).encode()).hexdigest()}

        @router.get('/{request_id}/archive-package')
        def package(request_id: str):
            with self.lock, self.store.connect() as db:
                row = self.get(request_id, db)
                bundle, prefix = ArchiveBundle(), 'time-request/' + row['id'] + '/'
                bundle.json(prefix + 'record.json', row, 'time-request-register')
                bundle.json(prefix + 'events.json', self.events(request_id, db), 'time-request-audit')
                bundle.json(prefix + 'current-check.json', self.policy_evidence.inspect(row, db), 'current-policy-check')
                for ref in row['data'].get('originals', []):
                    meta, raw = self.files.read(request_id, ref, db)
                    bundle.add(prefix + 'originals/' + ref + suffix(meta['filename']), raw,
                               'time-request-original', filename=meta['filename'])
                snapshot = self.policy_evidence.snapshot(row, db)
                bundle.json(prefix + 'policy-snapshot.json', without_bytes(snapshot), 'policy-reference-history')
                for original in snapshot['originals']:
                    meta, raw = unpack_original(original, original['data']['owner_id'], self.service.policies.files.kind)
                    bundle.add(prefix + 'policy-originals/' + original['id'] + suffix(meta['filename']), raw,
                               'policy-original', filename=meta['filename'])
                from core import archive_verify
                bundle.add('verify.py', Path(archive_verify.__file__).read_bytes(), 'offline-verifier')
                bundle.sources.append({'domain': 'people', 'kind': self.kind, 'id': row['id'],
                                       'version': row['version'], 'relationship': 'native-time-request'})
                bundle.sources.extend({'domain': 'people', 'kind': self.service.policies.kind,
                    'id': policy['id'], 'version': policy['version'], 'relationship': 'referenced-policy'}
                    for policy in snapshot['policies'])
                raw = bundle.finish(format='people-time-request/1', request_id=row['id'],
                    closed_at_export=row['data']['status'] in {'recorded', 'rejected', 'cancelled'},
                    professional_approval_verified=False)
            return Response(raw, media_type='application/zip', headers={'Cache-Control': 'no-store',
                'Content-Disposition': f'attachment; filename="time-request-{row["id"]}.zip"'})

    @staticmethod
    def events(request_id, db):
        return [dict(raw) for raw in db.execute('SELECT * FROM events WHERE object_id=? ORDER BY seq', (request_id,))]

    def _employee_rows(self, employee_id, db):
        rows = []
        for raw in db.execute("SELECT * FROM records WHERE kind=? ORDER BY rowid", (self.kind,)):
            row = self.store.row(raw)
            if row['data'].get('employee_id') == employee_id:
                rows.append(row)
        return rows

    @staticmethod
    def _employee_summary(employee):
        data = employee['data']
        return {key: data.get(key) for key in ('id', 'code', 'name', 'status') if key in data} | {
            'id': employee['id'], 'version': employee['version']}

    @staticmethod
    def _range(data):
        try:
            return date.fromisoformat(data['starts_on']), date.fromisoformat(data['ends_on'])
        except (KeyError, TypeError, ValueError):
            return None

    @staticmethod
    def _decimal_text(value):
        return format(value.quantize(Decimal('0.01')), 'f')

    @staticmethod
    def _descriptor(row):
        data = row['data']
        return {
            'id': row['id'], 'version': row['version'], 'code': data.get('code'),
            'category': data.get('category'), 'status': data.get('status'),
            'starts_on': data.get('starts_on'), 'ends_on': data.get('ends_on'),
            'quantity': data.get('quantity'), 'actual_quantity': data.get('actual_quantity'),
            'unit': data.get('unit'),
        }

    @classmethod
    def _overlaps(cls, rows):
        active = [row for row in rows if row['data'].get('status') in {'requested', 'approved', 'recorded'}]
        result = []
        for index, left in enumerate(active):
            left_range = cls._range(left['data'])
            if left_range is None:
                continue
            for right in active[index + 1:]:
                right_range = cls._range(right['data'])
                if right_range is None:
                    continue
                start, end = max(left_range[0], right_range[0]), min(left_range[1], right_range[1])
                if start > end:
                    continue
                result.append({
                    'kind': 'potential_date_overlap',
                    'overlap_start': start.isoformat(), 'overlap_end': end.isoformat(),
                    'left': cls._descriptor(left), 'right': cls._descriptor(right),
                    'requires_human_confirmation': True,
                    'message': '同一员工的两个事项日期有重叠，请人工核对是否为重复登记、并行事项或允许的业务安排。',
                })
        return result

    @classmethod
    def _summary(cls, employee, rows, year):
        if type(year) is not int or not 2000 <= year <= 2100:
            raise Conflict('年份必须在 2000 到 2100 之间。')
        year_start, year_end = date(year, 1, 1), date(year, 12, 31)
        period_rows = []
        for row in rows:
            period = cls._range(row['data'])
            if period is not None and period[0] <= year_end and period[1] >= year_start:
                period_rows.append(row)
        buckets = {
            'leave': {'requested_days': Decimal('0'), 'approved_days': Decimal('0'), 'recorded_days': Decimal('0')},
            'overtime': {'requested_hours': Decimal('0'), 'approved_hours': Decimal('0'), 'recorded_hours': Decimal('0')},
        }
        status_counts = {}
        attendance_corrections = 0
        for row in period_rows:
            data = row['data']
            status = data.get('status')
            status_counts[status] = status_counts.get(status, 0) + 1
            if data.get('category') == 'attendance_correction':
                attendance_corrections += 1
                continue
            category = data.get('category')
            if category not in buckets or status not in {'requested', 'approved', 'recorded'}:
                continue
            try:
                requested_quantity = Decimal(str(data.get('quantity', '0')))
            except (ArithmeticError, TypeError, ValueError):
                requested_quantity = Decimal('0')
            suffix = 'days' if category == 'leave' else 'hours'
            if status in {'requested', 'approved', 'recorded'}:
                buckets[category][f'requested_{suffix}'] += requested_quantity
            if status in {'approved', 'recorded'}:
                buckets[category][f'approved_{suffix}'] += requested_quantity
            if status == 'recorded':
                try:
                    actual_source = data.get('actual_quantity', data.get('quantity', '0'))
                    actual_quantity = Decimal(str(actual_source if actual_source is not None else data.get('quantity', '0')))
                except (ArithmeticError, TypeError, ValueError):
                    actual_quantity = Decimal('0')
                buckets[category][f'recorded_{suffix}'] += actual_quantity
        overlaps = [item for item in cls._overlaps(period_rows)]
        leave_recorded = cls._decimal_text(buckets['leave']['recorded_days'])
        return {
            'tool': 'people.time_request_summary', 'domain': 'people',
            'mode': 'deterministic-read-only', 'mutated': False,
            'employee': cls._employee_summary(employee), 'year': year,
            'ledger_scope': '按事项日期与当前登记状态汇总；不代表法定假额、排班、考勤机或工资结算。',
            'leave': {key: cls._decimal_text(value) for key, value in buckets['leave'].items()},
            'overtime': {key: cls._decimal_text(value) for key, value in buckets['overtime'].items()},
            'attendance_correction_count': attendance_corrections,
            'status_counts': status_counts,
            'potential_overlap_count': len(overlaps), 'potential_overlaps': overlaps[:100],
            'balance': {
                'entitlement_days': None, 'used_recorded_days': leave_recorded,
                'remaining_days': None, 'manual_entitlement_required': True,
            },
            'requires_human_confirmation': True,
            'data_boundary': '这是人事事实登记的只读摘要；系统没有法定假额、节假日、排班、审批权限或工资计算依据。',
        }

    def agent_summary(self, year=None):
        """Return a bounded aggregate for the people-agent read boundary.

        The per-employee HTTP endpoints intentionally expose the employee
        reference needed by the owner-facing UI.  This projection is for an
        agent tool, so it removes employee ids, names, request ids and source
        rows before returning.  It is an evidence-ledger summary only: no
        statutory entitlement, holiday, roster, attendance-device or payroll
        calculation is attempted.
        """
        if year is None:
            year = self.today().year
        if type(year) is not int or not 2000 <= year <= 2100:
            raise Conflict('年份必须在 2000 到 2100 之间。')
        with self.lock, self.store.connect() as db:
            employees = [self.store.row(raw) for raw in db.execute(
                "SELECT * FROM records WHERE kind=? ORDER BY rowid", ('employee',))]
            items = []
            totals = {
                'leave_requested_days': Decimal('0'),
                'leave_approved_days': Decimal('0'),
                'leave_recorded_days': Decimal('0'),
                'overtime_requested_hours': Decimal('0'),
                'overtime_approved_hours': Decimal('0'),
                'overtime_recorded_hours': Decimal('0'),
                'attendance_correction_count': 0,
                'potential_overlap_count': 0,
            }
            for index, employee in enumerate(employees[:200], start=1):
                summary = self._summary(employee, self._employee_rows(employee['id'], db), year)
                leave, overtime = summary['leave'], summary['overtime']
                for key in ('requested_days', 'approved_days', 'recorded_days'):
                    totals['leave_' + key] += Decimal(leave[key])
                for key in ('requested_hours', 'approved_hours', 'recorded_hours'):
                    totals['overtime_' + key] += Decimal(overtime[key])
                totals['attendance_correction_count'] += summary['attendance_correction_count']
                totals['potential_overlap_count'] += summary['potential_overlap_count']
                items.append({
                    'employee_label': f'员工汇总 {index}',
                    'employee_status': employee['data'].get('status'),
                    'leave': leave,
                    'overtime': overtime,
                    'attendance_correction_count': summary['attendance_correction_count'],
                    'potential_overlap_count': summary['potential_overlap_count'],
                })
            truncated = len(employees) > 200
        for key, value in list(totals.items()):
            if key.endswith(('_days', '_hours')):
                totals[key] = self._decimal_text(value)
        return {
            'tool': 'people.time_summary', 'domain': 'people',
            'mode': 'deterministic-read-only', 'mutated': False, 'year': year,
            'employee_count': len(employees), 'returned_employee_count': len(items),
            'truncated': truncated, 'totals': totals, 'items': items,
            'requires_human_confirmation': True,
            'coverage': '只读取人事事项登记的日期、状态和数量；不代表法定假额、节假日、排班、考勤机或工资结算。',
            'data_boundary': '这是受限的人事事实摘要，不含员工或事项内部标识；法定假额、剩余假期、排班冲突和薪资仍需人工或专业系统核对。',
        }

    def upload_guard(self, row, _db):
        self._editable(row, 'requested', 'approved', 'recorded')

    def policy_confirmation(self, row, body, stage, actor, db):
        check = self.policy_evidence.inspect(row, db)
        self.policy_evidence.guard(check, body, stage)
        if check:
            return {**self.policy_evidence.confirmation(check, actor, body.note),
                    'fingerprint': check['stage_fingerprints'][stage]}
        return None

    def _employee(self, employee_id, db):
        row = self.store.get(employee_id, db)
        if row["kind"] != "employee":
            raise Missing("没有找到对应员工，请刷新后核对。")
        return row

    def get(self, request_id, db=None):
        row = self.store.get(request_id, db)
        if row["kind"] != self.kind:
            raise Missing("没有找到这条人事事项，请刷新列表。")
        return row

    def _editable(self, row, *states):
        if row["kind"] != self.kind:
            raise Missing("没有找到这条人事事项，请刷新列表。")
        if row["data"]["status"] not in states:
            raise Conflict("事项状态已变化，请刷新后核对。")
        return deepcopy(row["data"])

    def _change(self, request_id, body, action, change):
        with self.lock:
            return self.store.change(request_id, body.version, action, body.key,
                                     body.model_dump(mode="json"),office_access.wrap_change(change,action),guard=office_access.guard())

    @staticmethod
    def _event(action, actor, on, note, **details):
        return {"action": action, "actor": actor, "on": on.isoformat(), "note": note, **details}

    def reminder_sources(self, db):
        sources = []
        for raw in db.execute("SELECT * FROM records WHERE kind=? ORDER BY rowid DESC", (self.kind,)):
            row = self.store.row(raw)
            data = row["data"]
            employee = self._employee(data["employee_id"], db)
            stages = (("decision", "核对并登记审批结果", "requested", "starts_on"),
                      ("actual", "登记实际发生结果", "approved", "ends_on"))
            steps = {key: {"due": data[field], "status": "pending" if data["status"] == status else "done",
                           "history": [], "cycle": row["version"]}
                     for key, _title, status, field in stages}
            check = self.policy_evidence.inspect(row, db)
            recheck = bool(check and check['needs_recheck'])
            steps['policy_review'] = {'due': data['ends_on'], 'notify_on': self.today().isoformat(),
                'status': 'pending' if recheck else 'done', 'history': [],
                'cycle': check['fingerprint'] if check else 'no-policy'}
            sources.append({"id": row["id"], "data": {
                "title": employee["data"]["name"] + " · " + data["code"],
                "status": "active" if data["status"] in {"requested", "approved"} or recheck else "completed",
                "definition": {"steps": [{"key": key, "title": title} for key, title, *_ in stages]
                    + [{'key': 'policy_review', 'title': '重新核对制度与实际材料依据'}]},
                "steps": steps, "history": []}})
        return sources

    def _insert(self, db, kind, data, dedupe=None):
        object_id = str(uuid4())
        db.execute("INSERT INTO records VALUES(?,?,?,?,?)", (object_id, kind, 1, encoded(data), dedupe))
        self.store.event(db, object_id, "created", 1)
        return self.store.get(object_id, db)

    def _replace(self, db, row, data, action):
        db.execute("UPDATE records SET version=?, data=? WHERE id=?",
                   (row["version"] + 1, encoded(data), row["id"]))
        self.store.event(db, row["id"], action, row["version"] + 1)
        return self.store.get(row["id"], db)


__all__ = ["TimeRequests"]
