"""Current, complete native-source review for a chosen accounting cutoff.

Native facts stay in their original Stores. Query-only snapshots are pinned by
independent audit heads, then attached to the ERP transaction before a closing
decision. A contract promise is never manufactured into a performance expense.
"""
from contextlib import ExitStack
from copy import deepcopy
from hashlib import sha256

from core import obligation_authority as access
from core import obligation_conclusion
from core.attached_store import AttachedStore
from core.reimbursement_summary import _snapshot
from core.record_evidence import RecordEvidence
from core.store import Conflict,Missing,Store,encoded
from .expense_sources import audit_head,basis as expense_basis
from .payroll_sources import approved_public,native_values
from .profit_closing import month_end
from .repository import PREFIX,STAFF,fields,timestamp
from .service_sources import source_basis as obligation_basis
from .upstream_rules import ZERO,UNIT,decimal,money

MAX_SOURCES=50000
REVIEW_KIND='period_source_review'


def complete_rows(db,where,args=()):
    rows=db.execute('SELECT * FROM records WHERE '+where+' ORDER BY rowid LIMIT ?',[*args,MAX_SOURCES+1]).fetchall()
    if len(rows)>MAX_SOURCES:raise Conflict('期末来源数量较多，请先核对分期归档安排，不能使用不完整清单结账。')
    return [Store.row(x) for x in rows]


def fingerprint(value):return sha256(encoded(value).encode()).hexdigest()


def source_item(kind,row,code,when,amount,*,parent=None,basis=None,problem='',references=None,**extra):
    return {'key':kind+':'+row['id'],'source_kind':kind,'source_id':row['id'],'source_version':row['version'],
        'source_code':code,'source_date':when,'amount':amount,'parent_id':parent,
        'source_basis':fingerprint({'kind':kind,'id':row['id'],'version':row['version'],'basis':basis if basis is not None else row['data']}),
        'problem':problem,'references':deepcopy(references or {}),**extra}


class PeriodSourceReader:
    def __init__(self,store,finance):self.store,self.finance=store,finance

    def stores(self):
        if self.finance is None:raise Conflict('期末业务来源暂不可用，请先核对财务工作区。')
        result={'finance':self.finance.store,'people':self.finance.people.people,
            'admin':self.finance.people.admin,'assets':self.finance.people.assets.store,
            'legal':self.finance.purchases.sources.legal}
        if any(s.mode!=self.store.mode for s in result.values()):raise Conflict('期末资料暂不可读取，请联系管理员核对财务工作区，原记录仍保留。')
        return result

    def load(self,actor,month):
        if not set(actor['roles'])&STAFF:raise Missing('请由财务或审批人员核对期末来源。')
        cutoff=month_end(month);stores=self.stores();items=[];excluded=[];external=[];tenant=actor['tenant_id']
        with ExitStack() as stack:
            erp=stack.enter_context(_snapshot(self.store,'erp'+(':production' if self.store.mode=='production' else '')))
            erp_head=audit_head(erp);native={}
            for domain,store in stores.items():
                # Fixed assets are exposed through the people admin store, so
                # the mapping key (``assets``) is a projection name rather
                # than the persisted database identity.  Validate the actual
                # Store domain to keep period-source reads aligned with the
                # source database and avoid a false identity mismatch.
                store_domain=getattr(store,'domain',domain)
                expected=store_domain+(':production' if store.mode=='production' else '')+(':cashbook' if store_domain=='finance' else '')
                native[domain]=stack.enter_context(_snapshot(store,expected))
            heads={k:audit_head(db) for k,db in native.items()};finance=native['finance'];people=native['people'];assets=native['assets']
            documents=complete_rows(erp,"instr(kind,'erp_business_')=1 AND json_extract(data,'$.tenant_id')=? AND kind NOT IN ('erp_business_revision','erp_business_gl_entry','erp_business_stock_move','erp_business_journal','erp_business_budget_usage','erp_business_report','erp_business_period_source_review','erp_business_period_source_receipt')",(tenant,))
            claims=complete_rows(finance,"kind='reimbursement' AND json_extract(data,'$.office_schema')=1 AND json_extract(data,'$.office_owner.tenant_id')=? AND json_extract(data,'$.status') IN ('submitted','approved','closed')",(tenant,))
            allocations=complete_rows(finance,"kind='reimbursement_settlement' AND json_extract(data,'$.status')='active' AND json_extract(data,'$.claim_id') IN (SELECT value FROM json_each(?))",(encoded([x['id'] for x in claims]),))
            for claim in claims:
                d=claim['data'];f=d['facts'];when=min((x['expense_on'] for x in f['lines']),default=f['submitted_on'])
                if when>cutoff:continue
                if not self.finance.reimbursements.office_policy.visible(claim,actor):raise Missing('期末报销来源有当前账号无权核对的申请。')
                approval=d.get('approval');amounts={x['key']:decimal(x['amount']) for x in approval['amounts']} if approval else {x['key']:decimal(x['amount']) for x in f['lines']}
                amount=money(sum(amounts.values(),ZERO));problem=''
                if not approval:problem='原报销尚未核准，请先在原申请完成审批或明确退回处理。'
                else:
                    try:
                        self.finance.reimbursements.office_policy.payment_ready(claim)
                        employee=self.finance.people.people.get(f['employee_id'],people) if f.get('employee_id') else None
                        check=self.finance.reimbursements.detail(claim,finance,employee=employee,admin_db=native['admin'])
                        if check['problems']:problem='原报销票据、核准或重复核对结果需要处理，请先打开原申请核对。'
                        employee_check={'id':employee['id'],'kind':employee['kind'],'data':{'name':employee['data']['name']}} if employee else None
                        external.append({'facts':deepcopy(f),'sources':deepcopy(check['sources']),'employee':employee_check})
                    except (Conflict,Missing):problem='原报销、票据或核准依据需要重新核对，请先处理原申请。'
                items.append(source_item('expense_claim',claim,f['code'],when,amount,basis={'expense_basis':expense_basis(claim),'status':d['status']},problem=problem,
                    source_label='报销核准费用',erp_kind='expense_accrual',match_field='native_claim_id',expected_basis=expense_basis(claim),basis_field='native_basis',amount_field='total',participants=[d['office_owner']['actor']],binding_kind='erp_expense_accrual',binding_field='claim_id'))
            claim_map={x['id']:x for x in claims}
            for row in allocations:
                d=row['data'];cash=self.finance.entry(d['entry_id'],finance)
                if cash['data'].get('office_tenant_id',tenant)!=tenant:raise Missing('部分资金归属不属于当前工作区，请先核对原关联。')
                when=cash['data']['facts']['occurred_on']
                if when>cutoff:continue
                claim=claim_map[d['claim_id']]
                items.append(source_item('expense_cash',row,d['reference'],when,d['amount'],parent=claim['id'],problem='' if cash['data']['status']=='confirmed' else '原资金已更正，请先核对当前有效归属。',
                    source_label='报销实际资金归属',erp_kind='expense_settlement',match_field='native_allocation_id',cash_id=d['entry_id'],direction=cash['data']['facts']['direction'],amount_field='total',participants=[claim['data']['office_owner']['actor']],binding_kind='erp_expense_posting',binding_field='allocation_id'))
            releases=complete_rows(people,"kind='erp_payroll_release' AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.status')='approved' AND json_extract(data,'$.period')<=?",(tenant,month))
            for row in releases:
                d=row['data'];problem='';public=approved_public(row)
                try:
                    values,_,_=native_values(self.finance.people.payroll,d['batch_id'],d['batch_version'],people,tenant=tenant)
                    if any(values[k]!=d[k] for k in values):problem='核准工资汇总与原批次不符，请由人事负责人重新核对。'
                except (Conflict,Missing,ValueError):problem='核准工资来源需要重新核对，请由人事负责人处理原批次。'
                total=money(decimal(public['totals']['gross'])+decimal(public['employer_contribution'])-decimal(public['expense_reduction']))
                items.append(source_item('payroll_release',row,d['code'],month_end(d['period']),total,basis={'summary_sha256':public['summary_sha256'],'status':d['status']},problem=problem,
                    source_label='核准薪资汇总',erp_kind='payroll_accrual',match_field='release_id',expected_basis=public['summary_sha256'],basis_field='release_summary_sha256',amount_field='total',participants=deepcopy(d['participants']),binding_kind='erp_payroll_posting',binding_field='release_id'))
            obligations=complete_rows(finance,access.scoped_sql()+" AND json_extract(data,'$.status') IN ('active','closed') AND json_extract(data,'$.facts.booked_on')<=? AND json_extract(data,'$.facts.basis_kind')<>'purchase'",(tenant,tenant,cutoff))
            obligation_ids=[x['id'] for x in obligations]
            company_cash=complete_rows(finance,"kind='obligation_settlement' AND json_extract(data,'$.status')='active' AND json_extract(data,'$.obligation_id') IN (SELECT value FROM json_each(?))",(encoded(obligation_ids),))
            for row in obligations:
                d=row['data'];f=d['facts'];access.require(row,actor,finance);problem='';basis=obligation_basis(row);conclusions=None
                try:
                    if f.get('currency')!='CNY':raise Conflict('请先核对人民币账套与原往来币种。')
                    who=access.owner(row,finance);signed=(d.get('confirmation') or {}).get('actor_identity') or {}
                    if signed.get('tenant_id')!=tenant or 'REVIEWER' not in signed.get('roles',[]) or not signed.get('actor') or signed.get('actor')!=(d.get('confirmation') or {}).get('actor') or signed.get('actor')==who['actor']:raise Conflict('原往来尚未由其他统一账号核准。')
                    conclusions=obligation_conclusion.summary(row,finance)
                    current=self.finance.obligations.basis(f,finance,legal_db=native['legal'] if f['basis_kind']=='contract' else None)
                    self.finance.obligations.claims(f,current,finance,exclude=row['id'])
                    if current['fingerprint']!=d['basis']['fingerprint']:raise Conflict('原合同或往来依据已变化。')
                    self.finance.obligations.files.check(row['id'],d['confirmation'].get('evidence_ids',[]),finance)
                    if f['basis_kind']=='contract':
                        grant=access.contract_grant(row,finance)
                        if not grant or grant['fingerprint']!=current['fingerprint']:raise Conflict('当前合同摘要尚未授权。')
                except (Conflict,Missing,ValueError):problem='原往来或合同依据需要核对，请由有权限的人员处理；约定金额不直接作为实际履约。'
                items.append(source_item('obligation',row,f['code'],f['booked_on'],'0.00',basis={'basis':basis,'owner':access.owner(row,finance),'scope':access.scope_row(finance,row['id']),'conclusions':conclusions['fingerprint_parts'] if conclusions else None},expected_basis=basis,problem=problem,source_label='公司往来履约确认',attestation=True,participants=[access.owner(row,finance)['actor']],native_status=d['status'],closed_on=(d.get('closing') or {}).get('occurred_on'),
                    explanation='核对截至本期是否已履约；合同和分期约定不自动生成收入费用。'))
            for row in company_cash:
                d=row['data'];cash=self.finance.entry(d['entry_id'],finance)
                if cash['data'].get('office_tenant_id',tenant)!=tenant:raise Missing('部分往来资金不属于当前工作区，请先核对原关联。')
                when=cash['data']['facts']['occurred_on']
                if when<=cutoff:items.append(source_item('obligation_cash',row,d['reference'],when,d['amount'],parent=d['obligation_id'],problem='' if cash['data']['status']=='confirmed' else '原资金已更正，请先核对有效往来归属。',
                    source_label='公司往来实际资金归属',erp_kind='obligation_cash',match_field='native_allocation_id',cash_id=d['entry_id'],direction=cash['data']['facts']['direction'],amount_field='total',binding_kind='erp_obligation_posting',binding_field='allocation_id',participants=[d['actor']]))
            cash_rows=complete_rows(finance,"kind='cash_entry' AND json_extract(data,'$.status')='confirmed' AND json_extract(data,'$.facts.occurred_on')<=? AND (json_extract(data,'$.office_tenant_id')=? OR json_extract(data,'$.office_tenant_id') IS NULL)",(cutoff,tenant))
            for row in cash_rows:
                d=row['data'];f=d['facts'];problem='';cash_basis=None
                try:cash_basis=self.finance.source(row,finance)
                except (Conflict,Missing,ValueError):problem='原收付款及其账户或原件需重新核对，请先处理原资金记录。'
                items.append(source_item('cash_entry',row,f['reference'],f['occurred_on'],f['amount'],problem=problem,
                    source_label='已确认原始收付款',cash_id=row['id'],cash_total=True,direction=f['direction'],expected_cash_basis=cash_basis,participants=[d['created_by']]))
            asset_cards={x['data'].get('native_asset_id'):x for x in documents
                         if x['kind']==PREFIX+'fixed_asset' and x['data'].get('native_asset_id')}
            asset_rows=complete_rows(assets,"kind='asset' AND json_extract(data,'$.office_tenant_id')=?",(tenant,))
            for row in asset_rows:
                d=row['data'];repair=d.get('repair') or {};card=asset_cards.get(row['id'])
                if (card is None or repair.get('status')!='closed' or not repair.get('closed_on')
                        or repair['closed_on']>cutoff or decimal(repair.get('cost','0'))<=ZERO):
                    continue
                actors={h.get('actor') for h in d.get('asset_history',[]) if isinstance(h.get('actor'),str)}
                items.append(source_item('asset_repair',row,repair['id'],repair['closed_on'],money(decimal(repair['cost'])),
                    parent=card['id'],problem='原生资产维修费用已登记，但尚未形成 ERP 费用凭证，请完成应付、付款或总账接入。',
                    references=deepcopy(card['data'].get('references',{})),source_label='资产维修费用来源',
                    erp_kind='asset_repair_accrual',match_field='native_repair_id',
                    expected_basis=sha256(encoded({'asset_id':row['id'],'asset_version':row['version'],
                        'asset_card_id':card['id'],'asset_card_version':card['version'],
                        'repair':repair,'references':card['data'].get('references',{})}).encode()).hexdigest(),
                    basis_field='native_basis',amount_field='total',
                    binding_kind='erp_asset_repair_accrual',binding_field='repair_id',
                    native_status='closed',participants=sorted(actors),
                    basis={'native_asset_version':row['version'],'repair_id':repair['id'],
                           'repair_closed':repair['closed_on'],'cost':repair['cost'],
                           'evidence_ids':repair.get('evidence_ids',[])},
                    explanation='原生资产维修完成日期和费用进入期末待处理清单；在正式费用凭证形成前不计入本期总账。'))
            stock_moves=complete_rows(erp,"kind='erp_business_stock_move' AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.posting_date')<=?",(tenant,cutoff))
            stock_lots={}
            for row in stock_moves:
                d=row['data'];key=(d.get('item_id'),d.get('warehouse_id'),d.get('lot_id'))
                current=stock_lots.setdefault(key,{'quantity':ZERO,'value':ZERO,'codes':set()})
                current['quantity']+=decimal(d.get('quantity','0'),scale=UNIT,signed=True)
                current['value']+=decimal(d.get('value','0'),signed=True)
                current['codes'].add(d.get('source_code',''))
            for (item_id,warehouse_id,lot_id),value in stock_lots.items():
                problems=[]
                if value['quantity']<ZERO:problems.append('库存数量为负')
                if value['value']<ZERO:problems.append('库存金额为负')
                if value['quantity']==ZERO and value['value']!=ZERO:problems.append('库存数量已清但金额未清')
                if not problems:continue
                synthetic={'id':'stock-lot:'+str(item_id)+':'+str(warehouse_id)+':'+str(lot_id),'version':1,
                    'data':{'code':'库存批次 '+str(lot_id),'posting_date':cutoff,'status':'posted','quantity':str(value['quantity']),'value':str(value['value'])}}
                items.append(source_item('stock_valuation',synthetic,synthetic['data']['code'],cutoff,money(abs(value['value'])),
                    problem='；'.join(problems)+'，请先更正原库存流水或形成有依据的 ERP 调整。',
                    basis={'item_id':item_id,'warehouse_id':warehouse_id,'lot_id':lot_id,'quantity':str(value['quantity']),'value':str(value['value']),'source_codes':sorted(value['codes'])},
                    source_label='ERP库存批次异常',explanation='库存批次异常只作为期末阻断来源展示，不覆盖原库存流水或总账凭证。'))
            native_stock=complete_rows(native['admin'],"kind='stock_item' AND (json_extract(data,'$.office_tenant_id')=? OR json_extract(data,'$.office_tenant_id') IS NULL)",(tenant,))
            for row in native_stock:
                d=row['data'];count=d.get('count') or {}
                if count.get('status')!='resolved' or not count.get('occurred_on') or count['occurred_on']>cutoff:
                    continue
                expected=decimal(count.get('expected','0'),scale=UNIT);counted=decimal(count.get('counted','0'),scale=UNIT)
                if counted==expected:continue
                linked=[x for x in documents if x['kind']==PREFIX+'stock_document' and (x['data'].get('native_stock_source') or {}).get('stock_id')==row['id'] and (x['data'].get('native_stock_source') or {}).get('count_id')==count.get('id') and x['data'].get('status')!='cancelled']
                if any(x['data'].get('status')=='posted' for x in linked):continue
                items.append(source_item('native_stock_count',row,d.get('code',row['id']),count['occurred_on'],'0.00',
                    problem='原生耗材盘点已核准但存在数量差异，请形成 ERP 库存调整并保留原盘点依据。',
                    basis={'stock_id':row['id'],'stock_version':row['version'],'count_id':count.get('id'),'expected':str(expected),'counted':str(counted),'difference':str(counted-expected)},
                    source_label='原生耗材盘点差异',native_status='resolved',explanation='原生库存盘点差异不自动改写 ERP 库存或总账，期末前须由财务确认调整依据。'))
            native_purchases=complete_rows(native['admin'],"kind='purchase' AND (json_extract(data,'$.office_tenant_id')=? OR json_extract(data,'$.office_tenant_id') IS NULL)",(tenant,))
            native_purchase_service=getattr(getattr(self.finance,'people',None),'purchases',None)
            native_cash_links={}
            for document in documents:
                if document['kind'] not in {PREFIX+'native_cash_journal',PREFIX+'native_cash_link'} or document['data'].get('status')!='posted':
                    continue
                native_id=document['data'].get('native_purchase_id')
                if native_id:native_cash_links.setdefault(native_id,[]).append(document)
            for row in native_purchases:
                d=row['data'];procurement=d.get('procurement') or {};history=procurement.get('history') or []
                dates=[str(x.get('occurred_on',''))[:10] for x in history if x.get('occurred_on')]
                if dates and min(dates)>cutoff:continue
                if not dates and d.get('status') in {'archived','cancelled'}:continue
                problems=[];finance_view=None
                if not dates:problems.append('原生采购缺少可用于期末范围判断的办理日期')
                try:
                    if native_purchase_service: native_purchase_service.totals(procurement)
                    finance_view=self.finance.summary(row,native['admin'],read_only=True) if procurement else None
                except (Conflict,Missing,ValueError,TypeError,KeyError) as exc:
                    problems.append('原生采购财务核对不可读取：'+str(exc))
                paid=decimal((finance_view or {}).get('paid','0.00'));refunded=decimal((finance_view or {}).get('refunded','0.00'))
                links=native_cash_links.get(row['id'],[])
                if (paid!=ZERO or refunded!=ZERO) and not links:
                    problems.append('原生采购已有付款或退款事实，但期末来源未找到对应 ERP 原资金/总账关联')
                if not problems:continue
                when=min(dates) if dates else cutoff
                items.append(source_item('native_purchase_bridge',row,d.get('code',row['id']),when,'0.00',
                    problem='；'.join(sorted(set(problems))),
                    basis={'native_purchase_id':row['id'],'native_purchase_version':row['version'],'paid':money(paid),'refunded':money(refunded),
                           'erp_cash_ids':[x['id'] for x in links],'erp_journal_ids':[x['data'].get('journal_id') or x['data'].get('linked_journal_id') for x in links if x['data'].get('journal_id') or x['data'].get('linked_journal_id')]},
                    source_label='原生行政采购付款与总账桥接',native_status=d.get('status',''),
                    explanation='原生行政采购保持原台账为事实源；已有付款或退款但未形成明确 ERP 原资金/总账关联时，只进入期末来源阻断，不自动复制或补记。'))
            if len(items)+len(excluded)>MAX_SOURCES:raise Conflict('期末来源数量过多，请先分期核对归档，不能使用部分清单结账。')
            bindings=complete_rows(finance,"kind IN ('erp_expense_accrual','erp_expense_posting','erp_service_accrual','erp_obligation_posting','erp_cash_attribution') AND json_extract(data,'$.tenant_id')=?",(tenant,))
            bindings+=complete_rows(people,"kind='erp_payroll_posting' AND json_extract(data,'$.tenant_id')=?",(tenant,))
            bindings+=complete_rows(assets,"kind='erp_asset_repair_accrual' AND json_extract(data,'$.tenant_id')=?",(tenant,))
            return {'month':month,'cutoff':cutoff,'erp_head':erp_head,'heads':heads,'items':items,'excluded':excluded,'bindings':bindings,
                'external':external,'documents':documents,'tenant_id':tenant,'actor':actor['username']}

    def check_external(self,snapshot):
        for x in snapshot['external']:
            # The employee was checked in the pinned people snapshot. Reuse
            # its minimal name proof instead of reserving a second writer on
            # a people database already attached to the coordinator.
            if self.finance.reimbursements.sources(x['facts'],employee=x['employee'])!=x['sources']:raise Conflict('期末报销原始依据已有变化，请重新读取来源再办理。')


class PeriodSources:
    def _require_period_receipt_shape(self,row):
        data=row.get('data') if isinstance(row,dict) else None
        required=('code','status','month','cutoff','ready','pending_count','items','excluded','checked_heads','basis','fingerprint','document_ids','review_ids','created_by')
        if not isinstance(data,dict) or row.get('kind')!=PREFIX+'period_source_receipt' or any(data.get(key) is None for key in required):
            raise Conflict('历史期末来源回执缺少月份、来源清单、指纹或审批关系快照，请保留原记录并核对。')
        if data['status']!='saved' or not isinstance(data['items'],list) or not isinstance(data['excluded'],list) or not isinstance(data['checked_heads'],dict) or not isinstance(data['document_ids'],list) or not isinstance(data['review_ids'],list):
            raise Conflict('历史期末来源回执结构无法确认，请保留原记录并核对。')
        return data

    def _require_period_review_shape(self,row):
        data=row.get('data') if isinstance(row,dict) else None
        required=('code','status','month','posting_date','source_key','decision','state_digest','native_source_id','native_source_kind','source_code','source_snapshot','document_ids','business_participants','evidence_not_before','created_by')
        if not isinstance(data,dict) or row.get('kind')!=PREFIX+REVIEW_KIND or any(data.get(key) is None for key in required):
            raise Conflict('历史期末来源核对缺少月份、来源、处理类型、依据或审批关系快照，请保留原记录并核对。')
        if data['status'] not in {'draft','returned','pending','approved','cancelled'} or data['decision'] not in {'performance_checked','cross_period','native_purchase_excluded'} or not isinstance(data['document_ids'],list) or not isinstance(data['business_participants'],list) or not isinstance(data['source_snapshot'],dict):
            raise Conflict('历史期末来源核对状态或来源结构无法确认，请保留原记录并核对。')
        if data['status']=='approved' and not isinstance(data.get('approval'),dict):
            raise Conflict('已批准期末来源核对缺少审批封存，请保留原记录并核对。')
        return data

    def period_snapshot(self,month=None):
        self.require('ADMIN','OPERATOR','REVIEWER');snapshot=getattr(self,'period_source_snapshot',None)
        if not snapshot or snapshot['tenant_id']!=self.tenant or snapshot['actor']!=self.username or month and month!=snapshot['month']:
            raise Conflict('请重新读取本月完整期末来源，再办理核对、结转或结账。')
        if not getattr(self,'_period_source_checked',False):
            if audit_head(self.db)!=snapshot['erp_head']:raise Conflict('账务来源刚被更新，请刷新期末清单后重试。')
            stores=PeriodSourceReader(self.store,self.finance_service).stores()
            for name,store in stores.items():
                participant=AttachedStore(self.db,store)
                if audit_head(self.db,participant.alias)!=snapshot['heads'][name]:raise Conflict('原业务资料刚被更新，请刷新期末清单后重试。')
            self._period_source_checked=True
        return snapshot

    @staticmethod
    def period_document_amount(row):
        d=row['data']
        if row['kind']==PREFIX+'obligation_conclusion':return '0.00'  # promise cancellation has no financial turnover
        if row['kind']==PREFIX+'receipt':return money(sum((decimal(x.get('net','0')) for x in d.get('lines',[])),ZERO))
        if row['kind']==PREFIX+'stock_document':
            return money(sum((decimal(x.get('inventory_net','0')) if 'inventory_net' in x else decimal(money(decimal(x.get('quantity','0'),scale=UNIT)*decimal(x.get('unit_cost','0'),scale=UNIT))) for x in d.get('lines',[])),ZERO))
        return money(decimal(d.get('total',d.get('totals',{}).get('total',d.get('cost','0'))),signed=True))

    def period_document_proof(self,row):
        d=row['data']
        return {'id':row['id'],'kind':row['kind'].removeprefix(PREFIX),'code':d.get('code','历史业务单据'),'posting_date':d.get('linked_posting_date',d.get('posting_date')),
            'status':d.get('status','待核对'),'journal_id':d.get('linked_journal_id',d.get('journal_id')),'amount':self.period_document_amount(row),
            'basis':fingerprint({k:d.get(k) for k in ('posting_date','journal_id','native_basis','native_claim_id','native_allocation_id','native_cash_id','native_obligation_id','native_stock_source','accrual_id','direction','bank_account','release_id','release_summary_sha256','total','totals','lines','entries','references','void_request_id','target_document_id','linked_journal_id','linked_posting_date','native_cash_basis','coverage','native_purchase_allocation_id')})}

    def period_binding_valid(self,entry,document,snapshot):
        kind=entry.get('binding_kind')
        if not kind:return True
        d=document['data'];candidates=[b['data'] for b in snapshot['bindings'] if b['kind']==kind and b['data'].get(entry['binding_field'])==entry['source_id']]
        if len(candidates)!=1:return False
        binding=candidates[0]
        if binding.get('active') is not True or binding.get('document_id')!=document['id'] or binding.get('journal_id')!=d.get('journal_id'):return False
        if binding.get('posting_date') and binding['posting_date']!=d.get('posting_date'):return False
        if binding.get('amount') is not None and decimal(binding['amount'])!=decimal(self.period_document_amount(document),signed=True):return False
        if entry.get('expected_basis'):
            if binding.get('basis') and binding['basis']!=entry['expected_basis']:return False
            if binding.get('summary_sha256') and binding['summary_sha256']!=entry['expected_basis']:return False
        if entry.get('cash_id'):
            if d.get('native_cash_id')!=entry['cash_id'] or not d.get('journal_id'):return False
            journal=self.get(d['journal_id'],'journal')['data']
            bank_net=sum((decimal(x.get('debit','0'))-decimal(x.get('credit','0')) for x in journal.get('entries',[]) if x.get('account')==d.get('bank_account')),ZERO)
            expected=decimal(entry['amount'])*(1 if entry['direction'] in {'receipt','refund_in'} else -1)
            if bank_net!=expected:return False
        return True

    def period_cash_classification_valid(self,entry,row,snapshot):
        d=row['data'];bindings=[x['data'] for x in snapshot['bindings'] if x['kind']=='erp_cash_attribution' and x['data'].get('document_id')==row['id']]
        if len(bindings)!=1:return False
        b=bindings[0];linked=row['kind']==PREFIX+'native_cash_link'
        journal_id=d.get('linked_journal_id') if linked else d.get('journal_id')
        if b.get('active') is not True or b.get('state')!='posted' or b.get('entry_id')!=entry.get('source_id') or b.get('source_fingerprint')!=entry.get('expected_cash_basis') or d.get('native_cash_basis')!=entry.get('expected_cash_basis'):return False
        if decimal(b.get('amount','0'))!=decimal(d.get('total','0')) or b.get('bank_account')!=d.get('bank_account') or b.get('posting_date')!=d.get('linked_posting_date',d.get('posting_date')):return False
        if linked:
            if b.get('target_journal_id')!=journal_id or b.get('target_document_id')!=d.get('target_document_id'):return False
            target=self.get(d.get('target_document_id'))
            if target['data'].get('journal_id')!=journal_id or target['data'].get('status')!='posted':return False
        elif b.get('journal_id')!=journal_id:return False
        journal=self.get(journal_id,'journal')['data']
        if journal.get('status')!='posted' or journal.get('source_id')!=(d.get('target_document_id') if linked else row['id']):return False
        net=sum((decimal(x.get('debit','0'))-decimal(x.get('credit','0')) for x in journal.get('entries',[]) if x.get('account')==d.get('bank_account')),ZERO)
        return net==decimal(d.get('total','0'))*(1 if entry.get('direction') in {'receipt','refund_in'} else -1)

    def period_source_position(self,month=None,*,_private=False):
        from .reporting import LABELS
        snapshot=self.period_snapshot(month);cutoff=snapshot['cutoff'];month=snapshot['month'];documents=snapshot['documents']
        self.checked_gl(max([cutoff,*[x['data'].get('posting_date') for x in documents if x['data'].get('status')=='posted' and x['data'].get('posting_date')]]))
        entries=deepcopy(snapshot['items']);excluded=deepcopy(snapshot['excluded']);result=[]
        bill_evidence=RecordEvidence(self.store,PREFIX+'bill',None)
        bill_evidence_problems={}
        for row in documents:
            if row['kind']!=PREFIX+'bill' or row['data'].get('status') not in {'pending','approved','posted'}:
                continue
            originals=bill_evidence.metadata(row,self.db)
            if not any(not item.get('error') for item in originals):
                bill_evidence_problems[row['id']]='应付发票缺少有效原件，请先补充或核对原件后再结账。'
        economic={'obligation_conclusion','native_cash_journal','native_cash_link','receipt','bill','bill_correction','payment','return','manual_journal','stock_document','stock_correction','asset_acquisition','asset_depreciation','asset_disposal','expense_accrual','expense_settlement',
            'sale_delivery','sale_invoice','sale_return','sale_collection','sale_advance','sale_advance_apply','payroll_accrual','payroll_settlement','service_accrual','service_credit','obligation_cash','service_advance_apply','purchase_advance','purchase_advance_apply','asset_repair_accrual','asset_repair_payment','settlement_adjustment'}
        for row in documents:
            d=row['data'];kind=row['kind'].removeprefix(PREFIX)
            if kind not in economic or kind=='obligation_conclusion' and d.get('status')=='approved':continue
            when=d.get('performance_on',month_end(d.get('month')) if kind=='asset_depreciation' and d.get('month') else d.get('posting_date'))
            if not when or when>cutoff:continue
            if kind in {'bill_correction','stock_correction'} and d.get('status')=='approved':
                target_kind='bill' if kind=='bill_correction' else 'stock_document'
                replacement_id=d.get('replacement_id')
                try:
                    target=self.get(d.get('target_id'),target_kind)
                    replacement=self.get(replacement_id,target_kind)
                    correction_complete=target['data'].get('status')=='cancelled' and replacement['data'].get('status')=='posted'
                except (Conflict,Missing,TypeError,KeyError,ValueError):
                    correction_complete=False
                # An approved correction is a control record. Once its
                # retained original is cancelled and its replacement is
                # posted, the replacement is the only economic source. Do
                # not leave the approval record blocking every later close.
                if correction_complete:continue
            if (d.get('status') in {'draft','returned','pending','approved'} or d.get('status')=='posted' and d.get('posting_date','')>cutoff
                    or row['id'] in bill_evidence_problems):
                entries.append(source_item('erp_document',row,d['code'],when,self.period_document_amount(row),problem=bill_evidence_problems.get(row['id'],''),references=d.get('references'),
                    source_label=LABELS.get(kind,'期末业务单据'),erp_kind=kind,match_field='id',amount_field='total',participants=sorted({x for x in [d.get('business_owner'),*d.get('business_participants',[]),*d.get('fact_editors',[])] if x})))
        gl_accounts={r['data']['code']:r['data']['purpose'] for r in self.rows('account')}
        cutoff_gl=self.checked_gl(cutoff)
        grni_control=-sum((decimal(row['data']['debit'])-decimal(row['data']['credit'])
                           for row in cutoff_gl if gl_accounts.get(row['data']['account'])=='grni'),ZERO)
        grni=self.grni_reconciliation_at(cutoff)
        grni_open=decimal(grni['totals']['open_grni'])
        grni_difference=grni_control-grni_open
        if grni_difference or grni['totals']['problem_count']:
            grni_row={'id':'grni:'+month,'version':1,
                      'data':{'code':'GRNI-'+month,'status':'posted','posting_date':cutoff}}
            problem='GRNI明细存在 '+str(grni['totals']['problem_count'])+' 项异常，请核对收货、未开票退货和应付 clearing。' if grni['totals']['problem_count'] else ''
            if grni_difference:
                problem+=(('；' if problem else '')+'GRNI总账余额与业务重建余额相差 '+money(grni_difference)+' 元，请先核对暂估凭证。')
            entries.append(source_item('grni_reconciliation',grni_row,grni_row['data']['code'],cutoff,
                money(abs(grni_difference)),problem=problem,
                basis={'grni_control':money(grni_control),'grni_open':money(grni_open),
                       'grni_difference':money(grni_difference),'problem_count':grni['totals']['problem_count']},
                source_label='收货暂估总账核对',explanation='按截止日收货、未开票退货、应付发票 clearing 与暂估科目余额重建，异常只阻断结账，不覆盖原业务或凭证。'))
        input_tax=self.input_tax_reconciliation_at(cutoff)
        input_tax_control=sum((decimal(row['data']['debit'])-decimal(row['data']['credit'])
                               for row in cutoff_gl if gl_accounts.get(row['data']['account'])=='input_tax'),ZERO)
        input_tax_expected=decimal(input_tax['totals']['net_input_tax'])
        input_tax_difference=input_tax_control-input_tax_expected
        if input_tax_difference or input_tax['totals']['problem_count']:
            tax_row={'id':'input-tax:'+month,'version':1,
                     'data':{'code':'INPUT-TAX-'+month,'status':'posted','posting_date':cutoff}}
            problem='进项税明细存在 '+str(input_tax['totals']['problem_count'])+' 项异常，请核对应付发票和退货冲回。' if input_tax['totals']['problem_count'] else ''
            if input_tax_difference:
                problem+=(('；' if problem else '')+'进项税总账余额与发票重建余额相差 '+money(input_tax_difference)+' 元，请先核对税额凭证。')
            entries.append(source_item('input_tax_reconciliation',tax_row,tax_row['data']['code'],cutoff,
                money(abs(input_tax_difference)),problem=problem,
                basis={'input_tax_control':money(input_tax_control),'input_tax_expected':money(input_tax_expected),
                       'input_tax_difference':money(input_tax_difference),'problem_count':input_tax['totals']['problem_count']},
                source_label='进项税总账核对',explanation='按截止日有效应付发票、供应商退货冲回和进项税科目余额重建，异常只阻断结账，不自动判断税务抵扣资格。'))
        output_tax=self.output_tax_reconciliation_at(cutoff)
        output_tax_control=-sum((decimal(row['data']['debit'])-decimal(row['data']['credit'])
                                for row in cutoff_gl if gl_accounts.get(row['data']['account'])=='output_tax'),ZERO)
        output_tax_expected=decimal(output_tax['totals']['net_output_tax'])
        output_tax_difference=output_tax_control-output_tax_expected
        if output_tax_difference or output_tax['totals']['problem_count']:
            tax_row={'id':'output-tax:'+month,'version':1,
                     'data':{'code':'OUTPUT-TAX-'+month,'status':'posted','posting_date':cutoff}}
            problem='销项税明细存在 '+str(output_tax['totals']['problem_count'])+' 项异常，请核对销售交付和退回冲回。' if output_tax['totals']['problem_count'] else ''
            if output_tax_difference:
                problem+=(('；' if problem else '')+'销项税总账余额与交付重建余额相差 '+money(output_tax_difference)+' 元，请先核对税额凭证。')
            entries.append(source_item('output_tax_reconciliation',tax_row,tax_row['data']['code'],cutoff,
                money(abs(output_tax_difference)),problem=problem,
                basis={'output_tax_control':money(output_tax_control),'output_tax_expected':money(output_tax_expected),
                       'output_tax_difference':money(output_tax_difference),'problem_count':output_tax['totals']['problem_count']},
                source_label='销项税总账核对',explanation='按截止日有效销售交付、客户退回冲回和销项税科目余额重建，异常只阻断结账，不自动判断外部申报状态。'))
        purchase_chain=self.purchase_chain_at(month+'-01',cutoff)
        if purchase_chain['problem_count']:
            purchase_items=purchase_chain.get('items',[]) if isinstance(purchase_chain.get('items'),list) else []
            purchase_date_order_problems=sum(len(item.get('date_order_problems',[])) for item in purchase_items if isinstance(item,dict))
            purchase_supplier_problems=sum(len(item.get('supplier_problems',[])) for item in purchase_items if isinstance(item,dict))
            purchase_supplier_profile_missing=sum(not any((item.get('supplier_profile') or {}).values()) for item in purchase_items if isinstance(item,dict))
            chain_row={'id':'purchase-chain:'+month,'version':1,
                       'data':{'code':'PURCHASE-CHAIN-'+month,'status':'posted','posting_date':cutoff}}
            entries.append(source_item('purchase_chain_reconciliation',chain_row,chain_row['data']['code'],cutoff,'0.00',
                problem='采购连续链路存在 '+str(purchase_chain['problem_count'])+' 项异常，请核对采购需求、订单、收货、库存、应付、付款/退款和总账凭证。',
                basis={'problem_count':purchase_chain['problem_count'],
                       'date_order_problem_count':purchase_date_order_problems,
                       'supplier_problem_count':purchase_supplier_problems,
                       'supplier_profile_missing_count':purchase_supplier_profile_missing},
                source_label='采购连续链路核对',explanation='按截止日采购订单、收货库存流水、应付发票、付款/退款、预付款、凭证关系和供应商采购档案快照重建，异常只阻断结账，不覆盖原采购业务或历史报告。'))
        purchase_source_integrity=self.purchase_source_integrity_at(month+'-01',cutoff)
        # A source row can be structurally valid while its retained source
        # date falls outside the closing month.  Such cross-period links must
        # still enter the period gate: otherwise the close silently ignores a
        # purchase source that needs an independent cross-period decision.
        if purchase_source_integrity['problem_count'] or purchase_source_integrity.get('cross_period_count'):
            source_row={'id':'purchase-source-integrity:'+month,'version':1,
                        'data':{'code':'PURCHASE-SOURCE-INTEGRITY-'+month,'status':'posted','posting_date':cutoff}}
            entries.append(source_item('purchase_source_integrity',source_row,source_row['data']['code'],cutoff,'0.00',
                problem='采购来源、版本或库存/应付/付款/总账凭证存在 '+str(purchase_source_integrity['problem_count'])+' 项异常'+('，另有 '+str(purchase_source_integrity.get('cross_period_count',0))+' 项跨期间来源需独立审批' if purchase_source_integrity.get('cross_period_count') else '')+'，请回采购工作台核对来源版本和跨期间依据。',
                basis={'problem_count':purchase_source_integrity['problem_count'],'cross_period_count':purchase_source_integrity.get('cross_period_count',0)},
                cross_period_reviewable=bool(purchase_source_integrity.get('cross_period_count')),
                source_label='采购来源完整性核对',explanation='按采购需求、供应商报价、订单/变更、收货库存、应付发票、付款/退款、采购预付/核销和总账凭证的保存来源版本重建，跨期间来源异常只阻断结账，不改写原业务或历史报告。'))
        inventory_valuation=self.inventory_valuation_integrity_at(month+'-01',cutoff)
        if inventory_valuation['problem_count']:
            valuation_row={'id':'inventory-valuation:'+month,'version':1,
                           'data':{'code':'INVENTORY-VALUATION-'+month,'status':'posted','posting_date':cutoff}}
            entries.append(source_item('inventory_valuation_integrity',valuation_row,valuation_row['data']['code'],cutoff,'0.00',
                problem='库存价值完整性存在 '+str(inventory_valuation['problem_count'])+' 项异常，请核对库存流水、来源原单、批次余额和存货凭证。',
                basis={'problem_count':inventory_valuation['problem_count'],'movement_count':inventory_valuation['movement_count']},
                source_label='库存价值完整性核对',explanation='按截止日库存流水、来源原单、批次历史余额及总账存货科目变动重建，异常只阻断结账，不覆盖库存、采购、销售或总账历史。'))
        sales_chain=self.sales_chain_at(month+'-01',cutoff)
        if sales_chain['problem_count']:
            chain_row={'id':'sales-chain:'+month,'version':1,
                       'data':{'code':'SALES-CHAIN-'+month,'status':'posted','posting_date':cutoff}}
            entries.append(source_item('sales_chain_reconciliation',chain_row,chain_row['data']['code'],cutoff,'0.00',
                problem='销售连续链路存在 '+str(sales_chain['problem_count'])+' 项异常，请核对销售订单、交付、发票、退回、收退款和总账凭证。',
                basis={'problem_count':sales_chain['problem_count']},
                source_label='销售连续链路核对',explanation='按截止日销售订单、交付库存流水、销售发票、退回、客户收退款和凭证关系重建，异常只阻断结账，不覆盖原业务或历史报告。'))
        sales_source_integrity=self.sales_source_integrity_at(month+'-01',cutoff)
        if sales_source_integrity['problem_count']:
            source_row={'id':'sales-source-integrity:'+month,'version':1,
                        'data':{'code':'SALES-SOURCE-INTEGRITY-'+month,'status':'posted','posting_date':cutoff}}
            entries.append(source_item('sales_source_integrity',source_row,source_row['data']['code'],cutoff,'0.00',
                problem='销售来源、版本或客户/库存/资金凭证存在 '+str(sales_source_integrity['problem_count'])+' 项异常，请回销售工作台核对原单和历史。',
                basis={'problem_count':sales_source_integrity['problem_count']},
                source_label='销售来源完整性核对',explanation='按销售订单、客户快照、交付版本、发票/退回来源、客户收退款、库存流水、银行凭据和总账凭证重建，异常只阻断结账，不改写销售或历史报告。'))
        sales_reversal_integrity=self.sales_reversal_integrity_at(month+'-01',cutoff)
        if sales_reversal_integrity['problem_count']:
            reversal_row={'id':'sales-reversal-integrity:'+month,'version':1,
                          'data':{'code':'SALES-REVERSAL-INTEGRITY-'+month,'status':'posted','posting_date':cutoff}}
            entries.append(source_item('sales_reversal_integrity',reversal_row,reversal_row['data']['code'],cutoff,'0.00',
                problem='销售冲销、更正或反向凭证存在 '+str(sales_reversal_integrity['problem_count'])+' 项异常，请核对原销售单、冲销申请和反向凭证。',
                basis={'problem_count':sales_reversal_integrity['problem_count']},
                source_label='销售冲销完整性核对',explanation='按销售原单、冲销申请、原总账凭证和反向凭证的目标、版本、状态与日期重建，异常只阻断结账，不改写销售、应收或历史报告。'))
        expense_chain=self.expense_chain_at(month+'-01',cutoff)
        if expense_chain['problem_count']:
            chain_row={'id':'expense-chain:'+month,'version':1,
                       'data':{'code':'EXPENSE-CHAIN-'+month,'status':'posted','posting_date':cutoff}}
            entries.append(source_item('expense_chain_reconciliation',chain_row,chain_row['data']['code'],cutoff,'0.00',
                problem='报销连续链路存在 '+str(expense_chain['problem_count'])+' 项异常，请核对原报销、费用入账、付款/退款和总账凭证。',
                basis={'problem_count':expense_chain['problem_count']},
                source_label='报销连续链路核对',explanation='按截止日原报销申请版本、费用入账、实际资金归属和付款/退款凭证关系重建，异常只阻断结账，不覆盖原申请或历史报告。'))
        expense_source_integrity=self.expense_source_integrity_at(month+'-01',cutoff)
        if expense_source_integrity['problem_count']:
            expense_row={'id':'expense-source-integrity:'+month,'version':1,
                         'data':{'code':'EXPENSE-SOURCE-INTEGRITY-'+month,'status':'posted','posting_date':cutoff}}
            entries.append(source_item('expense_source_integrity',expense_row,expense_row['data']['code'],cutoff,'0.00',
                problem='报销原申请、预算预留、费用明细、原生资金或总账来源存在 '+str(expense_source_integrity['problem_count'])+' 项异常，请回报销工作台核对。',
                basis={'problem_count':expense_source_integrity['problem_count']},
                source_label='报销来源完整性核对',explanation='按原报销申请版本、预算预留、费用明细、原生资金归属、银行凭据和总账来源重建，异常只阻断结账，不改写报销、资金或历史报告。'))
        asset_chain=self.asset_chain_at(month+'-01',cutoff)
        if asset_chain['problem_count']:
            chain_row={'id':'asset-chain:'+month,'version':1,
                       'data':{'code':'ASSET-CHAIN-'+month,'status':'posted','posting_date':cutoff}}
            entries.append(source_item('asset_chain_reconciliation',chain_row,chain_row['data']['code'],cutoff,'0.00',
                problem='固定资产连续链路存在 '+str(asset_chain['problem_count'])+' 项异常，请核对资本化、折旧、处置和总账凭证。',
                basis={'problem_count':asset_chain['problem_count']},
                source_label='固定资产连续链路核对',explanation='按截止日资产资本化、折旧、处置核销和总账凭证关系重建，异常只阻断结账，不覆盖资产卡片或历史报告。'))
        asset_source_integrity=self.asset_source_integrity_at(month+'-01',cutoff)
        if asset_source_integrity['problem_count']:
            asset_row={'id':'asset-source-integrity:'+month,'version':1,
                       'data':{'code':'ASSET-SOURCE-INTEGRITY-'+month,'status':'posted','posting_date':cutoff}}
            entries.append(source_item('asset_source_integrity',asset_row,asset_row['data']['code'],cutoff,'0.00',
                problem='资产来源、版本、维修费用或总账凭证存在 '+str(asset_source_integrity['problem_count'])+' 项异常，请回资产工作台核对。',
                basis={'problem_count':asset_source_integrity['problem_count']},
                source_label='资产来源完整性核对',explanation='按资产入账来源、资产卡片版本、库存资本化流水、折旧/处置、维修应付与付款和总账凭证重建，异常只阻断结账，不改写资产或历史报告。'))
        payroll_chain=self.payroll_chain_at(month+'-01',cutoff)
        if payroll_chain['problem_count']:
            chain_row={'id':'payroll-chain:'+month,'version':1,
                       'data':{'code':'PAYROLL-CHAIN-'+month,'status':'posted','posting_date':cutoff}}
            entries.append(source_item('payroll_chain_reconciliation',chain_row,chain_row['data']['code'],cutoff,'0.00',
                problem='工资连续链路存在 '+str(payroll_chain['problem_count'])+' 项异常，请核对核准汇总、费用入账、付款/收回和总账凭证。',
                basis={'problem_count':payroll_chain['problem_count']},
                source_label='工资连续链路核对',explanation='按截止日核准工资汇总、工资费用入账、工资净额/待缴款/其他扣款资金登记和凭证关系重建，异常只阻断结账，不复制员工明细或改写原工资资料。'))
        service_chain=self.service_chain_at(month+'-01',cutoff)
        if service_chain['problem_count']:
            chain_row={'id':'service-chain:'+month,'version':1,
                       'data':{'code':'SERVICE-CHAIN-'+month,'status':'posted','posting_date':cutoff}}
            entries.append(source_item('service_chain_reconciliation',chain_row,chain_row['data']['code'],cutoff,'0.00',
                problem='服务履约连续链路存在 '+str(service_chain['problem_count'])+' 项异常，请核对实际履约、抵减、资金、预付款核销和总账凭证。',
                basis={'problem_count':service_chain['problem_count']},
                source_label='服务履约连续链路核对',explanation='按截止日实际履约、红字/抵减、应收/应付资金、预付款核销、非现金差额和凭证关系重建，异常只阻断结账，不把合同约定直接作为收入或费用。'))
        service_source_integrity=self.service_source_integrity_at(month+'-01',cutoff)
        if service_source_integrity['problem_count']:
            service_row={'id':'service-source-integrity:'+month,'version':1,
                         'data':{'code':'SERVICE-SOURCE-INTEGRITY-'+month,'status':'posted','posting_date':cutoff}}
            entries.append(source_item('service_source_integrity',service_row,service_row['data']['code'],cutoff,'0.00',
                problem='服务原往来、履约、资金、预付款核销或总账来源存在 '+str(service_source_integrity['problem_count'])+' 项异常，请回服务工作台核对。',
                basis={'problem_count':service_source_integrity['problem_count']},
                source_label='服务来源完整性核对',explanation='按原往来版本与来源指纹、实际履约、抵减、资金、预付款核销、非现金结算和总账凭证重建，异常只阻断结账，不改写服务或历史报告。'))
        finance_reversal_integrity=self.finance_reversal_integrity_at(month+'-01',cutoff)
        if finance_reversal_integrity['problem_count']:
            reversal_row={'id':'finance-reversal-integrity:'+month,'version':1,
                         'data':{'code':'FINANCE-REVERSAL-INTEGRITY-'+month,'status':'posted','posting_date':cutoff}}
            entries.append(source_item('finance_reversal_integrity',reversal_row,reversal_row['data']['code'],cutoff,'0.00',
                problem='报销、资产、工资、服务或其他职能冲销关系存在 '+str(finance_reversal_integrity['problem_count'])+' 项异常，请核对原单、冲销申请和反向凭证。',
                basis={'problem_count':finance_reversal_integrity['problem_count']},
                source_label='职能冲销完整性核对',explanation='按职能原单、冲销申请、原总账凭证和反向凭证的目标、版本、状态与日期重建，异常只阻断结账，不改写职能业务或历史报告。'))
        budget_control=self.budget_control_at(month+'-01',cutoff,{})
        if budget_control['problem_count']:
            budget_row={'id':'budget-control:'+month,'version':1,
                        'data':{'code':'BUDGET-CONTROL-'+month,'status':'approved','posting_date':cutoff}}
            entries.append(source_item('budget_control_reconciliation',budget_row,budget_row['data']['code'],cutoff,'0.00',
                problem='预算控制存在 '+str(budget_control['problem_count'])+' 项超额或归属异常，请核对预算占用和预算调整。',
                basis={'problem_count':budget_control['problem_count']},
                source_label='预算控制核对',explanation='按整月采购承诺、费用入账和预留释放重建预算占用，异常只阻断结账，不覆盖原预算、业务单据或历史占用记录。'))
        voucher_gl=self.voucher_gl_integrity_at(month+'-01',cutoff,{})
        if voucher_gl['problem_count']:
            voucher_row={'id':'voucher-gl:'+month,'version':1,
                         'data':{'code':'VOUCHER-GL-'+month,'status':'posted','posting_date':cutoff}}
            entries.append(source_item('voucher_gl_integrity',voucher_row,voucher_row['data']['code'],cutoff,'0.00',
                problem='凭证与总账明细存在 '+str(voucher_gl['problem_count'])+' 项异常，请核对原单、凭证分录和总账明细。',
                basis={'problem_count':voucher_gl['problem_count']},
                source_label='凭证总账完整性核对',explanation='按截止日凭证借贷、科目、来源原单、来源版本和总账明细重建，异常只阻断结账，不自动补记或改写原凭证。'))
        employee_advance_chain=self.employee_advance_chain_at(month+'-01',cutoff,{})
        if employee_advance_chain['problem_count']:
            advance_row={'id':'employee-advance-chain:'+month,'version':1,
                         'data':{'code':'EMPLOYEE-ADVANCE-CHAIN-'+month,'status':'posted','posting_date':cutoff}}
            entries.append(source_item('employee_advance_chain',advance_row,advance_row['data']['code'],cutoff,'0.00',
                problem='员工借款连续链路存在 '+str(employee_advance_chain['problem_count'])+' 项来源或归属异常，请核对申请、实际发放、员工应收及后续核销。',
                basis={'problem_count':employee_advance_chain['problem_count']},
                source_label='员工借款连续链路核对',explanation='按批准申请、已确认实际付款、原生员工应收和归还/核销/工资抵扣事实重建，异常只阻断结账，不复制或重算原员工借款。'))
        employee_advance_source_integrity=self.employee_advance_source_integrity_at(month+'-01',cutoff,{})
        if employee_advance_source_integrity['problem_count']:
            advance_source_row={'id':'employee-advance-source-integrity:'+month,'version':1,
                               'data':{'code':'EMPLOYEE-ADVANCE-SOURCE-INTEGRITY-'+month,'status':'posted','posting_date':cutoff}}
            entries.append(source_item('employee_advance_source_integrity',advance_source_row,advance_source_row['data']['code'],cutoff,'0.00',
                problem='员工借款原生应收、实际发放或旧借款采用来源存在 '+str(employee_advance_source_integrity['problem_count'])+' 项异常，请逐笔回原资料核对。',
                basis={'problem_count':employee_advance_source_integrity['problem_count']},
                source_label='员工借款来源完整性核对',explanation='按原生员工应收、实际发放/旧借款采用绑定、来源版本、指纹和原件关系重建，未明确关联的旧借款只阻断结账，不自动采用或新增债权。'))
        financial_close=self.financial_close_integrity_at(month+'-01',cutoff,{},_period_gate=True)
        if financial_close['problem_count']:
            close_row={'id':'financial-close:'+month,'version':1,
                       'data':{'code':'FINANCIAL-CLOSE-'+month,'status':'posted','posting_date':cutoff}}
            entries.append(source_item('financial_close_integrity',close_row,close_row['data']['code'],cutoff,'0.00',
                problem='财务结账完整性存在 '+str(financial_close['problem_count'])+' 项异常，请核对管理报表、损益结转和期末来源。',
                basis={'problem_count':financial_close['problem_count']},
                 source_label='财务结账完整性核对',explanation='按总账试算、管理资产负债与利润、已记账损益结转及其凭证来源版本和期末来源准备状态重建，异常只阻断结账，不改写原凭证或历史报告。'))
        payroll_receipts=self.payroll_receipt_audit_at(month+'-01',cutoff,{})
        if payroll_receipts['problem_count']:
            payroll_row={'id':'payroll-receipt-audit:'+month,'version':1,
                         'data':{'code':'PAYROLL-RECEIPT-AUDIT-'+month,'status':'posted','posting_date':cutoff}}
            entries.append(source_item('payroll_receipt_audit',payroll_row,payroll_row['data']['code'],cutoff,'0.00',
                problem='工资到账来源存在 '+str(payroll_receipts['problem_count'])+' 项未关联或不可读异常，请回工资与人事来源核对。',
                basis={'problem_count':payroll_receipts['problem_count']},
                source_label='工资到账来源核对',explanation='按已记账工资入账与核准到账的原付款或零净额来源重建，异常只阻断结账，不复制员工明细或改写工资批次。'))
        supplier_refunds=self.supplier_refund_audit_at(month+'-01',cutoff,{})
        if supplier_refunds['problem_count']:
            refund_row={'id':'supplier-refund-audit:'+month,'version':1,
                        'data':{'code':'SUPPLIER-REFUND-AUDIT-'+month,'status':'posted','posting_date':cutoff}}
            entries.append(source_item('supplier_refund_audit',refund_row,refund_row['data']['code'],cutoff,'0.00',
                problem='供应商退款来源存在 '+str(supplier_refunds['problem_count'])+' 项异常，请核对原付款、供应商和累计退款。',
                basis={'problem_count':supplier_refunds['problem_count']},
                source_label='供应商退款来源核对',explanation='按退款总账凭证及其来源版本、原付款方向、供应商、退款明细和累计退款上限重建，异常只阻断结账，不自动补原付款指针。'))
        cash_links=self.cash_link_audit_at(month+'-01',cutoff)
        if cash_links['problem_count']:
            cash_row={'id':'cash-link-audit:'+month,'version':1,
                      'data':{'code':'CASH-LINK-AUDIT-'+month,'status':'posted','posting_date':cutoff}}
            entries.append(source_item('cash_link_audit',cash_row,cash_row['data']['code'],cutoff,'0.00',
                problem='银行流水与 ERP 资金单据存在 '+str(cash_links['problem_count'])+' 项关联异常，请核对原流水、匹配历史和资金凭证。',
                basis={'problem_count':cash_links['problem_count']},
                source_label='银行资金关联核对',explanation='按银行原文件、逐笔匹配/排除历史和 ERP 原资金单据重建，异常只阻断结账，不修改银行流水或新增凭证。'))
        purchase_payment=self.purchase_payment_integrity_at(month+'-01',cutoff,{})
        if purchase_payment['problem_count']:
            payment_row={'id':'purchase-payment-integrity:'+month,'version':1,
                         'data':{'code':'PURCHASE-PAYMENT-INTEGRITY-'+month,'status':'posted','posting_date':cutoff}}
            entries.append(source_item('purchase_payment_integrity',payment_row,payment_row['data']['code'],cutoff,'0.00',
                problem='采购付款、退款或预付款核销存在 '+str(purchase_payment['problem_count'])+' 项异常，请核对应付明细、原付款、银行凭据和总账来源。',
                basis={'problem_count':purchase_payment['problem_count'],'totals':purchase_payment.get('totals',{})},
                source_label='采购付款与预付款核对',explanation='按截止日付款/退款、采购预付款、预付款核销和应付发票行重建，异常只阻断结账，不自动新增资金或修复历史。'))
        purchase_reversals=self.purchase_reversal_integrity_at(month+'-01',cutoff,{})
        if purchase_reversals['problem_count'] or purchase_reversals.get('cross_period_count'):
            reversal_row={'id':'purchase-reversal-integrity:'+month,'version':1,
                          'data':{'code':'PURCHASE-REVERSAL-INTEGRITY-'+month,'status':'posted','posting_date':cutoff}}
            entries.append(source_item('purchase_reversal_integrity',reversal_row,reversal_row['data']['code'],cutoff,'0.00',
                problem='采购冲销、更正或反向凭证存在 '+str(purchase_reversals['problem_count'])+' 项异常'+('，另有 '+str(purchase_reversals.get('cross_period_count',0))+' 项跨期间更正需独立审批' if purchase_reversals.get('cross_period_count') else '')+'，请核对原单、冲销申请和总账反向凭证。',
                basis={'problem_count':purchase_reversals['problem_count'],'cross_period_count':purchase_reversals.get('cross_period_count',0)},cross_period_reviewable=bool(purchase_reversals.get('cross_period_count')),
                 source_label='采购冲销与反向凭证核对',explanation='按采购原单、冲销申请、原总账凭证及其来源版本、反向凭证及其来源版本的目标、版本、状态与日期重建，异常只阻断结账，不自动补冲销。'))
        stock_corrections=self.stock_correction_integrity_at(month+'-01',cutoff,{})
        if stock_corrections['problem_count']:
            correction_row={'id':'stock-correction-integrity:'+month,'version':1,
                            'data':{'code':'STOCK-CORRECTION-INTEGRITY-'+month,'status':'posted','posting_date':cutoff}}
            entries.append(source_item('stock_correction_integrity',correction_row,correction_row['data']['code'],cutoff,'0.00',
                problem='库存更正来源存在 '+str(stock_corrections['problem_count'])+' 项异常，请核对原库存单、反向流水、反向凭证和替换库存单。',
                basis={'problem_count':stock_corrections['problem_count']},
                source_label='库存更正来源完整性',explanation='按库存更正申请、原库存单、反向库存流水、反向总账凭证和替换库存单重建，异常只阻断结账，不自动修复历史。'))
        purchase_changes=self.purchase_change_integrity_at(month+'-01',cutoff,{})
        if purchase_changes['problem_count'] or purchase_changes.get('cross_period_count'):
            change_row={'id':'purchase-change-integrity:'+month,'version':1,
                        'data':{'code':'PURCHASE-CHANGE-INTEGRITY-'+month,'status':'posted','posting_date':cutoff}}
            entries.append(source_item('purchase_change_integrity',change_row,change_row['data']['code'],cutoff,'0.00',
                problem='采购订单变更存在 '+str(purchase_changes['problem_count'])+' 项来源或版本异常'+('，另有 '+str(purchase_changes.get('cross_period_count',0))+' 项跨期间更正需独立审批' if purchase_changes.get('cross_period_count') else '')+'，请核对原订单快照、审批、新报价和生效关系。',
                basis={'problem_count':purchase_changes['problem_count'],'cross_period_count':purchase_changes.get('cross_period_count',0)},cross_period_reviewable=bool(purchase_changes.get('cross_period_count')),
                source_label='采购订单变更核对',explanation='按采购订单变更原快照、申请/生效版本、审批人、新报价和连续变更关系重建，异常只阻断结账，不自动重放或撤回变更。'))
        purchase_settlements=self.purchase_settlement_integrity_at(month+'-01',cutoff,{})
        if purchase_settlements['problem_count']:
            settlement_row={'id':'purchase-settlement-integrity:'+month,'version':1,
                            'data':{'code':'PURCHASE-SETTLEMENT-INTEGRITY-'+month,'status':'posted','posting_date':cutoff}}
            entries.append(source_item('purchase_settlement_integrity',settlement_row,settlement_row['data']['code'],cutoff,'0.00',
                problem='采购非现金结算差额存在 '+str(purchase_settlements['problem_count'])+' 项异常，请核对应付明细、方向、累计余额和总账凭证。',
                basis={'problem_count':purchase_settlements['problem_count'],'totals':purchase_settlements.get('totals',{})},
                source_label='采购非现金结算核对',explanation='按应付发票、付款/退货、非现金差额明细、来源版本和总账来源重建，异常只阻断结账，不自动调整原发票或生成资金。'))
        if len(entries)+len(excluded)>MAX_SOURCES:raise Conflict('完整期末来源较多，请先核对分期归档安排，不能截断后作为已完成依据。')
        all_reviews=self.rows(REVIEW_KIND,status='approved');reviews=[x for x in all_reviews if x['data']['month']==month]
        receipts=self.rows('period_source_receipt')
        for receipt in receipts:self._require_period_receipt_shape(receipt)
        native_rows={x['key']:x for x in entries}
        for entry in entries:
            problem=entry.get('problem','');matches=[]
            if entry.get('erp_kind'):
                matches=[r for r in documents if r['kind']==PREFIX+entry['erp_kind'] and
                    (r['id']==entry['source_id'] if entry['match_field']=='id' else r['data'].get(entry['match_field'])==entry['source_id'])]
            elif entry.get('attestation'):
                matches=[r for r in documents if r['kind']==PREFIX+'service_accrual' and r['data'].get('native_obligation_id')==entry['source_id'] and r['data'].get('performance_on','')<=cutoff and r['data'].get('status')!='cancelled']
                matches.extend(r for r in documents if r['kind']==PREFIX+'obligation_conclusion' and r['data'].get('native_obligation_id')==entry['source_id'] and r['data'].get('posting_date','')<=cutoff and r['data'].get('status')=='approved')
                matches.extend(r for r in documents if r['kind']==PREFIX+'service_credit' and r['data'].get('native_obligation_id')==entry['source_id'] and r['data'].get('posting_date','')<=cutoff and r['data'].get('status')!='cancelled')
            elif entry.get('cash_total'):
                matches=[r for r in documents if r['kind'] in {PREFIX+'expense_settlement',PREFIX+'obligation_cash',PREFIX+'native_cash_journal',PREFIX+'native_cash_link'} and r['data'].get('native_cash_id')==entry['source_id'] and r['data'].get('status')=='posted']
            proofs=[self.period_document_proof(x) for x in sorted(matches,key=lambda r:r['id'])]
            active=[r for r in matches if r['data'].get('status')=='posted']
            before=[r for r in active if r['data'].get('linked_posting_date',r['data'].get('posting_date',''))<=cutoff];later=[r for r in active if r['data'].get('linked_posting_date',r['data'].get('posting_date',''))>cutoff]
            if entry.get('source_kind')=='asset_repair' and active:
                problem=''
            for row in active:
                d=row['data']
                if entry.get('basis_field') and d.get(entry['basis_field'])!=entry['expected_basis']:problem='原核准依据与入账来源不一致，请核对原单和对应凭证。'
                if not self.period_binding_valid(entry,row,snapshot):problem='原业务与入账关联不完整，请核对原单和原凭证。'
            if entry.get('attestation'):
                for row in active:
                    accrual=self.get(row['data']['accrual_id'],'service_accrual') if row['kind']==PREFIX+'service_credit' else row
                    binding={'source_id':accrual['id'],'binding_kind':access.ACCRUAL_KIND,'binding_field':'document_id'}
                    if accrual['data'].get('native_basis')!=entry['expected_basis'] or accrual['data'].get('native_obligation_id')!=entry['source_id']:
                        problem='原往来依据与实际履约不符，请核对原单。'
                    if not self.period_binding_valid(binding,accrual,snapshot):problem='实际履约与原业务关联不完整，请先核对。'
            amount=decimal(entry['amount'],signed=True)
            if entry.get('cash_total'):
                accounted=sum((decimal(self.period_document_amount(r),signed=True) for r in before),ZERO)
                future=sum((decimal(self.period_document_amount(r),signed=True) for r in later),ZERO)
                if accounted+future>amount:problem='原资金入账合计超过实际金额，请核对重复关联。'
                if len({r['data'].get('bank_account') for r in active})>1:problem='同一原资金使用了不同银行科目，请核对原归属后统一。'
                # Each split must have its own valid native attribution; the
                # raw cash check never legitimizes an unbound copied amount.
                for row in active:
                    parent_kind='expense_cash' if row['kind']==PREFIX+'expense_settlement' else 'obligation_cash'
                    key=parent_kind+':'+row['data'].get('native_allocation_id','')
                    item=native_rows.get(key)
                    if row['kind'] in {PREFIX+'native_cash_journal',PREFIX+'native_cash_link'}:
                        valid=self.period_cash_classification_valid(entry,row,snapshot)
                    else:valid=bool(item and self.period_binding_valid(item,row,snapshot))
                    if not valid:problem='部分资金尚无有效的资金分类或归属，请先核对原资金。'
                covered=accounted==amount;future_covered=accounted+future==amount and future>0
            else:
                accounted=sum((decimal(self.period_document_amount(r),signed=True) for r in before),ZERO)
                future=sum((decimal(self.period_document_amount(r),signed=True) for r in later),ZERO)
                covered=len(before)==1 and accounted==amount
                future_covered=len(active)==1 and future==amount and not before
                if not entry.get('attestation') and len(active)>1:problem='同一原始来源有多份有效入账，请先核对重复记录。'
                if not entry.get('attestation') and active and accounted+future!=amount:problem='原核准金额与关联入账金额不符，请先核对原单。'
            if entry.get('attestation'):
                state='pending_review';basis='需要确认截至本期是否已履约及实际履约是否全部登记；约定金额不直接计为收入费用。'
            elif amount==0 and not active and not problem:
                state='excluded';basis='原核准金额为零，保留来源，不另造费用或资金分录。'
            elif covered:
                state='accounted';basis='原始核准或实际资金已与本期末前的有效入账逐项对应。'
            elif future_covered:
                state='pending_cross_period';basis='已关联后期有效入账，仍须填写跨期依据并由其他审批人核对。'
            else:
                state='pending';basis='尚未完整入账，请先核对原单、实际履约或资金归属，完成入账后再结转或结账。'
            if problem:state='blocked';basis=problem
            digest=fingerprint({'source':entry['source_basis'],'month':month,'documents':proofs,'problem':problem,'state':state})
            approvals=[r for r in reviews if r['data']['source_key']==entry['key'] and r['data']['state_digest']==digest]
            if len(approvals)>1:raise Conflict('同一期间来源有多份有效核对，请保留原记录并处理重复审批。')
            review=approvals[0] if approvals else None
            if review and state=='blocked' and entry.get('source_kind')=='native_purchase_bridge' and review['data']['decision']=='native_purchase_excluded':
                state='excluded';basis='已由其他审批人确认该原生行政采购继续留在原行政台账，本期不复制或计入 ERP；原付款、原件和历史仍保留。'
            elif review and state=='blocked' and entry.get('cross_period_reviewable') and review['data']['decision']=='cross_period':
                state='cross_period';basis='已由其他审批人确认采购冲销或订单变更的跨期间处理依据，原业务日期、审批和历史仍保留。'
            elif review and state in {'pending_review','pending_cross_period'}:
                expected='performance_checked' if state=='pending_review' else 'cross_period'
                if review['data']['decision']==expected:state='reviewed' if expected=='performance_checked' else 'cross_period';basis='已按独立批准的履约核对或跨期依据处理，原单与原入账日期保留。'
            if not review and state=='pending_review' and entry.get('native_status')=='closed' and entry.get('closed_on'):
                prior=[r for r in all_reviews if r['data']['month']<month and r['data']['source_key']==entry['key'] and r['data']['decision']=='performance_checked'
                    and entry['closed_on']<=month_end(r['data']['month']) and r['data']['source_snapshot']['source_basis']==entry['source_basis'] and r['data']['source_snapshot']['documents']==proofs
                    and any(any(x.get('review_id')==r['id'] and x['key']==entry['key'] and x['state']=='reviewed' for x in saved['data']['items']) for saved in receipts if saved['data']['month']==r['data']['month'])]
                if prior:
                    review=max(prior,key=lambda r:r['data']['month']);state='reviewed'
                    basis='已结清往来沿用 '+review['data']['month']+' 月完整期末核对；原依据与履约未变，新业务或重开后需重新核对。'
            result.append({**entry,'state':state,'basis':basis,'state_digest':digest,'documents':proofs,'accounted':money(accounted),'later_accounted':money(future),
                'prior_reviews':[{'id':r['id'],'code':r['data']['code'],'applicable':r['data']['state_digest']==digest} for r in reviews if r['data']['source_key']==entry['key']],
                'review_id':review['id'] if review else None,'review_code':review['data']['code'] if review else None})
        for entry in result:
            if not entry.get('cash_total') or entry['state']!='pending_cross_period':continue
            parts=[x for x in result if x.get('cash_id')==entry['source_id'] and x['source_kind'] in {'expense_cash','obligation_cash'}]
            if parts and sum((decimal(x['amount']) for x in parts),ZERO)==decimal(entry['amount']) and all(x['state'] in {'accounted','cross_period'} for x in parts):
                entry['state']='cross_period';entry['basis']='原资金已按各有效归属分别入账或获准跨期，不再重复确认整笔资金。'
                entry['related_review_ids']=[x['review_id'] for x in parts if x.get('review_id')]
        blocking=[x for x in result if x['state'] in {'blocked','pending','pending_review','pending_cross_period'}]
        if not _private:
            for entry in [*result,*excluded]:entry.pop('participants',None)
        return {'month':month,'cutoff':cutoff,'ready':not blocking,'pending_count':len(blocking),'items':result,'excluded':excluded,
            'checked_heads':deepcopy(snapshot['heads']),'basis':'生成时核对当前公司已归属的业务资料及按原财务记录归属的资金，覆盖所选月末以前事项；无归属历史原资料保留，确认归属后再纳入。与历史总账发生额分列。实际履约需有依据，合同未来约定不直接记账；跨期须关联后期入账并单独审批。'}

    def period_require_ready(self,month):
        position=self.period_source_position(month)
        if not position['ready']:raise Conflict('本月期末来源还有 '+str(position['pending_count'])+' 项待处理，请先在经营核对页完成原单入账、履约核对或跨期审批，再结转或结账。')
        return position

    def save_period_source_receipt(self,position,reason):
        if not position['ready']:raise Conflict('期末来源尚未核对完成，请先处理待办，不能保存为已完成结账依据。')
        data={k:deepcopy(position[k]) for k in ('month','cutoff','ready','pending_count','items','excluded','checked_heads','basis')}
        digest=fingerprint(data)
        prior=[]
        for row in self.rows('period_source_receipt'):
            self._require_period_receipt_shape(row)
            if row['data']['month']==position['month'] and row['data']['fingerprint']==digest:prior.append(row)
        if len(prior)>1:raise Conflict('期末来源核对记录重复，请保留记录并核对。')
        if prior:return prior[0]
        if len(encoded(data).encode())>5_000_000:raise Conflict('完整期末依据较多，请先核对归档安排；不能截断后作为结账依据。')
        return self.new('period_source_receipt',{**data,'fingerprint':digest,'status':'saved','reason':reason,
            'document_ids':sorted({p['id'] for x in data['items'] for p in x['documents']}),
            'review_ids':sorted({r for x in data['items'] for r in [x.get('review_id'),*x.get('related_review_ids',[])] if r})})

    def period_review_values(self,body,*,exclude=None):
        values=fields(body,('month','source_key','state_digest','decision'),('month','source_key','state_digest','decision'))
        from .repository import text
        values['source_key']=text(values['source_key'],'期末来源',maximum=120)
        values['state_digest']=text(values['state_digest'],'核对依据',maximum=64)
        values['decision']=text(values['decision'],'处理类型',maximum=32)
        self.period(month_end(values['month']));position=self.period_source_position(values['month'],_private=True)
        source=next((x for x in position['items'] if x['key']==values['source_key']),None)
        if not source or source['state_digest']!=values['state_digest']:raise Conflict('该期末来源已改变，请刷新完整清单，重新核对后再保存。')
        decision=values['decision']
        allowed={'performance_checked','cross_period'}
        if source.get('source_kind')=='native_purchase_bridge':allowed.add('native_purchase_excluded')
        if decision not in allowed:raise Conflict('请选择履约核对、跨期处理或原生采购不纳入 ERP 的独立确认。')
        required='pending_review' if decision=='performance_checked' else 'blocked' if decision=='cross_period' and source.get('cross_period_reviewable') else 'pending_cross_period' if decision=='cross_period' else 'blocked'
        if source['state']!=required:raise Conflict('本来源当前不符合所选处理，请先完成原单或入账核对；不能直接跳过未入账金额。')
        if any(x['id']!=exclude and x['data']['month']==values['month'] and x['data']['source_key']==source['key'] and x['data']['status']=='pending' for x in self.rows(REVIEW_KIND)):
            raise Conflict('此来源已有待审批核对，请先处理原申请。')
        participants={x for x in source.get('participants',[]) if isinstance(x,str)}
        for proof in source['documents']:
            d=self.get(proof['id'])['data'];participants.update({d['business_owner'],*d.get('business_participants',[]),*d.get('fact_editors',[])})
        public={k:deepcopy(v) for k,v in source.items() if k not in {'participants','binding_kind','binding_field','expected_basis','basis_field','match_field','amount_field','prior_reviews'}}
        return {'month':values['month'],'posting_date':position['cutoff'],'source_key':source['key'],'decision':decision,
            'state_digest':source['state_digest'],'native_source_id':source['source_id'],'native_source_kind':source['source_kind'],
            'source_code':source['source_code'],'source_snapshot':public,'document_ids':[x['id'] for x in source['documents']],
            'business_participants':sorted(participants),'basis':'保留原业务与入账日期；核对须有独立审批，不新造费用、资金或合同履约。'}

    def create_period_source_review(self,body,reason):
        self.require('ADMIN','OPERATOR')
        if len(reason.strip())<6:raise Conflict('请填写至少六个字的期末处理原因，说明履约核对或跨期依据。')
        return self.new(REVIEW_KIND,{**self.period_review_values(body),'status':'draft','reason':reason,'evidence_not_before':timestamp()})

    def edit_period_source_review(self,row,body,reason):
        self.require('ADMIN','OPERATOR');self._require_period_review_shape(row);self.editable(row)
        if len(reason.strip())<6:raise Conflict('请填写至少六个字的期末处理原因。')
        values=self.period_review_values(body,exclude=row['id'])
        if any(values[k]!=row['data'][k] for k in ('month','source_key','decision')):raise Conflict('本申请的来源、月份和处理类型不能替换，请取消草稿后另建申请，原记录保留。')
        after=timestamp() if values['state_digest']!=row['data']['state_digest'] else row['data']['evidence_not_before']
        return self.save(row,{**row['data'],**values,'status':'draft','reason':reason,'evidence_not_before':after},'edit',reason)

    def period_review_originals(self,row):
        from core.record_evidence import RecordEvidence
        originals=RecordEvidence(self.store,row['kind'],None).metadata(row,self.db)
        if any(x.get('error') for x in originals):raise Conflict('期末核对原件需要重核，请保留现有记录并重新补充原件。')
        return originals

    def validate_period_source_review(self,row):
        d=self._require_period_review_shape(row);self.validate_posting_day(d['posting_date']);self.profit_posting_guard(d['posting_date'],row)
        current=self.period_review_values({k:d[k] for k in ('month','source_key','state_digest','decision')},exclude=row['id'])
        if any(current[k]!=d[k] for k in current):raise Conflict('原来源、入账或核对范围已变化，请撤回或退回后重新保存核对。')
        originals=self.period_review_originals(row)
        if (d['decision'] in {'performance_checked','native_purchase_excluded'} or (d['decision']=='cross_period' and (d.get('source_snapshot') or {}).get('cross_period_reviewable'))) and not any(x['at']>=d['evidence_not_before'] for x in originals):
            raise Conflict('请先补充本次来源核对依据原件，再提交审批；旧原件继续保留。')

    def approve_period_source_review(self,row,reason):
        self.approve_actor(row)
        if row['data']['status']!='pending':raise Conflict('请先提交期末来源核对审批。')
        self.validate_period_source_review(row)
        if any(x['actor']==self.username for x in self.period_review_originals(row)):raise Conflict('不能审批本人提供依据的期末核对，请交由其他审批人。')
        return self.save(row,{**row['data'],'status':'approved','approval':self.identity(),'approval_reason':reason},'approve',reason)

    def period_source_report_sheets(self,snapshot):
        data=snapshot.get('period_sources',{});rows=[['核对月份','来源类型','原单号','来源日期','原金额','当前有效关联的期末前入账','当前有效关联的后期入账','生成时核对状态','处理依据','核对单','关联入账单']]
        states={'blocked':'需修正原单','pending':'待入账或处理','pending_review':'待履约核对','pending_cross_period':'待跨期审批','accounted':'已入账','cross_period':'已核准跨期','reviewed':'已核准履约核对','excluded':'未计入'}
        from decimal import Decimal
        for x in data.get('items',[]):rows.append([data['month'],x['source_label'],x['source_code'],x['source_date'],Decimal(x['amount']),Decimal(x['accounted']),Decimal(x['later_accounted']),
            states[x['state']],x['basis'],x.get('review_code') or '', '、'.join(p['code'] for p in x['documents'])])
        notes=[['核对单','月份','原单号','处理类型','状态','本次适用性','原原因','审批人','审批意见']]
        from .reporting import STATES
        for row in snapshot.get('period_source_review_records',[]):
            d=row['data'];applies=any(x.get('review_id')==row['id'] for x in data.get('items',[]))
            notes.append([d['code'],d['month'],d['source_code'],'履约核对' if d['decision']=='performance_checked' else '跨期处理' if d['decision']=='cross_period' else '原生采购不纳入 ERP',STATES.get(d['status'],'待核对'),
                '本次采用' if applies else '仅保留历史，本次未采用',
                d['reason'],(d.get('approval') or {}).get('display_name',''),d.get('approval_reason','')])
        return [('期末业务来源核对',rows),('期末处理审批记录',notes)]

    def period_review_dependencies(self,object_id):
        rows=[]
        for row in self.rows(REVIEW_KIND,status='approved'):
            self._require_period_review_shape(row)
            if object_id in row['data']['document_ids']:rows.append(row)
        if rows:raise Conflict('本单仍作为已批准期末处理的依据，请先按原月份反结账、处理结转并撤销相关期末核对，再更正原入账。')
