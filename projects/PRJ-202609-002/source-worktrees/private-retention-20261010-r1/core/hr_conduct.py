"""奖惩管理 and 违纪单 (from the HR workbench).

Rewards (REWARD): type from the 奖励类型 dictionary, title, reason, date, document number, amount, notes;
editable until voided (void keeps the record with its reason).

Violations (VIOLATION):
  DRAFT / RETURNED --submit--> HR_REVIEW --approve--> CONFIRMED --deliveries...
                                         \\--return--> RETURNED
  * Submitting needs the complete basis: facts, type (惩处类型 dictionary), grade A/B/C, rule references, reason.
  * Review needs the REVIEW action (platform REVIEWER) and cannot be done by whoever created or submitted it.
  * Deliveries (送达) record method, date (not in the future), result (签收/拒收/未送达) and notes;
    签收 needs at least one receipt original uploaded to the violation.
  * Drafts and returned ones can be voided with a reason; confirmed ones stay.
Punishments: the confirmed violations, listed read-only under 奖惩管理.
"""
from __future__ import annotations

import io
import json
from contextvars import ContextVar
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from urllib.parse import quote, unquote
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from core import hr_archive
from core.erp_business.api import BusinessCommand
from core.record_evidence import EvidenceUpload, RecordEvidence
from core.store import Conflict, Missing, Store, encoded
from core.write_authority import protected_write

REWARD = 'erp_hr_reward'
VIOLATION = 'erp_hr_violation'
VIOLATION_STATUS = {'DRAFT': '草稿', 'HR_REVIEW': '待审核', 'RETURNED': '已退回', 'CONFIRMED': '已确认', 'VOIDED': '已作废'}
GRADES = ('A', 'B', 'C')
DELIVERY_RESULTS = {'RECEIVED': '已签收', 'REFUSED': '拒收', 'UNDELIVERED': '未送达'}
REWARD_FIELDS = ('rewardType', 'title', 'reason', 'awardedOn', 'documentNo', 'amount', 'notes')
# Who is uploading a receipt (per request/thread; RecordEvidence's guard has no identity argument).
_UPLOADER = ContextVar('hr_violation_uploader', default=None)
VIOLATION_FIELDS = ('title', 'facts', 'occurredOn', 'typeCode', 'grade', 'ruleReferences', 'decisionReason')


def _now():
    return datetime.now(timezone.utc).isoformat()


def _text(value, label, limit, required=False):
    if value is None:
        value = ''
    if not isinstance(value, str) or len(value) > limit or '\x00' in value:
        raise Conflict(label + '的内容不正确（最多 ' + str(limit) + ' 字）。')
    value = value.strip()
    if required and not value:
        raise Conflict('请填写' + label + '。')
    return value


def _date(value, label, required=True, not_future=None):
    if not value and not required:
        return ''
    try:
        day = date.fromisoformat(str(value))
    except ValueError:
        raise Conflict('请填写正确的' + label + '。') from None
    if not_future and day > not_future:
        raise Conflict(label + '不能晚于今天。')
    return day.isoformat()


class OfficeHrConduct:
    def __init__(self, archive):
        self.archive, self.people = archive, archive.people
        self.auth, self.lock, self.store = archive.auth, archive.lock, archive.store
        self.today = archive.today
        self.evidence = RecordEvidence(self.store, VIOLATION, self.lock, upload_guard=self.upload_guard)
        auth = self.auth
        router = self.router = APIRouter(prefix='/api/erp/office/hr', dependencies=[Depends(auth.read)])

        # ------------------------------------------------------------ rewards
        @router.get('/rewards')
        def rewards(request: Request, q: str = Query(default='', max_length=160), identity=Depends(auth.read)):
            self.people.basic(identity)
            result = self.rewards(identity, q)
            self.people.read_guard(request, identity)
            return result

        @router.post('/rewards')
        def save_reward(body: BusinessCommand, request: Request, identity=Depends(auth.write)):
            return protected_write(auth, self.lock, request, identity, lambda guard: self.save_reward(identity, body, guard=guard),
                                   extra_guard=lambda: self.people.basic(identity))

        @router.post('/rewards/{reward_id}/void')
        def void_reward(reward_id: UUID, body: BusinessCommand, request: Request, identity=Depends(auth.write)):
            return protected_write(auth, self.lock, request, identity,
                                   lambda guard: self.void(identity, REWARD, str(reward_id), body, guard=guard),
                                   extra_guard=lambda: self.people.basic(identity))

        @router.get('/rewards/export.xlsx')
        def export_rewards(request: Request, q: str = Query(default='', max_length=160), identity=Depends(auth.read)):
            self.people.basic(identity)
            if not self.archive.effective(identity).any('REWARD', 'EXPORT'):
                raise Conflict('当前账号没有“奖惩管理”的导出权限。')
            content = self.export_rewards(identity, q)
            self.people.read_guard(request, identity)
            return self.archive.xlsx(content, '奖惩记录.xlsx')

        # ------------------------------------------------------------ violations
        @router.get('/violations')
        def violations(request: Request, q: str = Query(default='', max_length=160), status: str = Query(default='', max_length=20),
                       identity=Depends(auth.read)):
            self.people.basic(identity)
            result = self.violations(identity, q, status)
            self.people.read_guard(request, identity)
            return result

        @router.post('/violations')
        def save_violation(body: BusinessCommand, request: Request, identity=Depends(auth.write)):
            return protected_write(auth, self.lock, request, identity, lambda guard: self.save_violation(identity, body, guard=guard),
                                   extra_guard=lambda: self.people.basic(identity))

        @router.post('/violations/{violation_id}/originals')
        async def upload(violation_id: UUID, request: Request, x_command_key: str = Header(), x_record_version: int = Header(),
                         x_file_name: str = Header(), x_change_reason: str = Header(), identity=Depends(auth.write)):
            if request.headers.get('content-type') != 'application/octet-stream':
                raise HTTPException(415, '请选择文件后上传。')
            try:
                body = EvidenceUpload(key=x_command_key, version=x_record_version,
                                      filename=unquote(x_file_name, errors='strict'), reason=unquote(x_change_reason, errors='strict'))
            except (ValidationError, UnicodeError):
                raise HTTPException(422, '请核对文件名和上传说明。') from None
            raw = await request.body()

            def run():
                self.people.basic(identity)
                token = _UPLOADER.set(identity)
                try:
                    protected_write(auth, self.lock, request, identity,
                                    lambda guard: self.evidence.upload(str(violation_id), body, raw, identity['username'], guard=guard),
                                    extra_guard=lambda: self.people.basic(identity))
                finally:
                    _UPLOADER.reset(token)
                return self.violation(identity, str(violation_id))
            return await run_in_threadpool(run)

        @router.post('/violations/{violation_id}/{action}')
        def act(violation_id: UUID, action: str, body: BusinessCommand, request: Request, identity=Depends(auth.write)):
            if action not in {'submit', 'approve', 'return', 'deliver', 'void'}:
                raise Missing('没有这项办理。')
            if action == 'void':
                work = lambda guard: self.void(identity, VIOLATION, str(violation_id), body, guard=guard)  # noqa: E731
            else:
                work = lambda guard: self.transition(identity, str(violation_id), action, body, guard=guard)  # noqa: E731
            return protected_write(auth, self.lock, request, identity, work, extra_guard=lambda: self.people.basic(identity))

        @router.get('/violations/{violation_id}/originals/{original_id}')
        def download(violation_id: UUID, original_id: UUID, request: Request, identity=Depends(auth.read)):
            self.people.basic(identity)
            with self.store.readonly() as db:
                row = self.record(db, identity, VIOLATION, str(violation_id))
                self.require(identity, 'VIOLATION', 'DOWNLOAD', row['data']['employee_id'], db)
                meta, raw = self.evidence.read(str(violation_id), str(original_id), db)
            self.people.read_guard(request, identity)
            return Response(raw, media_type=meta['mime'], headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
                            'Content-Disposition': "attachment; filename*=UTF-8''" + quote(meta['filename'], safe='')})

    # ---------------------------------------------------------------- shared
    def require(self, identity, resource, action, employee_id, db):
        person = self.archive.employee(identity, employee_id, db)
        if not self.archive.effective(identity).can(resource, action, self.archive.ref(person)):
            raise Conflict('当前账号无权办理这位员工的' + ('奖惩记录' if resource == 'REWARD' else '违纪单') + '。')
        return person

    def record(self, db, identity, kind, object_id):
        raw = db.execute('SELECT * FROM records WHERE id=? AND kind=?', (object_id, kind)).fetchone()
        row = Store.row(raw) if raw else None
        if not row or row['data'].get('tenant_id') != identity['tenant_id']:
            raise Missing('未找到该记录。')
        return row

    def rows(self, identity, kind, db):
        return [Store.row(x) for x in db.execute(
            "SELECT * FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? ORDER BY rowid DESC LIMIT 5001", (kind, identity['tenant_id']))]

    @staticmethod
    def actor(identity):
        return {k: identity[k] for k in ('username', 'display_name')}

    def write(self, db, row, data, action):
        if db.execute('UPDATE records SET version=?,data=? WHERE id=? AND version=?',
                      (row['version'] + 1, encoded(data), row['id'], row['version'])).rowcount != 1:
            raise Conflict('记录刚被修改，请刷新后重新核对。')
        self.store.event(db, row['id'], action, row['version'] + 1)
        return {'id': row['id'], 'version': row['version'] + 1}

    def insert(self, db, kind, data):
        object_id = str(uuid4())
        db.execute('INSERT INTO records VALUES(?,?,?,?,?)', (object_id, kind, 1, encoded(data), None))
        self.store.event(db, object_id, 'created', 1)
        return {'id': object_id, 'version': 1}

    def command(self, identity, body, name, operation, guard):
        key = 'hr-conduct:' + sha256(encoded([identity['tenant_id'], identity['username'], body.key]).encode()).hexdigest()
        return self.store.command(key, [name, body.model_dump(mode='json')], operation, guard=guard)

    def person(self, row):
        d = row['data']
        return {'id': row['id'], 'code': d.get('code', ''), 'name': d.get('name', ''), 'department': d.get('department') or ''}

    def void(self, identity, kind, object_id, body, *, guard):
        if set(body.fields) - {'confirm'}:
            raise Conflict('请确认作废。')
        resource = 'REWARD' if kind == REWARD else 'VIOLATION'

        def operation(db):
            row = self.record(db, identity, kind, object_id)
            data = json.loads(json.dumps(row['data']))
            self.require(identity, resource, 'UPDATE', data['employee_id'], db)
            if row['version'] != body.version:
                raise Conflict('记录刚被修改，请刷新后重新核对。')
            if data.get('voided') or data.get('status') == 'VOIDED':
                raise Conflict('该记录已作废。')
            if kind == VIOLATION and data['status'] not in {'DRAFT', 'RETURNED'}:
                raise Conflict('只有草稿或已退回的违纪单可以作废。')
            data['voided'] = {'at': _now(), 'actor': self.actor(identity), 'reason': body.reason}
            if kind == VIOLATION:
                data['status'] = 'VOIDED'
            data.setdefault('history', []).append({'at': _now(), 'actor': self.actor(identity), 'action': 'void', 'reason': body.reason})
            return self.write(db, row, data, 'hr.' + resource.lower() + '.void')
        return self.command(identity, body, 'hr.conduct.void', operation, guard)

    # ---------------------------------------------------------------- rewards
    def reward_values(self, identity, fields):
        allowed = {'id', 'employee_id', *REWARD_FIELDS}
        if set(fields) - allowed:
            raise Conflict('请核对奖励记录的内容。')
        value = {'rewardType': _text(fields.get('rewardType'), '奖励类型', 50, True), 'title': _text(fields.get('title'), '奖励名称', 200, True),
                 'reason': _text(fields.get('reason'), '奖励事由', 2000), 'awardedOn': _date(fields.get('awardedOn'), '奖励日期'),
                 'documentNo': _text(fields.get('documentNo'), '文件编号', 100), 'notes': _text(fields.get('notes'), '备注', 1000), 'amount': ''}
        types = self.archive.dictionary(identity).get('REWARD_TYPE') or set()
        if types and value['rewardType'] not in types:
            raise Conflict('奖励类型“' + value['rewardType'] + '”不在字典选项中。')
        if fields.get('amount') not in (None, ''):
            try:
                amount = Decimal(str(fields['amount']))
            except InvalidOperation:
                raise Conflict('奖励金额须为数字。') from None
            if amount < 0 or amount.as_tuple().exponent < -2 or amount >= Decimal('10000000000'):
                raise Conflict('奖励金额须为不小于 0、最多两位小数的金额。')
            value['amount'] = f'{amount:.2f}'
        return value

    def writable(self, effective, action, person):
        modes = effective.fields('REWARD', action, self.archive.ref(person))
        return {k for k in REWARD_FIELDS if modes.get(k) == 'WRITE'}

    def save_reward(self, identity, body, *, guard):
        if set(body.fields) - {'id', 'employee_id', *REWARD_FIELDS}:
            raise Conflict('请核对奖励记录的内容。')
        target = body.fields.get('id')

        def operation(db):
            if target:
                row = self.record(db, identity, REWARD, str(target))
                data = json.loads(json.dumps(row['data']))
                person = self.require(identity, 'REWARD', 'UPDATE', data['employee_id'], db)
                if row['version'] != body.version:
                    raise Conflict('记录刚被修改，请刷新后重新核对。')
                if data.get('voided'):
                    raise Conflict('该记录已作废，不能修改。')
                # Fields this account may not edit (hidden, masked, read-only) or did not send keep their stored value.
                writable = self.writable(self.archive.effective(identity), 'UPDATE', person)
                merged = {k: (body.fields[k] if k in writable and k in body.fields else data.get(k, '')) for k in REWARD_FIELDS}
                data.update(self.reward_values(identity, merged))
                data['history'].append({'at': _now(), 'actor': self.actor(identity), 'action': 'update', 'reason': body.reason})
                return self.write(db, row, data, 'hr.reward.update')
            try:
                employee_id = str(UUID(str(body.fields.get('employee_id'))))
            except ValueError:
                raise Conflict('请选择员工。') from None
            person = self.require(identity, 'REWARD', 'CREATE', employee_id, db)
            writable = self.writable(self.archive.effective(identity), 'CREATE', person)
            if any(body.fields.get(k) not in (None, '') for k in REWARD_FIELDS if k not in writable):
                raise Conflict('当前账号不能填写其中部分字段，请联系管理员授权。')
            value = self.reward_values(identity, body.fields)
            return self.insert(db, REWARD, {'tenant_id': identity['tenant_id'], 'employee_id': employee_id, **value, 'voided': None,
                                            'created_by': self.actor(identity), 'created_at': _now(),
                                            'history': [{'at': _now(), 'actor': self.actor(identity), 'action': 'create', 'reason': body.reason}]})
        return self.command(identity, body, 'hr.reward.save', operation, guard)

    def rewards(self, identity, q=''):
        effective = self.archive.effective(identity)
        if not effective.any('REWARD', 'READ'):
            raise Conflict('当前账号没有“奖惩管理”的查看权限，请联系管理员授权。')
        employees = {r['id']: r for r in self.archive.tenant_employees(identity, q)}
        rewards, punishments = [], []
        with self.store.readonly() as db:
            for row in self.rows(identity, REWARD, db):
                d = row['data']
                person = employees.get(d['employee_id'])
                if not person or d.get('voided') or not effective.can('REWARD', 'READ', self.archive.ref(person)):
                    continue
                modes = effective.fields('REWARD', 'READ', self.archive.ref(person))
                values = {k: (hr_archive.grants.mask(d[k], k) if modes.get(k) == 'MASKED' and d[k] else d[k]) for k in REWARD_FIELDS if k in modes}
                can_update = effective.can('REWARD', 'UPDATE', self.archive.ref(person))
                rewards.append({'id': row['id'], 'version': row['version'], 'employee': self.person(person), 'values': values,
                                'writable': can_update, 'editable': sorted(self.writable(effective, 'UPDATE', person)) if can_update else []})
            for row in self.rows(identity, VIOLATION, db):
                d = row['data']
                person = employees.get(d['employee_id'])
                if not person or d['status'] != 'CONFIRMED' or not effective.can('REWARD', 'READ', self.archive.ref(person)):
                    continue
                punishments.append({'id': row['id'], 'employee': self.person(person), 'type': d['typeCode'], 'title': d['title'],
                                    'occurred_on': d['occurredOn'], 'grade': d['grade'], 'code': d['code'],
                                    'delivered': any(x['result'] == 'RECEIVED' for x in d.get('deliveries', []))})
        rewards.sort(key=lambda x: x['values'].get('awardedOn', ''), reverse=True)
        punishments.sort(key=lambda x: x['occurred_on'], reverse=True)
        return {'rewards': rewards[:2000], 'punishments': punishments[:2000],
                'can_create': effective.any('REWARD', 'CREATE'), 'can_export': effective.any('REWARD', 'EXPORT')}

    def export_rewards(self, identity, q):
        listing = self.rewards(identity, q)
        from openpyxl import Workbook
        book = Workbook()
        sheet = book.active
        sheet.title = '奖励记录'
        sheet.append(['员工编号', '姓名', '部门', '奖励类型', '奖励名称', '奖励事由', '奖励日期', '文件编号', '奖励金额（元）', '备注'])
        for x in listing['rewards']:
            sheet.append([hr_archive._excel_safe(v) for v in (x['employee']['code'], x['employee']['name'], x['employee']['department'],
                          *(x['values'].get(k, '') for k in REWARD_FIELDS[:-2]), x['values'].get('amount', ''), x['values'].get('notes', ''))])
        other = book.create_sheet('惩处记录')
        other.append(['员工编号', '姓名', '部门', '违纪单号', '惩处类型', '标题', '发生日期', '等级', '已签收'])
        for x in listing['punishments']:
            other.append([hr_archive._excel_safe(v) for v in (x['employee']['code'], x['employee']['name'], x['employee']['department'],
                          x['code'], x['type'], x['title'], x['occurred_on'], x['grade'], '是' if x['delivered'] else '否')])
        stream = io.BytesIO()
        book.save(stream)
        return stream.getvalue()

    # ---------------------------------------------------------------- violations
    def violation_values(self, identity, fields):
        allowed = {'id', 'employee_id', *VIOLATION_FIELDS}
        if set(fields) - allowed:
            raise Conflict('请核对违纪单的内容。')
        value = {'title': _text(fields.get('title'), '标题', 200, True), 'facts': _text(fields.get('facts'), '事实说明', 20000, True),
                 'occurredOn': _date(fields.get('occurredOn'), '发生日期', not_future=self.today()),
                 'typeCode': _text(fields.get('typeCode'), '惩处类型', 64), 'grade': _text(fields.get('grade'), '等级', 1),
                 'ruleReferences': _text(fields.get('ruleReferences'), '制度依据', 10000),
                 'decisionReason': _text(fields.get('decisionReason'), '处理理由', 10000)}
        if value['grade'] and value['grade'] not in GRADES:
            raise Conflict('等级只能是 A、B、C。')
        types = self.archive.dictionary(identity).get('PUNISHMENT_TYPE') or set()
        if value['typeCode'] and types and value['typeCode'] not in types:
            raise Conflict('惩处类型“' + value['typeCode'] + '”不在字典选项中。')
        return value

    def save_violation(self, identity, body, *, guard):
        value = self.violation_values(identity, body.fields)
        target = body.fields.get('id')

        def operation(db):
            if target:
                row = self.record(db, identity, VIOLATION, str(target))
                data = json.loads(json.dumps(row['data']))
                self.require(identity, 'VIOLATION', 'UPDATE', data['employee_id'], db)
                if row['version'] != body.version:
                    raise Conflict('记录刚被修改，请刷新后重新核对。')
                if data['status'] not in {'DRAFT', 'RETURNED'}:
                    raise Conflict('只有草稿或已退回的违纪单可以修改。')
                data.update(value)
                data['history'].append({'at': _now(), 'actor': self.actor(identity), 'action': 'update', 'reason': body.reason})
                return self.write(db, row, data, 'hr.violation.update')
            try:
                employee_id = str(UUID(str(body.fields.get('employee_id'))))
            except ValueError:
                raise Conflict('请选择员工。') from None
            self.require(identity, 'VIOLATION', 'CREATE', employee_id, db)
            code = 'WJ-' + self.today().strftime('%Y%m%d') + '-' + uuid4().hex[:6].upper()
            return self.insert(db, VIOLATION, {'tenant_id': identity['tenant_id'], 'employee_id': employee_id, 'code': code, **value,
                                               'status': 'DRAFT', 'reviews': [], 'deliveries': [], 'originals': [], 'voided': None,
                                               'created_by': self.actor(identity), 'created_at': _now(),
                                               'history': [{'at': _now(), 'actor': self.actor(identity), 'action': 'create', 'reason': body.reason}]})
        return self.command(identity, body, 'hr.violation.save', operation, guard)

    @staticmethod
    def require_basis(data):
        missing = [label for key, label in (('facts', '事实说明'), ('typeCode', '惩处类型'), ('grade', '等级'),
                                            ('ruleReferences', '制度依据'), ('decisionReason', '处理理由')) if not data.get(key)]
        if missing:
            raise Conflict('提交或确认前须完整填写：' + '、'.join(missing) + '。')

    def transition(self, identity, violation_id, action, body, *, guard):
        f = body.fields
        today = self.today()

        def operation(db):
            row = self.record(db, identity, VIOLATION, violation_id)
            data = json.loads(json.dumps(row['data']))
            if row['version'] != body.version:
                raise Conflict('违纪单刚被修改，请刷新后重新核对。')
            status = data['status']
            actor = self.actor(identity)
            if action == 'submit':
                self.require(identity, 'VIOLATION', 'SUBMIT', data['employee_id'], db)
                if status not in {'DRAFT', 'RETURNED'}:
                    raise Conflict('只有草稿或已退回的违纪单可以提交。')
                self.require_basis(data)
                data.update(status='HR_REVIEW', submitted_by=actor, submitted_at=_now())
            elif action in {'approve', 'return'}:
                self.require(identity, 'VIOLATION', 'REVIEW', data['employee_id'], db)
                if status != 'HR_REVIEW':
                    raise Conflict('只有待审核的违纪单可以审核。')
                if identity['username'] in {data['created_by']['username'], (data.get('submitted_by') or {}).get('username')}:
                    raise Conflict('登记或提交本违纪单的人不能审核，请由其他审核人办理。')
                comment = _text(f.get('comment'), '审核意见', 2000, True)
                if action == 'approve':
                    self.require_basis(data)
                data['reviews'].append({'at': _now(), 'actor': actor, 'action': action.upper(), 'comment': comment})
                data['status'] = 'CONFIRMED' if action == 'approve' else 'RETURNED'
            else:  # deliver
                self.require(identity, 'VIOLATION', 'UPDATE', data['employee_id'], db)
                if status != 'CONFIRMED':
                    raise Conflict('违纪单确认后才能登记送达。')
                result = f.get('result')
                if result not in DELIVERY_RESULTS:
                    raise Conflict('请选择送达结果。')
                originals = f.get('original_ids') or []
                if not isinstance(originals, list) or any(x not in data.get('originals', []) for x in originals):
                    raise Conflict('回执材料须先上传到本违纪单。')
                if result == 'RECEIVED' and not originals:
                    raise Conflict('签收须关联实际回执材料，请先上传回执。')
                data['deliveries'].append({'at': _now(), 'actor': actor, 'method': _text(f.get('method'), '送达方式', 64, True),
                                           'delivered_on': _date(f.get('delivered_on'), '送达日期', not_future=today), 'result': result,
                                           'notes': _text(f.get('notes'), '送达说明', 5000, True), 'original_ids': originals})
            data['history'].append({'at': _now(), 'actor': actor, 'action': action, 'reason': body.reason})
            return self.write(db, row, data, 'hr.violation.' + action)
        return self.command(identity, body, 'hr.violation.' + action, operation, guard)

    def upload_guard(self, row, db):
        identity = _UPLOADER.get()
        if identity is None:
            raise Conflict('请从违纪单页面上传回执。')
        self.require(identity, 'VIOLATION', 'UPDATE', row['data']['employee_id'], db)
        if row['data']['status'] == 'VOIDED':
            raise Conflict('违纪单已作废，不能上传材料。')

    def present(self, identity, row, person, effective, db):
        d = row['data']
        ref = self.archive.ref(person)
        mine = identity['username'] in {d['created_by']['username'], (d.get('submitted_by') or {}).get('username')}
        originals = self.evidence.metadata(row, db)
        return {'id': row['id'], 'version': row['version'], 'code': d['code'], 'employee': self.person(person),
                **{k: d[k] for k in VIOLATION_FIELDS}, 'status': d['status'], 'status_label': VIOLATION_STATUS[d['status']],
                'reviews': d['reviews'], 'deliveries': [{**x, 'result_label': DELIVERY_RESULTS[x['result']]} for x in d['deliveries']],
                'originals': [{k: o.get(k) for k in ('id', 'filename', 'reason', 'size', 'error')} for o in originals],
                'created_by': d['created_by']['display_name'], 'created_at': d['created_at'], 'void_reason': (d.get('voided') or {}).get('reason', ''),
                'can_edit': d['status'] in {'DRAFT', 'RETURNED'} and effective.can('VIOLATION', 'UPDATE', ref),
                'can_submit': d['status'] in {'DRAFT', 'RETURNED'} and effective.can('VIOLATION', 'SUBMIT', ref),
                'can_review': d['status'] == 'HR_REVIEW' and not mine and effective.can('VIOLATION', 'REVIEW', ref),
                'can_deliver': d['status'] == 'CONFIRMED' and effective.can('VIOLATION', 'UPDATE', ref),
                'can_download': effective.can('VIOLATION', 'DOWNLOAD', ref)}

    def violations(self, identity, q='', status=''):
        effective = self.archive.effective(identity)
        if not effective.any('VIOLATION', 'READ'):
            raise Conflict('当前账号没有“违纪单”的查看权限，请联系管理员授权。')
        employees = {r['id']: r for r in self.archive.tenant_employees(identity, q)}
        items = []
        with self.store.readonly() as db:
            for row in self.rows(identity, VIOLATION, db):
                person = employees.get(row['data']['employee_id'])
                if not person or not effective.can('VIOLATION', 'READ', self.archive.ref(person)):
                    continue
                if status and row['data']['status'] != status:
                    continue
                items.append(self.present(identity, row, person, effective, db))
        return {'items': items[:1000], 'statuses': VIOLATION_STATUS, 'grades': GRADES, 'results': DELIVERY_RESULTS,
                'can_create': effective.any('VIOLATION', 'CREATE')}

    def violation(self, identity, violation_id):
        effective = self.archive.effective(identity)
        with self.store.readonly() as db:
            row = self.record(db, identity, VIOLATION, violation_id)
            person = self.require(identity, 'VIOLATION', 'READ', row['data']['employee_id'], db)
            return self.present(identity, row, person, effective, db)
