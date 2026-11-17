"""Dated customer balances, controlled receipt/refund and sales correction.

Receipt aggregation ports ErpFinanceReceiptServiceImpl.calculateTotalPrice
(MIT, Copyright (c) 2021 ruoyi-vue-pro, commit 4e0818dcd0db060a14427b96b939404a7f259451).
Current-store source locking, approval, refund attribution and GL are local code.
"""
from collections import defaultdict
from datetime import date
from copy import deepcopy
from hashlib import sha256
from uuid import uuid4
from core.store import Conflict,encoded
from .repository import fields,text,day,unique_lines,identifier,DIMENSIONS
from .upstream_rules import ZERO,UNIT,decimal,money,quantity,collection_totals
from .payables import invoice_key

SALE_ADVANCE_DOCUMENTS={'sale_advance','sale_advance_apply'}


class Receivables:
    def sale_position(self,delivery,*,as_of=None):
        self._require_sales_document_shape(delivery,'sale_delivery')
        cutoff=as_of or '2100-12-31';credit=collected=ZERO;proof=[];last=delivery['data']['posting_date']
        for row in self.rows('sale_return'):
            self._require_sales_document_shape(row,'sale_return')
            if not self.active_at(row,cutoff):continue
            matching=[x for x in row['data']['lines'] if x['delivery_id']==delivery['id']]
            if matching:
                credit+=sum((decimal(x['net'])+decimal(x['tax']) for x in matching),ZERO)
                proof.append([row['id'],row['version'],matching]);last=max(last,row['data']['posting_date'])
        for row in self.rows('sale_collection'):
            self._require_sales_document_shape(row,'sale_collection')
            if not self.active_at(row,cutoff):continue
            matching=[x for x in row['data']['allocations'] if x['delivery_id']==delivery['id']]
            if matching:
                collected+=sum((decimal(x['amount']) for x in matching),ZERO)*(1 if row['data']['direction']=='receipt' else -1)
                proof.append([row['id'],row['version'],matching]);last=max(last,row['data']['posting_date'])
        adjustments=self.settlement_totals(delivery['id'],as_of=cutoff);adjustment=adjustments['balance']
        for row in self.rows('settlement_adjustment'):
            if row['data']['target_id']==delivery['id'] and self.active_at(row,cutoff):
                proof.append([row['id'],row['version'],row['data']['lines']]);last=max(last,row['data']['posting_date'])
        total=decimal(delivery['data']['totals']['total']);balance=total-credit-collected-adjustment
        if collected<0 or credit>total:raise Conflict('应收或退款归属不一致，请保留原单并核对。')
        token=sha256(encoded([delivery['id'],delivery['version'],proof]).encode()).hexdigest()
        return {'total':money(total),'credit':money(credit),'collected':money(collected),'settlement':money(adjustment),'balance':money(balance),
            'outstanding':money(max(balance,ZERO)),'refund_due':money(max(-balance,ZERO)),
            'fingerprint':token,'last_date':last}

    def sale_collection_values(self,body,*,exclude=None):
        v=fields(body,('direction','bank_account','posting_date','allocations','correction_of'),('direction','bank_account','posting_date','allocations'))
        direction=v['direction']
        if not isinstance(direction,str) or direction not in {'receipt','refund'}:raise Conflict('请选择客户收款或退款。')
        when=day(v['posting_date']);self.period(when);self.account(v['bank_account'],purpose='bank')
        if self.finance_service and when>self.finance_service.today().isoformat():raise Conflict('请按实际资金日期登记，日期不能晚于今天。')
        lines=[];customer=None;participants=set();seen=set();provisional=defaultdict(lambda:ZERO)
        for raw in unique_lines(v['allocations']):
            raw=fields(raw,('id','delivery_id','delivery_version','amount','refund_of','refund_of_version'),('id','delivery_id','delivery_version','amount'))
            delivery=self.current(raw['delivery_id'],'sale_delivery',raw['delivery_version']);self._require_sales_document_shape(delivery,'sale_delivery');d=delivery['data']
            if d['status']!='posted':raise Conflict('请从尚未冲销的交付应收中分配收款。')
            refund_of=identifier(raw['refund_of']) if raw.get('refund_of') is not None else None
            group=(delivery['id'],refund_of if direction=='refund' else None)
            if group in seen:raise Conflict('同一交付与原收款的本次金额请合并填写。')
            seen.add(group)
            if customer and customer['id']!=d['customer']['id']:raise Conflict('一份收退款登记只能分配给同一客户。')
            customer=d['customer'];participants.add(d['business_owner']);position=self.sale_position(delivery)
            self.chronology(when,position['last_date']);amount=decimal(raw['amount'],positive=True)
            reserved=sum((decimal(x['amount']) for row in self.rows('sale_collection')
                if row['id']!=exclude and self._require_sales_document_shape(row,'sale_collection') and row['data']['status'] in {'pending','approved'} and row['data']['direction']==direction
                for x in row['data']['allocations'] if x['delivery_id']==delivery['id']),ZERO)
            reserved+=self.settlement_reserved(delivery['id'],'reduce_due' if direction=='receipt' else 'waive_refund',exclude=exclude)['balance']
            available=decimal(position['outstanding' if direction=='receipt' else 'refund_due'])-reserved-provisional[delivery['id']]
            if amount>available:raise Conflict('本次金额超过应收或应退余量，请核对已有资金和待审批占用。')
            if direction=='refund':
                if not refund_of:raise Conflict('客户退款须选择原收款单。')
                original=self.get(refund_of,'sale_collection')
                self._require_sales_document_shape(original,'sale_collection')
                if original['data']['status']!='posted' or original['data']['direction']!='receipt' or original['data']['customer']['id']!=customer['id']:
                    raise Conflict('原收款已冲销或不属于当前客户，请重新核对。')
                if raw.get('refund_of_version') is not None and (type(raw['refund_of_version']) is not int or raw['refund_of_version']!=original['version']):
                    raise Conflict('原收款记录已更新，请重新选择并提交退款审批。')
                self.chronology(when,original['data']['posting_date'])
                original_amount=sum((decimal(x['amount']) for x in original['data']['allocations'] if x['delivery_id']==delivery['id']),ZERO)
                used=sum((decimal(x['amount']) for row in self.rows('sale_collection') if row['id']!=exclude
                    and row['data']['direction']=='refund' and row['data']['status'] in {'pending','approved','posted'}
                    for x in row['data']['allocations'] if x.get('refund_of')==original['id'] and x['delivery_id']==delivery['id']),ZERO)
                if amount+used>original_amount:raise Conflict('退款超过所选原收款的可退金额，请核对已退及待审批记录。')
            elif refund_of:raise Conflict('普通收款不应指定退款来源。')
            provisional[delivery['id']]+=amount
            lines.append({'id':raw['id'],'delivery_id':delivery['id'],'delivery_version':delivery['version'],
                'delivery_code':d['code'],'amount':money(amount),'position_fingerprint':position['fingerprint'],
                'refund_of':refund_of,'refund_of_version':original['version'] if refund_of else None,'references':deepcopy(d['references'])})
        for delivery_id,amount in provisional.items():
            self.check_sale_cash_timeline(self.get(delivery_id,'sale_delivery'),extra=(when,amount if direction=='receipt' else -amount))
        correction=None
        if v.get('correction_of'):
            original=self.get(v['correction_of'],'sale_collection')
            self._require_sales_document_shape(original,'sale_collection')
            if original['data']['status']!='cancelled' or not original['data'].get('void_request_id') or original['data']['customer']['id']!=customer['id'] or original['data']['direction']!=direction or original['data']['bank_account']!=v['bank_account']:
                raise Conflict('更正来源须为同客户、同银行科目及同方向的已冲销资金单。')
            self.chronology(when,self.get(original['data']['void_request_id'],'void_request')['data']['posting_date']);correction=original['id']
        result={'direction':direction,'bank_account':v['bank_account'],'posting_date':when,'customer':deepcopy(customer),
            'allocations':lines,'total':collection_totals(lines),'references':{'customer':deepcopy(customer)},
            'business_participants':sorted(participants),'correction_of':correction}
        self.settlement_guard_event({'kind':'erp_business_sale_collection','data':result});return result

    def create_sale_collection(self,body,reason):
        self.require('ADMIN','OPERATOR')
        return self.new('sale_collection',{**self.sale_collection_values(body),'status':'draft','reason':reason})

    def sale_collection_input(self,d):
        return {k:d[k] for k in ('direction','bank_account','posting_date','correction_of')}|{
            'allocations':[{k:x[k] for k in ('id','delivery_id','delivery_version','amount','refund_of','refund_of_version') if k in x} for x in d['allocations']]}

    def validate_sale_collection(self,row):
        self._require_sales_document_shape(row,'sale_collection')
        self._require_sale_collection_journal_shape(row)
        actual=self.sale_collection_values(self.sale_collection_input(row['data']),exclude=row['id'])
        if any(actual[k]!=row['data'].get(k) for k in actual):raise Conflict('交付、抵减或资金余额已变化，请退回并重新保存后审批。')
        self.sale_evidence(row)

    def approve_sale_collection(self,row,reason):
        self._require_sales_document_shape(row,'sale_collection')
        self.approve_actor(row)
        if row['data']['status']!='pending':raise Conflict('请先提交客户资金登记审批。')
        self.validate_sale_collection(row)
        return self.save(row,{**row['data'],'status':'approved','approval':self.identity(),'approval_reason':reason},'approve',reason)

    def register_sale_collection(self,row,body,reason):
        self.require('ADMIN','OPERATOR');d=row['data']
        self._require_sales_document_shape(row,'sale_collection')
        if d['status']!='approved':raise Conflict('请先审批通过，再登记客户资金结果。')
        if d['approval']['username']==self.username:raise Conflict('请由审批人以外的财务人员登记资金结果。')
        self.validate_sale_collection(row);v=fields(body,('bank_reference',),('bank_reference',))
        reference=text(v['bank_reference'],'银行流水或实际资金凭据编号',maximum=120);reference_key=invoice_key(reference)
        self.check_cash_reference(reference,d['bank_account'],d['posting_date'],'sale_collection',exclude=row['id'])
        previous=[x for x in self.rows('sale_collection') if x['id']!=row['id'] and x['data'].get('bank_reference')
            and x['data']['bank_account']==d['bank_account'] and invoice_key(x['data']['bank_reference'])==reference_key]
        if previous and (previous[-1]['id']!=d.get('correction_of') or previous[-1]['data']['status']!='cancelled'):
            raise Conflict('该银行凭据已有记录，请核对原单或明确选择已冲销的更正来源。')
        entries=[];received=d['direction']=='receipt'
        for line in d['allocations']:
            entries.extend([self.entry('receivable',line['amount'],debit=not received,summary='客户收款归属' if received else '客户退款归属',dimensions=line['references']),
                {'id':str(uuid4()),'account':d['bank_account'],'summary':'登记客户实际资金结果',
                    'debit':line['amount'] if received else '0.00','credit':'0.00' if received else line['amount'],
                    'dimensions':deepcopy(line['references'])}])
        source={**row,'data':{**d,'bank_reference':reference,'bank_reference_key':reference_key}}
        journal=self.post_journal(source,d['posting_date'],entries,reason)
        return self.save(row,{**source['data'],'status':'posted','journal_id':journal['id'],'registered_by':self.identity()},'register',reason)

    def check_sale_cash_timeline(self,delivery,*,extra):
        changes=defaultdict(lambda:ZERO)
        for row in self.rows('sale_collection'):
            self._require_sales_document_shape(row,'sale_collection')
            d=row['data']
            if not d.get('journal_id') or d['status'] not in {'posted','cancelled'}:continue
            amount=sum((decimal(x['amount']) for x in d['allocations'] if x['delivery_id']==delivery['id']),ZERO)*(1 if d['direction']=='receipt' else -1)
            changes[d['posting_date']]+=amount
            if d['status']=='cancelled' and d.get('void_request_id'):
                changes[self.get(d['void_request_id'],'void_request')['data']['posting_date']]-=amount
        changes[extra[0]]+=extra[1];total=ZERO
        for _,delta in sorted(changes.items()):
            total+=delta
            if total<0 or total>decimal(delivery['data']['totals']['total']):raise Conflict('该日期会造成累计收退款超过原应收或已收金额，请核对办理顺序。')

    def void_sales(self,target,source,when,reason):
        self._require_sales_document_shape(target)
        kind=target['kind'].removeprefix('erp_business_');d=target['data']
        for other_kind in ('sale_delivery','sale_invoice','sale_return','sale_collection'):
            for row in self.rows(other_kind):
                self._require_sales_document_shape(row,other_kind)
                rd=row['data'];linked=rd.get('order_id')==target['id'] or any(x.get('delivery_id')==target['id'] or x.get('invoice_id')==target['id'] for x in rd.get('lines',[])) or any(x.get('delivery_id')==target['id'] for x in rd.get('allocations',[]))
                if not linked or row['id']==target['id']:continue
                if rd['status'] in {'pending','approved','posted'}:raise Conflict('原单还有有效或待审批的后续业务，请先处理关联交付、开票、退回或资金。')
                if rd['status']=='cancelled' and rd.get('void_request_id'):
                    self.chronology(when,self.get(rd['void_request_id'],'void_request')['data']['posting_date'])
        if kind=='sale_order':return
        if kind=='sale_collection':
            self._require_sale_collection_journal_shape(target)
            if d['status']!='posted':raise Conflict('未记账资金请退回取消，无需冲销凭证。')
            if d['direction']=='receipt' and any(row['data']['direction']=='refund' and row['data']['status'] in {'pending','approved','posted'}
                and any(x.get('refund_of')==target['id'] for x in row['data']['allocations']) for row in self.rows('sale_collection')):
                raise Conflict('请先处理引用本收款的退款申请或凭证，再更正原收款。')
            if d['direction']=='receipt':
                for row in self.rows('sale_collection',status='cancelled'):
                    if row['data']['direction']=='refund' and row['data'].get('void_request_id') and any(x.get('refund_of')==target['id'] for x in row['data']['allocations']):
                        self.chronology(when,self.get(row['data']['void_request_id'],'void_request')['data']['posting_date'])
            totals=defaultdict(lambda:ZERO)
            for line in d['allocations']:totals[line['delivery_id']]+=decimal(line['amount'])
            for delivery_id,amount in totals.items():
                self.check_sale_cash_timeline(self.get(delivery_id,'sale_delivery'),extra=(when,-amount*(1 if d['direction']=='receipt' else -1)))
        if kind=='sale_return':
            orders={x['order_id'] for x in d['lines']}
            for order_id in orders:
                order=self.get(order_id,'sale_order');fulfilled=self.sale_fulfilled(order_id,pending=True)
                for line in d['lines']:
                    if line['order_id']==order_id:fulfilled[line['order_line_id']]['quantity']+=decimal(line['quantity'],scale=UNIT)
                from .upstream_rules import check_sale_quantities
                check_sale_quantities({x['id']:x['quantity'] for x in order['data']['lines']},{k:quantity(v['quantity']) for k,v in fulfilled.items()})
        if kind in {'sale_delivery','sale_return'}:self.reverse_stock(target,source,when,reason)

    def receivables_at(self,as_of,filters=None):
        result=[]
        for row in self.rows('sale_delivery'):
            d=row['data']
            references=d.get('references') or {}
            if not self.active_at(row,as_of) or filters and any((references.get(k) or {}).get('id')!=v for k,v in filters.items() if v):continue
            position=self.sale_position(row,as_of=as_of)
            result.append({'id':row['id'],'code':d['code'],'customer':d['customer']['name'],'customer_id':d['customer']['id'],
                'due_date':d['due_date'],'references':deepcopy(references),**position,
                'overdue_days':max(0,(date.fromisoformat(as_of)-date.fromisoformat(d['due_date'])).days) if decimal(position['outstanding']) else 0})
        return result

    def sale_advance_position(self,source,*,exclude=None,as_of=None):
        """Rebuild customer prepayment balance from retained applications/refunds."""
        self._require_sales_document_shape(source,'sale_advance')
        cutoff=as_of or '2100-12-31';total=decimal(source['data']['total']);applied=refunded=ZERO
        for row in self.rows('sale_advance_apply'):
            self._require_sales_document_shape(row,'sale_advance_apply')
            d=row['data']
            if row['id']==exclude or d.get('advance_id')!=source['id'] or not self.active_at(row,cutoff):continue
            applied+=decimal(d['total'])
        for row in self.rows('sale_advance'):
            self._require_sales_document_shape(row,'sale_advance')
            d=row['data']
            if row['id']==exclude or d.get('direction')!='refund' or d.get('advance_id')!=source['id'] or not self.active_at(row,cutoff):continue
            refunded+=decimal(d['total'])
        unused=total-applied-refunded
        if min(unused,applied,refunded)<ZERO:raise Conflict('客户预收款核销或退款余额不一致，请保留原记录并核对。')
        return {'total':money(total),'applied':money(applied),'refunded':money(refunded),'unused':money(unused)}

    def sale_advance_values(self,body,*,exclude=None):
        v=fields(body,('direction','customer_id','posting_date','bank_account','total','references','advance_id','advance_version','correction_of'),
                 ('direction','posting_date','bank_account','total'))
        direction=v['direction']
        if direction not in {'receive','refund'}:raise Conflict('请选择客户预收登记或原预收退款。')
        when=self.validate_posting_day(v['posting_date']);self.account(v['bank_account'],purpose='bank');amount=decimal(v['total'],positive=True)
        source=None;customer=None
        if direction=='receive':
            customer=self.customer(v.get('customer_id'));refs=self.references(v.get('references',{}));refs['customer']=deepcopy(customer)
            if v.get('advance_id') or v.get('advance_version'):raise Conflict('新客户预收不应填写原预收退款来源。')
        else:
            source=self.get(identifier(v.get('advance_id')),'sale_advance');sd=source['data']
            self._require_sales_document_shape(source,'sale_advance')
            if sd.get('direction')!='receive' or sd.get('status')!='posted':raise Conflict('请选择已经登记的原客户预收款。')
            if type(v.get('advance_version')) is not int or v['advance_version']!=source['version']:raise Conflict('原客户预收已更新，请重新读取退款依据。')
            customer=deepcopy(sd['customer']);refs=deepcopy(sd['references']);self.chronology(when,sd['posting_date'])
            position=self.sale_advance_position(source,exclude=exclude,as_of='2100-12-31')
            if amount>decimal(position['unused']):raise Conflict('退款超过原客户预收未核销余额，请先处理核销或其他退款。')
        correction=None
        if v.get('correction_of'):
            original=self.get(v['correction_of'],'sale_advance')
            self._require_sales_document_shape(original,'sale_advance')
            od=original['data'];original_customer=(od.get('customer') or {}).get('id')
            if od.get('status')!='cancelled' or not od.get('void_request_id') or od.get('direction')!=direction or od.get('bank_account')!=v['bank_account'] or original_customer!=customer['id']:
                raise Conflict('预收更正须关联同方向、同银行科目的已冲销原登记。')
            self.chronology(when,self.get(od['void_request_id'],'void_request')['data']['posting_date']);correction=original['id']
        result={'direction':direction,'customer':deepcopy(customer),'references':deepcopy(refs),'posting_date':when,
            'bank_account':v['bank_account'],'total':money(amount),'advance_id':source['id'] if source else None,
            'advance_code':source['data']['code'] if source else None,'advance_version':source['version'] if source else None,
            'correction_of':identifier(v['correction_of']) if v.get('correction_of') else None,
            'business_participants':[]}
        return result

    def create_sale_advance(self,body,reason):
        self.require('ADMIN','OPERATOR');return self.new('sale_advance',{**self.sale_advance_values(body),'status':'draft','reason':reason})

    def validate_sale_advance(self,row):
        self._require_sales_document_shape(row,'sale_advance')
        self._require_sale_advance_journal_shape(row)
        d=row['data'];raw={k:deepcopy(d.get(k)) for k in ('direction','customer_id','posting_date','bank_account','advance_id','advance_version','correction_of')}
        raw['total']=d['total'];raw['customer_id']=(d.get('customer') or {}).get('id');raw['references']={k:(d.get('references',{}).get(k) or {}).get('id') for k in DIMENSIONS}
        actual=self.sale_advance_values(raw,exclude=row['id'])
        if any(actual[k]!=d.get(k) for k in actual):raise Conflict('原客户预收、退款或银行凭据已有变化，请重新保存草稿。')
        self.sale_evidence(row);return actual

    def approve_sale_advance(self,row,reason):
        self._require_sales_document_shape(row,'sale_advance')
        self.approve_actor(row)
        if row['data']['status']!='pending':raise Conflict('请先提交客户预收或退款审批。')
        self.validate_sale_advance(row)
        return self.save(row,{**row['data'],'status':'approved','approval':self.identity(),'approval_reason':reason},'approve',reason)

    def register_sale_advance(self,row,body,reason):
        self.require('ADMIN','OPERATOR');d=row['data']
        self._require_sales_document_shape(row,'sale_advance')
        if d['status']!='approved':raise Conflict('请先审批通过客户预收或退款。')
        if (d.get('approval') or {}).get('username')==self.username:raise Conflict('审批人不能同时登记客户预收或退款资金。')
        v=fields(body,('bank_reference',),('bank_reference',));reference=text(v['bank_reference'],'银行流水或实际资金凭据编号',maximum=120)
        self.validate_sale_advance(row);self.check_cash_reference(reference,d['bank_account'],d['posting_date'],'sale_advance',exclude=row['id'])
        entries=[];receive=d['direction']=='receive'
        entries.extend([self.entry('customer_advance',d['total'],debit=not receive,summary='登记客户预收退款' if not receive else '登记客户预收',dimensions=d['references']),
            {'id':str(uuid4()),'account':d['bank_account'],'summary':'客户预收实际资金登记' if receive else '客户预收退款实际资金登记',
             'debit':d['total'] if receive else '0.00','credit':'0.00' if receive else d['total'],'dimensions':deepcopy(d['references'])}])
        source={**row,'data':{**d,'bank_reference':reference,'bank_reference_key':invoice_key(reference)}}
        journal=self.post_journal(source,d['posting_date'],entries,reason)
        return self.save(row,{**source['data'],'status':'posted','journal_id':journal['id'],'registered_by':self.identity()},'register',reason)

    def sale_advance_apply_values(self,body,*,exclude=None):
        v=fields(body,('advance_id','advance_version','delivery_id','delivery_version','posting_date','total'),('advance_id','advance_version','delivery_id','delivery_version','posting_date','total'))
        source=self.get(v['advance_id'],'sale_advance');self._require_sales_document_shape(source,'sale_advance');delivery=self.current(v['delivery_id'],'sale_delivery',v['delivery_version']);self._require_sales_document_shape(delivery,'sale_delivery')
        sd=source['data'];dd=delivery['data']
        if sd.get('direction')!='receive' or sd.get('status')!='posted' or type(v['advance_version']) is not int or v['advance_version']!=source['version']:
            raise Conflict('请选择未更新的已登记客户预收款。')
        if dd.get('status')!='posted' or sd['customer']['id']!=dd['customer']['id']:raise Conflict('客户预收与交付客户不一致。')
        when=self.validate_posting_day(v['posting_date']);self.chronology(when,sd['posting_date']);self.chronology(when,dd['posting_date']);amount=decimal(v['total'],positive=True)
        position=self.sale_advance_position(source,exclude=exclude)
        occupied=sum((decimal(x['data']['total']) for x in self.rows('sale_advance_apply') if x['id']!=exclude and x['data'].get('status') in {'pending'} and x['data'].get('advance_id')==source['id']),ZERO)
        if amount+occupied>decimal(position['unused']):raise Conflict('本次核销超过客户预收未使用余额。')
        receivable=self.sale_position(delivery)
        reserved=sum((decimal(x['data']['total']) for x in self.rows('sale_advance_apply') if x['id']!=exclude and x['data'].get('status')=='pending' and x['data'].get('delivery_id')==delivery['id']),ZERO)
        if amount+reserved>decimal(receivable['outstanding']):raise Conflict('本次核销超过交付应收未收余额。')
        return {'advance_id':source['id'],'advance_version':source['version'],'advance_code':sd['code'],'delivery_id':delivery['id'],
            'delivery_version':delivery['version'],'delivery_code':dd['code'],'posting_date':when,'total':money(amount),
            'customer':deepcopy(dd['customer']),'references':deepcopy(dd['references']),'business_participants':sorted(set([dd['business_owner'],*dd.get('business_participants',[])]))}

    def create_sale_advance_apply(self,body,reason):
        self.require('ADMIN','OPERATOR');return self.new('sale_advance_apply',{**self.sale_advance_apply_values(body),'status':'draft','reason':reason})

    def validate_sale_advance_apply(self,row):
        self._require_sales_document_shape(row,'sale_advance_apply')
        self._require_sale_advance_apply_journal_shape(row)
        d=row['data'];actual=self.sale_advance_apply_values({k:d[k] for k in ('advance_id','advance_version','delivery_id','delivery_version','posting_date','total')},exclude=row['id'])
        if any(actual[k]!=d.get(k) for k in actual):raise Conflict('客户预收或交付应收余额已有变化，请重新保存核销草稿。')
        self.sale_evidence(row);return actual

    def approve_sale_advance_apply(self,row,reason):
        self._require_sales_document_shape(row,'sale_advance_apply')
        self.approve_actor(row)
        if row['data']['status']!='pending':raise Conflict('请先提交客户预收核销审批。')
        self.validate_sale_advance_apply(row);d=row['data'];entries=[self.entry('customer_advance',d['total'],debit=True,summary='转出客户预收款',dimensions=d['references']),self.entry('receivable',d['total'],debit=False,summary='核销交付应收',dimensions=d['references'])]
        source={**row,'data':{**d,'approval':self.identity(),'approval_reason':reason}};journal=self.post_journal(source,d['posting_date'],entries,reason)
        return self.save(row,{**source['data'],'status':'posted','journal_id':journal['id']},'post',reason)

    def sale_advances_at(self,as_of,filters=None):
        result=[]
        for row in self.rows('sale_advance'):
            d=row['data']
            references=d.get('references') or {}
            if d.get('direction')!='receive' or not self.active_at(row,as_of) or filters and any((references.get(k) or {}).get('id')!=v for k,v in filters.items() if v):continue
            result.append({'id':row['id'],'version':row['version'],'code':d['code'],'customer':d['customer']['name'],'posting_date':d['posting_date'],'bank_reference':d.get('bank_reference',''),'references':deepcopy(references),**self.sale_advance_position(row,as_of=as_of)})
        return result

    def reverse_sale_advance(self,target,request,when,reason):
        self._require_sales_document_shape(target)
        d=target['data'];kind=target['kind'].removeprefix('erp_business_')
        if kind=='sale_advance':
            self._require_sale_advance_journal_shape(target)
        elif kind=='sale_advance_apply':
            self._require_sale_advance_apply_journal_shape(target)
        if kind=='sale_advance':
            if any(x['data'].get('status') in {'pending','posted'} and x['data'].get('advance_id')==target['id'] for kind in SALE_ADVANCE_DOCUMENTS if kind!='sale_advance' for x in self.rows(kind)):
                raise Conflict('客户预收仍有核销，请先处理客户预收核销，再冲销原资金。')
            if any(x['data'].get('status') in {'pending','approved','posted'} and x['data'].get('advance_id')==target['id'] and x['data'].get('direction')=='refund' for x in self.rows('sale_advance')):
                raise Conflict('客户预收仍有退款，请先处理退款记录，再冲销原预收。')
            for child_kind in SALE_ADVANCE_DOCUMENTS:
                if child_kind=='sale_advance':
                    children=[x for x in self.rows(child_kind) if x['data'].get('advance_id')==target['id'] and x['data'].get('direction')=='refund']
                else:
                    children=[x for x in self.rows(child_kind) if x['data'].get('advance_id')==target['id']]
                for child in children:
                    if child['data'].get('status')=='cancelled' and child['data'].get('void_request_id'):
                        self.chronology(when,self.get(child['data']['void_request_id'],'void_request')['data']['posting_date'])
        else:
            source=self.get(d['advance_id'],'sale_advance')
            self._require_sales_document_shape(source,'sale_advance')
            if source['data'].get('status')=='cancelled':raise Conflict('原客户预收已冲销，请保留核销历史并按原顺序处理。')

    def sale_advance_report_sheets(self,snapshot):
        from decimal import Decimal
        balances=[['原客户预收','客户','记账日期','银行凭据','原预收金额','已核销','已退款','未核销','组织','项目','成本中心']]+[
            [x['code'],x['customer'],x['posting_date'],x.get('bank_reference',''),*[Decimal(x[k]) for k in ('total','applied','refunded','unused')],
             *[((x.get('references') or {}).get(k) or {}).get('name','') for k in ('organization','project','cost_center')]] for x in snapshot.get('sale_advances',[])]
        links=[['办理单','类型','客户','原客户预收','交付应收','日期','金额','原预收版本','交付版本','银行凭据','总账凭证','状态','依据']]
        for row in snapshot.get('sale_advance_records',[]):
            d=row['data'];kind=row['kind'].removeprefix('erp_business_');status={'draft':'草稿','pending':'待审批','approved':'待登记资金','posted':'已登记或核销','cancelled':'已冲销'}.get(d.get('status'),d.get('status','待核对'))
            if kind=='sale_advance_apply':links.append([d['code'],'预收核销',d['customer']['name'],d['advance_code'],d['delivery_code'],d['posting_date'],Decimal(d['total']),d.get('advance_version',''),d.get('delivery_version',''),'','',status,'转出客户预收并核销交付应收'])
            elif d.get('direction')=='receive':links.append([d['code'],'客户预收',d['customer']['name'],'','',''+d['posting_date'],Decimal(d['total']),'','',''+d.get('bank_reference',''),d.get('journal_id',''),status,'登记客户实际预收，原银行凭据和总账保留'])
            else:links.append([d['code'],'原预收退款',d['customer']['name'],d.get('advance_code',''),' ',d['posting_date'],Decimal(d['total']),d.get('advance_version',''),' ',d.get('bank_reference',''),d.get('journal_id',''),status,'退款沿原客户预收未核销余额办理'])
        return [('客户预收余额',balances),('客户预收核销退款关联',links)]
