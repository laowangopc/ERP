"""证件台账 and 到期提醒 (in-app notices + intranet e-mail).

* Certificates (FILES grant, per employee scope and field modes): type from the
  CERTIFICATE_TYPE dictionary, number sealed with the archive cipher, issuer,
  issue/expiry dates, notes, uploaded originals; update keeps fields the editor
  may not write; void keeps the record.
* Reminder rules (SETTINGS grant, company level): which expiries (certificates
  or labor contracts), how many days before, how often to repeat e-mail, and to
  whom: accounts (in-app) and/or e-mail addresses / the employee's archive e-mail.
* The scanner runs in the reminder loop. It keeps one in-app notice per rule,
  item, due date and account (closed when the item is voided, renewed or its date
  changes), and queues one e-mail per rule, item, recipient, due date and repeat
  slot. E-mail is queued only while SMTP is configured; a send whose outcome is
  unknown (process stopped mid-send) is marked UNKNOWN and never resent.
  Messages carry no certificate number.
"""
import io
import json
import os
import re
import smtplib
import ssl
from contextvars import ContextVar
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from hashlib import sha256
from pathlib import Path
from urllib.parse import quote, unquote
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from core import hr_archive
from core import people_authority
from core.erp_business.api import BusinessCommand
from core.record_evidence import EvidenceUpload, RecordEvidence
from core.store import Conflict, Missing, Store, encoded
from core.write_authority import protected_write

CERT = 'erp_hr_certificate'
POLICY = 'erp_hr_reminder_policy'
NOTICE = 'erp_hr_notice'
MAIL = 'erp_hr_mail'
LABOR = 'labor_contract'
CERT_FIELDS = ('certificateType', 'certificateNo', 'issuingAuthority', 'issuedOn', 'expiresOn', 'notes')
SEALED = {'certificateNo'}
MODULES = {'CERTIFICATE': '证件', 'CONTRACT': '劳动合同'}
MAIL_STATUS = {'PENDING': '待发送', 'SENDING': '发送中', 'SENT': '已发送', 'FAILED': '发送失败', 'UNKNOWN': '结果未知', 'CANCELLED': '已取消'}
EXPIRING_DAYS = 30
EMAIL = re.compile(r'^[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9.\-]{1,190}\.[A-Za-z]{2,24}$')
_UPLOADER = ContextVar('hr_certificate_uploader', default=None)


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


def _date(value, label, required=False):
    if not value and not required:
        return ''
    try:
        return date.fromisoformat(str(value)).isoformat()
    except ValueError:
        raise Conflict('请填写正确的' + label + '。') from None


def _int(value, label, low, high):
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise Conflict(f'{label}须为 {low}–{high} 的整数。')
    return value


class Mailer:
    """Intranet SMTP from environment. Never logs or returns the password."""

    def __init__(self, env=os.environ):
        self.host = env.get('ERP_SMTP_HOST', '').strip()
        self.port = int(env.get('ERP_SMTP_PORT', '587') or 587)
        self.sender = env.get('ERP_SMTP_FROM', '').strip()
        self.user = env.get('ERP_SMTP_USER', '').strip()
        self.password_file = env.get('ERP_SMTP_PASSWORD_FILE', '').strip()
        self.security = env.get('ERP_SMTP_SECURITY', 'starttls').strip().lower()

    @property
    def configured(self):
        return bool(self.host and EMAIL.match(self.sender or ''))

    def send(self, recipient, subject, body):
        message = EmailMessage()
        message['From'], message['To'], message['Subject'] = self.sender, recipient, subject
        message.set_content(body)
        context = ssl.create_default_context()
        smtp = smtplib.SMTP_SSL(self.host, self.port, timeout=20, context=context) if self.security == 'ssl' else smtplib.SMTP(self.host, self.port, timeout=20)
        with smtp:
            if self.security == 'starttls':
                smtp.starttls(context=context)
            if self.user:
                smtp.login(self.user, Path(self.password_file).read_text(encoding='utf-8').strip() if self.password_file else '')
            smtp.send_message(message)


class OfficeHrCertificates:
    def __init__(self, archive, mailer=None):
        self.archive, self.people = archive, archive.people
        self.auth, self.lock, self.store, self.today = archive.auth, archive.lock, archive.store, archive.today
        self.mailer = mailer or Mailer()
        self.evidence = RecordEvidence(self.store, CERT, self.lock, upload_guard=self.upload_guard)
        auth = self.auth
        router = self.router = APIRouter(prefix='/api/erp/office/hr', dependencies=[Depends(auth.read)])

        # ------------------------------------------------------------ certificates
        @router.get('/certificates')
        def certificates(request: Request, q: str = Query(default='', max_length=160), status: str = Query(default='', max_length=20),
                         identity=Depends(auth.read)):
            self.people.basic(identity)
            result = self.certificates(identity, q, status)
            self.people.read_guard(request, identity)
            return result

        @router.post('/certificates')
        def save(body: BusinessCommand, request: Request, identity=Depends(auth.write)):
            return protected_write(auth, self.lock, request, identity, lambda guard: self.save(identity, body, guard=guard),
                                   extra_guard=lambda: self.people.basic(identity))

        @router.post('/certificates/{certificate_id}/void')
        def void(certificate_id: UUID, body: BusinessCommand, request: Request, identity=Depends(auth.write)):
            return protected_write(auth, self.lock, request, identity, lambda guard: self.void(identity, str(certificate_id), body, guard=guard),
                                   extra_guard=lambda: self.people.basic(identity))

        @router.get('/certificates/export.xlsx')
        def export(request: Request, q: str = Query(default='', max_length=160), status: str = Query(default='', max_length=20),
                   identity=Depends(auth.read)):
            self.people.basic(identity)
            if not self.archive.effective(identity).any('FILES', 'EXPORT'):
                raise Conflict('当前账号没有“材料与证件”的导出权限。')
            content = self.workbook(self.certificates(identity, q, status)['items'])
            self.people.read_guard(request, identity)
            return self.archive.xlsx(content, '证件台账.xlsx')

        @router.post('/certificates/{certificate_id}/originals')
        async def upload(certificate_id: UUID, request: Request, x_command_key: str = Header(), x_record_version: int = Header(),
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
                                    lambda guard: self.evidence.upload(str(certificate_id), body, raw, identity['username'], guard=guard),
                                    extra_guard=lambda: self.people.basic(identity))
                finally:
                    _UPLOADER.reset(token)
                return {'ok': True}
            return await run_in_threadpool(run)

        @router.get('/certificates/{certificate_id}/originals/{original_id}')
        def download(certificate_id: UUID, original_id: UUID, request: Request, identity=Depends(auth.read)):
            self.people.basic(identity)
            with self.store.readonly() as db:
                row = self.record(db, identity, CERT, str(certificate_id))
                self.require(identity, 'DOWNLOAD', row['data']['employee_id'], db)
                meta, raw = self.evidence.read(str(certificate_id), str(original_id), db)
            self.people.read_guard(request, identity)
            return Response(raw, media_type=meta['mime'], headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
                            'Content-Disposition': "attachment; filename*=UTF-8''" + quote(meta['filename'], safe='')})

        # ------------------------------------------------------------ reminders
        @router.get('/reminders')
        def reminders(identity=Depends(auth.read)):
            self.people.basic(identity)
            return self.policies(identity)

        @router.post('/reminders/policies')
        def save_policy(body: BusinessCommand, request: Request, identity=Depends(auth.write)):
            return protected_write(auth, self.lock, request, identity, lambda guard: self.save_policy(identity, body, guard=guard),
                                   extra_guard=lambda: self.people.basic(identity))

        @router.post('/reminders/run')
        def run_now(identity=Depends(auth.write)):
            self.people.basic(identity)
            if not self.archive.effective(identity).any('SETTINGS', 'UPDATE'):
                raise Conflict('当前账号没有维护提醒规则的权限。')
            return self.advance()

        @router.get('/reminders/outbox')
        def outbox(status: str = Query(default='', max_length=20), identity=Depends(auth.read)):
            self.people.basic(identity)
            return self.outbox(identity, status)

        @router.get('/notices')
        def notices(identity=Depends(auth.read)):
            return self.notices(identity)

        @router.post('/notices/{notice_id}/read')
        def read_notice(notice_id: UUID, identity=Depends(auth.write)):
            return self.mark_read(identity, str(notice_id))

    # ---------------------------------------------------------------- shared
    def require(self, identity, action, employee_id, db):
        person = self.archive.employee(identity, employee_id, db)
        if not self.archive.effective(identity).can('FILES', action, self.archive.ref(person)):
            raise Conflict('当前账号无权办理这位员工的证件。')
        return person

    def record(self, db, identity, kind, object_id):
        raw = db.execute('SELECT * FROM records WHERE id=? AND kind=?', (object_id, kind)).fetchone()
        row = Store.row(raw) if raw else None
        if not row or row['data'].get('tenant_id') != identity['tenant_id']:
            raise Missing('未找到该记录。')
        return row

    @staticmethod
    def rows(db, kind, tenant):
        return [Store.row(x) for x in db.execute(
            "SELECT * FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? ORDER BY rowid DESC LIMIT 5001", (kind, tenant))]

    @staticmethod
    def actor(identity):
        return {k: identity[k] for k in ('username', 'display_name')}

    def write(self, db, row, data, action):
        if db.execute('UPDATE records SET version=?,data=? WHERE id=? AND version=?',
                      (row['version'] + 1, encoded(data), row['id'], row['version'])).rowcount != 1:
            raise Conflict('记录刚被修改，请刷新后重新核对。')
        self.store.event(db, row['id'], action, row['version'] + 1)
        return {'id': row['id'], 'version': row['version'] + 1}

    def insert(self, db, kind, data, dedupe=None):
        object_id = str(uuid4())
        db.execute('INSERT INTO records VALUES(?,?,?,?,?)', (object_id, kind, 1, encoded(data), dedupe))
        self.store.event(db, object_id, 'created', 1)
        return {'id': object_id, 'version': 1}

    def command(self, identity, body, name, operation, guard):
        key = 'hr-cert:' + sha256(encoded([identity['tenant_id'], identity['username'], body.key]).encode()).hexdigest()
        return self.store.command(key, [name, body.model_dump(mode='json')], operation, guard=guard)

    @staticmethod
    def person(row):
        d = row['data']
        return {'id': row['id'], 'code': d.get('code', ''), 'name': d.get('name', ''), 'department': d.get('department') or ''}

    # ---------------------------------------------------------------- certificates
    def stored(self, row):
        d = row['data']
        return {**d['values'], **self.archive.cipher.open(d.get('sealed', ''), row['id'] + ':' + d['employee_id'])}

    def expiry(self, expires_on, today):
        if not expires_on:
            return {'state': 'NONE', 'label': '长期有效', 'days': None}
        days = (date.fromisoformat(expires_on) - today).days
        if days < 0:
            return {'state': 'EXPIRED', 'label': f'已过期 {-days} 天', 'days': days}
        if days <= EXPIRING_DAYS:
            return {'state': 'EXPIRING', 'label': '今天到期' if days == 0 else f'{days} 天后到期', 'days': days}
        return {'state': 'VALID', 'label': '有效', 'days': days}

    def writable(self, effective, action, person):
        modes = effective.fields('FILES', action, self.archive.ref(person))
        return {k for k in CERT_FIELDS if modes.get(k) == 'WRITE'}

    def certificates(self, identity, q='', status=''):
        effective = self.archive.effective(identity)
        if not effective.any('FILES', 'READ'):
            raise Conflict('当前账号没有“材料与证件”的查看权限，请联系管理员授权。')
        employees = {r['id']: r for r in self.archive.tenant_employees(identity, q)}
        today, items = self.today(), []
        with self.store.readonly() as db:
            for row in self.rows(db, CERT, identity['tenant_id']):
                d = row['data']
                person = employees.get(d['employee_id'])
                ref = self.archive.ref(person) if person else None
                if not person or d.get('voided') or not effective.can('FILES', 'READ', ref):
                    continue
                state = self.expiry(d['values'].get('expiresOn'), today)
                if status and state['state'] != status:
                    continue
                modes = effective.fields('FILES', 'READ', ref)
                stored = self.stored(row)
                values = {k: (hr_archive.grants.mask(stored.get(k), k) if modes.get(k) == 'MASKED' and stored.get(k) else stored.get(k, ''))
                          for k in CERT_FIELDS if k in modes}
                can_update = effective.can('FILES', 'UPDATE', ref)
                items.append({'id': row['id'], 'version': row['version'], 'employee': self.person(person), 'values': values, 'expiry': state,
                              'originals': [{k: o.get(k) for k in ('id', 'filename', 'reason', 'size', 'error')} for o in self.evidence.metadata(row, db)],
                              'writable': can_update, 'editable': sorted(self.writable(effective, 'UPDATE', person)) if can_update else [],
                              'can_upload': effective.can('FILES', 'UPLOAD', ref), 'can_download': effective.can('FILES', 'DOWNLOAD', ref)})
        items.sort(key=lambda x: (x['expiry']['days'] is None, x['expiry']['days'] if x['expiry']['days'] is not None else 0))
        return {'items': items[:2000], 'can_create': effective.any('FILES', 'CREATE'), 'can_export': effective.any('FILES', 'EXPORT'),
                'expiring_days': EXPIRING_DAYS}

    def cert_values(self, identity, fields):
        value = {'certificateType': _text(fields.get('certificateType'), '证件类型', 100, True),
                 'certificateNo': _text(fields.get('certificateNo'), '证件号码', 100),
                 'issuingAuthority': _text(fields.get('issuingAuthority'), '发证单位', 200),
                 'issuedOn': _date(fields.get('issuedOn'), '发证日期'), 'expiresOn': _date(fields.get('expiresOn'), '到期日期'),
                 'notes': _text(fields.get('notes'), '证件说明', 2000)}
        types = self.archive.dictionary(identity).get('CERTIFICATE_TYPE') or set()
        if types and value['certificateType'] not in types:
            raise Conflict('证件类型“' + value['certificateType'] + '”不在字典选项中。')
        if value['issuedOn'] and value['expiresOn'] and value['expiresOn'] < value['issuedOn']:
            raise Conflict('到期日期不能早于发证日期。')
        return value

    def seal(self, data, object_id, value):
        data['values'] = {k: v for k, v in value.items() if k not in SEALED}
        data['sealed'] = self.archive.cipher.seal({k: value[k] for k in SEALED}, object_id + ':' + data['employee_id'])

    def save(self, identity, body, *, guard):
        if set(body.fields) - {'id', 'employee_id', *CERT_FIELDS}:
            raise Conflict('请核对证件的内容。')
        target = body.fields.get('id')

        def operation(db):
            effective = self.archive.effective(identity)
            if target:
                row = self.record(db, identity, CERT, str(target))
                data = json.loads(json.dumps(row['data']))
                person = self.require(identity, 'UPDATE', data['employee_id'], db)
                if row['version'] != body.version:
                    raise Conflict('记录刚被修改，请刷新后重新核对。')
                if data.get('voided'):
                    raise Conflict('该证件已作废，不能修改。')
                # Fields this account may not edit, or did not send, keep their stored value.
                writable, current = self.writable(effective, 'UPDATE', person), self.stored(row)
                merged = {k: (body.fields[k] if k in writable and k in body.fields else current.get(k, '')) for k in CERT_FIELDS}
                self.seal(data, row['id'], self.cert_values(identity, merged))
                data['history'].append({'at': _now(), 'actor': self.actor(identity), 'action': 'update', 'reason': body.reason})
                return self.write(db, row, data, 'hr.certificate.update')
            try:
                employee_id = str(UUID(str(body.fields.get('employee_id'))))
            except ValueError:
                raise Conflict('请选择员工。') from None
            person = self.require(identity, 'CREATE', employee_id, db)
            writable = self.writable(effective, 'CREATE', person)
            if any(body.fields.get(k) not in (None, '') for k in CERT_FIELDS if k not in writable):
                raise Conflict('当前账号不能填写其中部分字段，请联系管理员授权。')
            value = self.cert_values(identity, body.fields)
            object_id = str(uuid4())
            data = {'tenant_id': identity['tenant_id'], 'employee_id': employee_id, 'voided': None, 'created_by': self.actor(identity),
                    'created_at': _now(), 'history': [{'at': _now(), 'actor': self.actor(identity), 'action': 'create', 'reason': body.reason}]}
            self.seal(data, object_id, value)
            db.execute('INSERT INTO records VALUES(?,?,?,?,?)', (object_id, CERT, 1, encoded(data), None))
            self.store.event(db, object_id, 'created', 1)
            return {'id': object_id, 'version': 1}
        return self.command(identity, body, 'hr.certificate.save', operation, guard)

    def void(self, identity, object_id, body, *, guard):
        if set(body.fields) - {'confirm'}:
            raise Conflict('请确认作废。')

        def operation(db):
            row = self.record(db, identity, CERT, object_id)
            data = json.loads(json.dumps(row['data']))
            self.require(identity, 'UPDATE', data['employee_id'], db)
            if row['version'] != body.version:
                raise Conflict('记录刚被修改，请刷新后重新核对。')
            if data.get('voided'):
                raise Conflict('该证件已作废。')
            data['voided'] = {'at': _now(), 'actor': self.actor(identity), 'reason': body.reason}
            data['history'].append({'at': _now(), 'actor': self.actor(identity), 'action': 'void', 'reason': body.reason})
            return self.write(db, row, data, 'hr.certificate.void')
        return self.command(identity, body, 'hr.certificate.void', operation, guard)

    def upload_guard(self, row, db):
        identity = _UPLOADER.get()
        if identity is None:
            raise Conflict('请从证件台账页面上传原件。')
        if row['data'].get('tenant_id') != identity['tenant_id']:
            raise Missing('未找到该记录。')
        self.require(identity, 'UPLOAD', row['data']['employee_id'], db)
        if row['data'].get('voided'):
            raise Conflict('该证件已作废，不能上传原件。')

    @staticmethod
    def workbook(items):
        from openpyxl import Workbook
        book = Workbook()
        sheet = book.active
        sheet.title = '证件台账'
        sheet.append(['员工编号', '姓名', '部门', '证件类型', '证件号码', '发证单位', '发证日期', '到期日期', '状态', '说明'])
        for x in items:
            v = x['values']
            sheet.append([hr_archive._excel_safe(c) for c in (x['employee']['code'], x['employee']['name'], x['employee']['department'],
                          v.get('certificateType', ''), v.get('certificateNo', ''), v.get('issuingAuthority', ''), v.get('issuedOn', ''),
                          v.get('expiresOn', ''), x['expiry']['label'], v.get('notes', ''))])
        stream = io.BytesIO()
        book.save(stream)
        return stream.getvalue()

    # ---------------------------------------------------------------- reminder rules
    def smtp_state(self):
        return {'configured': self.mailer.configured,
                'description': '内网邮箱已配置；实际发送结果见邮件记录。' if self.mailer.configured
                else '尚未配置内网邮箱（ERP_SMTP_HOST、ERP_SMTP_FROM）：只发站内提醒，不生成邮件。'}

    def policies(self, identity):
        effective = self.archive.effective(identity)
        if not effective.any('SETTINGS', 'READ') and not effective.any('NOTIFICATION', 'READ'):
            raise Conflict('当前账号没有查看提醒规则的权限。')
        with self.store.readonly() as db:
            rows = self.rows(db, POLICY, identity['tenant_id'])
        items = [{'id': r['id'], 'version': r['version'], **{k: r['data'][k] for k in
                  ('name', 'module', 'days_before', 'repeat_days', 'in_app', 'email', 'notify_employee', 'accounts', 'emails', 'enabled')}}
                 for r in rows]
        items.sort(key=lambda x: (x['module'], x['days_before']))
        return {'items': items, 'modules': MODULES, 'smtp': self.smtp_state(), 'can_manage': effective.any('SETTINGS', 'UPDATE'),
                'can_view_outbox': effective.any('NOTIFICATION', 'READ')}

    @staticmethod
    def policy_values(fields):
        allowed = {'id', 'name', 'module', 'days_before', 'repeat_days', 'in_app', 'email', 'notify_employee', 'accounts', 'emails', 'enabled'}
        if set(fields) - allowed:
            raise Conflict('请核对提醒规则的内容。')
        if fields.get('module') not in MODULES:
            raise Conflict('请选择提醒对象（证件或劳动合同）。')
        flags = {k: fields.get(k, False) for k in ('in_app', 'email', 'notify_employee', 'enabled')}
        if any(not isinstance(v, bool) for v in flags.values()):
            raise Conflict('请核对提醒规则的开关。')
        accounts, emails = fields.get('accounts') or [], fields.get('emails') or []
        if not isinstance(accounts, list) or len(accounts) > 50 or any(not isinstance(a, str) or not 0 < len(a) <= 160 for a in accounts):
            raise Conflict('站内提醒账号最多 50 个。')
        if not isinstance(emails, list) or len(emails) > 20 or any(not isinstance(e, str) or not EMAIL.match(e.strip()) for e in emails):
            raise Conflict('请填写正确的收件邮箱（最多 20 个）。')
        value = {'name': _text(fields.get('name'), '规则名称', 100, True), 'module': fields['module'],
                 'days_before': _int(fields.get('days_before'), '提前天数', 1, 365), 'repeat_days': _int(fields.get('repeat_days'), '重复间隔天数', 1, 90),
                 **flags, 'accounts': sorted(set(accounts)), 'emails': sorted({e.strip().lower() for e in emails})}
        if not value['in_app'] and not value['email']:
            raise Conflict('请至少选择一种提醒方式（站内或邮件）。')
        if value['in_app'] and not value['accounts']:
            raise Conflict('站内提醒请选择接收账号。')
        if value['email'] and not value['emails'] and not value['notify_employee']:
            raise Conflict('邮件提醒请填写收件邮箱或选择发给员工本人。')
        return value

    def save_policy(self, identity, body, *, guard):
        value = self.policy_values(body.fields)
        target = body.fields.get('id')

        def operation(db):
            if not self.archive.effective(identity).any('SETTINGS', 'UPDATE'):
                raise Conflict('当前账号没有维护提醒规则的权限。')
            event = {'at': _now(), 'actor': self.actor(identity), 'action': 'update' if target else 'create', 'reason': body.reason}
            if target:
                row = self.record(db, identity, POLICY, str(target))
                if row['version'] != body.version:
                    raise Conflict('规则刚被修改，请刷新后重新核对。')
                data = {**row['data'], **value, 'history': [*row['data']['history'], event]}
                return self.write(db, row, data, 'hr.reminder_policy.update')
            return self.insert(db, POLICY, {'tenant_id': identity['tenant_id'], **value, 'history': [event]})
        return self.command(identity, body, 'hr.reminder_policy.save', operation, guard)

    # ---------------------------------------------------------------- scanner
    def candidates(self, db, tenant, module, today):
        """(kind, id, due_on, employee row, label) for live items of one tenant."""
        items = []
        if module == 'CERTIFICATE':
            for row in self.rows(db, CERT, tenant):
                d = row['data']
                if d.get('voided') or not d['values'].get('expiresOn'):
                    continue
                items.append((CERT, row['id'], d['values']['expiresOn'], d['employee_id'], d['values']['certificateType']))
        else:
            for raw in db.execute("SELECT * FROM records WHERE kind=? AND json_extract(data,'$.status')='current'", (LABOR,)):
                row = Store.row(raw)
                items.append((LABOR, row['id'], row['data']['end_on'], row['data']['employee_id'], '劳动合同'))
        result = []
        for kind, object_id, due, employee_id, label in items:
            raw = db.execute("SELECT * FROM records WHERE id=? AND kind='employee'", (employee_id,)).fetchone()
            if not raw:
                continue
            employee = Store.row(raw)
            if people_authority.scope(employee, db) != tenant:
                continue
            result.append((kind, object_id, due, employee, label))
        return result

    def employee_email(self, db, tenant, employee_id):
        row = self.archive.find(db, {'tenant_id': tenant}, employee_id, 'BASE', 'main')
        value = (self.archive.stored_values(row).get('email') or '').strip().lower() if row else ''
        return value if EMAIL.match(value) else ''

    def advance(self):
        """Background scan (reminder loop): refresh notices, queue and send e-mail. Returns counts."""
        today = self.today()
        counts = {'notices': 0, 'closed': 0, 'queued': 0, 'sent': 0, 'failed': 0}
        with self.lock, self.store.connect() as db:
            # A send interrupted mid-way may or may not have reached the server: never resend it.
            for row in [Store.row(x) for x in db.execute("SELECT * FROM records WHERE kind=? AND json_extract(data,'$.status')='SENDING'", (MAIL,))]:
                self.write(db, row, {**row['data'], 'status': 'UNKNOWN', 'error': 'interrupted'}, 'hr.mail.unknown')
            tenants = {r[0] for r in db.execute("SELECT DISTINCT json_extract(data,'$.tenant_id') FROM records WHERE kind=?", (POLICY,))}
            for tenant in tenants:
                self.scan_tenant(db, tenant, today, counts)
            pending = [Store.row(x) for x in db.execute("SELECT * FROM records WHERE kind=? AND json_extract(data,'$.status')='PENDING' ORDER BY rowid LIMIT 200", (MAIL,))]
            batch = []
            for row in pending:
                data = {**row['data'], 'status': 'SENDING', 'attempted_at': _now()}
                self.write(db, row, data, 'hr.mail.sending')
                batch.append((row['id'], data))
        for object_id, data in batch:  # network I/O outside the lock and transaction
            try:
                if not self.mailer.configured:
                    raise RuntimeError('not configured')
                self.mailer.send(data['recipient'], data['subject'], data['body'])
                result = {'status': 'SENT', 'sent_at': _now(), 'error': ''}
            except Exception as error:  # noqa: BLE001 - only a coarse marker is kept
                result = {'status': 'FAILED', 'error': type(error).__name__[:40]}
            with self.lock, self.store.connect() as db:
                row = self.store.get(object_id, db)
                self.write(db, row, {**row['data'], **result}, 'hr.mail.' + result['status'].lower())
            counts['sent' if result['status'] == 'SENT' else 'failed'] += 1
        return counts

    def scan_tenant(self, db, tenant, today, counts):
        policies = [r for r in self.rows(db, POLICY, tenant) if r['data']['enabled']]
        wanted_notices, wanted_mail = {}, {}
        for policy in policies:
            p = policy['data']
            for kind, object_id, due, employee, label in self.candidates(db, tenant, p['module'], today):
                due_day = date.fromisoformat(due)
                start = due_day - timedelta(days=p['days_before'])
                if today < start:
                    continue
                e = employee['data']
                title = f"{e.get('name', '')}（{e.get('code', '')}）的{label}" + ('已于' if due_day < today else '将于') + f'{due}到期'
                base = {'tenant_id': tenant, 'policy_id': policy['id'], 'module': p['module'], 'resource_kind': kind, 'resource_id': object_id,
                        'employee_id': employee['id'], 'employee': {'name': e.get('name', ''), 'code': e.get('code', '')}, 'label': label, 'due_on': due}
                if p['in_app']:
                    for account in p['accounts']:
                        key = 'hr-notice:' + encoded([tenant, policy['id'], object_id, due, account])
                        wanted_notices[key] = {**base, 'recipient': account, 'title': title}
                if p['email'] and today <= due_day and self.mailer.configured:
                    slot = (today - start).days // p['repeat_days']
                    recipients = set(p['emails'])
                    if p['notify_employee']:
                        recipients.add(self.employee_email(db, tenant, employee['id']))
                    for address in sorted(r for r in recipients if r):
                        key = 'hr-mail:' + encoded([tenant, policy['id'], object_id, address, due, slot])
                        left = (due_day - today).days
                        wanted_mail[key] = {**base, 'recipient': address, 'slot': slot,
                                            'subject': '到期提醒：' + MODULES[p['module']],
                                            'body': title + ('（今天到期）' if left == 0 else f'（剩余 {left} 天）') + '。\n请登录职能工作台查看并办理。\n此邮件由系统自动发送。'}
        # In-app: open new notices; close those whose item no longer qualifies (voided, renewed, date or rule changed).
        for row in self.rows(db, NOTICE, tenant):
            if row['data']['active'] and row['data']['key'] not in wanted_notices:
                self.write(db, row, {**row['data'], 'active': False, 'closed_at': _now()}, 'hr.notice.close')
                counts['closed'] += 1
        for key, value in wanted_notices.items():
            if not db.execute('SELECT 1 FROM records WHERE kind=? AND dedupe=?', (NOTICE, key)).fetchone():
                self.insert(db, NOTICE, {**value, 'key': key, 'active': True, 'read_at': None, 'created_at': _now()}, dedupe=key)
                counts['notices'] += 1
        # E-mail: queue new; cancel pending ones that no longer qualify.
        for row in [Store.row(x) for x in db.execute("SELECT * FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.status')='PENDING'",
                                                     (MAIL, tenant))]:
            if row['data']['key'] not in wanted_mail:
                self.write(db, row, {**row['data'], 'status': 'CANCELLED'}, 'hr.mail.cancel')
        for key, value in wanted_mail.items():
            if not db.execute('SELECT 1 FROM records WHERE kind=? AND dedupe=?', (MAIL, key)).fetchone():
                self.insert(db, MAIL, {**value, 'key': key, 'status': 'PENDING', 'created_at': _now(), 'error': ''}, dedupe=key)
                counts['queued'] += 1

    # ---------------------------------------------------------------- outbox and notices
    def outbox(self, identity, status=''):
        effective = self.archive.effective(identity)
        if not effective.any('NOTIFICATION', 'READ'):
            raise Conflict('当前账号没有查看提醒发送记录的权限。')
        modes = effective.fields('NOTIFICATION', 'READ')
        with self.store.readonly() as db:
            rows = self.rows(db, MAIL, identity['tenant_id'])
        items = []
        for r in rows:
            d = r['data']
            if status and d['status'] != status:
                continue
            recipient = d['recipient']
            if modes.get('recipient') == 'MASKED':
                recipient = hr_archive.grants.mask(recipient)
            elif modes.get('recipient') not in {'READ', 'WRITE'}:
                recipient = ''
            items.append({'id': r['id'], 'employee': d['employee'], 'module': MODULES[d['module']], 'label': d['label'], 'recipient': recipient,
                          'due_on': d['due_on'], 'status': d['status'], 'status_label': MAIL_STATUS[d['status']],
                          'created_at': d['created_at'], 'sent_at': d.get('sent_at', ''), 'error': d.get('error', '')})
        return {'items': items[:2000], 'statuses': MAIL_STATUS, 'smtp': self.smtp_state()}

    def notices(self, identity):
        with self.store.readonly() as db:
            rows = [Store.row(x) for x in db.execute(
                "SELECT * FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.recipient')=? ORDER BY rowid DESC LIMIT 200",
                (NOTICE, identity['tenant_id'], identity['username']))]
        today = self.today()
        items = [{'id': r['id'], 'title': r['data']['title'], 'module': MODULES[r['data']['module']], 'due_on': r['data']['due_on'],
                  'overdue': date.fromisoformat(r['data']['due_on']) < today, 'active': r['data']['active'], 'read': bool(r['data']['read_at']),
                  'created_at': r['data']['created_at']} for r in rows]
        return {'items': items, 'unread': sum(1 for x in items if x['active'] and not x['read'])}

    def mark_read(self, identity, notice_id):
        with self.lock, self.store.connect() as db:
            row = self.record(db, identity, NOTICE, notice_id)
            if row['data']['recipient'] != identity['username']:
                raise Missing('未找到该提醒。')
            if not row['data']['read_at']:
                self.write(db, row, {**row['data'], 'read_at': _now()}, 'hr.notice.read')
        return {'ok': True}
