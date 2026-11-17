"""Actual non-stock performance to payable/receivable, with source credits.

Contract and native obligation amounts are ceilings, never recognition events.
Each performance amount requires its own originals, date and peer approval.
Actual native cash attribution is integrated separately, never fabricated here.
"""
from collections import defaultdict
from copy import deepcopy
from datetime import date

from core.store import Conflict
from .repository import fields,text,day,unique_lines,DIMENSIONS,PREFIX
from .upstream_rules import ZERO,decimal,money
from .valuation import apportion
from .payables import invoice_key
from .service_sources import ServiceNative


def same_party(a,b):return ''.join(a.split()).casefold()==''.join(b.split()).casefold()


class Services(ServiceNative):
    def _require_service_document_shape(self,row,kind=None):
        data=row.get('data') if isinstance(row,dict) else None
        actual=kind or (row.get('kind','').removeprefix(PREFIX) if isinstance(row,dict) else '')
        required={
            'service_accrual':('code','status','native_obligation_id','native_obligation_version','native_basis','native_approval','native_terms','direction','party_id','party_name','title','performance_on','posting_date','references','lines','total','created_by'),
            'service_credit':('code','status','accrual_id','accrual_code','native_obligation_id','direction','party_id','party_name','posting_date','credit_reference','credit_key','references','lines','total','created_by'),
        }.get(actual,())
        if not isinstance(data,dict) or row.get('kind')!=PREFIX+actual or any(key not in data or data.get(key) is None for key in required):
            raise Conflict('历史服务财务单缺少原往来、履约/抵减、金额、归属或审批依据，请保留原记录并核对。')
        if data.get('status') not in {'draft','returned','pending','posted','cancelled'} or not isinstance(data.get('references'),dict) or not isinstance(data.get('lines'),list):
            raise Conflict('历史服务财务单状态、归属或明细结构无法确认，请保留原记录并核对。')
        if data.get('status') in {'posted','cancelled'} and (not isinstance(data.get('approval'),dict) or not data.get('journal_id')):
            raise Conflict('已记账服务财务单缺少审批或总账凭证，请保留原记录并核对。')
        return data

    def service_claimed(self,obligation_id,term_key,*,exclude=None,exclude_credit=None):
        total=ZERO;accruals={r['id']:r for r in self.rows('service_accrual') if r['data']['native_obligation_id']==obligation_id
            and r['id']!=exclude and r['data']['status'] in {'pending','posted'}}
        for row in accruals.values():
            total+=sum((decimal(x['gross']) for x in row['data']['lines'] if x['term_key']==term_key),ZERO)
        for row in self.rows('service_credit',status='posted'):
            if row['id']==exclude_credit or row['data']['accrual_id'] not in accruals:continue
            total-=sum((decimal(x['gross']) for x in row['data']['lines'] if x['term_key']==term_key),ZERO)
        return total

    def service_invoice_unique(self,number,direction,party_id,*,exclude=None,posting_date=None,caller='service_accrual'):
        if not number:return
        key=invoice_key(number)
        for row in self.rows('service_accrual'):
            d=row['data']
            if row['id']==exclude or d['direction']!=direction or d.get('invoice_key')!=key or direction=='payable' and d['party_id']!=party_id:continue
            if d['status']!='cancelled':raise Conflict('同号发票已经用于履约入账，请核对原单，避免重复确认。')
            if posting_date and d.get('void_request_id'):self.chronology(posting_date,self.get(d['void_request_id'],'void_request')['data']['posting_date'])
        for kind in (('bill',) if direction=='payable' else ('sale_invoice',)):
            for row in self.rows(kind):
                d=row['data'];other=(d['references'].get('supplier') or {}).get('id') if direction=='payable' else d['customer']['id']
                if row['id']==exclude or d.get('invoice_key')!=key or direction=='payable' and other!=party_id:continue
                if d['status']!='cancelled' or kind=='sale_invoice' and caller=='service_accrual':
                    raise Conflict('同号发票已用于采购或销售记录，请沿原单处理，不能再次确认收入或费用。')
                if posting_date and d.get('void_request_id'):self.chronology(posting_date,self.get(d['void_request_id'],'void_request')['data']['posting_date'])

    def service_accrual_values(self,body,*,exclude=None):
        keys=('source_id','source_version','title','performance_on','posting_date','invoice_number','invoice_date','references','customer_id','party_relation','lines')
        v=fields(body,keys,('source_id','source_version','title','performance_on','posting_date','lines'))
        snap=self.service_snapshot(v['source_id']);source=snap['row'];d=source['data'];f=d['facts']
        if type(v['source_version']) is not int or v['source_version']!=source['version']:raise Conflict('原往来已有更新，请重新读取当前核准版本。')
        when=self.validate_posting_day(v['posting_date']);performed=day(v['performance_on'])
        self.chronology(when,f['booked_on'])
        self.chronology(when,performed)
        if performed>self.finance_service.today().isoformat():raise Conflict('实际履约日期不能晚于今天，请核对验收或交付依据。')
        for old in self.rows('service_accrual',status='cancelled'):
            if old['data']['native_obligation_id']==source['id'] and old['data'].get('void_request_id'):
                self.chronology(when,self.get(old['data']['void_request_id'],'void_request')['data']['posting_date'])
        raw_refs=fields(v.get('references',{}),DIMENSIONS);supplier_id=raw_refs.pop('supplier',None)
        refs=self.references(raw_refs);customer=None
        if supplier_id:refs['supplier']=self.historical_reference('supplier',supplier_id)
        if f['direction']=='payable':
            if not refs['supplier']:raise Conflict('请选择本往来的供应商归属。')
            party=refs['supplier'];party_id=party['id']
        else:
            customer=self.customer(v.get('customer_id'),active=False);party=customer;party_id=customer['id'];refs['customer']=deepcopy(customer)
        relation=text(v.get('party_relation',''),'主体关系说明',maximum=1000,required=False)
        if not same_party(party['name'],f['party']) and len(relation)<2:raise Conflict('所选主资料与原往来对方不同，请核对主体关系并写明依据。')
        number=text(v.get('invoice_number',''),'发票或结算凭据编号',maximum=100,required=False)
        invoice_date=day(v['invoice_date']) if v.get('invoice_date') else None
        if bool(number)!=bool(invoice_date):raise Conflict('发票或结算单号与开具日期请同时填写，尚未取得时可均留空。')
        if invoice_date:self.chronology(when,invoice_date)
        self.service_invoice_unique(number,f['direction'],party_id,exclude=exclude,posting_date=when)
        terms={x['key']:x for x in f['terms']};lines=[];seen=set()
        for raw in unique_lines(v['lines']):
            item=fields(raw,('id','term_key','description','net','tax'),('id','term_key','description','net','tax'))
            term=terms.get(item['term_key']) if isinstance(item['term_key'],str) else None
            if term is None or term['key'] in seen:raise Conflict('请选择不重复的原往来分期。')
            seen.add(term['key']);net,tax=decimal(item['net']),decimal(item['tax']);gross=net+tax;decimal(money(gross),positive=True)
            if tax and not number:raise Conflict('本次填写税额时，请同时保留相应发票编号、日期和原件依据。')
            used=self.service_claimed(source['id'],term['key'],exclude=exclude)
            cancelled=self.conclusion_cancelled(source['id'],term['key'])
            if used+gross+cancelled>decimal(term['amount']):raise Conflict('本次加上已入账或待审批金额超过原分期上限，请核对原单和抵减。')
            lines.append({'id':item['id'],'term_key':term['key'],'term_title':term['title'],'due_date':term['due'],
                'description':text(item['description'],'实际履约说明',maximum=200),'net':money(net),'tax':money(tax),'gross':money(gross)})
        total=sum((decimal(x['gross']) for x in lines),ZERO);decimal(money(total),positive=True)
        return {'native_obligation_id':source['id'],'native_obligation_version':source['version'],'native_obligation_code':f['code'],
            'native_basis':snap['basis'],'native_approval':deepcopy(snap['confirmation']),'source_summary':deepcopy(snap['source']),
            'native_terms':deepcopy(f['terms']),
            'direction':f['direction'],'party_id':party_id,'party_name':party['name'],'party_relation':relation,'customer':customer,
            'title':text(v['title'],'履约名称',maximum=120),'performance_on':performed,'posting_date':when,
            'invoice_number':number,'invoice_key':invoice_key(number) if number else None,'invoice_date':invoice_date,
            'references':refs,'lines':lines,'total':money(total),'net':money(sum((decimal(x['net']) for x in lines),ZERO)),
            'tax':money(sum((decimal(x['tax']) for x in lines),ZERO)),'business_participants':[snap['owner']['actor']]}

    def create_service_accrual(self,body,reason):
        self.require('ADMIN','OPERATOR');return self.new('service_accrual',{**self.service_accrual_values(body),'status':'draft','reason':reason})

    def validate_service_accrual(self,row):
        d=self._require_service_document_shape(row,'service_accrual');snap=self.service_snapshot(d['native_obligation_id'])
        raw={k:deepcopy(d[k]) for k in ('title','performance_on','posting_date','invoice_number','invoice_date','party_relation')}
        raw.update(source_id=d['native_obligation_id'],source_version=snap['row']['version'],customer_id=(d.get('customer') or {}).get('id'),
            references={k:(d['references'].get(k) or {}).get('id') for k in DIMENSIONS},
            lines=[{k:x[k] for k in ('id','term_key','description','net','tax')} for x in d['lines']])
        actual=self.service_accrual_values(raw,exclude=row['id'])
        # Progress (follow-ups, cash allocations and added originals) can
        # advance the native row version without changing its agreed facts.
        if any(actual[k]!=d[k] for k in actual if k not in {'native_obligation_version','source_summary'}):
            raise Conflict('原约定、审批或归属已有变化，请重新保存履约草稿后提交。')
        self.sale_evidence(row)

    def approve_service_accrual(self,row,reason):
        self.approve_actor(row)
        if row['data']['status']!='pending':raise Conflict('请先提交本次实际履约入账审批。')
        self.validate_service_accrual(row);d=row['data'];payable=d['direction']=='payable';entries=[]
        for line in d['lines']:
            entries.extend([self.entry('expense' if payable else 'revenue',line['net'],debit=payable,summary=line['description'],dimensions=d['references']),
                self.entry('input_tax' if payable else 'output_tax',line['tax'],debit=payable,summary='履约发票人工核对税额',dimensions=d['references']),
                self.entry('payable' if payable else 'receivable',line['gross'],debit=not payable,summary='确认服务应付' if payable else '确认服务应收',dimensions=d['references'])])
        source={**row,'data':{**d,'approval':self.identity(),'approval_reason':reason,'approval_source_version':self.service_source_snapshot['row']['version']}}
        journal=self.post_journal(source,d['posting_date'],entries,reason);self.bind_service_accrual(source,journal,reason)
        return self.save(row,{**source['data'],'status':'posted','journal_id':journal['id']},'post',reason)

    def service_credited(self,accrual_id,line_id,*,exclude=None,reserve=False,as_of=None):
        result={k:ZERO for k in ('gross','net','tax')}
        for row in self.rows('service_credit'):
            if row['id']==exclude or row['data']['accrual_id']!=accrual_id:continue
            selected=self.active_at(row,as_of) if as_of else row['data']['status'] in ({'pending','posted'} if reserve else {'posted'})
            if not selected:continue
            for line in row['data']['lines']:
                if line['accrual_line_id']==line_id:
                    for k in result:result[k]+=decimal(line[k])
        return result

    def service_credit_values(self,body,*,exclude=None):
        v=fields(body,('accrual_id','posting_date','credit_reference','lines'),('accrual_id','posting_date','credit_reference','lines'))
        accrual=self.get(v['accrual_id'],'service_accrual');d=accrual['data']
        if d['status']!='posted':raise Conflict('请选择已入账的原履约单据。')
        when=self.validate_posting_day(v['posting_date']);self.chronology(when,d['posting_date'])
        reference=text(v['credit_reference'],'抵减或红字凭据编号',maximum=120);ref_key=invoice_key(reference)
        if any(x['id']!=exclude and x['data']['status']!='cancelled' and x['data']['direction']==d['direction'] and x['data']['party_id']==d['party_id']
            and x['data']['credit_key']==ref_key for x in self.rows('service_credit')):raise Conflict('同一对方的该抵减凭据已有登记，请核对原记录。')
        original={x['id']:x for x in d['lines']};seen=set();lines=[]
        for item in unique_lines(v['lines']):
            item=fields(item,('id','accrual_line_id','amount','net','tax'),('id','accrual_line_id','amount'));source=original.get(item['accrual_line_id']) if isinstance(item['accrual_line_id'],str) else None
            if not source or source['id'] in seen:raise Conflict('请选择不重复的原履约明细。')
            seen.add(source['id']);used=self.service_credited(accrual['id'],source['id'],exclude=exclude,reserve=True)
            available={k:decimal(source[k])-used[k] for k in used};amount=decimal(item['amount'],positive=True)
            if amount>available['gross']:raise Conflict('本次抵减超过原明细剩余金额，请核对已办理和待审批记录。')
            if 'net' in item or 'tax' in item:
                if 'net' not in item or 'tax' not in item:raise Conflict('抵减未税金额与税额请同时填写，或均留空按原比例核对。')
                net,tax=decimal(item['net']),decimal(item['tax'])
                if net+tax!=amount or net>available['net'] or tax>available['tax']:raise Conflict('抵减金额或税额超过原明细余量，请核对实际红字或抵减凭据。')
            else:net=apportion(available['net'],amount,available['gross']);tax=amount-net
            lines.append({'id':item['id'],'accrual_line_id':source['id'],'term_key':source['term_key'],'description':source['description'],
                'gross':money(amount),'net':money(net),'tax':money(tax)})
        return {'accrual_id':accrual['id'],'accrual_code':d['code'],'native_obligation_id':d['native_obligation_id'],
            'direction':d['direction'],'party_id':d['party_id'],'party_name':d['party_name'],'title':'履约抵减 · '+d['code'],
            'posting_date':when,'credit_reference':reference,'credit_key':ref_key,'references':deepcopy(d['references']),
            'lines':lines,'total':money(sum((decimal(x['gross']) for x in lines),ZERO)),'business_participants':deepcopy(d['business_participants'])}

    def create_service_credit(self,body,reason):
        self.require('ADMIN','OPERATOR');return self.new('service_credit',{**self.service_credit_values(body),'status':'draft','reason':reason})

    def validate_service_credit(self,row):
        d=self._require_service_document_shape(row,'service_credit');raw={k:d[k] for k in ('accrual_id','posting_date','credit_reference')}
        raw['lines']=[{'id':x['id'],'accrual_line_id':x['accrual_line_id'],'amount':x['gross'],'net':x['net'],'tax':x['tax']} for x in d['lines']]
        actual=self.service_credit_values(raw,exclude=row['id'])
        if any(actual[k]!=d[k] for k in actual):raise Conflict('履约或抵减依据已有变化，请重新保存草稿后提交。')
        self.sale_evidence(row)

    def approve_service_credit(self,row,reason):
        self.approve_actor(row)
        if row['data']['status']!='pending':raise Conflict('请先提交履约抵减审批。')
        self.validate_service_credit(row);d=row['data'];payable=d['direction']=='payable';entries=[]
        self.settlement_guard_credit('service_accrual',d['accrual_id'],{x['accrual_line_id'] for x in d['lines']})
        for line in d['lines']:
            entries.extend([self.entry('payable' if payable else 'receivable',line['gross'],debit=payable,summary='核准服务履约抵减',dimensions=d['references']),
                self.entry('expense' if payable else 'revenue',line['net'],debit=not payable,summary='抵减原履约金额',dimensions=d['references']),
                self.entry('input_tax' if payable else 'output_tax',line['tax'],debit=not payable,summary='抵减原人工核对税额',dimensions=d['references'])])
        source={**row,'data':{**d,'approval':self.identity(),'approval_reason':reason}};journal=self.post_journal(source,d['posting_date'],entries,reason)
        return self.save(row,{**source['data'],'status':'posted','journal_id':journal['id']},'post',reason)

    def reverse_service(self,target,request,when,reason):
        kind=target['kind'].removeprefix(PREFIX);self._require_service_document_shape(target,kind);d=target['data']
        if target['kind']==PREFIX+'service_accrual':
            if any(x['data']['accrual_id']==target['id'] and x['data']['status'] in {'pending','posted'} for x in self.rows('service_credit')):
                raise Conflict('请先取消待审批抵减并冲销已入账抵减，再更正原履约。')
            for kind in ('obligation_cash','service_advance_apply'):
                if any(x['data']['status'] in {'pending','posted'} and (x['data'].get('accrual_id')==target['id'] or
                    any(a.get('accrual_id')==target['id'] for a in x['data'].get('applications',[]))) for x in self.rows(kind)):
                    raise Conflict('请先处理相关资金凭证和预付款核销，再更正原履约。')
            for kind in ('service_credit','obligation_cash','service_advance_apply'):
                for child in self.rows(kind,status='cancelled'):
                    c=child['data']
                    if c.get('void_request_id') and (c.get('accrual_id')==target['id'] or any(x['accrual_id']==target['id'] for x in c.get('applications',[]))):
                        self.chronology(when,self.get(c['void_request_id'],'void_request')['data']['posting_date'])
            self.unbind_service_accrual(target,request,when,reason)
        else:
            source=self.get(d['accrual_id'],'service_accrual')
            for term_key in {x['term_key'] for x in d['lines']}:
                amount=next(x['amount'] for x in self.get_native_term_facts(source) if x['key']==term_key)
                if self.service_claimed(d['native_obligation_id'],term_key,exclude_credit=target['id'])+self.conclusion_cancelled(d['native_obligation_id'],term_key)>decimal(amount):
                    raise Conflict('抵减后已有新的履约入账，请先更正后续记录，再撤销本次抵减。')
            if any(x['data']['status'] in {'pending','posted'} and x['data'].get('direction') in {'refund_in','refund_out'} and
                any(a.get('accrual_id')==d['accrual_id'] for a in x['data'].get('applications',[])) for x in self.rows('obligation_cash')):
                raise Conflict('原履约已有退款资金凭证，请先处理相关退款，再撤销抵减。')

    def get_native_term_facts(self,source):
        # Original approved terms are retained on the financial source, never
        # silently substituted with a later contract version during reversal.
        return source['data']['native_terms']

    def service_line_positions(self,accrual,*,as_of=None):
        selected=lambda row:self.active_at(row,as_of) if as_of else row['data']['status']=='posted'
        paid=defaultdict(lambda:ZERO)
        for row in self.rows('obligation_cash'):
            if not selected(row):continue
            cash=row['data'];sign=-1 if cash.get('direction') in {'refund_in','refund_out'} else 1
            for part in cash.get('applications') or []:
                if part['accrual_id']==accrual['id']:paid[part['term_key']]+=sign*decimal(part['amount'])
        for row in self.rows('service_advance_apply'):
            if selected(row) and row['data']['accrual_id']==accrual['id']:
                paid[row['data']['term_key']]+=decimal(row['data']['total'])
        result=[];adjustments=self.settlement_totals(accrual['id'],as_of=as_of)
        for line in accrual['data']['lines']:
            credited=self.service_credited(accrual['id'],line['id'],as_of=as_of)['gross']
            adjustment=adjustments[line['id']];balance=decimal(line['gross'])-credited-paid[line['term_key']]-adjustment
            result.append({'line_id':line['id'],'term_key':line['term_key'],'description':line['description'],'due_date':line['due_date'],
                'gross':line['gross'],'credit':money(credited),'paid':money(paid[line['term_key']]),'settlement':money(adjustment),'balance':money(balance),
                'outstanding':money(max(balance,ZERO)),'refund_due':money(max(-balance,ZERO))})
        return result

    def services_at(self,as_of,filters=None):
        result=[]
        for row in self.rows('service_accrual'):
            d=row['data']
            references=d.get('references') or {}
            if not self.active_at(row,as_of) or filters and any((references.get(k) or {}).get('id')!=v for k,v in filters.items() if v):continue
            positions=self.service_line_positions(row,as_of=as_of)
            credit=sum((decimal(x['credit']) for x in positions),ZERO);paid=sum((decimal(x['paid'],signed=True) for x in positions),ZERO)
            adjustment=sum((decimal(x['settlement'],signed=True) for x in positions),ZERO)
            balance=decimal(d['total'])-credit-paid-adjustment;unsettled=[x['due_date'] for x in positions if decimal(x['outstanding'])>0]
            due=min(unsettled) if unsettled else max((x['due_date'] for x in positions),default=d.get('performance_on',as_of))
            result.append({'id':row['id'],'version':row['version'],'code':d['code'],'title':d['title'],'direction':d['direction'],
                'native_obligation_id':d['native_obligation_id'],'native_obligation_code':d['native_obligation_code'],'party':d['party_name'],
                'invoice_number':d['invoice_number'],'performance_on':d['performance_on'],'posting_date':d['posting_date'],'due_date':due,
                'total':d['total'],'credit':money(credit),'paid':money(paid),'settlement':money(adjustment),'balance':money(balance),'outstanding':money(sum((decimal(x['outstanding']) for x in positions),ZERO)),
                'refund_due':money(sum((decimal(x['refund_due']) for x in positions),ZERO)),'overdue_days':max((date.fromisoformat(as_of)-date.fromisoformat(due)).days,0) if unsettled else 0,
                'positions':positions,
                'references':deepcopy(references),'basis':'按核准实际履约、抵减、会计资金、预付核销、独立非现金差额及冲销计算一次；合同约定不直接作为收入费用'})
        return result
