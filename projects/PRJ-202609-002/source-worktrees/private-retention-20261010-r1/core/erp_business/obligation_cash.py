"""Native company cash allocations, advances and source-specific refunds.

This adapter never creates a bank fact. Each cash voucher consumes exactly one
active native allocation, atomically binding that allocation to its journal.
Applications and subsequent advance clearing retain the original term key.
"""
from collections import defaultdict
from copy import deepcopy
from uuid import uuid4

from core.store import Conflict,Missing
from .repository import fields,text,unique_lines,PREFIX,DIMENSIONS
from .upstream_rules import ZERO,decimal,money
from .services import same_party


class ObligationCash:
    def _require_obligation_cash_journal_shape(self,row,data=None):
        """Require a posted service cash voucher to match its source and split.

        Retained historical rows stay readable through the audit/report paths,
        but a new validation or reversal must not treat a voucher with a
        different source, bank account, or payable/receivable split as a valid
        cash fact.
        """
        data=data or (row.get('data') if isinstance(row,dict) else None)
        if not isinstance(data,dict) or data.get('status')!='posted':
            return data
        try:
            journal=self.get(data.get('journal_id'),'journal');jd=journal.get('data') or {}
        except (Conflict,Missing,TypeError,KeyError,ValueError):
            raise Conflict('已记账履约资金引用的总账凭证不存在或不可读，请保留原记录并核对。') from None
        if (jd.get('status')!='posted' or jd.get('source_id')!=row.get('id')
                or jd.get('source_kind')!=row.get('kind')
                or jd.get('source_code')!=data.get('code')
                or jd.get('posting_date')!=data.get('posting_date')):
            raise Conflict('已记账履约资金的总账凭证来源或日期与原单不一致，请保留原记录并核对。')
        source_version=jd.get('source_version')
        if (type(source_version) is not int or source_version<1
                or type(row.get('version')) is int and source_version>row['version']):
            raise Conflict('已记账履约资金的总账凭证来源版本无效，请保留原记录并核对。')
        entries=jd.get('entries')
        if not isinstance(entries,list):
            raise Conflict('已记账履约资金的总账凭证明细不可读，请保留原记录并核对。')
        accounts={x['data'].get('code'):x['data'].get('purpose') for x in self.rows('account')}
        try:
            amount=decimal(data.get('total','0'),positive=True)
            applied=decimal(data.get('applied','0'),positive=False)
            advance=decimal(data.get('advance','0'),positive=False)
            debit=sum((decimal(entry.get('debit','0')) for entry in entries),ZERO)
            credit=sum((decimal(entry.get('credit','0')) for entry in entries),ZERO)
        except (Conflict,TypeError,KeyError,ValueError):
            raise Conflict('已记账履约资金的总账金额不可读，请保留原记录并核对。') from None
        if applied<ZERO or advance<ZERO or applied+advance!=amount:
            raise Conflict('已记账履约资金的分配金额与预付预收余额不一致，请保留原记录并核对。')
        if debit!=credit:
            raise Conflict('已记账履约资金的总账凭证借贷不平，请保留原记录并核对。')
        payable=data.get('obligation_direction')=='payable'
        refund=data.get('direction') in {'refund_in','refund_out'}
        debit_control=payable!=refund
        control='payable' if payable else 'receivable'
        advance_purpose='advance' if payable else 'customer_advance'
        expected_codes={purpose:self.settings()['data']['accounts'].get(purpose)
                        for purpose in (control,advance_purpose)}
        bank_account=data.get('bank_account')
        if accounts.get(bank_account)!='bank':
            raise Conflict('已记账履约资金指定的银行科目用途不一致，请保留原记录并核对。')
        active=[]
        try:
            for entry in entries:
                entry_debit=decimal(entry.get('debit','0'))
                entry_credit=decimal(entry.get('credit','0'))
                if entry_debit or entry_credit:
                    active.append((entry,accounts.get(entry.get('account')),entry_debit,entry_credit))
        except (Conflict,TypeError,KeyError,ValueError):
            raise Conflict('已记账履约资金的总账金额不可读，请保留原记录并核对。') from None
        bank_active=[x for x in active if x[1]=='bank']
        if len(bank_active)!=1 or bank_active[0][0].get('account')!=bank_account:
            raise Conflict('已记账履约资金的实际银行科目与原单指定科目不一致，请保留原记录并核对。')
        expected={control:(applied if debit_control else ZERO, ZERO if debit_control else applied),
                  advance_purpose:(advance if debit_control else ZERO, ZERO if debit_control else advance),
                  'bank':(ZERO if debit_control else amount, amount if debit_control else ZERO)}
        actual={purpose:[ZERO,ZERO] for purpose in expected}
        for entry,purpose,entry_debit,entry_credit in active:
            if purpose not in expected:
                raise Conflict('已记账履约资金的总账科目结构与原单不一致，请保留原记录并核对。')
            if purpose!='bank' and entry.get('account')!=expected_codes.get(purpose):
                raise Conflict('已记账履约资金的控制科目与原单不一致，请保留原记录并核对。')
            actual[purpose][0]+=entry_debit;actual[purpose][1]+=entry_credit
        if any(tuple(actual[purpose])!=tuple(values) for purpose,values in expected.items()):
            raise Conflict('已记账履约资金的银行、往来或预付预收科目方向与金额不一致，请保留原记录并核对。')
        return data

    def _require_service_advance_apply_journal_shape(self,row,data=None):
        """Require an advance-application voucher to match its settlement split."""
        data=data or (row.get('data') if isinstance(row,dict) else None)
        if not isinstance(data,dict) or data.get('status')!='posted':
            return data
        try:
            journal=self.get(data.get('journal_id'),'journal');jd=journal.get('data') or {}
        except (Conflict,Missing,TypeError,KeyError,ValueError):
            raise Conflict('已记账预付预收核销引用的总账凭证不存在或不可读，请保留原记录并核对。') from None
        if (jd.get('status')!='posted' or jd.get('source_id')!=row.get('id')
                or jd.get('source_kind')!=row.get('kind')
                or jd.get('source_code')!=data.get('code')
                or jd.get('posting_date')!=data.get('posting_date')):
            raise Conflict('已记账预付预收核销的总账凭证来源或日期与原单不一致，请保留原记录并核对。')
        source_version=jd.get('source_version')
        if (type(source_version) is not int or source_version<1
                or type(row.get('version')) is int and source_version>row['version']):
            raise Conflict('已记账预付预收核销的总账凭证来源版本无效，请保留原记录并核对。')
        entries=jd.get('entries')
        if not isinstance(entries,list):
            raise Conflict('已记账预付预收核销的总账凭证明细不可读，请保留原记录并核对。')
        accounts={x['data'].get('code'):x['data'].get('purpose') for x in self.rows('account')}
        try:
            amount=decimal(data.get('total','0'),positive=True)
            debit=sum((decimal(entry.get('debit','0')) for entry in entries),ZERO)
            credit=sum((decimal(entry.get('credit','0')) for entry in entries),ZERO)
        except (Conflict,TypeError,KeyError,ValueError):
            raise Conflict('已记账预付预收核销的总账金额不可读，请保留原记录并核对。') from None
        if debit!=credit:
            raise Conflict('已记账预付预收核销的总账凭证借贷不平，请保留原记录并核对。')
        payable=data.get('direction')=='payable'
        expected_purposes=(('payable',amount,ZERO),('advance',ZERO,amount)) if payable else (('receivable',ZERO,amount),('customer_advance',amount,ZERO))
        expected_codes={purpose:self.settings()['data']['accounts'].get(purpose) for purpose,_,_ in expected_purposes}
        actual={purpose:[ZERO,ZERO] for purpose,_,_ in expected_purposes}
        active=0
        try:
            for entry in entries:
                entry_debit=decimal(entry.get('debit','0'));entry_credit=decimal(entry.get('credit','0'))
                if not entry_debit and not entry_credit:continue
                active+=1;purpose=accounts.get(entry.get('account'))
                if purpose not in actual or entry.get('account')!=expected_codes.get(purpose):
                    raise Conflict('已记账预付预收核销的总账科目结构与原单不一致，请保留原记录并核对。')
                actual[purpose][0]+=entry_debit;actual[purpose][1]+=entry_credit
        except (Conflict,TypeError,KeyError,ValueError) as exc:
            if isinstance(exc,Conflict):raise
            raise Conflict('已记账预付预收核销的总账金额不可读，请保留原记录并核对。') from None
        if active!=2 or any(tuple(actual[purpose])!=(debit_expected,credit_expected) for purpose,debit_expected,credit_expected in expected_purposes):
            raise Conflict('已记账预付预收核销的往来或预付预收科目方向、金额与原单不一致，请保留原记录并核对。')
        return data

    def _require_obligation_cash_shape(self,row,kind=None):
        data=row.get('data') if isinstance(row,dict) else None
        actual=kind or (row.get('kind','').removeprefix(PREFIX) if isinstance(row,dict) else '')
        required={
            'obligation_cash':('code','status','native_obligation_id','native_obligation_code','native_obligation_version','native_basis','native_allocation_id','native_allocation_version','native_cash_id','native_cash_version','native_cash_reference','native_cash_account','native_cash_amount','native_occurred_on','term_key','obligation_direction','direction','party_id','party_name','total','applied','advance','applications','references','bank_account','posting_date','created_by'),
            'service_advance_apply':('code','status','cash_id','cash_code','accrual_id','accrual_code','native_obligation_id','native_obligation_code','term_key','direction','party_id','party_name','posting_date','total','references','advance_references','created_by'),
        }.get(actual,())
        if not isinstance(data,dict) or row.get('kind')!=PREFIX+actual or any(key not in data or data.get(key) is None for key in required):
            raise Conflict('历史往来资金财务单缺少原往来、原资金、金额、分配、归属或版本快照，请保留原记录并核对。')
        if data.get('status') not in {'draft','returned','pending','posted','cancelled'} or not isinstance(data.get('references'),dict):
            raise Conflict('历史往来资金财务单状态或归属结构无法确认，请保留原记录并核对。')
        if actual=='obligation_cash' and not isinstance(data.get('applications'),list):
            raise Conflict('历史往来资金分配明细无法确认，请保留原记录并核对。')
        if data.get('status') in {'posted','cancelled'} and (not isinstance(data.get('approval'),dict) or not data.get('journal_id')):
            raise Conflict('已记账往来资金财务单缺少审批或总账凭证，请保留原记录并核对。')
        return data

    @staticmethod
    def cash_refund(row):return row['data']['direction'] in {'refund_in','refund_out'}

    def cash_children(self,source,*,exclude=None,reserve=False,as_of=None):
        selected=lambda r:self.active_at(r,as_of) if as_of else r['data']['status'] in ({'pending','posted'} if reserve else {'posted'})
        return [r for kind in ('obligation_cash','service_advance_apply') for r in self.rows(kind)
            if r['id']!=exclude and r['data'].get('cash_id')==source['id'] and selected(r)]

    def obligation_cash_position(self,source,*,exclude=None,reserve=False,as_of=None):
        d=source['data'];advance=decimal(d['advance']);applied=defaultdict(lambda:ZERO)
        for p in d.get('applications') or []:applied[p['accrual_id']]+=decimal(p['amount'])
        for child in self.cash_children(source,exclude=exclude,reserve=reserve,as_of=as_of):
            c=child['data']
            if child['kind']==PREFIX+'service_advance_apply':
                advance-=decimal(c['total']);applied[c['accrual_id']]+=decimal(c['total'])
            else:
                advance-=decimal(c['advance'])
                for p in c.get('applications') or []:applied[p['accrual_id']]-=decimal(p['amount'])
        if advance<0 or any(v<0 for v in applied.values()):raise Conflict('原资金分配余额不一致，请先核对后续核销和退款。')
        return {'advance':money(advance),'applications':{k:money(v) for k,v in applied.items()}}

    def service_application_room(self,accrual,term_key,*,exclude=None,as_of=None,include_adjustments=True):
        positions=self.service_line_positions(accrual,as_of=as_of)
        position=next((p for p in positions if p['term_key']==term_key),None)
        if not position:raise Conflict('资金分期与原履约明细不一致，请重新选择。')
        reserved=ZERO
        for kind in ('obligation_cash','service_advance_apply'):
            for row in self.rows(kind,status='pending'):
                d=row['data']
                if row['id']==exclude:continue
                if kind=='obligation_cash':
                    if self.cash_refund(row):continue
                    reserved+=sum((decimal(x['amount']) for x in d['applications'] if x['accrual_id']==accrual['id'] and x['term_key']==term_key),ZERO)
                elif d['accrual_id']==accrual['id'] and d['term_key']==term_key:reserved+=decimal(d['total'])
        adjustment=self.settlement_reserved(accrual['id'],'reduce_due',exclude=exclude)[position['line_id']] if include_adjustments else ZERO
        return max(decimal(position['balance'],signed=True)-reserved-adjustment,ZERO)

    def obligation_cash_values(self,body,*,exclude=None):
        v=fields(body,('source_id','source_version','posting_date','bank_account','references','customer_id','applications','cash_id','party_relation'),
            ('source_id','source_version','posting_date','bank_account','applications'))
        snap=getattr(self,'service_source_snapshot',None)
        if not snap or not snap.get('allocation') or snap['allocation']['id']!=v['source_id']:raise Conflict('请先读取原公司资金归属。')
        snap=self.service_snapshot(snap['source_id']);source=snap['row'];a=snap['allocation'];cash=snap['cash'];ad=a['data'];f=source['data']['facts'];cf=cash['data']['facts']
        if type(v['source_version']) is not int or v['source_version']!=a['version']:raise Conflict('资金归属已有更新，请重新读取原单。')
        when=self.validate_posting_day(v['posting_date']);self.chronology(when,cf['occurred_on']);self.chronology(when,ad['occurred_on'])
        self.account(v['bank_account'],purpose='bank')
        self.check_cash_reference(cf['reference'],v['bank_account'],when,'obligation_cash',exclude=exclude,native_cash_id=cash['id'])
        amount=decimal(ad['amount'],positive=True)
        self.check_native_cash_capacity(cash['id'],cf['amount'],v['bank_account'],amount,exclude=exclude)
        for old in self.rows('obligation_cash'):
            if old['id']==exclude or old['data']['native_allocation_id']!=a['id']:continue
            if old['data']['status'] in {'pending','posted'}:raise Conflict('本资金归属已有入账或待审批记录，请查看原凭证。')
            if old['data']['status']=='cancelled' and old['data'].get('void_request_id'):
                self.chronology(when,self.get(old['data']['void_request_id'],'void_request')['data']['posting_date'])
        refund=ad['direction'] in {'refund_in','refund_out'};parent=None
        if refund:
            parent=self.get(v.get('cash_id'),'obligation_cash');pd=parent['data']
            if pd['status']!='posted' or self.cash_refund(parent) or pd['native_cash_id']!=cf.get('parent_id') or pd['native_obligation_id']!=source['id'] or pd['term_key']!=ad['term_key']:
                raise Conflict('请选择本分期、同一真实原流水对应的已入账收付款，退款须沿原记录办理。')
            self.chronology(when,pd['posting_date']);refs=deepcopy(pd['references']);customer=deepcopy(pd.get('customer'))
            remaining=self.obligation_cash_position(parent,exclude=exclude,reserve=True)
            posted_remaining=self.obligation_cash_position(parent)
        else:
            if v.get('cash_id'):raise Conflict('普通收付款不需要退款原单，请核对方向。')
            refs=self.references(v.get('references',{}));customer=None
            if f['direction']=='payable' and not refs['supplier']:raise Conflict('请选择预付或付款对应的供应商。')
            if f['direction']=='receivable':customer=self.customer(v.get('customer_id'));refs['customer']=deepcopy(customer)
        party_id=refs['supplier']['id'] if f['direction']=='payable' else customer['id']
        relation=parent['data']['party_relation'] if parent else text(v.get('party_relation',''),'主体关系说明',maximum=1000,required=False)
        party=refs['supplier'] if f['direction']=='payable' else customer
        if not same_party(party['name'],f['party']) and len(relation)<2:raise Conflict('所选主资料与原往来对方不同，请写明核对后的主体关系。')
        parts=[];seen=set()
        for item in unique_lines(v['applications'],minimum=0):
            item=fields(item,('id','accrual_id','amount'),('id','accrual_id','amount'));accrual=self.get(item['accrual_id'],'service_accrual');d=accrual['data']
            if accrual['id'] in seen or d['status']!='posted' or d['native_obligation_id']!=source['id'] or d['party_id']!=party_id or d['native_basis']!=snap['basis']:
                raise Conflict('请选择本往来、同一对方且核准依据一致的不重复履约单。')
            seen.add(accrual['id']);self.chronology(when,d['posting_date']);value=decimal(item['amount'],positive=True)
            line=next((x for x in d['lines'] if x['term_key']==ad['term_key']),None)
            if not line:raise Conflict('原资金分期不在所选履约明细中，请核对分期归属。')
            if refund:
                if value>min(decimal(remaining['applications'].get(accrual['id'],'0')),decimal(posted_remaining['applications'].get(accrual['id'],'0'))):raise Conflict('本次退款超过这笔原资金已核销的履约金额，请核对原付款及退款。')
            elif value>min(self.service_application_room(accrual,ad['term_key'],exclude=exclude),self.service_application_room(accrual,ad['term_key'],exclude=exclude,as_of=when)):
                raise Conflict('本次核销超过该分期可结金额，请核对已入账、抵减和待审批分配。')
            parts.append({'id':item['id'],'accrual_id':accrual['id'],'accrual_code':d['code'],'term_key':ad['term_key'],
                'accrual_line_id':line['id'],'amount':money(value),'references':deepcopy(d['references'])})
            self.check_service_paid_timeline(accrual,ad['term_key'],extra=(when,-value if refund else value))
        applied=sum((decimal(x['amount']) for x in parts),ZERO);advance=amount-applied
        if advance<0:raise Conflict('履约分配合计超过原资金归属金额，请核对本次明细。')
        if refund and advance>decimal(remaining['advance']):raise Conflict('退回预付或预收超过原资金尚未核销余额，请先处理核销和其他退款。')
        result={'native_obligation_id':source['id'],'native_obligation_code':f['code'],'native_obligation_version':source['version'],'native_basis':snap['basis'],
            'native_allocation_id':a['id'],'native_allocation_version':a['version'],'native_allocation':deepcopy(ad),
            'native_cash_id':cash['id'],'native_cash_version':cash['version'],'native_cash_reference':cf['reference'],
            'native_cash_account':cf['account'],'native_cash_amount':cf['amount'],'native_occurred_on':cf['occurred_on'],
            'term_key':ad['term_key'],'obligation_direction':f['direction'],'direction':ad['direction'],'party_id':party_id,'customer':customer,
            'title':f['title'],'party_name':f['party'],'party_relation':relation,'total':money(amount),'applied':money(applied),'advance':money(advance),
            'applications':parts,'references':refs,'bank_account':v['bank_account'],'posting_date':when,'cash_id':parent['id'] if parent else None,
            'business_participants':sorted({snap['owner']['actor'],ad['actor'],cash['data']['created_by']})}
        if parent:self.check_service_cash_timeline(parent,extra=(when,result,1))
        self.settlement_guard_event({'kind':PREFIX+'obligation_cash','data':result})
        return result

    def create_obligation_cash(self,body,reason):
        self.require('ADMIN','OPERATOR');return self.new('obligation_cash',{**self.obligation_cash_values(body),'status':'draft','reason':reason})

    def validate_obligation_cash(self,row):
        self._require_obligation_cash_shape(row,'obligation_cash')
        self._require_obligation_cash_journal_shape(row)
        d=row['data'];raw={'source_id':d['native_allocation_id'],'source_version':d['native_allocation_version'],
            'posting_date':d['posting_date'],'bank_account':d['bank_account'],'cash_id':d['cash_id'],
            'party_relation':d['party_relation'],
            'references':{k:(d['references'].get(k) or {}).get('id') for k in DIMENSIONS},'customer_id':(d.get('customer') or {}).get('id'),
            'applications':[{k:x[k] for k in ('id','accrual_id','amount')} for x in d['applications']]}
        actual=self.obligation_cash_values(raw,exclude=row['id'])
        if any(actual[k]!=d[k] for k in actual if k!='native_obligation_version'):raise Conflict('原资金、履约或归属已变化，请重新保存资金入账草稿。')
        self.sale_evidence(row)

    def approve_obligation_cash(self,row,reason):
        self._require_obligation_cash_shape(row,'obligation_cash')
        self.approve_actor(row)
        if row['data']['status']!='pending':raise Conflict('请先提交本次资金归属入账审批。')
        self.validate_obligation_cash(row);d=row['data'];payable=d['obligation_direction']=='payable';refund=self.cash_refund(row)
        debit_control=payable!=refund;entries=[]
        for p in d['applications']:entries.append(self.entry('payable' if payable else 'receivable',p['amount'],debit=debit_control,summary='公司往来实际资金核销',dimensions=p['references']))
        entries.append(self.entry('advance' if payable else 'customer_advance',d['advance'],debit=debit_control,summary='尚未履约的预付或预收归属',dimensions=d['references']))
        entries.append({'id':str(uuid4()),'account':d['bank_account'],'summary':'沿原收付款归属记账',
            'debit':'0.00' if debit_control else d['total'],'credit':d['total'] if debit_control else '0.00','dimensions':deepcopy(d['references'])})
        source={**row,'data':{**d,'approval':self.identity(),'approval_reason':reason}}
        journal=self.post_journal(source,d['posting_date'],entries,reason);self.bind_obligation_cash(source,journal,reason)
        return self.save(row,{**source['data'],'status':'posted','journal_id':journal['id']},'post',reason)

    def service_advance_apply_values(self,body,*,exclude=None):
        v=fields(body,('cash_id','accrual_id','amount','posting_date'),('cash_id','accrual_id','amount','posting_date'))
        cash=self.get(v['cash_id'],'obligation_cash');d=cash['data'];accrual=self.get(v['accrual_id'],'service_accrual');a=accrual['data']
        if d['status']!='posted' or self.cash_refund(cash) or a['status']!='posted' or d['native_obligation_id']!=a['native_obligation_id'] or d['party_id']!=a['party_id'] or d['native_basis']!=a['native_basis']:
            raise Conflict('请选择本往来、同一对方和核准依据的原预付或预收与履约单。')
        when=self.validate_posting_day(v['posting_date']);self.chronology(when,d['posting_date']);self.chronology(when,a['posting_date']);amount=decimal(v['amount'],positive=True)
        if amount>decimal(self.obligation_cash_position(cash,exclude=exclude,reserve=True)['advance']):raise Conflict('核销超过这笔原资金的未用预付或预收，请核对原资金余额。')
        if amount>min(self.service_application_room(accrual,d['term_key'],exclude=exclude),self.service_application_room(accrual,d['term_key'],exclude=exclude,as_of=when)):
            raise Conflict('核销超过本履约分期可结金额，请核对抵减、资金和待审批记录。')
        result={'cash_id':cash['id'],'cash_code':d['code'],'accrual_id':accrual['id'],'accrual_code':a['code'],
            'native_obligation_id':d['native_obligation_id'],'native_obligation_code':d['native_obligation_code'],'term_key':d['term_key'],
            'direction':d['obligation_direction'],'party_id':d['party_id'],'party_name':d['party_name'],'title':a['title'],
            'posting_date':when,'total':money(amount),'references':deepcopy(a['references']),'advance_references':deepcopy(d['references']),
            'business_participants':sorted(set(d['business_participants'])|set(a['business_participants']))}
        self.check_service_cash_timeline(cash,extra=(when,result,1),exclude=exclude)
        self.check_service_paid_timeline(accrual,d['term_key'],extra=(when,amount))
        self.settlement_guard_event({'kind':PREFIX+'service_advance_apply','data':result})
        return result

    def create_service_advance_apply(self,body,reason):
        self.require('ADMIN','OPERATOR');return self.new('service_advance_apply',{**self.service_advance_apply_values(body),'status':'draft','reason':reason})

    def validate_service_advance_apply(self,row):
        self._require_obligation_cash_shape(row,'service_advance_apply')
        self._require_service_advance_apply_journal_shape(row)
        d=row['data'];actual=self.service_advance_apply_values({'cash_id':d['cash_id'],'accrual_id':d['accrual_id'],'amount':d['total'],'posting_date':d['posting_date']},exclude=row['id'])
        if any(actual[k]!=d[k] for k in actual):raise Conflict('原预付款或履约依据已变化，请重新保存核销草稿。')
        self.sale_evidence(row)

    def approve_service_advance_apply(self,row,reason):
        self._require_obligation_cash_shape(row,'service_advance_apply')
        self.approve_actor(row)
        if row['data']['status']!='pending':raise Conflict('请先提交预付或预收核销审批。')
        self.validate_service_advance_apply(row);d=row['data'];payable=d['direction']=='payable'
        source={**row,'data':{**d,'approval':self.identity(),'approval_reason':reason}}
        journal=self.post_journal(source,d['posting_date'],[
            self.entry('payable' if payable else 'receivable',d['total'],debit=payable,summary='已履约预付或预收核销',dimensions=d['references']),
            self.entry('advance' if payable else 'customer_advance',d['total'],debit=not payable,summary='转出原预付或预收余额',dimensions=d['advance_references'])],reason)
        return self.save(row,{**source['data'],'status':'posted','journal_id':journal['id']},'post',reason)

    def check_service_cash_timeline(self,source,*,extra,exclude=None):
        # Two independent balances: unused advance and source-paid amounts per
        # accrual. Native term identity is fixed on this source for its lifetime.
        timeline=defaultdict(lambda:defaultdict(lambda:ZERO));d=source['data']
        timeline[d['posting_date']]['advance']+=decimal(d['advance'])
        for p in d['applications']:timeline[d['posting_date']][p['accrual_id']]+=decimal(p['amount'])
        def add(when,values,sign):
            if 'applications' in values:
                timeline[when]['advance']-=sign*decimal(values['advance'])
                for p in values['applications']:timeline[when][p['accrual_id']]-=sign*decimal(p['amount'])
            else:
                timeline[when]['advance']-=sign*decimal(values['total']);timeline[when][values['accrual_id']]+=sign*decimal(values['total'])
        for kind in ('obligation_cash','service_advance_apply'):
            for row in self.rows(kind):
                x=row['data']
                if row['id']==exclude or x.get('cash_id')!=source['id'] or not x.get('journal_id'):continue
                add(x['posting_date'],x,1)
                if x['status']=='cancelled' and x.get('void_request_id'):add(self.get(x['void_request_id'],'void_request')['data']['posting_date'],x,-1)
        add(*extra);balances=defaultdict(lambda:ZERO)
        for _,deltas in sorted(timeline.items()):
            for name,value in deltas.items():balances[name]+=value
            if any(value<0 for value in balances.values()):raise Conflict('所选日期会提前用尽原预付或已核销资金，请核对日期和后续退款、核销及冲销顺序。')

    def reverse_obligation_cash(self,target,request,when,reason):
        kind=target['kind'].removeprefix(PREFIX);self._require_obligation_cash_shape(target,kind);d=target['data']
        if kind=='obligation_cash':self._require_obligation_cash_journal_shape(target)
        elif kind=='service_advance_apply':self._require_service_advance_apply_journal_shape(target)
        parts=d['applications'] if 'applications' in d else [{'accrual_id':d['accrual_id'],'term_key':d['term_key'],'amount':d['total']}]
        for part in parts:
            self.check_service_paid_timeline(self.get(part['accrual_id'],'service_accrual'),part['term_key'],
                extra=(when,decimal(part['amount'])*(1 if target['kind']==PREFIX+'obligation_cash' and self.cash_refund(target) else -1)))
        if target['kind']==PREFIX+'service_advance_apply' or self.cash_refund(target):
            source=self.get(d['cash_id'],'obligation_cash');self.check_service_cash_timeline(source,extra=(when,d,-1))
            if target['kind']==PREFIX+'service_advance_apply':
                accrual=self.get(d['accrual_id'],'service_accrual');position=next(p for p in self.service_line_positions(accrual) if p['term_key']==d['term_key'])
                if decimal(position['paid'],signed=True)<decimal(d['total']):raise Conflict('这笔核销已有退款，请先处理原资金的相关退款。')
        elif self.cash_children(target,reserve=True):raise Conflict('原收付款仍有核销或退款，请先处理后续记录，再更正原资金凭证。')
        if target['kind']==PREFIX+'obligation_cash' and not self.cash_refund(target):
            for kind in ('obligation_cash','service_advance_apply'):
                for child in self.rows(kind,status='cancelled'):
                    if child['data'].get('cash_id')==target['id'] and child['data'].get('void_request_id'):
                        self.chronology(when,self.get(child['data']['void_request_id'],'void_request')['data']['posting_date'])
        if target['kind']==PREFIX+'obligation_cash':self.unbind_obligation_cash(target,request,when,reason)

    def check_service_paid_timeline(self,accrual,term_key,*,extra):
        timeline=defaultdict(lambda:ZERO)
        ceiling=decimal(next(x['gross'] for x in accrual['data']['lines'] if x['term_key']==term_key))
        for kind in ('obligation_cash','service_advance_apply'):
            for row in self.rows(kind):
                d=row['data']
                if not d.get('journal_id'):continue
                parts=d.get('applications',[{'accrual_id':d.get('accrual_id'),'term_key':d.get('term_key'),'amount':d['total']}])
                amount=sum((decimal(p['amount']) for p in parts if p['accrual_id']==accrual['id'] and p['term_key']==term_key),ZERO)
                if kind=='obligation_cash' and self.cash_refund(row):amount=-amount
                timeline[d['posting_date']]+=amount
                if d['status']=='cancelled' and d.get('void_request_id'):timeline[self.get(d['void_request_id'],'void_request')['data']['posting_date']]-=amount
        timeline[extra[0]]+=extra[1];paid=ZERO
        for _,amount in sorted(timeline.items()):
            paid+=amount
            if paid<0 or paid>ceiling:raise Conflict('此日期会使本分期核销净额超出原履约金额，请先核对后续付款、退款及冲销。')

    def service_advances_at(self,as_of,filters=None):
        result=[]
        for row in self.rows('obligation_cash'):
            d=row['data']
            references=d.get('references') or {}
            if self.cash_refund(row) or not self.active_at(row,as_of) or filters and any((references.get(k) or {}).get('id')!=v for k,v in filters.items() if v):continue
            pos=self.obligation_cash_position(row,as_of=as_of)
            result.append({'id':row['id'],'code':d['code'],'native_obligation_code':d['native_obligation_code'],'term_key':d['term_key'],
                'direction':d['obligation_direction'],'party':d['party_name'],'total':d['total'],'advance_original':d['advance'],'advance':pos['advance'],
                'posting_date':d['posting_date'],'native_cash_reference':d['native_cash_reference'],'references':deepcopy(references)})
        return result

    def service_cash_report_sheets(self,snapshot):
        from decimal import Decimal
        advances=[['原资金入账单','原往来编号','原分期','对方','预付或预收','原资金金额','原预付预收','期末未核销','原流水号','记账日期','组织','供应商','项目','成本中心']]+[
            [x['code'],x['native_obligation_code'],x['term_key'],x['party'],'预付' if x['direction']=='payable' else '预收',
                Decimal(x['total']),Decimal(x['advance_original']),Decimal(x['advance']),x['native_cash_reference'],x['posting_date'],
                *[((x.get('references') or {}).get(k) or {}).get('name','') for k in DIMENSIONS]] for x in snapshot.get('service_advances',[])]
        positions=[['履约单','原分期','履约明细','到期日','原核准','已抵减','资金核销净额','未结净额','待付或待收','待退款']]+[
            [x['code'],p['term_key'],p['description'],p['due_date'],*[Decimal(p[k]) for k in ('gross','credit','paid','balance','outstanding','refund_due')]]
            for x in snapshot.get('services',[]) for p in x['positions']]
        sources=[['会计资金单','原往来','原资金归属ID','原资金归属版本','原流水ID','原流水版本','原流水号','原流水总额','本次入账','履约核销','预付预收或退回','原资金入账单ID','记账日期','核准依据校验']]+[
            [r['data']['code'],r['data']['native_obligation_code'],r['data']['native_allocation_id'],r['data']['native_allocation_version'],
                r['data']['native_cash_id'],r['data']['native_cash_version'],r['data']['native_cash_reference'],
                *[Decimal(r['data'][k]) for k in ('native_cash_amount','total','applied','advance')],r['data']['cash_id'] or '',r['data']['posting_date'],r['data']['native_basis']]
            for r in snapshot.get('service_cash_records',[])]
        return [('公司预付预收',advances),('履约分期结算',positions),('公司资金原流水',sources)]
