"""制度库: company policies with drafts, published versions and originals.

* Everyone signed in to the workbench reads the published version of every
  policy (and downloads its originals); drafts and history need POLICY
  CREATE/UPDATE. Policies are company-wide, not employee-scoped.
* A policy is edited as a draft. Publishing freezes a version (label, effective
  date, title, category, summary, text, the originals attached at that moment)
  and keeps every earlier version. Retiring hides it from readers without
  deleting anything.
* Search covers title, category, summary and text of published versions.
"""
import json
from contextvars import ContextVar
from datetime import date, datetime, timezone
from hashlib import sha256
from urllib.parse import quote, unquote
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from core.erp_business.api import BusinessCommand
from core.record_evidence import EvidenceUpload, RecordEvidence
from core.store import Conflict, Missing, Store, encoded
from core.write_authority import protected_write

KIND = 'erp_hr_policy'
STATUS = {'DRAFT': '草稿', 'PUBLISHED': '已发布', 'RETIRED': '已废止'}
FIELDS = ('title', 'category', 'summary', 'content')
_UPLOADER = ContextVar('hr_policy_uploader', default=None)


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


class OfficeHrPolicies:
    def __init__(self, archive):
        self.archive, self.people = archive, archive.people
        self.auth, self.lock, self.store, self.today = archive.auth, archive.lock, archive.store, archive.today
        self.evidence = RecordEvidence(self.store, KIND, self.lock, upload_guard=self.upload_guard)
        auth = self.auth
        router = self.router = APIRouter(prefix='/api/erp/office/hr/policies', dependencies=[Depends(auth.read)])

        @router.get('')
        def listing(q: str = Query(default='', max_length=100), identity=Depends(auth.read)):
            return self.listing(identity, q)

        @router.get('/{policy_id}')
        def detail(policy_id: UUID, identity=Depends(auth.read)):
            return self.detail(identity, str(policy_id))

        @router.post('')
        def save(body: BusinessCommand, request: Request, identity=Depends(auth.write)):
            return protected_write(auth, self.lock, request, identity, lambda guard: self.save(identity, body, guard=guard))

        @router.post('/{policy_id}/{action}')
        def act(policy_id: UUID, action: str, body: BusinessCommand, request: Request, identity=Depends(auth.write)):
            if action not in {'publish', 'retire'}:
                raise Missing('没有这项办理。')
            return protected_write(auth, self.lock, request, identity, lambda guard: self.act(identity, str(policy_id), action, body, guard=guard))

        @router.post('/{policy_id}/originals/upload')
        async def upload(policy_id: UUID, request: Request, x_command_key: str = Header(), x_record_version: int = Header(),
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
                token = _UPLOADER.set(identity)
                try:
                    protected_write(auth, self.lock, request, identity,
                                    lambda guard: self.evidence.upload(str(policy_id), body, raw, identity['username'], guard=guard))
                finally:
                    _UPLOADER.reset(token)
                return self.detail(identity, str(policy_id))
            return await run_in_threadpool(run)

        @router.get('/{policy_id}/originals/{original_id}')
        def download(policy_id: UUID, original_id: UUID, identity=Depends(auth.read)):
            with self.store.readonly() as db:
                row = self.record(db, identity, str(policy_id))
                if not self.can_edit(identity):
                    published = row['data']['published']
                    if row['data']['status'] != 'PUBLISHED' or str(original_id) not in published[-1]['original_ids']:
                        raise Missing('未找到该原件。')
                meta, raw = self.evidence.read(str(policy_id), str(original_id), db)
            return Response(raw, media_type=meta['mime'], headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
                            'Content-Disposition': "attachment; filename*=UTF-8''" + quote(meta['filename'], safe='')})

    # ---------------------------------------------------------------- helpers
    def can_edit(self, identity):
        effective = self.archive.effective(identity)
        return effective.any('POLICY', 'UPDATE') or effective.any('POLICY', 'CREATE')

    def record(self, db, identity, object_id):
        raw = db.execute('SELECT * FROM records WHERE id=? AND kind=?', (object_id, KIND)).fetchone()
        row = Store.row(raw) if raw else None
        if not row or row['data'].get('tenant_id') != identity['tenant_id']:
            raise Missing('未找到该制度。')
        return row

    def rows(self, db, identity):
        return [Store.row(x) for x in db.execute(
            "SELECT * FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? ORDER BY rowid DESC LIMIT 2001", (KIND, identity['tenant_id']))]

    @staticmethod
    def actor(identity):
        return {k: identity[k] for k in ('username', 'display_name')}

    def write(self, db, row, data, action):
        if db.execute('UPDATE records SET version=?,data=? WHERE id=? AND version=?',
                      (row['version'] + 1, encoded(data), row['id'], row['version'])).rowcount != 1:
            raise Conflict('制度刚被修改，请刷新后重新核对。')
        self.store.event(db, row['id'], action, row['version'] + 1)
        return {'id': row['id'], 'version': row['version'] + 1}

    def command(self, identity, body, name, operation, guard):
        key = 'hr-policy:' + sha256(encoded([identity['tenant_id'], identity['username'], body.key]).encode()).hexdigest()
        return self.store.command(key, [name, body.model_dump(mode='json')], operation, guard=guard)

    @staticmethod
    def brief(row, version):
        return {'id': row['id'], 'title': version['title'], 'category': version['category'], 'summary': version['summary'],
                'version_label': version['version_label'], 'effective_on': version['effective_on'], 'published_at': version['published_at']}

    # ---------------------------------------------------------------- reads
    def listing(self, identity, q=''):
        editor = self.can_edit(identity)
        needle = q.strip().lower()
        items = []
        with self.store.readonly() as db:
            for row in self.rows(db, identity):
                d = row['data']
                current = d['published'][-1] if d['published'] else None
                if not editor and (d['status'] != 'PUBLISHED' or not current):
                    continue
                shown = current if (current and not editor) else d['draft']
                if needle and needle not in ' '.join(str(shown.get(k, '')) for k in FIELDS).lower():
                    continue
                items.append({'id': row['id'], 'version': row['version'], 'status': d['status'], 'status_label': STATUS[d['status']],
                              'title': shown['title'], 'category': shown['category'], 'summary': shown['summary'],
                              'version_label': current['version_label'] if current else '', 'effective_on': current['effective_on'] if current else '',
                              'has_draft_changes': editor and d['draft_changed']})
        items.sort(key=lambda x: (x['category'], x['title']))
        return {'items': items, 'statuses': STATUS, 'can_edit': editor, 'categories': sorted({x['category'] for x in items if x['category']})}

    def detail(self, identity, object_id):
        editor = self.can_edit(identity)
        with self.store.readonly() as db:
            row = self.record(db, identity, object_id)
            d = row['data']
            if not editor and (d['status'] != 'PUBLISHED' or not d['published']):
                raise Missing('未找到该制度。')
            originals = {o['id']: {k: o.get(k) for k in ('id', 'filename', 'reason', 'size', 'error')} for o in self.evidence.metadata(row, db)}
        current = d['published'][-1] if d['published'] else None
        result = {'id': row['id'], 'version': row['version'], 'status': d['status'], 'status_label': STATUS[d['status']], 'can_edit': editor,
                  'current': current and {**current, 'originals': [originals[i] for i in current['original_ids'] if i in originals]}}
        if editor:
            result.update({'draft': d['draft'], 'draft_changed': d['draft_changed'], 'originals': list(originals.values()),
                           'versions': [{k: v[k] for k in ('version_label', 'effective_on', 'title', 'published_at', 'published_by', 'note')}
                                        for v in reversed(d['published'])],
                           'history': d['history'][-50:]})
        return result

    # ---------------------------------------------------------------- writes
    def save(self, identity, body, *, guard):
        if set(body.fields) - {'id', *FIELDS}:
            raise Conflict('请核对制度的内容。')
        draft = {'title': _text(body.fields.get('title'), '制度名称', 200, True), 'category': _text(body.fields.get('category'), '制度类别', 50),
                 'summary': _text(body.fields.get('summary'), '摘要', 1000), 'content': _text(body.fields.get('content'), '制度正文', 200000)}
        target = body.fields.get('id')

        def operation(db):
            effective = self.archive.effective(identity)
            event = {'at': _now(), 'actor': self.actor(identity), 'action': 'update' if target else 'create', 'reason': body.reason}
            if target:
                if not effective.any('POLICY', 'UPDATE'):
                    raise Conflict('当前账号没有修改制度的权限。')
                row = self.record(db, identity, str(target))
                if row['version'] != body.version:
                    raise Conflict('制度刚被修改，请刷新后重新核对。')
                data = json.loads(json.dumps(row['data']))
                data['draft'], data['draft_changed'] = draft, True
                data['history'].append(event)
                return self.write(db, row, data, 'hr.policy.update')
            if not effective.any('POLICY', 'CREATE'):
                raise Conflict('当前账号没有新增制度的权限。')
            object_id = str(uuid4())
            db.execute('INSERT INTO records VALUES(?,?,?,?,?)', (object_id, KIND, 1, encoded(
                {'tenant_id': identity['tenant_id'], 'status': 'DRAFT', 'draft': draft, 'draft_changed': True, 'published': [],
                 'originals': [], 'history': [event]}), None))
            self.store.event(db, object_id, 'created', 1)
            return {'id': object_id, 'version': 1}
        return self.command(identity, body, 'hr.policy.save', operation, guard)

    def act(self, identity, object_id, action, body, *, guard):
        f = body.fields

        def operation(db):
            if not self.archive.effective(identity).any('POLICY', 'UPDATE'):
                raise Conflict('当前账号没有发布或废止制度的权限。')
            row = self.record(db, identity, object_id)
            if row['version'] != body.version:
                raise Conflict('制度刚被修改，请刷新后重新核对。')
            data = json.loads(json.dumps(row['data']))
            if action == 'publish':
                if set(f) - {'version_label', 'effective_on', 'original_ids'}:
                    raise Conflict('请核对发布信息。')
                label = _text(f.get('version_label'), '版本号', 50, True)
                if any(v['version_label'] == label for v in data['published']):
                    raise Conflict('版本号“' + label + '”已发布过，请换一个。')
                try:
                    effective_on = date.fromisoformat(str(f.get('effective_on'))).isoformat()
                except ValueError:
                    raise Conflict('请填写正确的生效日期。') from None
                known = {o['id'] for o in self.evidence.metadata(row, db)}
                original_ids = f.get('original_ids') or []
                if not isinstance(original_ids, list) or any(i not in known for i in original_ids):
                    raise Conflict('请选择本制度已上传的原件。')
                if not data['draft']['content'] and not original_ids:
                    raise Conflict('请填写制度正文或附上原件后再发布。')
                data['published'].append({**data['draft'], 'version_label': label, 'effective_on': effective_on, 'original_ids': original_ids,
                                          'published_at': _now(), 'published_by': identity['display_name'], 'note': body.reason})
                data['status'], data['draft_changed'] = 'PUBLISHED', False
            else:
                if data['status'] != 'PUBLISHED':
                    raise Conflict('只有已发布的制度可以废止。')
                data['status'] = 'RETIRED'
            data['history'].append({'at': _now(), 'actor': self.actor(identity), 'action': action, 'reason': body.reason})
            return self.write(db, row, data, 'hr.policy.' + action)
        return self.command(identity, body, 'hr.policy.' + action, operation, guard)

    def upload_guard(self, row, db):
        identity = _UPLOADER.get()
        if identity is None or row['data'].get('tenant_id') != identity['tenant_id']:
            raise Missing('未找到该制度。')
        if not self.archive.effective(identity).any('POLICY', 'UPLOAD'):
            raise Conflict('当前账号没有上传制度原件的权限。')
