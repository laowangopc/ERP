"""Account-bound business BFF. Reuses native facts, evidence, approvals and history."""
from copy import deepcopy
from datetime import date
from decimal import Decimal
from typing import Literal
from urllib.parse import quote, unquote
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Header
from fastapi.responses import Response
from pydantic import Field, ValidationError
from starlette.concurrency import run_in_threadpool

from core.contracts import Input
from core.erp_attribution import token
from core.erp_office_policy import OfficePolicy, OWNER_ACTIONS, actor_snapshot, owner, purchase_basis
from core.record_evidence import EvidenceUpload
from core.store import Conflict, Missing, encoded
from core.write_authority import protected_write

Kind = Literal['reimbursement', 'purchase']


class PurchaseCreate(Input):
    key: str = Field(min_length=8, max_length=128)
    code: str = Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$')
    title: str = Field(min_length=2, max_length=120)
    due: date
    note: str = Field(default='', max_length=500)
    synthetic: bool = Field(strict=True)


def redact_other_claims(value,can_read_other=None,*,allow_other=False):
    """Project each related claim by current object authority, including history.

    Global duplicate detection still reads its complete native basis. This only
    changes the returned projection; IDs and fingerprints remain usable for
    native concurrency checks, without granting access to private drafts.
    """
    if isinstance(value, list):
        return [redact_other_claims(item,can_read_other,allow_other=allow_other) for item in value]
    if not isinstance(value, dict):
        return value
    hidden = {'other': {'notice': '其他申请的详细资料请由审批人核对。'},
              'other_code': '其他申请', 'other_originals': [], 'other_amount': '请由审批人核对'}
    identifier=value.get('other_claim_id')
    if identifier is not None:allow_other=bool(can_read_other and can_read_other(str(identifier)))
    result={key:deepcopy(hidden[key]) if key in hidden and not allow_other else
        redact_other_claims(item,can_read_other,allow_other=allow_other) for key,item in value.items()}
    if identifier is not None:result['other_can_open']=allow_other
    return result


class ErpOffice:
    def __init__(self, erp, auth, *, finance, people):
        self.erp, self.auth, self.finance, self.people = erp, auth, finance, people
        self.policy = OfficePolicy(auth)
        self.lock = people.lock
        self.native = {'reimbursement': finance.reimbursements, 'purchase': people.purchases}
        if self.policy.active() and any(getattr(getattr(native,'office_policy',None),'auth',None) is not auth
                                        for native in self.native.values()):
            raise ValueError('platform business mode requires the account-bound native reimbursement/purchase overrides')
        self.router = APIRouter(prefix='/api/erp/office', dependencies=[Depends(auth.read)])
        router = self.router

        @router.get('/profile')
        def profile(identity=Depends(auth.read)):
            self.require()
            return {'display_name': identity['display_name'], 'roles': identity['roles'],
                    'can_create': 'BUSINESS_USER' in identity['roles'],
                    'can_review': 'REVIEWER' in identity['roles'],
                    'can_register': bool(set(identity['roles']) & {'ADMIN', 'OPERATOR'})}

        @router.get('/applications')
        def listing(request:Request,kind: Kind = 'reimbursement', q: str = Query(default='', max_length=160),
                    before: UUID | None = None, limit: int = Query(default=25, ge=1, le=100), identity=Depends(auth.read)):
            self.require()
            store = self.native[kind].store
            captured_roles=tuple(sorted(identity['roles']))
            scope, args = self.policy.read_scope(kind, identity)
            with self.lock, store.connect() as db:
                cursor = None
                if before:
                    saved = db.execute('SELECT rowid FROM records WHERE id=? AND ' + scope, [str(before), *args]).fetchone()
                    if saved is None:
                        raise HTTPException(404, '列表位置已失效，请重新查询。')
                    cursor = saved['rowid']
                where = scope
                if cursor is not None:
                    where += ' AND rowid<?'; args.append(cursor)
                if q.strip():
                    search = "coalesce(json_extract(data,'$.facts.code'),'')||' '||coalesce(json_extract(data,'$.facts.title'),'')||' '||coalesce(json_extract(data,'$.code'),'')||' '||coalesce(json_extract(data,'$.title'),'')"
                    where += ' AND instr(lower(' + search + '),lower(?))>0'; args.append(q.strip())
                rows = [store.row(row) for row in db.execute('SELECT * FROM records WHERE ' + where + ' ORDER BY rowid DESC LIMIT ?', [*args, limit + 1])]
                items = [self.summary(row, identity) for row in rows[:limit] if self.policy.visible(row, identity)]
            self.read_guard(request,identity,captured_roles)
            return {'kind': kind, 'items': items, 'next': rows[limit-1]['id'] if len(rows)>limit else None}

        @router.get('/{kind}/{record_id}')
        def detail(kind: Kind, record_id: UUID, request:Request,identity=Depends(auth.read)):
            self.require()
            roles=tuple(sorted(identity['roles']));result=self.detail(kind,str(record_id),identity)
            self.read_guard(request,identity,roles)
            return result

        from finance_operations.reimbursements import Create, Edit, Review, Approval, DuplicateReview, Settlement, Release
        from finance_operations.service import Action
        from people_domain.purchases import (Plan, Quote, Selection, Approval as PurchaseApproval, Order,
            Receipt, StockPosting, Return, ReceiptCorrection, Waive, PurchaseCommand, Unlink,Reference)
        from people_domain.order_changes import Proposal, Approval as ChangeApproval, Result, Withdrawal
        self.models = {
            'reimbursement': {'edit': Edit, 'submit': Review, 'approve': Approval, 'return': Action, 'cancel': Action,'review-budget':Action,
                'settle': Settlement, 'release': Release, 'close': Review, 'reopen': Action, 'review-duplicates': DuplicateReview},
            'purchase': {'plan': Plan, 'quotes': Quote, 'select': Selection, 'submit-review': PurchaseCommand,
                'return-review': PurchaseCommand, 'withdraw-review': PurchaseCommand, 'approve': PurchaseApproval,
                'order': Order, 'receive': Receipt, 'post-stock': StockPosting, 'return': Return,
                'correct-receipt': ReceiptCorrection, 'waive': Waive, 'finish': PurchaseCommand,
                'reopen': PurchaseCommand, 'cancel': PurchaseCommand, 'unlink': Unlink,
                'archive': PurchaseCommand, 'link':Reference, 'propose-order-change': Proposal, 'approve-order-change': ChangeApproval,
                'record-order-change': Result, 'withdraw-order-change': Withdrawal}}

        @router.post('/reimbursement')
        def create_reimbursement(body: Create, request: Request, identity=Depends(auth.write)):
            self.require()
            saved=protected_write(auth, self.lock, request, identity,
                lambda guard: finance.reimbursements.create(body, identity['username'], guard=guard, office_identity=identity))
            return self.safe_result(saved,identity)

        @router.post('/purchase')
        def create_purchase(body: PurchaseCreate, request: Request, identity=Depends(auth.write)):
            self.require()
            erp._check_mode(body.synthetic)
            if body.synthetic and not body.code.startswith('TEST-'):
                raise HTTPException(422, '测试采购编号请以 TEST- 开头。')
            def execute(guard):
                guarded = self.policy.guarded('purchase', None, 'create', identity, identity['username'], guard)
                def operation(db):
                    if db.execute('SELECT 1 FROM records WHERE dedupe=?', (body.code,)).fetchone():
                        raise Conflict('采购编号已存在，请查询原记录或使用新的编号。')
                    ref = str(uuid4())
                    data = body.model_dump(mode='json', exclude={'key', 'synthetic'})
                    data.update(category='purchase', status='requested', amount='0.00', employee_id=None, result=None,
                        originals=[], office_schema=1, office_owner=actor_snapshot(identity))
                    db.execute('INSERT INTO records VALUES(?,?,?,?,?)', (ref, 'purchase', 1, encoded(data), body.code))
                    people.admin.event(db, ref, 'created', 1)
                    return people.admin.get(ref, db)
                return people.admin.command(body.key, ['office.purchase.create', body.model_dump(mode='json'), identity['username']], operation, guard=guarded)
            return self.safe_result(protected_write(auth, self.lock, request, identity, execute),identity)

        def register(kind, action, model):
            @router.post('/'+kind+'/{record_id}/'+action)
            def change(record_id: UUID, body: model, request: Request, identity=Depends(auth.write)):
                self.require()
                saved=protected_write(auth, self.lock, request, identity,
                    lambda guard: self.native[kind].change(str(record_id), action, body, identity['username'],
                                                          guard=guard, office_identity=identity))
                return self.safe_result(saved,identity)
        for kind, actions in self.models.items():
            for action, model in actions.items():
                register(kind, action, model)

        @router.post('/{kind}/{record_id}/originals')
        async def upload(kind: Kind, record_id: UUID, request: Request, x_command_key: str = Header(),
                         x_record_version: int = Header(), x_file_name: str = Header(),
                         x_change_reason: str = Header(), identity=Depends(auth.write)):
            self.require()
            if request.headers.get('content-type') != 'application/octet-stream':
                raise HTTPException(415, '请选择文件后从原件入口上传。')
            try:
                body = EvidenceUpload(key=x_command_key, version=x_record_version,
                    filename=unquote(x_file_name, errors='strict'), reason=unquote(x_change_reason, errors='strict'))
            except (ValidationError, UnicodeError):
                raise HTTPException(422, '请核对文件名和上传说明。') from None
            raw = await request.body()
            def execute():
                files = self.native[kind].files
                with self.lock, files.store.connect() as db:
                    hint = files.owner(str(record_id), db)
                    self.policy.authority(kind,hint,'upload',identity)
                    self.policy.upload_state(hint)
                saved=protected_write(auth, self.lock, request, identity,
                    lambda guard: files.upload(str(record_id), body, raw, identity['username'],
                        guard=self.policy.guarded(kind, hint, 'upload', identity, identity['username'], guard)))
                return self.safe_result(saved,identity)
            return await run_in_threadpool(execute)

        @router.get('/{kind}/{record_id}/originals/{original_id}')
        def original(kind: Kind, record_id: UUID, original_id: UUID, request: Request, identity=Depends(auth.read)):
            self.require()
            files = self.native[kind].files
            with self.lock, files.store.connect() as db:
                row = files.owner(str(record_id), db)
                self.policy.read(row, identity)
                meta, raw = files.read(str(record_id), str(original_id), db)
            auth.read(request); self.policy.read(row, identity)
            return Response(raw, media_type=meta['mime'], headers={'Cache-Control':'no-store',
                'X-Content-Type-Options':'nosniff', 'Content-Disposition':"attachment; filename*=UTF-8''"+quote(meta['filename'],safe='')})

    def require(self):
        if not self.policy.active():
            raise HTTPException(403, '请先配置公司统一账号，再使用多人业务办理。')

    def read_guard(self,request,identity,roles):
        current=self.auth.read(request);self.policy.principal(identity)
        if current is not identity or request.state.sid!=identity['_sid']:
            raise HTTPException(401,'登录状态已改变，请重新打开业务页面。')
        if tuple(sorted(identity['roles']))!=roles:
            raise HTTPException(403,'账号权限已有变化，请重新打开业务页面。')

    def safe_result(self,row,identity):
        self.policy.read(row,identity)
        with self.finance.store.connect() as db:return self.project_related(row,identity,db)

    def project_related(self,value,identity,db):
        cache={}
        def readable(identifier):
            if identifier not in cache:
                try:
                    related=self.finance.store.get(identifier,db)
                    cache[identifier]=related['kind']=='reimbursement' and self.policy.visible(related,identity)
                except Missing:cache[identifier]=False
            return cache[identifier]
        return redact_other_claims(value,readable)

    def summary(self, row, identity):
        self.policy.read(row, identity)
        data = row['data']; facts = data.get('facts') or data
        if row['kind'] == 'reimbursement':
            amount = format(sum((Decimal(line['amount']) for line in facts['lines']), Decimal(0)), '.2f')
            submission = data.get('submission')
        else:
            amount = data['amount']; submission = (data.get('procurement') or {}).get('office_submission')
        display_status=data['status']
        if row['kind']=='purchase' and data['status']=='requested':
            display_status=('submitted' if submission and submission.get('state')=='submitted' and
                submission.get('basis')==purchase_basis(data) else 'returned' if submission and submission.get('state')=='returned' else 'draft')
        return {'id':row['id'], 'kind':row['kind'], 'version':row['version'], 'source_fingerprint':token(row),
                'code':facts['code'], 'title':facts['title'], 'status':data['status'], 'display_status':display_status, 'amount':amount,
                'owner':deepcopy(data['office_owner']), 'submitted':bool(submission),
                'is_owner':owner(row)==identity['username']}

    def detail(self, kind, record_id, identity):
        native = self.native[kind]
        with self.lock, native.store.connect() as db:
            row = native.files.owner(record_id, db)
            self.policy.read(row, identity)
            if kind == 'reimbursement':
                result = native.detail(row, db)
                if getattr(self,'business_core',None):result['budget_commitment']=self.business_core.expense_budget.public(row,identity,cash_net=result['net'])
                binding=db.execute("SELECT * FROM records WHERE kind='erp_expense_accrual' AND dedupe=? AND json_extract(data,'$.active')=1",
                    ('erp-expense-accrual:'+str(record_id),)).fetchone()
                if binding:
                    posted=native.store.row(binding)['data']
                    if posted.get('tenant_id')==identity['tenant_id']:
                        result['ledger_binding']={key:deepcopy(posted[key]) for key in ('document_id','document_code','journal_id','amount')}
                        result['ledger_binding']['can_open']=bool(set(identity['roles'])&{'ADMIN','OPERATOR','REVIEWER'})
            else:
                result = {'purchase':row, 'originals':native.files.metadata(row, db),
                    'totals':native.totals(row['data'].get('procurement')),
                    'current_order':native.current_order(row['data'].get('procurement')),
                    'reference_checks':native.reference_checks(row),
                    'finance':native.finance.summary(row,db) if native.finance and row['data'].get('procurement') else None}
            result['summary'] = self.summary(row, identity)
            permitted = []
            for action in self.models[kind]:
                try:
                    self.policy.authority(kind, row, action, identity)
                    permitted.append(action)
                except HTTPException:
                    pass
            result['permissions'] = {'actions':permitted, 'can_upload':'upload' in OWNER_ACTIONS[kind] and
                owner(row)==identity['username'] and 'BUSINESS_USER' in identity['roles'],
                'can_register':bool(set(identity['roles']) & {'ADMIN','OPERATOR'})}
            if result.get('ledger_binding'):
                result['permissions']['actions']=[action for action in permitted if action not in {'edit','return','cancel','reopen'}]
            try:
                self.policy.upload_state(row)
            except Conflict:
                result['permissions']['can_upload']=False
            if kind == 'purchase':
                sub = (row['data'].get('procurement') or {}).get('office_submission') or {}
                result['submission_current'] = sub.get('state')=='submitted' and sub.get('basis')==purchase_basis(row['data'])
            result=self.project_related(result,identity,db) if kind=='reimbursement' else result
            return result
