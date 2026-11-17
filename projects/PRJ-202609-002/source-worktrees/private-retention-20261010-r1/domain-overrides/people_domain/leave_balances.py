"""Human-approved allowance accounts and explicit native leave attribution.

No statutory entitlement, holiday, salary, eligibility or automatic rollover
calculation. All credits and dispositions retain their human evidence. Reading
changed sources never consumes, refunds or silently rewrites recorded usage.
"""
from copy import deepcopy
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from typing import Literal
import unicodedata
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Request, Response
from pydantic import Field, model_validator

from core.contracts import Command, Input
from core.archive_bundle import ArchiveBundle, suffix
from core.record_evidence import RecordEvidence
from core.store import Conflict, Missing, encoded
from core import people_authority as office_access


class Account(Input):
    key: str = Field(min_length=8, max_length=128)
    code: str = Field(pattern=r'^TEST-[A-Za-z0-9-]{1,30}$')
    employee_id: UUID
    label: str = Field(min_length=2, max_length=60)
    starts_on: date
    ends_on: date
    opening_days: Decimal = Field(ge=0, max_digits=8, decimal_places=2)
    reference: str = Field(min_length=2, max_length=200)
    note: str = Field(min_length=2, max_length=500)
    synthetic: Literal[True]

    @model_validator(mode='after')
    def period(self):
        if self.ends_on < self.starts_on:
            raise ValueError('额度结束日期不能早于开始日期。')
        return self


class RealAccount(Account):
    code: str = Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$')
    synthetic: Literal[False]


class EvidenceAction(Command):
    evidence_ids: list[UUID] = Field(min_length=1, max_length=20)
    reference: str = Field(min_length=2, max_length=200)
    note: str = Field(min_length=2, max_length=500)
    confirmed: Literal[True]

    @model_validator(mode='after')
    def distinct(self):
        if len(set(self.evidence_ids)) != len(self.evidence_ids):
            raise ValueError('同一原件不需要重复选择。')
        return self


class Adjustment(EvidenceAction):
    days: Decimal = Field(max_digits=8, decimal_places=2)

    @model_validator(mode='after')
    def nonzero(self):
        if self.days == 0:
            raise ValueError('调整天数不能为 0，请填写增加或减少的天数。')
        return self


class Disposition(EvidenceAction):
    request_id: UUID
    request_version: int = Field(ge=1)


class Allocation(Disposition):
    days: Decimal = Field(gt=0, max_digits=8, decimal_places=2)
    starts_on: date
    ends_on: date

    @model_validator(mode='after')
    def period(self):
        if self.ends_on < self.starts_on:
            raise ValueError('归属结束日期不能早于开始日期。')
        return self


class Reconciliation(EvidenceAction):
    fingerprint: str = Field(pattern=r'^[a-f0-9]{64}$')


def days(value):
    try:
        number = Decimal(str(value))
        if not number.is_finite() or number != number.quantize(Decimal('.01')):
            raise ValueError()
        return number
    except (ValueError, TypeError, InvalidOperation):
        raise Conflict('天数记录不完整，请保留原记录并重新核对。') from None


def text_days(value):
    return format(days(value), '.2f')


class LeaveBalances:
    kind = 'leave_balance_account'
    domain = 'people'
    reminder_kind = 'leave_balance_reminder'
    reminder_source_type = 'leave_balance'

    def __init__(self, service, auth):
        self.service, self.store, self.lock = service, service.people, service.lock
        self.today, self.requests = service.today, service.time_requests
        self.files = RecordEvidence(self.store, self.kind, self.lock, self.upload_guard)
        Body = RealAccount if self.store.mode == 'production' else Account
        router = self.router = APIRouter(prefix='/api/people/leave-balances', dependencies=[Depends(auth.read)])

        @router.get('')
        def records():
            return self.store.list(self.kind)

        @router.get('/summary/{employee_id}/{year}')
        def summary(employee_id: str, year: int):
            if not 1900 <= year <= 2200:
                raise Conflict('请填写 1900 至 2200 年之间的年份。')
            with self.lock, self.store.connect() as db:
                self.employee(employee_id, db)
                rows = self.accounts(db)
                selected = [row for row in rows if row['data']['employee_id'] == employee_id and
                    row['data']['starts_on'] <= f'{year:04d}-12-31' and row['data']['ends_on'] >= f'{year:04d}-01-01']
                return {'employee_id': employee_id, 'year': year, 'accounts': [self.inspect(row, db) for row in selected],
                    'manual_entitlement_only': True, 'combined_interchangeable_balance': None,
                    'mutated': False, 'statutory_or_payroll_calculated': False}

        @router.get('/{object_id}')
        def record(object_id: str):
            return self.get(object_id)

        @router.get('/{object_id}/inspection')
        def inspection(object_id: str):
            with self.lock, self.store.connect() as db:
                return self.inspect(self.get(object_id, db), db)

        @router.get('/{object_id}/archive-package')
        def package(object_id: str, request: Request):
            # Fresh authorization at the worker boundary; one coherent read snapshot.
            with auth.lock:
                auth.read(request)
                with self.lock, self.store.connect() as db:
                    # Store.connect() already starts the coherent read transaction.
                    row=self.get(object_id,db); check=self.inspect(row,db)
                    if check['issues'] or row['data']['status']=='closed' and not check['close_review_current']:
                        raise Conflict('当前额度或归属需要重新核对，请先保存当前结果再下载核对材料。')
                    bundle=ArchiveBundle(); source_facts=[]
                    for meta in check['originals']:
                        current,raw=self.files.read(object_id,meta['id'],db)
                        bundle.add('originals/allowance/'+meta['id']+suffix(meta['filename']),raw,
                            'leave-balance-original',owner_id=object_id,original_id=meta['id'],filename=current['filename'])
                    for entry in check['sources']:
                        source=self.requests.get(entry['request_id'],db)
                        originals=self.requests.files.metadata(source,db)
                        for meta in originals:
                            current,raw=self.requests.files.read(source['id'],meta['id'],db)
                            bundle.add('originals/time/'+source['id']+'/'+meta['id']+suffix(meta['filename']),raw,
                                'time-request-original',owner_id=source['id'],original_id=meta['id'],filename=current['filename'])
                        source_facts.append({'record':source,'originals':originals,'policy':self.requests.policy_evidence.inspect(source,db)})
                    payload={'account':row,'employee':self.employee(row['data']['employee_id'],db),'inspection':check,
                        'source_facts':source_facts,'events':[dict(value) for value in db.execute(
                            'SELECT * FROM events WHERE object_id=? ORDER BY seq',(object_id,))]}
                    from core.leave_balance_archive_verify import FORMAT, no_private_bytes, verify_bytes
                    no_private_bytes(payload)
                    bundle.json('snapshot.json',payload,'leave-balance-snapshot')
                    bundle.add('README.txt',('额度、原件与归属仅代表导出时资料，不证明法定假额、专业批准或导出后的实时状态。\n'
                        '请使用发布目录中的可信 core/leave_balance_archive_verify.py 及本次 HTTPS 响应的 X-Archive-SHA256 核验；不得运行包内代码。\n').encode('utf-8'),'instructions')
                    bundle.sources=[{'domain':'people','kind':row['kind'],'id':row['id'],'version':row['version']},
                        *[{'domain':'people','kind':fact['record']['kind'],'id':fact['record']['id'],'version':fact['record']['version']} for fact in source_facts]]
                    raw=bundle.finish(format=FORMAT,domain='people',mode=self.store.mode,snapshot_only=True,
                        closed_current=check['close_review_current'],live_after_export_validated=False,professional_approval_verified=False)
                    digest=sha256(raw).hexdigest()
                    verify_bytes(raw,digest)
                auth.read(request)
            return Response(raw,media_type='application/zip',headers={'Cache-Control':'no-store','X-Archive-SHA256':digest,
                'Content-Disposition':f'attachment; filename="leave-balance-{row["id"]}.zip"'})

        @router.post('', dependencies=[Depends(auth.write)])
        def create(body: Body, identity=Depends(auth.write)):
            value = body.model_dump(mode='json', exclude={'key', 'synthetic'})
            value['employee_id'] = str(body.employee_id)
            value['opening_days'] = text_days(body.opening_days)
            value['normalized_label'] = self.label(body.label)

            def operation(db):
                office_access.before("leave-create",None,db,value)
                person = self.employee(value['employee_id'], db)
                if value['ends_on'] < person['data']['start']:
                    raise Conflict('额度期间在员工入职之前，请核对员工及期间。')
                prior = db.execute('SELECT * FROM records WHERE dedupe=?', ('leave-balance:' + body.code,)).fetchone()
                if prior:
                    old = self.store.row(prior)
                    office_access.before("leave-reuse",old,db)
                    if any(old['data'].get(name) != selected for name, selected in value.items()):
                        raise Conflict('额度编号已经用于不同内容，请核对后更换编号。')
                    return old
                for existing in self.accounts(db):
                    data = existing['data']
                    if data['employee_id'] == value['employee_id'] and data['normalized_label'] == value['normalized_label'] and \
                            data['starts_on'] <= value['ends_on'] and value['starts_on'] <= data['ends_on']:
                        raise Conflict('同一员工、假类及期间已有额度账户，请打开原账户核对，不重复增加额度。')
                object_id = str(uuid4())
                data = {**value, 'status': 'draft', 'originals': [], 'credits': [], 'credit_reviews': {},
                    'allocations': {}, 'exclusions': {}, 'reconciliation': None, 'close_review': None,
                    'history': [self.event('draft', identity['username'], body.note, reference=body.reference)]}
                scoped=office_access.before('leave-created',None,db,data)
                if scoped is not None:data.update(scoped)
                db.execute('INSERT INTO records VALUES(?,?,?,?,?)', (object_id, self.kind, 1, encoded(data), 'leave-balance:' + body.code))
                self.store.event(db, object_id, 'created', 1)
                return self.get(object_id, db)
            with self.lock:
                return self.store.command(body.key, ['leave-balance.create', value, identity['username']], operation,guard=office_access.guard())

        @router.post('/{object_id}/approve', dependencies=[Depends(auth.write)])
        def approve(object_id: str, body: EvidenceAction, identity=Depends(auth.write)):
            def change(row, db):
                data = self.editable(row, 'draft')
                proof = self.proof(row, body, identity['username'], db)
                data['credits'].append({'id': str(uuid4()), 'kind': 'opening', 'days': data['opening_days'], **proof})
                data['status'] = 'approved'
                data['history'].append(self.event('approved', identity['username'], body.note, credit=deepcopy(data['credits'][-1])))
                return data
            return self.change(object_id, body, 'approved', identity, change)

        @router.post('/{object_id}/adjust', dependencies=[Depends(auth.write)])
        def adjust(object_id: str, body: Adjustment, identity=Depends(auth.write)):
            def change(row, db):
                data = self.editable(row, 'approved')
                check = self.inspect(row, db)
                if check['credit_problems']:
                    raise Conflict('原额度依据需要重新核对，请先核对批准及调整原件。')
                credited, used, reserved = self.ledger(data)
                if credited + body.days < used + reserved:
                    raise Conflict('调整后额度小于已用和占用天数，请先核对归属，不覆盖已登记结果。')
                credit = {'id': str(uuid4()), 'kind': 'adjustment', 'days': text_days(body.days), **self.proof(row, body, identity['username'], db)}
                data['credits'].append(credit)
                data['history'].append(self.event('adjusted', identity['username'], body.note, credit=deepcopy(credit)))
                return data
            return self.change(object_id, body, 'adjusted', identity, change)

        @router.post('/{object_id}/credits/{credit_id}/evidence-review', dependencies=[Depends(auth.write)])
        def credit_review(object_id: str, credit_id: str, body: EvidenceAction, identity=Depends(auth.write)):
            def change(row, db):
                data = self.editable(row, 'approved')
                if not any(credit['id'] == credit_id for credit in data['credits']):
                    raise Missing('没有找到这次额度批准或调整，请重新打开账户。')
                previous = deepcopy(data['credit_reviews'].get(credit_id))
                data['credit_reviews'][credit_id] = self.proof(row, body, identity['username'], db)
                data['history'].append(self.event('credit.evidence-reviewed', identity['username'], body.note,
                    credit_id=credit_id, previous=previous, current=deepcopy(data['credit_reviews'][credit_id])))
                return data
            return self.change(object_id, body, 'credit.evidence-reviewed', identity, change)

        @router.post('/{object_id}/allocations', dependencies=[Depends(auth.write)])
        def allocate(object_id: str, body: Allocation, identity=Depends(auth.write)):
            def change(row, db):
                data = self.editable(row, 'approved')
                source = self.selected_source(row, body, db)
                if source['stage'] is None:
                    raise Conflict('请先核对请假审核或实际结果，未批准、已撤销或已拒绝的申请不占用额度。')
                if not (data['starts_on'] <= body.starts_on.isoformat() <= body.ends_on.isoformat() <= data['ends_on'] and
                    source['record']['data']['starts_on'] <= body.starts_on.isoformat() <= body.ends_on.isoformat() <= source['record']['data']['ends_on']):
                    raise Conflict('归属片段必须同时在本账户期间和该请假期间内，请明确核对片段及天数。')
                if self.inspect(row, db)['credit_problems']:
                    raise Conflict('额度依据需要重新核对，请先核对批准或调整原件。')
                request_id = str(body.request_id)
                global_days = self.global_allocated(request_id, db, exclude_account=row['id'])
                if global_days + body.days > source['quantity']:
                    raise Conflict('各额度账户归属天数合计超过该申请当前数量，请先核对或解除原归属。')
                credit, used, reserved = self.ledger(data, excluding=request_id)
                if credit < used + reserved + body.days:
                    raise Conflict('本账户可占用额度不足，请先核对额度或原归属，不自动增加假额。')
                previous = deepcopy(data['allocations'].get(request_id))
                allocation = {'state': 'active', 'days': text_days(body.days), 'stage': source['stage'],
                    'starts_on': body.starts_on.isoformat(), 'ends_on': body.ends_on.isoformat(),
                    'source_fingerprint': source['fingerprint'], 'source_version': source['record']['version'],
                    'source_snapshot': deepcopy(source['record']), **self.proof(row, body, identity['username'], db)}
                data['allocations'][request_id] = allocation
                if request_id in data['exclusions']:
                    data['exclusions'][request_id]['state'] = 'released'
                data['history'].append(self.event('allocation.reviewed', identity['username'], body.note,
                    request_id=request_id, previous=previous, current=deepcopy(allocation)))
                return data
            return self.change(object_id, body, 'allocation.reviewed', identity, change)

        @router.post('/{object_id}/exclude', dependencies=[Depends(auth.write)])
        def exclude(object_id: str, body: Disposition, identity=Depends(auth.write)):
            def change(row, db):
                data = self.editable(row, 'approved'); source = self.selected_source(row, body, db)
                request_id = str(body.request_id)
                if data['allocations'].get(request_id, {}).get('state') == 'active':
                    raise Conflict('本账户已有该请假归属，请先明确解除归属再登记未计入原因。')
                if not self.overlaps(data, source['record']['data']):
                    raise Conflict('请假期间不在本账户期间内，无需登记本账户排除结果。')
                previous = deepcopy(data['exclusions'].get(request_id))
                current = {'state': 'active', 'source_fingerprint': source['fingerprint'],
                    'source_version': source['record']['version'], 'source_snapshot': deepcopy(source['record']),
                    **self.proof(row, body, identity['username'], db)}
                data['exclusions'][request_id] = current
                data['history'].append(self.event('source.excluded', identity['username'], body.note,
                    request_id=request_id, previous=previous, current=deepcopy(current)))
                return data
            return self.change(object_id, body, 'source.excluded', identity, change)

        def release_route(group, name):
            @router.post('/{object_id}/' + group + '/{request_id}/release', dependencies=[Depends(auth.write)])
            def release(object_id: str, request_id: str, body: EvidenceAction, identity=Depends(auth.write)):
                def change(row, db):
                    data = self.editable(row, 'approved')
                    previous = deepcopy(data[group].get(request_id))
                    if not previous or previous['state'] != 'active':
                        raise Conflict('没有待解除的登记，请刷新本账户核对。')
                    review = self.proof(row, body, identity['username'], db)
                    data[group][request_id] = {**previous, 'state': 'released', 'release': review}
                    data['history'].append(self.event(name, identity['username'], body.note,
                        request_id=request_id, previous=previous, current=deepcopy(data[group][request_id])))
                    return data
                return self.change(object_id, body, name, identity, change)
        release_route('allocations', 'allocation.released')
        release_route('exclusions', 'exclusion.released')

        @router.post('/{object_id}/reconcile', dependencies=[Depends(auth.write)])
        def reconcile(object_id: str, body: Reconciliation, identity=Depends(auth.write)):
            def change(row, db):
                data = self.editable(row, 'approved'); check = self.inspect(row, db)
                self.guard_review(check, body)
                previous = deepcopy(data['reconciliation'])
                data['reconciliation'] = {'fingerprint': check['fingerprint'], 'balance': deepcopy(check['balance']),
                    'sources': deepcopy(check['sources']), **self.proof(row, body, identity['username'], db)}
                data['history'].append(self.event('reconciled', identity['username'], body.note,
                    previous=previous, current=deepcopy(data['reconciliation'])))
                return data
            return self.change(object_id, body, 'reconciled', identity, change)

        @router.post('/{object_id}/close', dependencies=[Depends(auth.write)])
        def close(object_id: str, body: Reconciliation, identity=Depends(auth.write)):
            def change(row, db):
                data = self.editable(row, 'approved'); check = self.inspect(row, db)
                self.guard_review(check, body)
                if date.fromisoformat(data['ends_on']) > self.today():
                    raise Conflict('额度期间尚未结束，请保留在办账户，不提前关账。')
                if not check['reconciliation_current']:
                    raise Conflict('请先逐项核对当前资料并保存余额核对记录，再关账。')
                if days(check['balance']['reserved_days']) != 0:
                    raise Conflict('还有已批准但尚未登记实际结果的占用，请核对实际结果或明确解除后再关账。')
                data['close_review'] = {'fingerprint': check['fingerprint'], 'balance': deepcopy(check['balance']),
                    'sources': deepcopy(check['sources']), **self.proof(row, body, identity['username'], db)}
                data['status'] = 'closed'
                data['history'].append(self.event('closed', identity['username'], body.note, receipt=deepcopy(data['close_review'])))
                return data
            return self.change(object_id, body, 'closed', identity, change)

        @router.post('/{object_id}/reopen', dependencies=[Depends(auth.write)])
        def reopen(object_id: str, body: EvidenceAction, identity=Depends(auth.write)):
            def change(row, db):
                data = self.editable(row, 'closed'); review = self.proof(row, body, identity['username'], db)
                data['status'] = 'approved'; data['reconciliation'] = None
                data['history'].append(self.event('reopened', identity['username'], body.note,
                    previous_receipt=deepcopy(data['close_review']), review=review))
                return data
            return self.change(object_id, body, 'reopened', identity, change)

        self.files.routes(router, auth)

    @staticmethod
    def label(value):
        return ' '.join(unicodedata.normalize('NFKC', value).casefold().split())

    def get(self, object_id, db=None):
        row = self.store.get(object_id, db)
        if row['kind'] != self.kind:
            raise Missing('没有找到该假额账户，请刷新后重新选择。')
        return row

    def employee(self, employee_id, db):
        return self.service.employment.employee(employee_id, db)

    def accounts(self, db):
        return [self.store.row(row) for row in db.execute('SELECT * FROM records WHERE kind=? ORDER BY id', (self.kind,))]

    def change(self, object_id, body, action, identity, callback):
        def operation(row, db):
            self.get(object_id, db)
            return callback(row, db)
        with self.lock:
            return self.store.change(object_id, body.version, 'leave-balance.' + action, body.key,
                [body.model_dump(mode='json'), identity['username']], office_access.wrap_change(operation,'leave-balance.'+action),guard=office_access.guard())

    @staticmethod
    def editable(row, *states):
        if row['data']['status'] not in states:
            raise Conflict('该账户当前不能这样修改；已关账的账户请先说明原因并重新办理。')
        return deepcopy(row['data'])

    def upload_guard(self, row, db):
        self.editable(row, 'draft', 'approved')

    def event(self, action, actor, note, **details):
        return {'action': action, 'actor': actor, 'on': self.today().isoformat(),
            'at': datetime.now(timezone.utc).isoformat(), 'note': note, **details}

    def proof(self, row, body, actor, db):
        refs = [str(ref) for ref in body.evidence_ids]
        if not set(refs) <= set(row['data']['originals']):
            raise Missing('所选依据不属于本假额账户，请上传本账户的实际依据。')
        self.files.check(row['id'], refs, db)
        person = self.employee(row['data']['employee_id'], db)
        return {'evidence_ids': refs, 'original_snapshots': [self.reference(self.files.read(row['id'], ref, db)[0]) for ref in refs],
            'employee_version': person['version'], 'reference': body.reference, 'note': body.note,
            'actor': actor, 'on': self.today().isoformat(), 'at': datetime.now(timezone.utc).isoformat()}

    @staticmethod
    def reference(meta):
        return {name: meta[name] for name in ('id', 'filename', 'mime', 'size', 'sha256')}

    def proof_problems(self, row, proof, person, db):
        try:
            if proof.get('employee_version') != person['version']:
                return ['员工资料已变化，请重新核对本账户依据及本人归属。']
            refs = proof['evidence_ids']
            if not refs or not set(refs) <= set(row['data']['originals']):
                raise ValueError()
            current = [self.reference(self.files.read(row['id'], ref, db)[0]) for ref in refs]
            if current != proof['original_snapshots']:
                raise ValueError()
        except (Missing, Conflict, KeyError, TypeError, ValueError):
            return ['额度或归属依据暂不可用，请保留旧记录并重新上传核对。']
        return []

    def source(self, request_id, employee_id, db):
        row = self.requests.get(request_id, db); data = row['data']
        if data['employee_id'] != employee_id or data['category'] != 'leave' or data['unit'] != 'days':
            raise Conflict('请选择本员工的请假天数记录；其他员工、加班和考勤更正不能归入本假额。')
        quantity = days(data.get('actual_quantity', data['quantity']) if data['status'] == 'recorded' else data['quantity'])
        if quantity <= 0:
            raise Conflict('请假数量不可用，请先核对原申请或实际结果。')
        originals = self.requests.files.metadata(row, db)
        if any('error' in original for original in originals):
            raise Conflict('请假原件暂不可用，请先核对该请假事项的原件。')
        policy = self.requests.policy_evidence.inspect(row, db)
        if policy and (policy['needs_recheck'] or self.requests.policy_evidence.blockers(policy,
            'actual' if data['status'] == 'recorded' else 'decision')):
            raise Conflict('请假制度或材料需要重新核对，请先完成原请假事项的依据核对。')
        stage = {'approved': 'reserved', 'recorded': 'used'}.get(data['status'])
        fingerprint = sha256(encoded({'record': row, 'originals': [self.reference(item) for item in originals],
            'policy': policy}).encode()).hexdigest()
        return {'record': row, 'quantity': quantity, 'stage': stage, 'fingerprint': fingerprint}

    def selected_source(self, row, body, db):
        source = self.source(str(body.request_id), row['data']['employee_id'], db)
        if source['record']['version'] != body.request_version:
            raise Conflict('请假记录已变化，请重新打开原申请核对当前数量和结果。')
        return source

    @staticmethod
    def overlaps(account, request):
        return account['starts_on'] <= request['ends_on'] and request['starts_on'] <= account['ends_on']

    @staticmethod
    def ledger(data, excluding=None):
        credit = sum((days(item['days']) for item in data['credits']), Decimal('0'))
        totals = {'used': Decimal('0'), 'reserved': Decimal('0')}
        for request_id, item in data['allocations'].items():
            if request_id != excluding and item['state'] == 'active':
                if item['stage'] not in totals or days(item['days']) <= 0:
                    raise Conflict('原归属记录不完整，请保留历史并核对。')
                totals[item['stage']] += days(item['days'])
        return credit, totals['used'], totals['reserved']

    def global_entries(self, request_id, db, exclude_account=None):
        entries = []
        for account in self.accounts(db):
            allocation = account['data']['allocations'].get(request_id)
            if account['id'] != exclude_account and allocation and allocation['state'] == 'active':
                entries.append({'account_id': account['id'], 'allocation': allocation})
        return entries

    def global_allocated(self, request_id, db, exclude_account=None):
        return sum((days(entry['allocation']['days']) for entry in self.global_entries(request_id, db, exclude_account)), Decimal('0'))

    def inspect(self, row, db):
        data = row['data']; person = self.employee(data['employee_id'], db)
        credit, used, reserved = self.ledger(data)
        issues, credit_problems, sources = [], [], []
        for item in data['credits']:
            credit_problems.extend(self.proof_problems(row, data['credit_reviews'].get(item['id'], item), person, db))
        issues.extend(credit_problems)
        if data['status'] == 'draft':
            issues.append('额度尚未人工批准，请补齐依据后确认额度。')
        if credit < used + reserved:
            issues.append('已用与占用超过登记额度，请核对原额度及归属，不使用当前余额。')
        ids = {request_id for group in ('allocations', 'exclusions') for request_id, item in data[group].items() if item['state'] == 'active'}
        for candidate in db.execute("SELECT * FROM records WHERE kind=? AND json_extract(data,'$.employee_id')=? ORDER BY id",
            (self.requests.kind, data['employee_id'])):
            candidate = self.store.row(candidate); source_data = candidate['data']
            if source_data['category'] == 'leave' and source_data['status'] in {'requested', 'approved', 'recorded'} and self.overlaps(data, source_data):
                ids.add(candidate['id'])
        for request_id in sorted(ids):
            allocation = data['allocations'].get(request_id); exclusion = data['exclusions'].get(request_id)
            active_allocation = allocation if allocation and allocation['state'] == 'active' else None
            active_exclusion = exclusion if exclusion and exclusion['state'] == 'active' else None
            entry = {'request_id': request_id, 'disposition': 'assigned' if active_allocation else 'excluded' if active_exclusion else 'unclassified', 'problems': []}
            try:
                source = self.source(request_id, data['employee_id'], db)
                entry.update(source_version=source['record']['version'], source_fingerprint=source['fingerprint'],
                    source=source['record'], quantity=text_days(source['quantity']), global_allocations=self.global_entries(request_id, db))
                old = active_allocation or active_exclusion
                if old:
                    entry['problems'].extend(self.proof_problems(row, old, person, db))
                    if old['source_fingerprint'] != source['fingerprint']:
                        entry['problems'].append('请假来源已变化，请重新核对原归属或排除依据。')
                else:
                    entry['problems'].append('请逐项选择该请假在本账户的归属，或登记本账户未计入的原因与依据。')
                if active_allocation:
                    if source['stage'] is None or active_allocation['stage'] != source['stage']:
                        entry['problems'].append('请假状态已变化，不自动转换或释放原占用，请明确重核或解除。')
                    if self.global_allocated(request_id, db) > source['quantity']:
                        entry['problems'].append('各账户归属合计超过当前请假数量，请逐项核对后调整。')
            except (Missing, Conflict, KeyError, TypeError, ValueError) as error:
                entry['problems'].append(str(error) if isinstance(error, (Missing, Conflict)) else '请假来源不完整，请保留历史并核对。')
            issues.extend(entry['problems']); sources.append(entry)
        issues = list(dict.fromkeys(issues)); credit_problems = list(dict.fromkeys(credit_problems))
        verified = not issues
        balance = {'approved_days': text_days(credit), 'used_days': text_days(used), 'reserved_days': text_days(reserved),
            'ledger_remaining_days': text_days(credit-used), 'remaining_days': text_days(credit-used) if verified else None,
            'available_days': text_days(credit-used-reserved) if verified else None, 'verified': verified}
        # Receipt, close/open status, own version and history do not invalidate
        # a newly saved reconciliation. Facts and global source attribution do.
        basis = {'account': {name: data[name] for name in ('code','employee_id','label','normalized_label','starts_on','ends_on','opening_days')},
            'credits': data['credits'], 'credit_reviews': data['credit_reviews'], 'allocations': data['allocations'],
            'exclusions': data['exclusions'], 'employee': person, 'sources': sources, 'issues': issues}
        fingerprint = sha256(encoded(basis).encode()).hexdigest()
        receipt = data['reconciliation']
        return {'record': row, 'originals': self.files.metadata(row, db), 'balance': balance,
            'fingerprint': fingerprint, 'sources': sources, 'issues': issues, 'credit_problems': credit_problems,
            'reconciliation_current': verified and isinstance(receipt, dict) and receipt.get('fingerprint') == fingerprint,
            'close_review_current': verified and data['status'] == 'closed' and isinstance(data['close_review'], dict) and data['close_review'].get('fingerprint') == fingerprint,
            'mutated': False, 'manual_entitlement_only': True, 'statutory_or_payroll_calculated': False}

    @staticmethod
    def guard_review(check, body):
        if body.fingerprint != check['fingerprint']:
            raise Conflict('核对期间资料已经变化，请重新打开账户逐项核对后保存。')
        if check['issues']:
            raise Conflict(check['issues'][0])

    def checks(self):
        result = []
        with self.lock, self.store.connect() as db:
            for row in self.accounts(db):
                check = self.inspect(row, db)
                if row['data']['status'] == 'closed' and check['close_review_current']:
                    continue
                if row['data']['status'] == 'approved' and check['reconciliation_current'] and row['data']['ends_on'] > self.today().isoformat():
                    continue
                result.append({'id':row['id'], 'source':'leave_balance', 'kind':'review',
                    'message':row['data']['label']+'：请打开请假额度，核对批准依据、逐笔归属和当前余额。'})
        return result

    def reminder_sources(self, db):
        sources = []
        for row in self.accounts(db):
            data = row['data']; check = self.inspect(row, db)
            person = self.employee(data['employee_id'], db)
            pending = {'approve':data['status']=='draft',
                'reconcile':data['status']=='approved' and not check['reconciliation_current'] or
                    data['status']=='closed' and not check['close_review_current'],
                'close':data['status']=='approved' and check['reconciliation_current']}
            cycle = sha256(encoded([row['version'],check['fingerprint']]).encode()).hexdigest()
            definitions = [{'key':'approve','title':'核对原件并确认请假额度'},
                {'key':'reconcile','title':'逐笔核对请假归属和当前余额'},
                {'key':'close','title':'核对期末结果并关账'}]
            steps = {definition['key']:{'due':data['starts_on'] if definition['key']=='approve' else data['ends_on'],
                'notify_on':data['ends_on'] if definition['key']=='close' else self.today().isoformat(),
                'status':'pending' if pending[definition['key']] else 'done','history':[],'cycle':cycle}
                for definition in definitions}
            sources.append({'id':row['id'],'data':{'title':person['data']['name']+' · '+data['label'],
                'status':'active' if any(pending.values()) else 'completed',
                'definition':{'steps':definitions},'steps':steps,'history':[]}})
        return sources

    def _insert(self, db, kind, data):
        object_id = str(uuid4())
        db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)',(object_id,kind,1,encoded(data)))
        self.store.event(db,object_id,'created',1)
        return self.store.get(object_id,db)

    def _replace(self, db, row, data, action):
        db.execute('UPDATE records SET version=?,data=? WHERE id=?',(row['version']+1,encoded(data),row['id']))
        self.store.event(db,row['id'],action,row['version']+1)
        return self.store.get(row['id'],db)


__all__ = ['LeaveBalances']
