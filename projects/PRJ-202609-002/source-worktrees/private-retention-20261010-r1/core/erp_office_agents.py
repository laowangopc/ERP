"""Four-domain entry over existing reference SOPs and private work items.

No professional-domain facts are copied or globally searched. Reference guides
are starting points, not effective company policy or completed business actions.
"""
from typing import Literal
from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import Field

from agents.workflow_guide import choose_focus
from core.contracts import Input
from core.erp_office_policy import owner
from core.store import Conflict, Missing
from core.workflow_catalog import catalog

Domain = Literal['finance', 'legal', 'people', 'admin']
DOMAINS = {
    'finance': {'name': '财务 Agent', 'purpose': '报销、票据核对、审批跟进与报告', 'native_entry': 'office'},
    'legal': {'name': '法务 Agent', 'purpose': '合同资料准备、审阅事项与履约跟进', 'native_entry': None},
    'people': {'name': '人事 Agent', 'purpose': '入职、任职变更、离职的资料准备与跟进', 'native_entry': None},
    'admin': {'name': '行政 Agent', 'purpose': '采购办理、资产来源和行政事项跟进', 'native_entry': 'purchase'},
}


class GuideQuestion(Input):
    question: str = Field(min_length=2, max_length=500)
    guide_code: str | None = Field(default=None, max_length=60)
    work_item_id: UUID | None = None


def guides(domain):
    return [{'code': row['definition']['code'], 'name': row['definition']['name'],
        'purpose': row['definition']['purpose'],
        'materials': [{'label': field['label'], 'kind': field['kind'], 'required': field['required']}
            for field in row['definition']['materials']],
        'steps': [{'title': step['title'], 'instructions': step['instructions']} for step in row['definition']['steps']]}
        for row in catalog() if row['domain'] == domain]


class OfficeAgents:
    def __init__(self, items):
        self.items, self.office = items, items.office
        auth = items.auth
        self.router = APIRouter(prefix='/api/erp/office/agents', dependencies=[Depends(auth.read)])

        @self.router.get('')
        def overview(request: Request, identity=Depends(auth.read)):
            check = items.reader(request, identity)
            result = [{**value, 'domain': domain, 'work_items': self.summary(domain, identity)['counts'],
                       'scope': '本人当前域及跨职能工作项；参考指南不读取专业台账'} for domain, value in DOMAINS.items()]
            check()
            return {'items': result, 'external_runtime_enabled': False}

        @self.router.get('/profile')
        def profile(request: Request, identity=Depends(auth.read)):
            """Expose current legal/admin function assignments without writes.

            The profile is only a routing hint for the business Agent.  It
            never grants a native legal or administrative operation and does
            not copy professional records, originals, or private facts.
            """
            check = items.reader(request, identity)
            functions = getattr(self.office, 'functions', None)
            domains = ('people', 'people_private', 'payroll', 'employee_finance', 'legal', 'admin')
            assignments = {}
            for domain in domains:
                assignments[domain] = {
                    'operator': bool(functions and functions.allows(identity, domain, 'operator')),
                    'reviewer': bool(functions and functions.allows(identity, domain, 'reviewer')),
                }
            result = {'assignments': assignments, 'mutated': False,
                'business_write_enabled': False, 'requires_human_confirmation': True,
                'scope': '当前账号当前租户的职能岗位状态；具体法务/行政原单仍回原业务工作台办理。'}
            check()
            return result

        @self.router.get('/{domain}')
        def detail(domain: Domain, request: Request, identity=Depends(auth.read)):
            check = items.reader(request, identity)
            summary = self.summary(domain, identity)
            check()
            return {**DOMAINS[domain], 'domain': domain, 'guides': guides(domain), **summary,
                'professional_boundary': ('可办理有权处理的业务，跟进流程、提醒并查看报告。' if domain in {'finance', 'admin'} else
                    '此入口提供准备指引和本人事项跟进。专业台账的多人办理将在后续接入；这里不替代专业审核。')}

        @self.router.get('/{domain}/business-summary')
        def business_summary(domain: Domain, request: Request, identity=Depends(auth.read)):
            check = items.reader(request, identity)
            result = self.business_summary(domain, identity)
            check()
            return result

        @self.router.get('/{domain}/attention')
        def attention(domain: Domain, request: Request, identity=Depends(auth.read)):
            """Return the bounded, read-only queue used by the Agent surface.

            The queue is materialized by the existing reminder runner.  This
            endpoint never scans, creates, closes, or edits reminders and it
            deliberately returns only the fields needed to open the original
            business page.  Business decisions and writes stay in the native
            workbench.
            """
            check = items.reader(request, identity)
            result = self.attention(domain, identity)
            check()
            return result

        @self.router.post('/{domain}/ask')
        def ask(domain: Domain, body: GuideQuestion, request: Request, identity=Depends(auth.write)):
            check = items.reader(request, identity)
            available = guides(domain); chosen = None
            if body.guide_code:
                chosen = next((row for row in available if row['code'] == body.guide_code), None)
                if chosen is None:raise Missing('请从当前职能的参考流程重新选择。')
            else:
                matched = [row for row in available if row['name'] in body.question]
                if len(matched) == 1:chosen = matched[0]
            work = None
            if body.work_item_id:
                row = items.load(str(body.work_item_id), identity)
                if owner(row) != identity['username'] or row['data']['domain'] not in {domain, 'shared'}:
                    raise Missing('未找到本职能的本人工作项。')
                work = items.present(row, identity)
            focus = choose_focus(body.question, None)
            if work and focus in {'progress', 'history', 'blockers'}:
                names = {'pending': '待处理', 'in_progress': '跟进中', 'waiting_approval': '等待原单审批',
                         'completed': '跟进完成', 'blocked': '受阻', 'cancelled': '已取消'}
                answer = '本人工作项“'+work['data']['title']+'”的跟进状态为'+names[work['data']['status']]+'。'
                if focus == 'history':answer += ' 已保留 '+str(len(work['data']['history']))+' 次修改前记录。'
                answer += ' 工作项状态不证明原单审批、付款或专业审核已经完成，请打开原事项核对。'
            elif chosen:
                if focus == 'missing':
                    labels = [field['label'] for field in chosen['materials'] if field['required']]
                    answer = '参考流程“'+chosen['name']+'”列出的准备材料为：'+('、'.join(labels) or '请按原业务台账核对阶段依据')+'。这是准备清单，尚未读取或判断你的原件是否齐全。'
                else:
                    step = chosen['steps'][0]
                    answer = '参考流程“'+chosen['name']+'”可先核对“'+step['title']+'”：'+step['instructions']+' 原单办理和专业结论仍需由相应权限人员核实。'
            else:
                answer = '请先选择一个本职能参考流程；也可选择本人工作项核对进度和历史。这里不会跨域查询合同或员工资料。'
            result = {'answer': answer, 'focus': focus, 'model_used': False, 'business_changed': False,
                'evidence': [{'kind': 'reference_guide', 'domain': domain, 'code': chosen['code'], 'name': chosen['name'],
                              'source': 'core.workflow_catalog.catalog'}] if chosen else [],
                'work_item': work, 'requires_human_confirmation': True}
            check()
            return result

    def scoped_people_checks(self, identity):
        tenant=identity['tenant_id'];people=self.office.people
        employee_ids={row['id'] for row in people.people.list('employee')
                      if row['data'].get('office_tenant_id')==tenant}
        employee_ids.update(row['data'].get('employee_id') for row in people.people.list('erp_employee_account')
                            if row['data'].get('tenant_id')==tenant and row['data'].get('active') and row['data'].get('employee_id'))
        return [item for item in people.people_checks() if item.get('id') in employee_ids]

    def scoped_people_lifecycle(self, identity):
        """Return bounded lifecycle counts without exposing employee rows to Agent summaries."""
        tenant=identity['tenant_id'];people=self.office.people
        bound_ids={row['data'].get('employee_id') for row in people.people.list('erp_employee_account')
                   if row['data'].get('tenant_id')==tenant and row['data'].get('active') and row['data'].get('employee_id')}
        rows=[row for row in people.people.list('employee') if row['data'].get('office_tenant_id')==tenant or row['id'] in bound_ids]
        checks=self.scoped_people_checks(identity)
        source_counts={source:sum(item.get('kind')==source for item in checks) for source in ('recruitment','leave_balance')}
        statuses={status:sum(row['data'].get('status')==status for row in rows)
                  for status in ('onboarding','active','offboarding','departed')}
        return {'employee_count':len(rows),'status_counts':statuses,
            'review_count':sum(item.get('kind')=='review' for item in checks),
            'due_count':sum(item.get('kind')=='due' for item in checks),
            'pending_count':len(checks),'blocked_assignment_count':sum('任职变更待核对' in item.get('message','') for item in checks),
            'recruitment_check_count':source_counts['recruitment'],'leave_balance_check_count':source_counts['leave_balance'],
            'basis':'按当前账号租户范围读取员工状态和既有材料、劳动合同、财务交接及任职变更核对结果；不返回员工明细、原件或可执行办理参数。'}

    def scoped_payroll_sources(self, identity):
        """Expose bounded native payroll-source counts without employee rows or amounts."""
        payroll=getattr(self.office.people,'payroll',None)
        if payroll is None:
            return {'available':False,'batch_count':0,'pending_count':0,'approved_count':0,
                'basis':'当前租户未连接原生工资批次来源。'}
        tenant=identity['tenant_id']
        try:
            rows=[row for row in payroll.list('payroll_preparation') if row['data'].get('office_tenant_id')==tenant]
        except (Conflict,Missing,ValueError,KeyError,TypeError):
            return {'available':False,'batch_count':0,'pending_count':0,'approved_count':0,
                'basis':'原生工资批次来源暂不可读取，请回工资工作台核对。'}
        return {'available':True,'batch_count':len(rows),
            'pending_count':sum(row['data'].get('status') in {'draft','pending','returned'} for row in rows),
            'approved_count':sum(row['data'].get('status')=='approved' for row in rows),
            'basis':'只返回当前租户原生工资批次数量和状态计数；员工明细、工资金额、原件和核准汇总仍受工资岗位权限控制。'}

    def scoped_admin_checks(self, identity):
        tenant=identity['tenant_id'];admin=self.office.people
        ids={row['id'] for row in admin.admin.list()
             if row['data'].get('office_tenant_id')==tenant or
             (row['data'].get('office_owner') or {}).get('tenant_id')==tenant}
        return [item for item in admin.admin_checks() if item.get('id') in ids]

    def scoped_admin_service_requests(self, identity):
        """Return tenant-bounded service-request status counts only."""
        tenant=identity['tenant_id'];admin=self.office.people
        rows=[row for row in admin.admin.list('service_request')
              if row['data'].get('office_tenant_id')==tenant or
              (row['data'].get('office_owner') or {}).get('tenant_id')==tenant]
        statuses={}
        for row in rows:
            status=row['data'].get('status','unknown')
            statuses[status]=statuses.get(status,0)+1
        return {'total_count':len(rows),
                'followup_count':sum(count for status,count in statuses.items()
                                     if status not in {'accepted','cancelled'}),
                'status_counts':statuses,
                'basis':'只返回当前租户报修与服务请求的状态计数；原件、描述、供应商、验收和写入仍在行政工作台核对。'}

    def summary(self, domain, identity):
        where, args = self.items.item_scope(identity)
        where += " AND json_extract(data,'$.office_owner.actor')=? AND json_extract(data,'$.domain') IN (?, 'shared')"
        args += [identity['username'], domain]
        with self.items.store.connect() as db:
            count = db.execute('SELECT count(*) FROM records WHERE '+where, args).fetchone()[0]
            if count > 5000:raise Conflict('本人工作项超过单次概览容量，请在工作项页面分页查询。')
            rows = db.execute("SELECT json_extract(data,'$.status') AS status,count(*) AS total FROM records WHERE "+where+
                              " GROUP BY json_extract(data,'$.status')", args).fetchall()
            ids = [row[0] for row in db.execute('SELECT id FROM records WHERE '+where+' ORDER BY rowid DESC LIMIT 25', args)]
        return {'counts': {row['status']: row['total'] for row in rows},
                'items': [self.items.present(self.items.load(identifier, identity), identity, history=False) for identifier in ids],
                'more_in_work_items': count > 25, 'scope': '本人工作项，含跨职能项；不汇总专业台账金额。'}

    @staticmethod
    def _attention_item(row):
        """Strip reminder internals before they cross the Agent boundary."""
        return {key: row.get(key) for key in (
            'reminder_id', 'title', 'case_title', 'status', 'level', 'due',
            'unread', 'trigger_reason', 'triggered_at', 'trigger_count',
            'next_action', 'source_type', 'requires_human_confirmation')}

    def attention(self, domain, identity, limit=25):
        """Expose current reminders without granting source or write access."""
        self.items.current(identity)
        if domain not in DOMAINS:
            raise Missing('没有找到该职能，请重新选择。')
        runner = getattr(getattr(self.items, 'workflow_service', None), 'reminders', None)
        if runner is None:
            return {'available': False, 'domain': domain, 'items': [], 'count': 0,
                'mutated': False, 'requires_human_confirmation': True,
                'message': '提醒服务尚未就绪，请回业务工作台查看。'}
        try:
            rows = runner.attention(domain, limit)
        except (Conflict, Missing, ValueError, KeyError, TypeError):
            return {'available': False, 'domain': domain, 'items': [], 'count': 0,
                'mutated': False, 'requires_human_confirmation': True,
                'message': '当前职能提醒暂不可读取，请回业务工作台核对。'}
        items = [self._attention_item(row) for row in rows]
        return {'available': True, 'domain': domain, 'items': items, 'count': len(items),
            'truncated': len(items) >= limit, 'mutated': False,
            'requires_human_confirmation': True,
            'scope': '当前账号已授权职能的提醒摘要；原单、原件、审批和办理写入仍在业务工作台完成。'}

    def business_summary(self, domain, identity):
        """Expose a bounded, read-only ERP projection to finance/admin agents."""
        unavailable = {
            'available': False, 'domain': domain, 'mode': 'deterministic-read-only',
            'mutated': False, 'requires_human_confirmation': True,
            'message': '当前职能的 ERP 汇总暂不可读取，请打开业务工作台核对原单。',
            'coverage': '只返回当前账套的汇总指标和待办数量，不返回原件、凭据或可执行写入参数。',
        }
        if domain == 'people':
            try:
                checks=self.scoped_people_checks(identity)
                lifecycle=self.scoped_people_lifecycle(identity)
                payroll_sources=self.scoped_payroll_sources(identity)
            except (Conflict, Missing, ValueError, KeyError, TypeError):
                return unavailable
            return {'available':True,'domain':'people','mode':'deterministic-read-only','mutated':False,
                'counts':{'pending_checks':len(checks),'review_checks':sum(x.get('kind')=='review' for x in checks),
                          'due_checks':sum(x.get('kind')=='due' for x in checks),
                          'employee_count':lifecycle['employee_count'],'onboarding_count':lifecycle['status_counts']['onboarding'],
                          'active_count':lifecycle['status_counts']['active'],'offboarding_count':lifecycle['status_counts']['offboarding'],
                          'departed_count':lifecycle['status_counts']['departed'],'blocked_assignment_count':lifecycle['blocked_assignment_count'],
                          'recruitment_check_count':lifecycle['recruitment_check_count'],'leave_balance_check_count':lifecycle['leave_balance_check_count'],
                          'payroll_batch_count':payroll_sources['batch_count'],'payroll_pending_count':payroll_sources['pending_count'],
                          'payroll_approved_count':payroll_sources['approved_count']},
                'lifecycle':lifecycle,
                'payroll_source':payroll_sources,
                'requires_human_confirmation':True,
                'coverage':'只返回人事当前账号范围内待核对和临近到期的数量，不返回员工明细、薪资原件或可执行写入参数。',
                'data_boundary':'摘要不代表任职、离职、工资或制度事项已经完成；具体记录和原件必须回人事工作台核对。'}
        if domain == 'legal':
            try:
                legal=getattr(getattr(self.office.people,'seals',None),'legal',None)
                if legal is None:return unavailable
                summary=legal.milestones.agent_summary()
                checks=legal.checks()
            except (Conflict,Missing,ValueError,KeyError,TypeError,AttributeError):
                return unavailable
            return {'available':True,'domain':'legal','mode':'deterministic-read-only','mutated':False,
                'counts':{'contract_count':summary.get('contract_count',0),'obligation_count':summary.get('obligation_count',0),
                          'problem_count':summary.get('problem_count',0),'review_checks':sum(x.get('kind')=='review' for x in checks),
                          'due_checks':sum(x.get('kind')=='due' for x in checks)},
                'legal_summary':{k:summary.get(k) for k in ('contract_status_counts','status_counts','kind_counts','due_buckets','amounts','coverage','data_boundary')},
                'requires_human_confirmation':True,
                'coverage':'只读取当前登记合同履约清单的数量、状态、到期分层和问题计数；不提供法律意见、付款授权或自动催办。',
                'data_boundary':'合同原文、签署依据、履约原件和法律判断仍回法务工作台核对。'}
        if domain == 'admin':
            # Administrative Agent reads stay in the native administrative
            # source boundary.  Do not reuse the finance projection here:
            # administrative staff need bounded follow-up counts, not
            # payable, bank or tax amounts from another function.
            try:
                checks = self.scoped_admin_checks(identity)
                service_requests = self.scoped_admin_service_requests(identity)
                attention = self.attention(domain, identity)
            except (Conflict, Missing, ValueError, KeyError, TypeError, AttributeError):
                return unavailable
            return {'available': True, 'domain': 'admin', 'mode': 'deterministic-read-only',
                'mutated': False,
                'counts': {'pending_checks': len(checks),
                    'review_checks': sum(item.get('kind') == 'review' for item in checks),
                    'due_checks': sum(item.get('kind') == 'due' for item in checks),
                    'reminder_count': attention.get('count', 0),
                    'service_request_count': service_requests['total_count'],
                    'service_request_followup_count': service_requests['followup_count']},
                'service_requests': service_requests,
                'attention': attention,
                'requires_human_confirmation': True,
                'coverage': '只返回当前租户行政原生资产、采购、会议、续期、文档和服务事项的待跟进数量与提醒摘要；不返回财务金额、原件或可执行写入参数。',
                'data_boundary': '行政原单、资产原件、会议资料和采购付款事实仍回原业务工作台核对。'}
        if domain not in {'finance', 'admin'}:
            return unavailable
        business = getattr(self.office, 'business_core', None)
        service = getattr(business, 'service', None) if business is not None else None
        if service is None:
            return unavailable
        finance = getattr(service, 'finance_service', None)
        try:
            today = finance.today().isoformat() if callable(getattr(finance, 'today', None)) else date.today().isoformat()
            raw = service.read({k: identity[k] for k in ('tenant_id', 'username', 'display_name', 'roles')},
                               'summary', date_from=today[:4] + '-01-01', date_to=today, filters={})
        except (Conflict, Missing, ValueError, KeyError, TypeError):
            return unavailable
        metrics = raw.get('metrics', {}) if isinstance(raw, dict) else {}
        bank = raw.get('bank_reconciliation', {}) if isinstance(raw, dict) else {}
        bank_metrics = bank.get('metrics', {}) if isinstance(bank, dict) else {}
        chain = raw.get('purchase_chain', {}) if isinstance(raw, dict) else {}
        purchase_source_integrity = raw.get('purchase_source_integrity', {}) if isinstance(raw, dict) else {}
        sales_chain = raw.get('sales_chain', {}) if isinstance(raw, dict) else {}
        sales_source_integrity = raw.get('sales_source_integrity', {}) if isinstance(raw, dict) else {}
        sales_reversal_integrity = raw.get('sales_reversal_integrity', {}) if isinstance(raw, dict) else {}
        finance_reversal_integrity = raw.get('finance_reversal_integrity', {}) if isinstance(raw, dict) else {}
        expense_chain = raw.get('expense_chain', {}) if isinstance(raw, dict) else {}
        expense_source_integrity = raw.get('expense_source_integrity', {}) if isinstance(raw, dict) else {}
        asset_chain = raw.get('asset_chain', {}) if isinstance(raw, dict) else {}
        asset_source_integrity = raw.get('asset_source_integrity', {}) if isinstance(raw, dict) else {}
        payroll_chain = raw.get('payroll_chain', {}) if isinstance(raw, dict) else {}
        service_chain = raw.get('service_chain', {}) if isinstance(raw, dict) else {}
        service_source_integrity = raw.get('service_source_integrity', {}) if isinstance(raw, dict) else {}
        budget_control = raw.get('budget_control', {}) if isinstance(raw, dict) else {}
        voucher_gl = raw.get('voucher_gl_integrity', {}) if isinstance(raw, dict) else {}
        inventory_valuation = raw.get('inventory_valuation_integrity', {}) if isinstance(raw, dict) else {}
        stock_correction_integrity = raw.get('stock_correction_integrity', {}) if isinstance(raw, dict) else {}
        employee_advance_chain = raw.get('employee_advance_chain', {}) if isinstance(raw, dict) else {}
        employee_advance_source_integrity = raw.get('employee_advance_source_integrity', {}) if isinstance(raw, dict) else {}
        employee_advance_application_problems = sum(bool(item.get('problems')) for item in employee_advance_source_integrity.get('items', []) if isinstance(item,dict) and item.get('kind')=='application') if isinstance(employee_advance_source_integrity,dict) and isinstance(employee_advance_source_integrity.get('items'),list) else 0
        financial_close_integrity = raw.get('financial_close_integrity', {}) if isinstance(raw, dict) else {}
        payroll_receipt_audit = raw.get('payroll_receipt_audit', {}) if isinstance(raw, dict) else {}
        supplier_refund_audit = raw.get('supplier_refund_audit', {}) if isinstance(raw, dict) else {}
        purchase_payment_integrity = raw.get('purchase_payment_integrity', {}) if isinstance(raw, dict) else {}
        purchase_reversal_integrity = raw.get('purchase_reversal_integrity', {}) if isinstance(raw, dict) else {}
        purchase_change_integrity = raw.get('purchase_change_integrity', {}) if isinstance(raw, dict) else {}
        purchase_settlement_integrity = raw.get('purchase_settlement_integrity', {}) if isinstance(raw, dict) else {}
        cash_link_audit = raw.get('cash_link_audit', {}) if isinstance(raw, dict) else {}
        grni = raw.get('grni_reconciliation', {}) if isinstance(raw, dict) else {}
        input_tax = raw.get('input_tax_reconciliation', {}) if isinstance(raw, dict) else {}
        output_tax = raw.get('output_tax_reconciliation', {}) if isinstance(raw, dict) else {}
        native_inventory = raw.get('native_inventory', {}) if isinstance(raw, dict) else {}
        native_purchases = raw.get('native_purchases', {}) if isinstance(raw, dict) else {}
        native_inventory_adjustments = raw.get('native_inventory_adjustments', []) if isinstance(raw, dict) else []
        supplier_settlement = raw.get('supplier_settlement', {}) if isinstance(raw, dict) else {}
        purchase_advances = raw.get('purchase_advances', []) if isinstance(raw, dict) and isinstance(raw.get('purchase_advances'), list) else []
        evidence = raw.get('bill_evidence', []) if isinstance(raw, dict) else []
        pending = raw.get('pending', {}) if isinstance(raw, dict) else {}
        attention = self.attention(domain, identity)
        native_admin_available=True;native_admin_checks=[]
        if domain=='admin':
            try:native_admin_checks=self.scoped_admin_checks(identity)
            except (Conflict, Missing, ValueError, KeyError, TypeError):native_admin_available=False
        payroll_receipt_unlinked=sum(item.get('receipt_unlinked_count',0) for item in raw.get('payroll',[]) if isinstance(item,dict)) if isinstance(raw.get('payroll'),list) else 0
        payroll_receipt_unavailable=sum(not item.get('receipt_source_available',False) for item in raw.get('payroll',[]) if isinstance(item,dict)) if isinstance(raw.get('payroll'),list) else 0
        purchase_items=chain.get('items',[]) if isinstance(chain,dict) and isinstance(chain.get('items'),list) else []
        purchase_date_order_problems=sum(len(item.get('date_order_problems',[])) for item in purchase_items if isinstance(item,dict))
        purchase_supplier_problems=sum(len(item.get('supplier_problems',[])) for item in purchase_items if isinstance(item,dict))
        purchase_supplier_profile_missing=sum(not any((item.get('supplier_profile') or {}).values()) for item in purchase_items if isinstance(item,dict))
        return {
            'available': True, 'domain': domain, 'mode': 'deterministic-read-only',
            'mutated': False, 'date_from': today[:4] + '-01-01', 'date_to': today,
            'metrics': {key: metrics.get(key, '0.00') for key in (
                'outstanding', 'refund_due', 'stock_value', 'payable_difference',
                'stock_difference', 'expense_outstanding', 'receivable_outstanding', 'purchase_chain_problems', 'sales_chain_problems', 'sales_source_integrity_problems', 'sales_reversal_integrity_problems', 'finance_reversal_integrity_problems', 'expense_chain_problems', 'expense_source_integrity_problems', 'asset_chain_problems', 'asset_source_integrity_problems', 'payroll_chain_problems', 'service_chain_problems', 'service_source_integrity_problems', 'budget_control_problems',
                'asset_repair_cost_pending', 'asset_repair_accrued', 'asset_repair_outstanding',
                'grni_control', 'grni_open', 'grni_difference', 'grni_problems',
                'input_tax_control', 'input_tax_expected', 'input_tax_difference', 'input_tax_problems',
                 'output_tax_control', 'output_tax_expected', 'output_tax_difference', 'output_tax_problems', 'voucher_gl_problems', 'inventory_valuation_problems', 'stock_correction_integrity_problems', 'purchase_chain_date_order_problems', 'purchase_chain_supplier_problems', 'purchase_budget_problems', 'purchase_supplier_profile_missing', 'purchase_source_integrity_problems', 'purchase_source_integrity_cross_period', 'purchase_reversal_cross_period', 'purchase_change_cross_period', 'purchase_payment_integrity_problems', 'purchase_reversal_integrity_problems', 'purchase_change_integrity_problems', 'purchase_settlement_integrity_problems', 'purchase_advance_count', 'purchase_advance_refund_total', 'purchase_advance_application_total', 'native_purchase_count', 'native_purchase_problems', 'native_purchase_unsettled', 'employee_advance_chain_problems', 'employee_advance_source_integrity_problems', 'employee_advance_application_problems', 'financial_close_problems', 'payroll_receipt_audit_problems', 'payroll_duplicate_reference_count', 'supplier_refund_audit_problems', 'cash_link_audit_problems')},
            'bank_reconciliation': {key: bank_metrics.get(key, '0.00') for key in (
                'matched', 'pending', 'unlinked', 'unscoped')},
            'purchase_chain': {
                'problem_count': chain.get('problem_count', 0) if isinstance(chain, dict) else 0,
                'date_order_problem_count': purchase_date_order_problems,
                'supplier_problem_count': purchase_supplier_problems,
                'budget_problem_count': metrics.get('purchase_budget_problems',0),
                'supplier_profile_missing_count': purchase_supplier_profile_missing,
                'items': purchase_items[:25],
                'basis': chain.get('basis', '') if isinstance(chain, dict) else '',
                'truncated': bool(isinstance(chain, dict) and isinstance(chain.get('items'), list)
                                and len(chain['items']) > 25),
            },
            'purchase_source_integrity': {
                'problem_count': purchase_source_integrity.get('problem_count', 0) if isinstance(purchase_source_integrity, dict) else 0,
                'cross_period_count': purchase_source_integrity.get('cross_period_count', 0) if isinstance(purchase_source_integrity, dict) else 0,
                'items': purchase_source_integrity.get('items', [])[:25] if isinstance(purchase_source_integrity, dict) and isinstance(purchase_source_integrity.get('items'), list) else [],
                'basis': purchase_source_integrity.get('basis', '') if isinstance(purchase_source_integrity, dict) else '',
                'truncated': bool(isinstance(purchase_source_integrity, dict) and isinstance(purchase_source_integrity.get('items'), list)
                                and len(purchase_source_integrity['items']) > 25),
            },
            'sales_chain': {
                'problem_count': sales_chain.get('problem_count', 0) if isinstance(sales_chain, dict) else 0,
                'items': sales_chain.get('items', [])[:25] if isinstance(sales_chain, dict) and isinstance(sales_chain.get('items'), list) else [],
                'basis': sales_chain.get('basis', '') if isinstance(sales_chain, dict) else '',
                'truncated': bool(isinstance(sales_chain, dict) and isinstance(sales_chain.get('items'), list)
                                and len(sales_chain['items']) > 25),
            },
            'sales_source_integrity': {
                'problem_count': sales_source_integrity.get('problem_count', 0) if isinstance(sales_source_integrity, dict) else 0,
                'items': sales_source_integrity.get('items', [])[:25] if isinstance(sales_source_integrity, dict) and isinstance(sales_source_integrity.get('items'), list) else [],
                'basis': sales_source_integrity.get('basis', '') if isinstance(sales_source_integrity, dict) else '',
                'truncated': bool(isinstance(sales_source_integrity, dict) and isinstance(sales_source_integrity.get('items'), list)
                                and len(sales_source_integrity['items']) > 25),
            },
            'sales_reversal_integrity': {
                'problem_count': sales_reversal_integrity.get('problem_count', 0) if isinstance(sales_reversal_integrity, dict) else 0,
                'items': sales_reversal_integrity.get('items', [])[:25] if isinstance(sales_reversal_integrity, dict) and isinstance(sales_reversal_integrity.get('items'), list) else [],
                'basis': sales_reversal_integrity.get('basis', '') if isinstance(sales_reversal_integrity, dict) else '',
                'truncated': bool(isinstance(sales_reversal_integrity, dict) and isinstance(sales_reversal_integrity.get('items'), list)
                                and len(sales_reversal_integrity['items']) > 25),
            },
            'finance_reversal_integrity': {
                'problem_count': finance_reversal_integrity.get('problem_count', 0) if isinstance(finance_reversal_integrity, dict) else 0,
                'items': finance_reversal_integrity.get('items', [])[:25] if isinstance(finance_reversal_integrity, dict) and isinstance(finance_reversal_integrity.get('items'), list) else [],
                'basis': finance_reversal_integrity.get('basis', '') if isinstance(finance_reversal_integrity, dict) else '',
                'truncated': bool(isinstance(finance_reversal_integrity, dict) and isinstance(finance_reversal_integrity.get('items'), list)
                                and len(finance_reversal_integrity['items']) > 25),
            },
            'employee_advance_source_integrity': {
                'problem_count': employee_advance_source_integrity.get('problem_count', 0) if isinstance(employee_advance_source_integrity, dict) else 0,
                'application_problem_count': employee_advance_application_problems,
                'items': employee_advance_source_integrity.get('items', [])[:25] if isinstance(employee_advance_source_integrity, dict) and isinstance(employee_advance_source_integrity.get('items'), list) else [],
                'basis': employee_advance_source_integrity.get('basis', '') if isinstance(employee_advance_source_integrity, dict) else '',
                'truncated': bool(isinstance(employee_advance_source_integrity, dict) and isinstance(employee_advance_source_integrity.get('items'), list)
                                and len(employee_advance_source_integrity['items']) > 25),
            },
            'expense_chain': {
                'problem_count': expense_chain.get('problem_count', 0) if isinstance(expense_chain, dict) else 0,
                'items': expense_chain.get('items', [])[:25] if isinstance(expense_chain, dict) and isinstance(expense_chain.get('items'), list) else [],
                'basis': expense_chain.get('basis', '') if isinstance(expense_chain, dict) else '',
                'truncated': bool(isinstance(expense_chain, dict) and isinstance(expense_chain.get('items'), list)
                                and len(expense_chain['items']) > 25),
            },
            'expense_source_integrity': {
                'problem_count': expense_source_integrity.get('problem_count', 0) if isinstance(expense_source_integrity, dict) else 0,
                'items': expense_source_integrity.get('items', [])[:25] if isinstance(expense_source_integrity, dict) and isinstance(expense_source_integrity.get('items'), list) else [],
                'basis': expense_source_integrity.get('basis', '') if isinstance(expense_source_integrity, dict) else '',
                'truncated': bool(isinstance(expense_source_integrity, dict) and isinstance(expense_source_integrity.get('items'), list)
                                and len(expense_source_integrity['items']) > 25),
            },
            'asset_chain': {
                'problem_count': asset_chain.get('problem_count', 0) if isinstance(asset_chain, dict) else 0,
                'items': asset_chain.get('items', [])[:25] if isinstance(asset_chain, dict) and isinstance(asset_chain.get('items'), list) else [],
                'basis': asset_chain.get('basis', '') if isinstance(asset_chain, dict) else '',
                'truncated': bool(isinstance(asset_chain, dict) and isinstance(asset_chain.get('items'), list)
                                and len(asset_chain['items']) > 25),
            },
            'asset_source_integrity': {
                'problem_count': asset_source_integrity.get('problem_count', 0) if isinstance(asset_source_integrity, dict) else 0,
                'items': asset_source_integrity.get('items', [])[:25] if isinstance(asset_source_integrity, dict) and isinstance(asset_source_integrity.get('items'), list) else [],
                'basis': asset_source_integrity.get('basis', '') if isinstance(asset_source_integrity, dict) else '',
                'truncated': bool(isinstance(asset_source_integrity, dict) and isinstance(asset_source_integrity.get('items'), list)
                                and len(asset_source_integrity['items']) > 25),
            },
            'payroll_chain': {
                'problem_count': payroll_chain.get('problem_count', 0) if isinstance(payroll_chain, dict) else 0,
                'items': payroll_chain.get('items', [])[:25] if isinstance(payroll_chain, dict) and isinstance(payroll_chain.get('items'), list) else [],
                'duplicate_reference_count': payroll_chain.get('duplicate_reference_count', 0) if isinstance(payroll_chain, dict) else 0,
                'duplicate_reference_groups': payroll_chain.get('duplicate_reference_groups', [])[:25] if isinstance(payroll_chain, dict) and isinstance(payroll_chain.get('duplicate_reference_groups'), list) else [],
                'basis': payroll_chain.get('basis', '') if isinstance(payroll_chain, dict) else '',
                'truncated': bool(isinstance(payroll_chain, dict) and isinstance(payroll_chain.get('items'), list)
                                and len(payroll_chain['items']) > 25),
            },
            'service_chain': {
                'problem_count': service_chain.get('problem_count', 0) if isinstance(service_chain, dict) else 0,
                'items': service_chain.get('items', [])[:25] if isinstance(service_chain, dict) and isinstance(service_chain.get('items'), list) else [],
                'basis': service_chain.get('basis', '') if isinstance(service_chain, dict) else '',
                'truncated': bool(isinstance(service_chain, dict) and isinstance(service_chain.get('items'), list)
                                and len(service_chain['items']) > 25),
            },
            'service_source_integrity': {
                'problem_count': service_source_integrity.get('problem_count', 0) if isinstance(service_source_integrity, dict) else 0,
                'items': service_source_integrity.get('items', [])[:25] if isinstance(service_source_integrity, dict) and isinstance(service_source_integrity.get('items'), list) else [],
                'basis': service_source_integrity.get('basis', '') if isinstance(service_source_integrity, dict) else '',
                'truncated': bool(isinstance(service_source_integrity, dict) and isinstance(service_source_integrity.get('items'), list)
                                and len(service_source_integrity['items']) > 25),
            },
            'budget_control': {
                'problem_count': budget_control.get('problem_count', 0) if isinstance(budget_control, dict) else 0,
                'items': budget_control.get('items', [])[:25] if isinstance(budget_control, dict) and isinstance(budget_control.get('items'), list) else [],
                'basis': budget_control.get('basis', '') if isinstance(budget_control, dict) else '',
                'truncated': bool(isinstance(budget_control, dict) and isinstance(budget_control.get('items'), list)
                                and len(budget_control['items']) > 25),
            },
            'voucher_gl_integrity': {
                'problem_count': voucher_gl.get('problem_count', 0) if isinstance(voucher_gl, dict) else 0,
                'items': voucher_gl.get('items', [])[:25] if isinstance(voucher_gl, dict) and isinstance(voucher_gl.get('items'), list) else [],
                'basis': voucher_gl.get('basis', '') if isinstance(voucher_gl, dict) else '',
                'truncated': bool(isinstance(voucher_gl, dict) and isinstance(voucher_gl.get('items'), list)
                                and len(voucher_gl['items']) > 25),
            },
            'inventory_valuation_integrity': {
                'problem_count': inventory_valuation.get('problem_count', 0) if isinstance(inventory_valuation, dict) else 0,
                'movement_count': inventory_valuation.get('movement_count', 0) if isinstance(inventory_valuation, dict) else 0,
                'items': inventory_valuation.get('items', [])[:25] if isinstance(inventory_valuation, dict) and isinstance(inventory_valuation.get('items'), list) else [],
                'basis': inventory_valuation.get('basis', '') if isinstance(inventory_valuation, dict) else '',
                'truncated': bool(isinstance(inventory_valuation, dict) and isinstance(inventory_valuation.get('items'), list)
                                and len(inventory_valuation['items']) > 25),
            },
            'stock_correction_integrity': {
                'problem_count': stock_correction_integrity.get('problem_count', 0) if isinstance(stock_correction_integrity, dict) else 0,
                'items': stock_correction_integrity.get('items', [])[:25] if isinstance(stock_correction_integrity, dict) and isinstance(stock_correction_integrity.get('items'), list) else [],
                'basis': stock_correction_integrity.get('basis', '') if isinstance(stock_correction_integrity, dict) else '',
                'truncated': bool(isinstance(stock_correction_integrity, dict) and isinstance(stock_correction_integrity.get('items'), list)
                                and len(stock_correction_integrity['items']) > 25),
            },
            'employee_advance_chain': {
                'available': bool(employee_advance_chain.get('available')) if isinstance(employee_advance_chain, dict) else False,
                'problem_count': employee_advance_chain.get('problem_count', 0) if isinstance(employee_advance_chain, dict) else 0,
                'items': employee_advance_chain.get('items', [])[:25] if isinstance(employee_advance_chain, dict) and isinstance(employee_advance_chain.get('items'), list) else [],
                'unmapped': employee_advance_chain.get('unmapped', [])[:25] if isinstance(employee_advance_chain, dict) and isinstance(employee_advance_chain.get('unmapped'), list) else [],
                'basis': employee_advance_chain.get('basis', '') if isinstance(employee_advance_chain, dict) else '',
                'truncated': bool(isinstance(employee_advance_chain, dict) and isinstance(employee_advance_chain.get('items'), list)
                                and len(employee_advance_chain['items']) > 25),
            },
            'financial_close_integrity': {
                'problem_count': financial_close_integrity.get('problem_count', 0) if isinstance(financial_close_integrity, dict) else 0,
                'problems': financial_close_integrity.get('problems', [])[:25] if isinstance(financial_close_integrity, dict) and isinstance(financial_close_integrity.get('problems'), list) else [],
                'trial_balanced': financial_close_integrity.get('trial_balanced', False) if isinstance(financial_close_integrity, dict) else False,
                'statement_difference': financial_close_integrity.get('statement_difference', '0.00') if isinstance(financial_close_integrity, dict) else '0.00',
                'period_ready': financial_close_integrity.get('period_ready', False) if isinstance(financial_close_integrity, dict) else False,
                'period_pending_count': financial_close_integrity.get('period_pending_count', 0) if isinstance(financial_close_integrity, dict) else 0,
                'profit_close_count': financial_close_integrity.get('profit_close_count', 0) if isinstance(financial_close_integrity, dict) else 0,
                'basis': financial_close_integrity.get('basis', '') if isinstance(financial_close_integrity, dict) else '',
            },
            'payroll_receipt_audit': {
                'problem_count': payroll_receipt_audit.get('problem_count', 0) if isinstance(payroll_receipt_audit, dict) else 0,
                'items': payroll_receipt_audit.get('items', [])[:25] if isinstance(payroll_receipt_audit, dict) and isinstance(payroll_receipt_audit.get('items'), list) else [],
                'basis': payroll_receipt_audit.get('basis', '') if isinstance(payroll_receipt_audit, dict) else '',
                'truncated': bool(isinstance(payroll_receipt_audit, dict) and isinstance(payroll_receipt_audit.get('items'), list)
                                and len(payroll_receipt_audit['items']) > 25),
            },
            'supplier_refund_audit': {
                'problem_count': supplier_refund_audit.get('problem_count', 0) if isinstance(supplier_refund_audit, dict) else 0,
                'items': supplier_refund_audit.get('items', [])[:25] if isinstance(supplier_refund_audit, dict) and isinstance(supplier_refund_audit.get('items'), list) else [],
                'basis': supplier_refund_audit.get('basis', '') if isinstance(supplier_refund_audit, dict) else '',
                'truncated': bool(isinstance(supplier_refund_audit, dict) and isinstance(supplier_refund_audit.get('items'), list)
                                and len(supplier_refund_audit['items']) > 25),
            },
            'cash_link_audit': {
                'problem_count': cash_link_audit.get('problem_count', 0) if isinstance(cash_link_audit, dict) else 0,
                'items': cash_link_audit.get('items', [])[:25] if isinstance(cash_link_audit, dict) and isinstance(cash_link_audit.get('items'), list) else [],
                'basis': cash_link_audit.get('basis', '') if isinstance(cash_link_audit, dict) else '',
                'truncated': bool(isinstance(cash_link_audit, dict) and isinstance(cash_link_audit.get('items'), list)
                                and len(cash_link_audit['items']) > 25),
            },
            'purchase_payment_integrity': {
                'problem_count': purchase_payment_integrity.get('problem_count', 0) if isinstance(purchase_payment_integrity, dict) else 0,
                'items': purchase_payment_integrity.get('items', [])[:25] if isinstance(purchase_payment_integrity, dict) and isinstance(purchase_payment_integrity.get('items'), list) else [],
                'totals': purchase_payment_integrity.get('totals', {}) if isinstance(purchase_payment_integrity, dict) else {},
                'basis': purchase_payment_integrity.get('basis', '') if isinstance(purchase_payment_integrity, dict) else '',
                'truncated': bool(isinstance(purchase_payment_integrity, dict) and isinstance(purchase_payment_integrity.get('items'), list)
                                and len(purchase_payment_integrity['items']) > 25),
            },
             'purchase_advances': {
                 'items': purchase_advances[:25],
                 'truncated': len(purchase_advances) > 25,
                 'basis': '按截止日读取原采购预付、预付核销、预付退款、银行凭据、ERP 原资金关联和总账凭证；不新增资金事实。',
             },
            'purchase_reversal_integrity': {
                'problem_count': purchase_reversal_integrity.get('problem_count', 0) if isinstance(purchase_reversal_integrity, dict) else 0,
                'items': purchase_reversal_integrity.get('items', [])[:25] if isinstance(purchase_reversal_integrity, dict) and isinstance(purchase_reversal_integrity.get('items'), list) else [],
                'basis': purchase_reversal_integrity.get('basis', '') if isinstance(purchase_reversal_integrity, dict) else '',
                'truncated': bool(isinstance(purchase_reversal_integrity, dict) and isinstance(purchase_reversal_integrity.get('items'), list)
                                and len(purchase_reversal_integrity['items']) > 25),
            },
            'purchase_change_integrity': {
                'problem_count': purchase_change_integrity.get('problem_count', 0) if isinstance(purchase_change_integrity, dict) else 0,
                'items': purchase_change_integrity.get('items', [])[:25] if isinstance(purchase_change_integrity, dict) and isinstance(purchase_change_integrity.get('items'), list) else [],
                'basis': purchase_change_integrity.get('basis', '') if isinstance(purchase_change_integrity, dict) else '',
                'truncated': bool(isinstance(purchase_change_integrity, dict) and isinstance(purchase_change_integrity.get('items'), list)
                                and len(purchase_change_integrity['items']) > 25),
            },
            'purchase_settlement_integrity': {
                'problem_count': purchase_settlement_integrity.get('problem_count', 0) if isinstance(purchase_settlement_integrity, dict) else 0,
                'items': purchase_settlement_integrity.get('items', [])[:25] if isinstance(purchase_settlement_integrity, dict) and isinstance(purchase_settlement_integrity.get('items'), list) else [],
                'totals': purchase_settlement_integrity.get('totals', {}) if isinstance(purchase_settlement_integrity, dict) else {},
                'basis': purchase_settlement_integrity.get('basis', '') if isinstance(purchase_settlement_integrity, dict) else '',
                'truncated': bool(isinstance(purchase_settlement_integrity, dict) and isinstance(purchase_settlement_integrity.get('items'), list)
                                and len(purchase_settlement_integrity['items']) > 25),
            },
            'grni_reconciliation': {
                'totals': grni.get('totals', {}) if isinstance(grni, dict) else {},
                'items': grni.get('items', [])[:25] if isinstance(grni, dict) and isinstance(grni.get('items'), list) else [],
                'basis': grni.get('basis', '') if isinstance(grni, dict) else '',
                'truncated': bool(isinstance(grni, dict) and isinstance(grni.get('items'), list)
                                  and len(grni['items']) > 25),
            },
            'input_tax_reconciliation': {
                'totals': input_tax.get('totals', {}) if isinstance(input_tax, dict) else {},
                'items': input_tax.get('items', [])[:25] if isinstance(input_tax, dict) and isinstance(input_tax.get('items'), list) else [],
                'problems': input_tax.get('problems', [])[:25] if isinstance(input_tax, dict) and isinstance(input_tax.get('problems'), list) else [],
                'basis': input_tax.get('basis', '') if isinstance(input_tax, dict) else '',
                'truncated': bool(isinstance(input_tax, dict) and isinstance(input_tax.get('items'), list)
                                  and len(input_tax['items']) > 25),
            },
            'output_tax_reconciliation': {
                'totals': output_tax.get('totals', {}) if isinstance(output_tax, dict) else {},
                'items': output_tax.get('items', [])[:25] if isinstance(output_tax, dict) and isinstance(output_tax.get('items'), list) else [],
                'problems': output_tax.get('problems', [])[:25] if isinstance(output_tax, dict) and isinstance(output_tax.get('problems'), list) else [],
                'basis': output_tax.get('basis', '') if isinstance(output_tax, dict) else '',
                'truncated': bool(isinstance(output_tax, dict) and isinstance(output_tax.get('items'), list)
                                  and len(output_tax['items']) > 25),
            },
            'supplier_settlement': {
                'items': [{k:v for k,v in item.items() if k!='bill_ids'} for item in supplier_settlement.get('items', [])[:25]] if isinstance(supplier_settlement, dict) and isinstance(supplier_settlement.get('items'), list) else [],
                'basis': supplier_settlement.get('basis', '') if isinstance(supplier_settlement, dict) else '',
                'truncated': bool(isinstance(supplier_settlement, dict) and isinstance(supplier_settlement.get('items'), list)
                                  and len(supplier_settlement['items']) > 25),
            },
            'native_inventory': {
                'available': bool(native_inventory.get('available')) if isinstance(native_inventory, dict) else False,
                'items': native_inventory.get('items', [])[:25] if isinstance(native_inventory, dict) and isinstance(native_inventory.get('items'), list) else [],
                'basis': native_inventory.get('basis', '') if isinstance(native_inventory, dict) else '',
                'truncated': bool(isinstance(native_inventory, dict) and isinstance(native_inventory.get('items'), list)
                                  and len(native_inventory['items']) > 25),
            },
            'native_purchases': {
                'available': bool(native_purchases.get('available')) if isinstance(native_purchases, dict) else False,
                'filter_supported': bool(native_purchases.get('filter_supported')) if isinstance(native_purchases, dict) else False,
                'items': native_purchases.get('items', [])[:25] if isinstance(native_purchases, dict) and isinstance(native_purchases.get('items'), list) else [],
                'problem_count': native_purchases.get('problem_count', 0) if isinstance(native_purchases, dict) else 0,
                'totals': native_purchases.get('totals', {}) if isinstance(native_purchases, dict) else {},
                'basis': native_purchases.get('basis', '') if isinstance(native_purchases, dict) else '',
                'truncated': bool(isinstance(native_purchases, dict) and isinstance(native_purchases.get('items'), list)
                                  and len(native_purchases['items']) > 25),
            },
            'counts': {
                'payables': len(raw.get('payables', [])) if isinstance(raw.get('payables'), list) else 0,
                'stock_lots': len(raw.get('stock', [])) if isinstance(raw.get('stock'), list) else 0,
                'bill_evidence_missing': sum(not item.get('ready') for item in evidence if isinstance(item, dict)),
                'asset_repair_records': metrics.get('asset_repair_records', 0),
                'asset_repair_accruals': len(raw.get('repair_accruals', [])) if isinstance(raw.get('repair_accruals'), list) else 0,
                'asset_inventory_batches': metrics.get('asset_inventory_batches', 0),
                'asset_inventory_open': metrics.get('asset_inventory_open', 0),
                'asset_inventory_unresolved': metrics.get('asset_inventory_unresolved', 0),
                'native_inventory_items': len(native_inventory.get('items', [])) if isinstance(native_inventory, dict) and isinstance(native_inventory.get('items'), list) else 0,
                'native_inventory_pending_counts': native_inventory.get('pending_count', 0) if isinstance(native_inventory, dict) else 0,
                'native_inventory_low_stock': native_inventory.get('low_stock_count', 0) if isinstance(native_inventory, dict) else 0,
                'native_inventory_adjustment_pending': native_inventory.get('adjustment_pending_count', 0) if isinstance(native_inventory, dict) else 0,
                'native_inventory_adjustments': len(native_inventory_adjustments) if isinstance(native_inventory_adjustments, list) else 0,
                'native_inventory_source_available': bool(native_inventory.get('available')) if isinstance(native_inventory, dict) else False,
                 'native_purchase_items': len(native_purchases.get('items', [])) if isinstance(native_purchases, dict) and isinstance(native_purchases.get('items'), list) else 0,
                 'native_purchase_problems': native_purchases.get('problem_count', 0) if isinstance(native_purchases, dict) else 0,
                 'native_purchase_source_available': bool(native_purchases.get('available')) if isinstance(native_purchases, dict) else False,
                'supplier_settlement_suppliers': len(supplier_settlement.get('items', [])) if isinstance(supplier_settlement, dict) and isinstance(supplier_settlement.get('items'), list) else 0,
                'sales_chain_items': len(sales_chain.get('items', [])) if isinstance(sales_chain, dict) and isinstance(sales_chain.get('items'), list) else 0,
                'sales_chain_problems': sales_chain.get('problem_count', 0) if isinstance(sales_chain, dict) else 0,
                'sales_source_integrity_items': len(sales_source_integrity.get('items', [])) if isinstance(sales_source_integrity, dict) and isinstance(sales_source_integrity.get('items'), list) else 0,
                'sales_source_integrity_problems': sales_source_integrity.get('problem_count', 0) if isinstance(sales_source_integrity, dict) else 0,
                'sales_reversal_integrity_items': len(sales_reversal_integrity.get('items', [])) if isinstance(sales_reversal_integrity, dict) and isinstance(sales_reversal_integrity.get('items'), list) else 0,
                'sales_reversal_integrity_problems': sales_reversal_integrity.get('problem_count', 0) if isinstance(sales_reversal_integrity, dict) else 0,
                'finance_reversal_integrity_items': len(finance_reversal_integrity.get('items', [])) if isinstance(finance_reversal_integrity, dict) and isinstance(finance_reversal_integrity.get('items'), list) else 0,
                'finance_reversal_integrity_problems': finance_reversal_integrity.get('problem_count', 0) if isinstance(finance_reversal_integrity, dict) else 0,
                'employee_advance_source_integrity_items': len(employee_advance_source_integrity.get('items', [])) if isinstance(employee_advance_source_integrity, dict) and isinstance(employee_advance_source_integrity.get('items'), list) else 0,
                'employee_advance_source_integrity_problems': employee_advance_source_integrity.get('problem_count', 0) if isinstance(employee_advance_source_integrity, dict) else 0,
                'employee_advance_application_problems': employee_advance_application_problems,
                'employee_advance_application_problems': employee_advance_application_problems,
                'expense_chain_items': len(expense_chain.get('items', [])) if isinstance(expense_chain, dict) and isinstance(expense_chain.get('items'), list) else 0,
                'expense_chain_problems': expense_chain.get('problem_count', 0) if isinstance(expense_chain, dict) else 0,
                'expense_source_integrity_items': len(expense_source_integrity.get('items', [])) if isinstance(expense_source_integrity, dict) and isinstance(expense_source_integrity.get('items'), list) else 0,
                'expense_source_integrity_problems': expense_source_integrity.get('problem_count', 0) if isinstance(expense_source_integrity, dict) else 0,
                'asset_chain_items': len(asset_chain.get('items', [])) if isinstance(asset_chain, dict) and isinstance(asset_chain.get('items'), list) else 0,
                'asset_chain_problems': asset_chain.get('problem_count', 0) if isinstance(asset_chain, dict) else 0,
                'asset_source_integrity_items': len(asset_source_integrity.get('items', [])) if isinstance(asset_source_integrity, dict) and isinstance(asset_source_integrity.get('items'), list) else 0,
                'asset_source_integrity_problems': asset_source_integrity.get('problem_count', 0) if isinstance(asset_source_integrity, dict) else 0,
                'payroll_chain_items': len(payroll_chain.get('items', [])) if isinstance(payroll_chain, dict) and isinstance(payroll_chain.get('items'), list) else 0,
                'payroll_chain_problems': payroll_chain.get('problem_count', 0) if isinstance(payroll_chain, dict) else 0,
                'service_chain_items': len(service_chain.get('items', [])) if isinstance(service_chain, dict) and isinstance(service_chain.get('items'), list) else 0,
                'service_chain_problems': service_chain.get('problem_count', 0) if isinstance(service_chain, dict) else 0,
                'service_source_integrity_items': len(service_source_integrity.get('items', [])) if isinstance(service_source_integrity, dict) and isinstance(service_source_integrity.get('items'), list) else 0,
                'service_source_integrity_problems': service_source_integrity.get('problem_count', 0) if isinstance(service_source_integrity, dict) else 0,
                'budget_control_items': len(budget_control.get('items', [])) if isinstance(budget_control, dict) and isinstance(budget_control.get('items'), list) else 0,
                'budget_control_problems': budget_control.get('problem_count', 0) if isinstance(budget_control, dict) else 0,
                'voucher_gl_items': len(voucher_gl.get('items', [])) if isinstance(voucher_gl, dict) and isinstance(voucher_gl.get('items'), list) else 0,
                'voucher_gl_problems': voucher_gl.get('problem_count', 0) if isinstance(voucher_gl, dict) else 0,
                'inventory_valuation_items': len(inventory_valuation.get('items', [])) if isinstance(inventory_valuation, dict) and isinstance(inventory_valuation.get('items'), list) else 0,
                'inventory_valuation_problems': inventory_valuation.get('problem_count', 0) if isinstance(inventory_valuation, dict) else 0,
                'stock_correction_integrity_items': len(stock_correction_integrity.get('items', [])) if isinstance(stock_correction_integrity, dict) and isinstance(stock_correction_integrity.get('items'), list) else 0,
                'stock_correction_integrity_problems': stock_correction_integrity.get('problem_count', 0) if isinstance(stock_correction_integrity, dict) else 0,
                'employee_advance_chain_items': len(employee_advance_chain.get('items', [])) if isinstance(employee_advance_chain, dict) and isinstance(employee_advance_chain.get('items'), list) else 0,
                'employee_advance_chain_problems': employee_advance_chain.get('problem_count', 0) if isinstance(employee_advance_chain, dict) else 0,
                'financial_close_problems': financial_close_integrity.get('problem_count', 0) if isinstance(financial_close_integrity, dict) else 0,
                'payroll_receipt_audit_items': len(payroll_receipt_audit.get('items', [])) if isinstance(payroll_receipt_audit, dict) and isinstance(payroll_receipt_audit.get('items'), list) else 0,
                'payroll_receipt_audit_problems': payroll_receipt_audit.get('problem_count', 0) if isinstance(payroll_receipt_audit, dict) else 0,
                'supplier_refund_audit_items': len(supplier_refund_audit.get('items', [])) if isinstance(supplier_refund_audit, dict) and isinstance(supplier_refund_audit.get('items'), list) else 0,
                'supplier_refund_audit_problems': supplier_refund_audit.get('problem_count', 0) if isinstance(supplier_refund_audit, dict) else 0,
                'cash_link_audit_items': len(cash_link_audit.get('items', [])) if isinstance(cash_link_audit, dict) and isinstance(cash_link_audit.get('items'), list) else 0,
                'cash_link_audit_problems': cash_link_audit.get('problem_count', 0) if isinstance(cash_link_audit, dict) else 0,
                'purchase_payment_integrity_items': len(purchase_payment_integrity.get('items', [])) if isinstance(purchase_payment_integrity, dict) and isinstance(purchase_payment_integrity.get('items'), list) else 0,
                'purchase_payment_integrity_problems': purchase_payment_integrity.get('problem_count', 0) if isinstance(purchase_payment_integrity, dict) else 0,
                 'purchase_advance_items': len(purchase_advances),
                'purchase_source_integrity_items': len(purchase_source_integrity.get('items', [])) if isinstance(purchase_source_integrity, dict) and isinstance(purchase_source_integrity.get('items'), list) else 0,
                'purchase_source_integrity_problems': purchase_source_integrity.get('problem_count', 0) if isinstance(purchase_source_integrity, dict) else 0,
                'purchase_reversal_integrity_items': len(purchase_reversal_integrity.get('items', [])) if isinstance(purchase_reversal_integrity, dict) and isinstance(purchase_reversal_integrity.get('items'), list) else 0,
                'purchase_reversal_integrity_problems': purchase_reversal_integrity.get('problem_count', 0) if isinstance(purchase_reversal_integrity, dict) else 0,
                'purchase_change_integrity_items': len(purchase_change_integrity.get('items', [])) if isinstance(purchase_change_integrity, dict) and isinstance(purchase_change_integrity.get('items'), list) else 0,
                'purchase_change_integrity_problems': purchase_change_integrity.get('problem_count', 0) if isinstance(purchase_change_integrity, dict) else 0,
                'purchase_settlement_integrity_items': len(purchase_settlement_integrity.get('items', [])) if isinstance(purchase_settlement_integrity, dict) and isinstance(purchase_settlement_integrity.get('items'), list) else 0,
                'purchase_settlement_integrity_problems': purchase_settlement_integrity.get('problem_count', 0) if isinstance(purchase_settlement_integrity, dict) else 0,
                'grni_items': len(grni.get('items', [])) if isinstance(grni, dict) and isinstance(grni.get('items'), list) else 0,
                'grni_problems': grni.get('totals', {}).get('problem_count', 0) if isinstance(grni, dict) else 0,
                'input_tax_items': len(input_tax.get('items', [])) if isinstance(input_tax, dict) and isinstance(input_tax.get('items'), list) else 0,
                'input_tax_problems': input_tax.get('totals', {}).get('problem_count', 0) if isinstance(input_tax, dict) else 0,
                'output_tax_items': len(output_tax.get('items', [])) if isinstance(output_tax, dict) and isinstance(output_tax.get('items'), list) else 0,
                'output_tax_problems': output_tax.get('totals', {}).get('problem_count', 0) if isinstance(output_tax, dict) else 0,
                'payroll_receipt_unlinked': payroll_receipt_unlinked,
                'payroll_receipt_unavailable': payroll_receipt_unavailable,
                'native_admin_followups':len(native_admin_checks),
                'native_admin_source_available':native_admin_available,
                'stock_correction_pending': pending.get('stock_correction', 0) if isinstance(pending, dict) else 0,
                'pending_documents': sum(value for value in pending.values() if isinstance(value, int)),
                'reminder_count': attention.get('count', 0),
            },
            'attention': attention,
            'requires_human_confirmation': True,
            'coverage': '只读取当前账套年度内采购、库存、应付、销售交付、进项税、销项税、总账、银行对账和发票证据的汇总；不读取原件，不创建、审批、付款或修改业务记录。',
            'data_boundary': '汇总不代表业务已经审批、付款或完成；具体金额、原单、原件和历史必须返回 ERP 工作台核对。',
        }
