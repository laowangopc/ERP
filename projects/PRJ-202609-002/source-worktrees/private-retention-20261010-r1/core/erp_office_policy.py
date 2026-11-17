"""Business object authority, separate from platform account and role administration."""
from copy import deepcopy
from hashlib import sha256
from fastapi import HTTPException
from core.store import Conflict, encoded

REVIEW_ACTIONS = {
    'reimbursement': frozenset({'approve', 'return'}),
    'purchase': frozenset({'approve', 'return-review', 'approve-order-change', 'correct-receipt', 'waive'}),
}
FINANCE_ACTIONS = {'reimbursement': frozenset({'settle', 'release', 'close', 'reopen'}), 'purchase': frozenset()}
OWNER_ACTIONS = {
    'reimbursement': frozenset({'create', 'edit', 'upload', 'submit', 'cancel', 'review-duplicates'}),
    'purchase': frozenset({'create', 'upload', 'plan', 'quotes', 'select', 'submit-review', 'withdraw-review',
        'order', 'receive', 'post-stock', 'return', 'finish', 'reopen',
        'cancel', 'link', 'unlink', 'archive', 'propose-order-change', 'record-order-change', 'withdraw-order-change'}),
}


def actor_snapshot(identity):
    return {'actor': identity['username'], 'display_name': identity['display_name'],
            'tenant_id': identity['tenant_id'], 'roles': sorted(identity['roles'])}


def native_receipt_actor(identity):
    """Native receipt audit accepts 64 chars, while platform actors use 73.

    This full digest is only an audit representation. Ownership/authorization
    and no-self-approval always keep the original complete platform identity.
    The office event atomically records both representations, without rewriting
    any old native audit event or shortening the platform subject.
    """
    return sha256(encoded(['office-native-receipt-actor/1',identity['tenant_id'],identity['username']]).encode('utf-8')).hexdigest()


def owner(row):
    data = row['data']
    saved = data.get('office_owner')
    if (data.get('office_schema') != 1 or not isinstance(saved, dict) or
            not isinstance(saved.get('actor'), str) or not saved['actor'].startswith('platform:')):
        return None
    if row['kind'] == 'reimbursement' and saved['actor'] != data.get('created_by'):
        return None
    return saved['actor']


def purchase_basis(data):
    """Facts/evidence bound to approval; excludes mutable status and the approval itself."""
    p = data.get('procurement') or {}
    fields = {key: deepcopy(p.get(key)) for key in
              ('revision', 'purpose', 'budget', 'currency', 'lines', 'plans', 'quotes', 'selection', 'references')}
    return sha256(encoded({'code': data.get('code'), 'title': data.get('title'),
                           'originals': data.get('originals', []), 'procurement': fields}).encode()).hexdigest()


class OfficePolicy:
    def __init__(self, auth):
        self.auth = auth
        # Installed by account-scoped document intake only, never by a browser.
        self.receipt_scope = None
        self.contract_scope = None

    def active(self):
        return self.auth.identity_mode == 'platform'

    def principal(self,identity,actor=None):
        if (not identity or not identity.get('_sid') or self.auth.sessions.get(identity['_sid']) is not identity or
            identity.get('tenant_id') != self.auth.provider.tenant_id or
            (actor is not None and identity['username'] != actor)):
            raise HTTPException(403,'请使用本人统一账号重新登录后办理。')

    def catalog(self,identity,*,actor=None):
        if not self.active():return
        self.principal(identity,actor)
        if 'ADMIN' not in identity['roles']:
            raise HTTPException(403,'请由管理员维护公共库存目录。')

    def guarded_catalog(self,identity,actor,guard):
        if not self.active():return guard
        if guard is None:raise HTTPException(403,'请从公共库存目录页面提交本次操作。')
        def check():
            guard();self.catalog(identity,actor=actor)
        return check

    def finance(self, identity, *, actor=None, account_admin=False, row=None):
        if not self.active():
            return
        if (not identity or not identity.get('_sid') or self.auth.sessions.get(identity['_sid']) is not identity or
            identity.get('tenant_id') != self.auth.provider.tenant_id or
            (actor is not None and identity['username'] != actor)):
            raise HTTPException(403, '请使用本人统一账号重新登录后办理。')
        needed = {'ADMIN'} if account_admin else {'ADMIN','OPERATOR'}
        if not set(identity['roles']) & needed:
            raise HTTPException(403, '请由管理员维护财务账户。' if account_admin else '请由财务登记人员核对资金记录。')
        if row and row['data'].get('office_tenant_id',identity['tenant_id']) != identity['tenant_id']:
            raise HTTPException(403, '本记录不属于当前工作区，请返回列表重新选择。')

    def guarded_finance(self, identity, actor, guard, *, account_admin=False, row=None):
        if not self.active():
            return guard
        if guard is None:
            raise HTTPException(403, '请从财务登记页面提交本次操作。')
        def check():
            guard()
            self.finance(identity, actor=actor, account_admin=account_admin, row=row)
        return check

    def finance_purchase(self, row, identity, actor):
        if not self.active():
            return
        self.finance(identity, actor=actor)
        self.read(row,identity)
        approval=(row['data'].get('procurement') or {}).get('approval') or {}
        signed=approval.get('actor_identity') or {}
        if (approval.get('actor')==owner(row) or 'REVIEWER' not in signed.get('roles',[]) or
            signed.get('tenant_id')!=identity['tenant_id']):
            raise Conflict('采购尚未由其他审批人审核，请先核对审批记录。')

    def authority(self, kind, row, action, identity, *, actor=None):
        if not self.active():
            return
        if (not identity or not identity.get('_sid') or
                self.auth.sessions.get(identity['_sid']) is not identity or
                identity.get('tenant_id') != self.auth.provider.tenant_id or
                (actor is not None and actor != identity['username'])):
            raise HTTPException(403, '请使用本人统一账号重新登录后办理。')
        roles = set(identity['roles'])
        owned = owner(row) if row else None
        if row and (not owned or row['data']['office_owner'].get('tenant_id') != identity['tenant_id']):
            raise HTTPException(403, '原记录尚未分配经办人，请联系管理员核对，原历史仍保留。')
        if kind=='reimbursement' and action=='review-budget':
            if not row or not self.visible(row,identity) or not (roles&{'ADMIN','OPERATOR'} or 'BUSINESS_USER' in roles and owned==identity['username']):
                raise HTTPException(403,'请由本申请经办人或财务登记人员核对预算。')
            return
        if action in FINANCE_ACTIONS[kind]:
            if not roles & {'ADMIN', 'OPERATOR'}:
                raise HTTPException(403, '请由财务登记人员核对本次报销或更正。')
        elif action in REVIEW_ACTIONS[kind]:
            if 'REVIEWER' not in roles:
                raise HTTPException(403, '请由具有审批权限的账号审核。')
            if owned == identity['username']:
                raise HTTPException(403, '不能审批自己的申请，请交由其他审批人审核。')
            if kind == 'reimbursement':
                submitter = (row['data'].get('submission') or {}).get('actor')
            else:
                submitter = ((row['data'].get('procurement') or {}).get('office_submission') or {}).get('actor')
            if submitter == identity['username']:
                raise HTTPException(403, '不能审批本人提交的申请，请交由其他审批人审核。')
        elif action in OWNER_ACTIONS[kind]:
            if 'BUSINESS_USER' not in roles or (row and owned != identity['username']):
                raise HTTPException(403, '请由本申请的经办人办理。')
        else:
            raise HTTPException(403, '此操作尚未开放，请返回业务页面核对。')

    def guarded(self, kind, row, action, identity, actor, guard):
        if not self.active():
            return guard
        if guard is None:
            raise HTTPException(403, '请从业务办理页面提交本次操作。')
        def check():
            guard()
            # The hint is used only for immutable ownership/current-role checks,
            # never for state, version or facts. Native mutation checks its own DB row.
            self.authority(kind, row, action, identity, actor=actor)
        return check

    def visible(self, row, identity):
        if not self.active() or not identity or not owner(row):
            return False
        if row['data']['office_owner'].get('tenant_id') != identity.get('tenant_id'):
            return False
        roles = set(identity['roles'])
        if 'ADMIN' in roles or ('BUSINESS_USER' in roles and owner(row) == identity['username']):
            return True
        if not roles & {'REVIEWER', 'OPERATOR'}:
            return False
        data = row['data']
        if row['kind'] == 'reimbursement':
            return bool(data.get('submission'))
        return bool((data.get('procurement') or {}).get('office_submission'))

    def read_scope(self, kind, identity):
        """Bounded SQL prefilter; visible() remains the final object decision."""
        self.principal(identity)
        roles = set(identity['roles'])
        visibility, values = [], []
        if 'ADMIN' in roles:
            visibility.append('1=1')
        if 'BUSINESS_USER' in roles:
            visibility.append("json_extract(data,'$.office_owner.actor')=?")
            values.append(identity['username'])
        if roles & {'REVIEWER', 'OPERATOR'}:
            path = '$.submission' if kind == 'reimbursement' else '$.procurement.office_submission'
            visibility.append("json_type(data,'" + path + "')='object'")
        scope = ("kind=? AND json_extract(data,'$.office_schema')=1 AND "
                 "json_extract(data,'$.office_owner.tenant_id')=? AND (" +
                 (' OR '.join(visibility) or '0=1') + ')')
        return scope, [kind, identity['tenant_id'], *values]

    def read(self, row, identity):
        if not self.visible(row, identity):
            raise HTTPException(404, '未找到本人可查看的申请，请返回业务列表。')

    def claimant(self, facts, identity, row=None):
        if not self.active():
            return
        names = {identity['display_name']}
        if row:
            names.add(row['data']['office_owner']['display_name'])
        if facts.claimant_kind != 'self' or facts.employee_id is not None or facts.claimant not in names:
            raise HTTPException(403, '请使用本人账号提交本人报销。')
        for line in facts.lines:
            if line.receipt_id is not None and (self.receipt_scope is None or
                    not self.receipt_scope(str(line.receipt_id), identity, row)):
                raise HTTPException(403, '请先在本申请上传并核对票据，再选择本人可使用的票据。')

    def purchase_source(self,kind,identifier,identity,row=None):
        if not self.active():return
        self.principal(identity)
        if kind=='contract':
            authorization=self.contract_scope(str(identifier),identity,row) if self.contract_scope is not None else None
            required={'kind','grant_id','grant_version','release_id','source_fingerprint','tenant_id','grantee_actor'}
            if (not isinstance(authorization,dict) or not required<=set(authorization) or row is None or row.get('kind')!='purchase' or
                authorization.get('kind')!='contract-grant' or authorization.get('tenant_id')!=identity['tenant_id'] or authorization.get('grantee_actor')!=owner(row)):
                raise HTTPException(403,'本合同未提供给当前采购、已撤销或约定已变化，请联系管理员重新核对。')
            return {key:deepcopy(authorization[key]) for key in ('kind','grant_id','grant_version','release_id','source_fingerprint','tenant_id','grantee_actor')}
        if kind!='receipt':raise HTTPException(403,'请选择当前采购可用的发票或合同。')
        if self.receipt_scope is None or not self.receipt_scope(str(identifier),identity,row):
            raise HTTPException(403,'请从本人已上传并确认的发票中选择采购依据。')
        return {'kind':'owned-receipt','receipt_id':str(identifier),'tenant_id':identity['tenant_id'],'actor':identity['username']}

    def upload_state(self, row, db=None):
        if not self.active():
            return
        if row['kind']=='purchase' and (row['data'].get('procurement') or {}).get('financial_status')=='settled':
            raise Conflict('采购已完成财务核对，请先重开核对，再补充原件。')
        allowed = {'draft','returned'} if row['kind']=='reimbursement' else {'requested','ordered','receiving','received'}
        if row['data']['status'] not in allowed:
            raise Conflict('请先退回核对或重新办理，再补充原件；原批准和历史仍保留。')

    def cash_upload_state(self, row, db=None):
        if self.active() and row['data'].get('office_tenant_id',self.auth.provider.tenant_id)!=self.auth.provider.tenant_id:
            raise HTTPException(403, '本记录不属于当前工作区，请返回列表重新选择。')
        if self.active() and row['data']['status'] not in {'draft','void'}:
            raise Conflict('请先解除关联并更正作废，再补充资金原件，原记录仍保留。')

    def payment_ready(self, row):
        data = row['data']
        if data.get('office_reopened_pending_allocations'):
            raise Conflict('原付款归属尚未重新核对，请先解除旧归属，再重新提交和审批。')
        approval = data.get('approval') or {}
        if not approval or approval.get('actor') in {owner(row), (data.get('submission') or {}).get('actor')}:
            raise Conflict('请先由其他审批人审核通过，再登记报销。')
        snapshot = approval.get('actor_identity') or {}
        if 'REVIEWER' not in snapshot.get('roles', []) or snapshot.get('tenant_id') != data['office_owner']['tenant_id']:
            raise Conflict('原审批尚未绑定统一账号，请重新核对并审批。')
