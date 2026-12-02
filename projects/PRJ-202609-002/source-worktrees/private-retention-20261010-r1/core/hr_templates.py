"""文书模板: company DOCX/XLSX templates filled from an employee archive or a violation notice.

* A template has a purpose (员工档案 or 违纪单). Each upload is a new immutable
  file version; placeholders are written {{key}} and must all be on the
  purpose's whitelist, otherwise the upload is refused with the unknown names.
  Macro-enabled files are refused.
* Publishing fixes the file version used for generation; disabling stops it.
* Generating needs TEMPLATES READ and read access to the source record. Values
  follow the generator's own field grants (hidden -> blank, masked -> masked).
  Every generation is logged (template, file version, source, actor, missing
  fields; no values). A generated file is a draft for people to check; it is
  not signed or issued by the system.
"""
import base64
import io
import json
import re
import zipfile
from datetime import datetime, timezone
from hashlib import sha256
from urllib.parse import quote, unquote
from uuid import UUID, uuid4
from xml.sax.saxutils import escape, unescape

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import Field, ValidationError
from starlette.concurrency import run_in_threadpool

from core import hr_archive
from core.contracts import Command
from core.erp_business.api import BusinessCommand
from core.store import Conflict, Missing, Store, encoded
from core.write_authority import protected_write

KIND = 'erp_hr_template'
FILE = 'erp_hr_template_file'
RENDER = 'erp_hr_template_render'
MODULES = {'ARCHIVE': '员工档案', 'VIOLATION': '违纪单'}
STATUS = {'DRAFT': '草稿', 'PUBLISHED': '已发布', 'DISABLED': '已停用'}
MAX_BYTES = 5 * 1024 * 1024
PLACEHOLDER = re.compile(r'\{\{\s*([A-Za-z][A-Za-z0-9_]{0,63})\s*\}\}')
WT = re.compile(r'(<w:t(?:\s[^>]*)?>)(.*?)(</w:t>)', re.S)
MIME = {'DOCX': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
        'XLSX': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'}
COMMON = {'today': '生成日期（如 2026-01-31）', 'todayCn': '生成日期（如 2026年1月31日）'}
VIOLATION_FIELDS = {'code': '违纪单号', 'title': '标题', 'facts': '事实说明', 'occurredOn': '发生日期', 'typeCode': '惩处类型', 'grade': '等级',
                    'ruleReferences': '制度依据', 'decisionReason': '处理理由', 'status': '状态',
                    'employeeName': '员工姓名', 'employeeNo': '员工编号', 'department': '部门'}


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


def catalog(module):
    if module == 'ARCHIVE':
        fields = {f['key']: f['label'] for f in hr_archive.SECTIONS['BASE']['fields']}
    else:
        fields = dict(VIOLATION_FIELDS)
    return {**fields, **COMMON}


# ---------------------------------------------------------------- file handling
def _parts(names):
    return [n for n in names if n == 'word/document.xml' or re.fullmatch(r'word/(header|footer)\d*\.xml', n)]


def _paragraphs(xml):
    """Split at paragraph ends; all text runs of one paragraph sit in one piece."""
    return xml.split('</w:p>')


def inspect(raw, filename):
    """Validate a template upload; return (format, placeholders)."""
    if not raw or len(raw) > MAX_BYTES:
        raise Conflict('模板文件须小于 5 MB。')
    suffix = filename.lower().rsplit('.', 1)[-1] if '.' in filename else ''
    if suffix not in {'docx', 'xlsx'}:
        raise Conflict('模板只支持 .docx 或 .xlsx 文件。')
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
        infos = archive.infolist()
    except zipfile.BadZipFile:
        raise Conflict('无法读取模板文件，请确认是 Word 或 Excel 文件。') from None
    if len(infos) > 2000 or sum(i.file_size for i in infos) > 60 * 1024 * 1024:
        raise Conflict('模板文件结构异常，请重新保存后上传。')
    names = {i.filename for i in infos}
    if any(n.lower().endswith('vbaproject.bin') for n in names):
        raise Conflict('不支持含宏的模板。')
    found = set()
    if suffix == 'docx':
        if 'word/document.xml' not in names:
            raise Conflict('这不是 Word（.docx）文件。')
        for part in _parts(names):
            xml = archive.read(part).decode('utf-8', errors='strict')
            for piece in _paragraphs(xml):
                found.update(PLACEHOLDER.findall(unescape(''.join(m.group(2) for m in WT.finditer(piece)))))
        return 'DOCX', found
    if 'xl/workbook.xml' not in names:
        raise Conflict('这不是 Excel（.xlsx）文件。')
    from openpyxl import load_workbook
    try:
        book = load_workbook(io.BytesIO(raw))
    except Exception:  # noqa: BLE001 - any parser failure is an unreadable file
        raise Conflict('无法读取 Excel 模板，请重新保存后上传。') from None
    for sheet in book.worksheets:
        for row in sheet.iter_rows():
            for cell in row:
                if cell.data_type == 's' and isinstance(cell.value, str):
                    found.update(PLACEHOLDER.findall(cell.value))
    return 'XLSX', found


def render(raw, fmt, values):
    """Fill placeholders. Unknown or empty values become blank."""
    def fill(text, excel=False):
        def one(match):
            value = values.get(match.group(1), '')
            return hr_archive._excel_safe(value) if excel and match.group(0) == text else value
        return PLACEHOLDER.sub(one, text)

    if fmt == 'DOCX':
        source = zipfile.ZipFile(io.BytesIO(raw))
        out = io.BytesIO()
        with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as target:
            parts = set(_parts(source.namelist()))
            for info in source.infolist():
                data = source.read(info.filename)
                if info.filename in parts:
                    pieces = []
                    for piece in _paragraphs(data.decode('utf-8')):
                        runs = list(WT.finditer(piece))
                        text = unescape(''.join(m.group(2) for m in runs))
                        if '{{' in text and PLACEHOLDER.search(text):
                            filled, cursor, rebuilt = fill(text), 0, []
                            for index, m in enumerate(runs):
                                rebuilt.append(piece[cursor:m.start()])
                                if index == 0:
                                    lines = escape(filled).split('\n')
                                    rebuilt.append('<w:t xml:space="preserve">' + '</w:t><w:br/><w:t xml:space="preserve">'.join(lines) + '</w:t>')
                                else:
                                    rebuilt.append(m.group(1) + m.group(3))
                                cursor = m.end()
                            rebuilt.append(piece[cursor:])
                            piece = ''.join(rebuilt)
                        pieces.append(piece)
                    data = '</w:p>'.join(pieces).encode('utf-8')
                target.writestr(info, data)
        return out.getvalue()
    from openpyxl import load_workbook
    book = load_workbook(io.BytesIO(raw))
    for sheet in book.worksheets:
        for row in sheet.iter_rows():
            for cell in row:
                if cell.data_type == 's' and isinstance(cell.value, str) and '{{' in cell.value:
                    cell.value = fill(cell.value, excel=True)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


class TemplateUpload(Command):
    filename: str = Field(min_length=1, max_length=160)
    reason: str = Field(min_length=2, max_length=1000)


class OfficeHrTemplates:
    def __init__(self, archive, conduct):
        self.archive, self.conduct, self.people = archive, conduct, archive.people
        self.auth, self.lock, self.store, self.today = archive.auth, archive.lock, archive.store, archive.today
        auth = self.auth
        router = self.router = APIRouter(prefix='/api/erp/office/hr/templates', dependencies=[Depends(auth.read)])

        @router.get('')
        def listing(identity=Depends(auth.read)):
            return self.listing(identity)

        @router.get('/fields')
        def fields(module: str = Query(max_length=20), identity=Depends(auth.read)):
            if module not in MODULES:
                raise Missing('没有这类模板。')
            return {'items': [{'key': k, 'label': v} for k, v in catalog(module).items()]}

        @router.post('')
        def save(body: BusinessCommand, request: Request, identity=Depends(auth.write)):
            return protected_write(auth, self.lock, request, identity, lambda guard: self.save(identity, body, guard=guard))

        @router.post('/{template_id}/render')
        def generate(template_id: UUID, body: BusinessCommand, request: Request, identity=Depends(auth.write)):
            # A POST: generation is recorded, and reads run in read-only transactions.
            result = {}
            protected_write(auth, self.lock, request, identity,
                            lambda guard: self.generate(identity, str(template_id), body, result, guard=guard))
            return self.file_response(*result['file'])

        @router.post('/{template_id}/{action}')
        def act(template_id: UUID, action: str, body: BusinessCommand, request: Request, identity=Depends(auth.write)):
            if action not in {'publish', 'disable'}:
                raise Missing('没有这项办理。')
            return protected_write(auth, self.lock, request, identity, lambda guard: self.act(identity, str(template_id), action, body, guard=guard))

        @router.post('/{template_id}/files/upload')
        async def upload(template_id: UUID, request: Request, x_command_key: str = Header(), x_record_version: int = Header(),
                         x_file_name: str = Header(), x_change_reason: str = Header(), identity=Depends(auth.write)):
            if request.headers.get('content-type') != 'application/octet-stream':
                raise HTTPException(415, '请选择文件后上传。')
            try:
                body = TemplateUpload(key=x_command_key, version=x_record_version,
                                      filename=unquote(x_file_name, errors='strict'), reason=unquote(x_change_reason, errors='strict'))
            except (ValidationError, UnicodeError):
                raise HTTPException(422, '请核对文件名和上传说明。') from None
            raw = await request.body()
            return await run_in_threadpool(lambda: protected_write(
                auth, self.lock, request, identity, lambda guard: self.upload(identity, str(template_id), body, raw, guard=guard)))

        @router.get('/{template_id}/files/{file_id}')
        def download(template_id: UUID, file_id: UUID, identity=Depends(auth.read)):
            if not self.archive.effective(identity).any('TEMPLATES', 'DOWNLOAD'):
                raise Conflict('当前账号没有下载模板原件的权限。')
            with self.store.readonly() as db:
                row = self.record(db, identity, str(template_id))
                version = next((f for f in row['data']['files'] if f['id'] == str(file_id)), None)
                if not version:
                    raise Missing('未找到该模板文件。')
                raw = self.file_bytes(db, version)
            return self.file_response(raw, version['format'], version['filename'])

        @router.get('/{template_id}/check')
        def check(template_id: UUID, source_id: UUID, identity=Depends(auth.read)):
            template, version, values = self.prepare(identity, str(template_id), str(source_id))
            labels = catalog(template['data']['module'])
            return {'missing': [labels[k] for k in sorted(version['placeholders']) if not values.get(k)]}

    # ---------------------------------------------------------------- helpers
    def record(self, db, identity, object_id):
        raw = db.execute('SELECT * FROM records WHERE id=? AND kind=?', (object_id, KIND)).fetchone()
        row = Store.row(raw) if raw else None
        if not row or row['data'].get('tenant_id') != identity['tenant_id']:
            raise Missing('未找到该模板。')
        return row

    @staticmethod
    def actor(identity):
        return {k: identity[k] for k in ('username', 'display_name')}

    def write(self, db, row, data, action):
        if db.execute('UPDATE records SET version=?,data=? WHERE id=? AND version=?',
                      (row['version'] + 1, encoded(data), row['id'], row['version'])).rowcount != 1:
            raise Conflict('模板刚被修改，请刷新后重新核对。')
        self.store.event(db, row['id'], action, row['version'] + 1)
        return {'id': row['id'], 'version': row['version'] + 1}

    def command(self, identity, body, name, operation, guard):
        key = 'hr-template:' + sha256(encoded([identity['tenant_id'], identity['username'], body.key]).encode()).hexdigest()
        return self.store.command(key, [name, body.model_dump(mode='json')], operation, guard=guard)

    def file_bytes(self, db, version):
        row = self.store.get(version['id'], db)
        if row['kind'] != FILE:
            raise Missing('未找到该模板文件。')
        raw = base64.b64decode(row['data']['b64'])
        if sha256(raw).hexdigest() != version['sha256']:
            raise Conflict('模板文件校验不一致，请联系管理员。')
        return raw

    @staticmethod
    def file_response(raw, fmt, filename):
        return Response(raw, media_type=MIME[fmt], headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
                        'Content-Disposition': "attachment; filename*=UTF-8''" + quote(filename, safe='')})

    def require(self, identity, action):
        if not self.archive.effective(identity).any('TEMPLATES', action):
            raise Conflict('当前账号没有' + {'READ': '查看', 'CREATE': '新增', 'UPDATE': '维护', 'UPLOAD': '上传'}[action] + '文书模板的权限。')

    # ---------------------------------------------------------------- reads
    def listing(self, identity):
        self.require(identity, 'READ')
        effective = self.archive.effective(identity)
        manage = effective.any('TEMPLATES', 'UPDATE')
        with self.store.readonly() as db:
            rows = [Store.row(x) for x in db.execute(
                "SELECT * FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? ORDER BY rowid DESC LIMIT 1001", (KIND, identity['tenant_id']))]
        items = []
        for r in rows:
            d = r['data']
            if not manage and d['status'] != 'PUBLISHED':
                continue
            published = next((f for f in d['files'] if f['id'] == d['published_file_id']), None)
            items.append({'id': r['id'], 'version': r['version'], 'code': d['code'], 'name': d['name'], 'module': d['module'],
                          'module_label': MODULES[d['module']], 'status': d['status'], 'status_label': STATUS[d['status']], 'notes': d['notes'],
                          'published': published, 'files': list(reversed(d['files'])) if manage else []})
        items.sort(key=lambda x: (x['module'], x['code']))
        return {'items': items, 'modules': MODULES, 'can_manage': manage, 'can_create': effective.any('TEMPLATES', 'CREATE'),
                'can_upload': effective.any('TEMPLATES', 'UPLOAD'), 'can_download': effective.any('TEMPLATES', 'DOWNLOAD')}

    # ---------------------------------------------------------------- writes
    def save(self, identity, body, *, guard):
        f = body.fields
        if set(f) - {'id', 'code', 'name', 'module', 'notes'}:
            raise Conflict('请核对模板的内容。')
        code = _text(f.get('code'), '模板编码', 40, True)
        if not re.fullmatch(r'[A-Za-z0-9_\-]{2,40}', code):
            raise Conflict('模板编码只能用字母、数字、下划线或短横线（2–40 位）。')
        if f.get('module') not in MODULES:
            raise Conflict('请选择模板用途。')
        value = {'code': code, 'name': _text(f.get('name'), '模板名称', 100, True), 'module': f['module'], 'notes': _text(f.get('notes'), '说明', 1000)}
        target = f.get('id')

        def operation(db):
            event = {'at': _now(), 'actor': self.actor(identity), 'action': 'update' if target else 'create', 'reason': body.reason}
            dedupe = 'hr-template:' + encoded([identity['tenant_id'], code.lower()])
            clash = db.execute('SELECT id FROM records WHERE kind=? AND dedupe=?', (KIND, dedupe)).fetchone()
            if target:
                self.require(identity, 'UPDATE')
                row = self.record(db, identity, str(target))
                if row['version'] != body.version:
                    raise Conflict('模板刚被修改，请刷新后重新核对。')
                if clash and clash[0] != row['id']:
                    raise Conflict('模板编码“' + code + '”已存在。')
                if row['data']['files'] and value['module'] != row['data']['module']:
                    raise Conflict('已上传文件的模板不能改用途，请新建模板。')
                data = {**row['data'], **value, 'history': [*row['data']['history'], event]}
                db.execute('UPDATE records SET dedupe=? WHERE id=?', (dedupe, row['id']))
                return self.write(db, row, data, 'hr.template.update')
            self.require(identity, 'CREATE')
            if clash:
                raise Conflict('模板编码“' + code + '”已存在。')
            object_id = str(uuid4())
            db.execute('INSERT INTO records VALUES(?,?,?,?,?)', (object_id, KIND, 1, encoded(
                {'tenant_id': identity['tenant_id'], **value, 'status': 'DRAFT', 'files': [], 'published_file_id': None, 'history': [event]}), dedupe))
            self.store.event(db, object_id, 'created', 1)
            return {'id': object_id, 'version': 1}
        return self.command(identity, body, 'hr.template.save', operation, guard)

    def upload(self, identity, template_id, body, raw, *, guard):
        fmt, found = inspect(raw, body.filename)

        def operation(db):
            self.require(identity, 'UPLOAD')
            row = self.record(db, identity, template_id)
            if row['version'] != body.version:
                raise Conflict('模板刚被修改，请刷新后重新核对。')
            unknown = sorted(found - set(catalog(row['data']['module'])))
            if unknown:
                raise Conflict('模板中有不认识的字段：' + '、'.join('{{' + k + '}}' for k in unknown[:20]) + '。请对照“可用字段”修改。')
            if not found:
                raise Conflict('模板中没有任何 {{字段}} 占位符。')
            file_id = str(uuid4())
            db.execute('INSERT INTO records VALUES(?,?,?,?,?)', (file_id, FILE, 1, encoded(
                {'tenant_id': identity['tenant_id'], 'template_id': template_id, 'b64': base64.b64encode(raw).decode()}), None))
            self.store.event(db, file_id, 'created', 1)
            data = json.loads(json.dumps(row['data']))
            data['files'].append({'id': file_id, 'filename': body.filename, 'format': fmt, 'size': len(raw), 'sha256': sha256(raw).hexdigest(),
                                  'placeholders': sorted(found), 'uploaded_at': _now(), 'uploaded_by': identity['display_name'], 'reason': body.reason})
            data['history'].append({'at': _now(), 'actor': self.actor(identity), 'action': 'upload', 'reason': body.reason})
            return self.write(db, row, data, 'hr.template.upload')
        return self.command(identity, body, 'hr.template.upload', operation, guard)

    def act(self, identity, template_id, action, body, *, guard):
        def operation(db):
            self.require(identity, 'UPDATE')
            row = self.record(db, identity, template_id)
            if row['version'] != body.version:
                raise Conflict('模板刚被修改，请刷新后重新核对。')
            data = json.loads(json.dumps(row['data']))
            if action == 'publish':
                file_id = body.fields.get('file_id')
                if set(body.fields) - {'file_id'} or file_id not in {f['id'] for f in data['files']}:
                    raise Conflict('请选择要发布的模板文件版本。')
                data['status'], data['published_file_id'] = 'PUBLISHED', file_id
            else:
                if data['status'] != 'PUBLISHED':
                    raise Conflict('只有已发布的模板可以停用。')
                data['status'] = 'DISABLED'
            data['history'].append({'at': _now(), 'actor': self.actor(identity), 'action': action, 'reason': body.reason})
            return self.write(db, row, data, 'hr.template.' + action)
        return self.command(identity, body, 'hr.template.' + action, operation, guard)

    # ---------------------------------------------------------------- generation
    def values(self, identity, module, source_id):
        today = self.today()
        common = {'today': today.isoformat(), 'todayCn': f'{today.year}年{today.month}月{today.day}日'}
        if module == 'ARCHIVE':
            view = self.archive.view(identity, source_id)
            base = next(s for s in view['sections'] if s['key'] == 'BASE')['entries'][0]['values']
            return {**{k: str(v or '') for k, v in base.items()}, **common}
        item = self.conduct.violation(identity, source_id)
        if item['status'] == 'VOIDED':
            raise Conflict('违纪单已作废，不能生成文书。')
        return {**{k: str(item.get(k) or '') for k in ('code', 'title', 'facts', 'occurredOn', 'typeCode', 'grade', 'ruleReferences', 'decisionReason')},
                'status': item['status_label'], 'employeeName': item['employee']['name'], 'employeeNo': item['employee']['code'],
                'department': item['employee']['department'], **common}

    def prepare(self, identity, template_id, source_id):
        self.require(identity, 'READ')
        with self.store.readonly() as db:
            template = self.record(db, identity, template_id)
        d = template['data']
        if d['status'] != 'PUBLISHED':
            raise Conflict('模板未发布或已停用。')
        version = next(f for f in d['files'] if f['id'] == d['published_file_id'])
        return template, version, self.values(identity, d['module'], source_id)

    def generate(self, identity, template_id, body, result, *, guard):
        if set(body.fields) != {'source_id'}:
            raise Conflict('请选择要生成文书的记录。')
        try:
            source_id = str(UUID(str(body.fields['source_id'])))
        except ValueError:
            raise Conflict('请选择要生成文书的记录。') from None
        template, version, values = self.prepare(identity, template_id, source_id)
        with self.store.readonly() as db:
            raw = self.file_bytes(db, version)
        output = render(raw, version['format'], values)
        missing = sorted(k for k in version['placeholders'] if not values.get(k))
        suffix = '.docx' if version['format'] == 'DOCX' else '.xlsx'
        label = values.get('name') or values.get('employeeName') or ''
        result['file'] = (output, version['format'], template['data']['name'] + ('-' + label if label else '') + suffix)

        def operation(db):
            object_id = str(uuid4())
            db.execute('INSERT INTO records VALUES(?,?,?,?,?)', (object_id, RENDER, 1, encoded(
                {'tenant_id': identity['tenant_id'], 'template_id': template_id, 'file_id': version['id'], 'module': template['data']['module'],
                 'source_id': source_id, 'actor': self.actor(identity), 'missing': missing, 'at': _now()}), None))
            self.store.event(db, object_id, 'hr.template.render', 1)
            return {'id': object_id}
        return self.command(identity, body, 'hr.template.render', operation, guard)
