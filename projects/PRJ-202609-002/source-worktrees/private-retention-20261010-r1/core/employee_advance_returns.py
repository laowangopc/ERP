"""Employee cash returns against exact funded receivables and posted GL sources."""
import base64
from copy import deepcopy
from uuid import uuid4
from core import people_authority
from core.attached_store import AttachedStore
from core.employee_advance_sources import PeopleRead
from core.employee_advance_funding import BINDING,PURPOSE,FinanceRead,funding_binding_shape
from core.employee_advance_return_rules import MARKER,covered
from core.record_evidence import unpack_original
from core.store import Conflict,Store
from core.workflow_files import MAX_CASE_BYTES
from core.erp_business.repository import identifier,day,text,timestamp,PREFIX,unique_lines
from core.erp_business.upstream_rules import ZERO,decimal,money,balanced_entries


class EmployeeAdvanceReturns:
    def advance_return_context(self,funding_id,participant):
        funding=self.get(identifier(funding_id),'native_cash_journal');self.readable(funding);d=funding['data']
        if not d.get('employee_advance_request_id') or d['status']!='posted':raise Conflict('请选择尚未冲销的实际发放原单。')
        raw=self.db.execute('SELECT * FROM '+participant.alias+'.records WHERE kind=? AND dedupe=?',(BINDING,'employee-advance-funding:'+funding['id'])).fetchone()
        binding=Store.row(raw) if raw else None;b=binding['data'] if binding else {}
        if binding:funding_binding_shape(binding,strict=True)
        if not b.get('active') or b.get('tenant_id')!=self.tenant or b.get('document_id')!=funding['id'] or b.get('journal_id')!=d['journal_id']:raise Conflict('原发放与员工应收归属待核对，请保留原单。')
        loan=participant.get(b['obligation_id']);f=loan['data']['facts'];link=loan['data'].get('office_employee_advance') or {}
        if loan['kind']!='obligation' or f.get('employee_category')!='loan' or f['direction']!='receivable' or link.get('document_id')!=funding['id'] or link.get('tenant_id')!=self.tenant or self.advance_loan_basis(loan,participant)!=b['loan_basis_sha256']:raise Conflict('原员工应收事实与发放依据不一致，请先核对。')
        people=AttachedStore(self.db,self.finance_service.people.people);view=PeopleRead(self.db,people.alias)
        employee=people_authority.employee(self.finance_service.people.people,f['employee_id'],self.tenant,view)
        subjects=people_authority.subject_actors(view,f['employee_id'])
        detail=self.finance_service.obligations.detail(loan,FinanceRead(self.db,participant.alias))
        if detail['problems']:raise Conflict('原员工应收存在来源或归还问题，请先核对原往来。')
        return {'funding':funding,'binding':binding,'loan':loan,'employee':employee,'subjects':subjects,'detail':detail}

    def advance_return_options(self,funding_id):
        self.advance_authority('operator')
        participant=AttachedStore(self.db,self.finance_service.store);c=self.advance_return_context(funding_id,participant)
        if c['loan']['data']['status']!='active':raise Conflict('原员工应收已结清或不在可归还阶段，请查看原记录。')
        reserved=sum((decimal(x['data']['total']) for x in self.rows('native_cash_journal',status='pending') if x['data'].get('employee_advance_return_of')==c['funding']['id']),ZERO)
        d=c['funding']['data']
        return {'funding_id':c['funding']['id'],'code':d['code'],'loan_id':c['loan']['id'],'loan_basis':c['detail']['fingerprint'],'available':money(max(decimal(c['detail']['remaining'])-reserved,ZERO)),
            'request_id':d['employee_advance_request_id'],'request_code':d['employee_advance_request_code'],'source_cash_id':d['native_cash_id'],'references':deepcopy(d['references']),'account':d['cash_slots'][0]['account']}

    def advance_return_values(self,v,snap,participant,*,exclude=None):
        if v.get('employee_advance_request_id') or v.get('employee_advance_approved_version') is not None or v.get('target_document_id') or v.get('native_purchase_allocation_id'):raise Conflict('归还请单独关联原发放，不另建申请或采用普通资金关联。')
        if type(v.get('source_version')) is not int or v['source_version']!=snap['cash']['version']:raise Conflict('归还所选原资金已有变化，请重新读取原流水。')
        c=self.advance_return_context(v['employee_advance_return_of'],participant);fund=c['funding'];d=fund['data'];f=snap['cash']['data']['facts'];loan=c['loan']
        if loan['data']['status']!='active' or v.get('employee_advance_loan_basis')!=c['detail']['fingerprint']:raise Conflict('原借款归还余额或材料已有变化，请刷新原发放后重新保存草稿。')
        if snap['cash']['data'].get('office_tenant_id')!=self.tenant or f['currency']!='CNY' or f['direction'] not in {'receipt','refund_in'}:raise Conflict('请选择明确归属本公司的人民币实际收回原款。')
        if f['direction']=='refund_in' and f.get('parent_id')!=d['native_cash_id'] or f['direction']=='receipt' and f.get('parent_id'):raise Conflict('原付款收回须对应同一发放原流水，不能按金额猜测原款。')
        if v.get('refund_of') not in {None,'',fund['id']}:raise Conflict('归还原款与原发放不一致，请重新核对。')
        norm=lambda x:''.join(str(x).split()).casefold()
        if norm(f['party']) not in {norm(c['employee']['data']['name']),norm(loan['data']['facts']['party']),norm(d['native_party'])}:raise Conflict('归还原款对方与原员工不一致，请核对原资金及员工资料。')
        when=self.validate_posting_day(v['posting_date']);self.chronology(when,f['occurred_on']);self.chronology(when,d['posting_date']);self.chronology(f['occurred_on'],d['native_occurred_on'])
        refs=deepcopy(d['references']);raw_refs=v.get('references') or {}
        if raw_refs and self.references(raw_refs)!=refs:raise Conflict('借款归还沿原发放归属，请在原业务更正归属。')
        raw=unique_lines(v.get('lines'),maximum=1)[0];amount=decimal(raw['amount'],positive=True);account=d['cash_slots'][0]['account']
        if raw.get('account') not in {None,account} or raw.get('parent_line_id') not in {None,d['cash_slots'][0]['id']}:raise Conflict('借款归还科目和明细须对应同一原发放。')
        self.account(account,purpose=PURPOSE);self.account(v['bank_account'],purpose='bank')
        reserved=ZERO
        for other in self.rows('native_cash_journal'):
            x=other['data']
            if other['id']==exclude or x.get('employee_advance_return_of')!=fund['id']:continue
            if x['status']=='pending':reserved+=decimal(x['total'])
            if x.get('journal_id'):
                self.chronology(when,x['posting_date']);self.chronology(f['occurred_on'],x['native_occurred_on'])
                if x['status']=='cancelled' and x.get('void_request_id'):self.chronology(when,self.get(x['void_request_id'],'void_request')['data']['posting_date'])
        if amount+reserved>decimal(c['detail']['remaining']):raise Conflict('本次加上待审批归还超过原员工应收余额，请核对分次归还与其他核销。')
        self.native_cash_capacity(snap,amount,v['bank_account'],exclude,None,when)
        self.check_cash_reference(f['reference'],v['bank_account'],when,'native_cash_journal',exclude=exclude,native_cash_id=snap['cash']['id'])
        summary=text(raw['summary'],'归还说明',maximum=200);slot={'id':raw['id'],'account':account,'amount':money(amount),'summary':summary,'references':refs,'counter_debit':False,'parent_line_id':d['cash_slots'][0]['id'],
            'cost_root_id':fund['id'],'cost_root_line_id':d['cash_slots'][0]['id']}
        entries=[{'id':str(uuid4()),'account':v['bank_account'],'debit':money(amount),'credit':'0.00','summary':summary,'dimensions':deepcopy(refs)},
            {'id':str(uuid4()),'account':account,'debit':'0.00','credit':money(amount),'summary':summary,'dimensions':deepcopy(refs)}]
        # Stable entry IDs allow submit/approve to compare source-derived facts.
        from uuid import uuid5,NAMESPACE_URL
        for item in entries:item['id']=str(uuid5(NAMESPACE_URL,snap['cash']['id']+':'+raw['id']+':'+item['account']))
        balanced_entries(entries);relation=text(v.get('party_relation',''),'归还对应依据',maximum=1000)
        if len(relation)<6:raise Conflict('请填写至少六个字的归还原款与借款对应依据。')
        return {'employee_advance_return_of':fund['id'],'employee_advance_loan_id':loan['id'],'employee_advance_loan_basis':c['detail']['fingerprint'],
            'employee_advance_return_request_id':d['employee_advance_request_id'],'employee_advance_return_request_code':d['employee_advance_request_code'],
            'native_cash_id':snap['cash']['id'],'native_cash_version':snap['cash']['version'],'native_cash_basis':snap['source_fp'],
            'native_cash_reference':f['reference'],'native_cash_account':f['account'],'native_cash_amount':f['amount'],'native_occurred_on':f['occurred_on'],'native_party':f['party'],'direction':f['direction'],
            'posting_date':when,'bank_account':v['bank_account'],'total':money(amount),'cash_slots':[slot],'entries':entries,
            'refund_of':fund['id'] if f['direction']=='refund_in' else None,'refund_slices':[{'parent_line_id':slot['parent_line_id'],'line_id':slot['id'],'amount':money(amount),'account':account,'references':deepcopy(refs),'cost_root_id':fund['id'],'cost_root_line_id':slot['parent_line_id']}] if f['direction']=='refund_in' else [],
            'references':refs,'coverage':'free','native_purchase_allocation_id':None,'native_purchase_id':None,'native_purchase_basis':None,
            'native_originals':deepcopy(snap['originals']),'party_relation':relation,
            'business_participants':sorted(c['subjects']|set(d['business_participants'])|{snap['cash']['data']['created_by'],*[x['actor'] for x in snap['originals']]})}

    def advance_return_post(self,row,journal,reason):
        d=row['data']
        if not d.get('employee_advance_return_of'):return None
        snap,participant=self.cash_snapshot(d['native_cash_id']);c=self.advance_return_context(d['employee_advance_return_of'],participant);loan=c['loan']
        if c['detail']['fingerprint']!=d['employee_advance_loan_basis'] or decimal(d['total'])>decimal(c['detail']['remaining']):raise Conflict('原员工应收余额已有变化，本次未入账，请刷新核对。')
        prior=self.db.execute('SELECT 1 FROM '+participant.alias+'.records WHERE dedupe=?',('employee-advance-return:'+row['id'],)).fetchone()
        if prior:raise Conflict('本次归还已有员工应收分配，请核对原结果。')
        native=self.finance_service.obligations;value=deepcopy(loan['data']);originals=[];size=sum(unpack_original(participant.get(ref),loan['id'],native.files.kind)[0]['size'] for ref in value['originals'])
        for source in snap['originals']:
            meta,raw=unpack_original(participant.get(source['id']),snap['cash']['id'],self.finance_service.files.kind);size+=len(raw)
            if len(value['originals'])+len(originals)>=160 or size>MAX_CASE_BYTES:raise Conflict('员工借款原件较多，请先安排完整归档。')
            ref=str(uuid4());participant.insert(ref,native.files.kind,{**{k:v for k,v in meta.items() if k!='id'},'owner_id':loan['id'],'source_owner_id':snap['cash']['id'],'source_original_id':source['id'],'employee_visible':meta.get('employee_visible') is True,'copied_by':self.username,'content_base64':base64.b64encode(raw).decode('ascii')});originals.append(ref)
        if not originals:raise Conflict('实际归还原款缺少确认原件，请先核对原流水。')
        event={'action':'settle','actor':self.username,'actor_identity':self.identity(),'at':timestamp(),'occurred_on':self.finance_service.today().isoformat(),'accounting_posted_on':d['posting_date'],'note':reason,'evidence_ids':originals}
        allocation=participant.insert(str(uuid4()),'obligation_settlement',{**event,'obligation_id':loan['id'],'term_key':'principal','entry_id':snap['cash']['id'],'reference':d['native_cash_reference'],'direction':d['direction'],'parent_id':snap['cash']['data']['facts'].get('parent_id'),
            'amount':d['total'],'source_fingerprint':d['native_cash_basis'],'purchase_allocation_id':None,'party_exception':d['party_relation'],'status':'active',
            MARKER:{'schema':1,'tenant_id':self.tenant,'document_id':row['id'],'funding_id':d['employee_advance_return_of'],'obligation_id':loan['id'],'journal_id':journal['id'],'posting_date':d['posting_date'],'actual_on':d['native_occurred_on']}},dedupe='employee-advance-return:'+row['id'])
        if len(value['history'])>=2000:raise Conflict('员工应收历史较多，请先安排完整归档。')
        value['originals'].extend(originals);value['history'].append({**event,'allocation_id':allocation['id']})
        participant.change(loan,value,'employee-advance.return-funded')
        # Added owned return proofs do not change the retained funded facts.
        b=deepcopy(c['binding']['data']);b['loan_basis_sha256']=self.advance_loan_basis(participant.get(loan['id']),participant)
        b['history'].append({'action':'return-proof-attached','actor':self.identity(),'at':timestamp(),'document_id':row['id'],'reason':reason})
        if len(b['history'])>2000:raise Conflict('发放关联历史较多，请先安排完整归档。')
        participant.change(c['binding'],b,'employee-advance.return-proofs')
        attr=self.cash_attribution(row,participant);a=deepcopy(attr['data']);a['native_obligation_allocation_id']=allocation['id']
        participant.change(attr,a,'employee-advance.return-cash-covered')
        covered(allocation,FinanceRead(self.db,participant.alias))
        return allocation

    def advance_return_reverse(self,target,request,reason):
        d=target['data'];self.advance_authority('reviewer');snap,participant=self.cash_snapshot(d['native_cash_id'],correction=True)
        c=self.advance_return_context(d['employee_advance_return_of'],participant)
        if self.username in c['subjects']:raise Conflict('不能核准本人借款归还的冲销，请交由其他审批人。')
        allocation=participant.get(d['employee_advance_return_allocation_id']);a=deepcopy(allocation['data']);mark=a.get(MARKER) or {}
        if allocation['kind']!='obligation_settlement' or a['status']!='active' or mark.get('document_id')!=target['id'] or mark.get('journal_id')!=d['journal_id'] or a['amount']!=d['total']:raise Conflict('归还分配与原凭证不一致，请保留记录核对。')
        covered(allocation,FinanceRead(self.db,participant.alias))
        if self.finance_service.refunds(FinanceRead(self.db,participant.alias),d['native_cash_id']):raise Conflict('原归还资金已有退款，请先核对后续原款和会计更正。')
        when=request['data']['posting_date']
        for other in self.rows('native_cash_journal'):
            x=other['data']
            if other['id']==target['id'] or x.get('employee_advance_return_of')!=d['employee_advance_return_of']:continue
            if x['status']=='pending':raise Conflict('本借款仍有待审批归还，请先处理该待办。')
            if x.get('journal_id'):
                self.chronology(when,x['posting_date'])
                if x.get('void_request_id'):self.chronology(when,self.get(x['void_request_id'],'void_request')['data']['posting_date'])
        event={'action':'release','actor':self.username,'actor_identity':self.identity(),'at':timestamp(),'occurred_on':self.finance_service.today().isoformat(),'accounting_posted_on':when,'note':reason,'evidence_ids':a['evidence_ids'],'allocation_id':allocation['id'],'reversal_id':request['id']}
        a.update(status='released',release=deepcopy(event));participant.change(allocation,a,'employee-advance.return-reversed')
        loan=c['loan'];value=deepcopy(loan['data'])
        if len(value['history'])>=2000:raise Conflict('员工应收历史较多，请先安排完整归档。')
        if value['status']=='closed':event['previous_closing']=deepcopy(value.get('closing'));value['status']='active'
        value['history'].append(event);participant.change(loan,value,'employee-advance.return-release')
