"""Released payroll aggregates to accrual, payable and actual cash records.

No employee rows, payee accounts or private originals are copied from people.
Deduction classification and employer contributions are explicitly human
released; the module does not infer tax/social-insurance rules or execute pay.
"""
from collections import defaultdict
from copy import deepcopy
from uuid import uuid4
from calendar import monthrange

from core.store import Conflict,Missing
from .repository import fields,day,text,PREFIX
from .upstream_rules import ZERO,decimal,money
from .payroll_sources import PayrollNative
from .payables import invoice_key
from core.payroll_deduction_clearing import public_extra,liability_limit,liability_purpose


class Payroll(PayrollNative):
    def _require_payroll_journal_shape(self,row,actual,data):
        """Keep posted payroll documents bound to their own voucher and controls."""
        if data.get('status')!='posted':
            return
        journal_id=data.get('journal_id')
        try:
            journal=self.get(journal_id,'journal');journal_data=journal.get('data') or {}
        except (Conflict,Missing,TypeError,KeyError,ValueError):
            raise Conflict('已记账工资财务单引用的总账凭证不存在或不可读，请保留原记录并核对。') from None
        if (journal_data.get('status')!='posted' or journal_data.get('source_id')!=row.get('id')
                or journal_data.get('source_kind')!=row.get('kind')
                or journal_data.get('source_code')!=data.get('code')
                or journal_data.get('posting_date')!=data.get('posting_date')):
            raise Conflict('已记账工资财务单的总账凭证来源或日期与原单不一致，请保留原记录并核对。')
        source_version=journal_data.get('source_version')
        if source_version is not None and (type(source_version) is not int or source_version<1
                                           or type(row.get('version')) is int and source_version>row['version']):
            raise Conflict('已记账工资财务单的总账凭证来源版本无效，请保留原记录并核对。')
        entries=journal_data.get('entries')
        if not isinstance(entries,list):
            raise Conflict('已记账工资财务单的总账凭证明细不可读，请保留原记录并核对。')
        accounts={x['data'].get('code'):x['data'].get('purpose') for x in self.rows('account')}
        try:
            debit_total=sum((decimal(entry.get('debit','0')) for entry in entries),ZERO)
            credit_total=sum((decimal(entry.get('credit','0')) for entry in entries),ZERO)
        except (Conflict,TypeError,KeyError,ValueError):
            raise Conflict('已记账工资财务单的总账金额不可读，请保留原记录并核对。') from None
        if debit_total!=credit_total:
            raise Conflict('已记账工资财务单的总账凭证借贷不平，请保留原记录并核对。')
        if actual=='payroll_accrual':
            try:
                expectations=(
                    ('payroll_expense',decimal(data.get('gross','0'))-decimal(data.get('expense_reduction','0')),ZERO),
                    ('payroll_social_expense',decimal(data.get('employer_contribution','0')),ZERO),
                    ('payroll_payable',ZERO,decimal(data.get('net','0'))),
                    ('payroll_deductions',ZERO,decimal(data.get('withheld','0'))+decimal(data.get('employer_contribution','0'))),
                    ('payroll_other_deductions',ZERO,decimal(data.get('other_deductions','0'))),
                )
            except (Conflict,TypeError,KeyError,ValueError):
                raise Conflict('已记账工资费用的金额不可读，请保留原记录并核对。') from None
        else:
            try:
                purpose=liability_purpose(data.get('liability'))
                amount=decimal(data.get('total','0'))
            except (Conflict,TypeError,KeyError,ValueError):
                raise Conflict('已记账工资资金的款项类别或金额不可读，请保留原记录并核对。') from None
            expectations=((purpose,amount if data.get('direction')=='pay' else ZERO,
                           amount if data.get('direction')=='refund' else ZERO),
                          ('bank',ZERO,amount) if data.get('direction')=='pay' else ('bank',amount,ZERO))
        expected_codes={purpose:self.settings()['data']['accounts'].get(purpose)
                        for purpose,_,_ in expectations if purpose!='bank'}
        expected_purposes={purpose for purpose,_,_ in expectations}
        actual_amounts={purpose:[ZERO,ZERO] for purpose in expected_purposes}
        bank_accounts=set()
        try:
            for entry in entries:
                entry_debit=decimal(entry.get('debit','0'))
                entry_credit=decimal(entry.get('credit','0'))
                if not entry_debit and not entry_credit:
                    continue
                purpose=accounts.get(entry.get('account'))
                if purpose not in expected_purposes:
                    raise Conflict('已记账工资财务单的总账科目结构与原单不一致，请保留原记录并核对。')
                if purpose!='bank' and entry.get('account')!=expected_codes.get(purpose):
                    raise Conflict('已记账工资财务单的'+purpose+'科目代码与账套控制科目不一致，请保留原记录并核对。')
                actual_amounts[purpose][0]+=entry_debit
                actual_amounts[purpose][1]+=entry_credit
                if purpose=='bank':
                    bank_accounts.add(entry.get('account'))
        except (Conflict,TypeError,KeyError,ValueError) as exc:
            if isinstance(exc,Conflict):
                raise
            raise Conflict('已记账工资财务单的总账金额或科目不可读，请保留原记录并核对。') from None
        for purpose,debit_expected,credit_expected in expectations:
            if tuple(actual_amounts[purpose])!=(debit_expected,credit_expected):
                raise Conflict('已记账工资财务单的'+purpose+'科目方向或金额与原单不一致，请保留原记录并核对。')
        if actual=='payroll_settlement':
            bank_account=data.get('bank_account')
            if accounts.get(bank_account)!='bank':
                raise Conflict('已记账工资资金的银行科目用途不一致，请保留原记录并核对。')
            if bank_accounts!={bank_account}:
                raise Conflict('已记账工资资金的实际银行科目与原单指定科目不一致，请保留原记录并核对。')

    def _require_payroll_document_shape(self,row,kind=None):
        data=row.get('data') if isinstance(row,dict) else None
        actual=kind or (row.get('kind','').removeprefix(PREFIX) if isinstance(row,dict) else '')
        required={
            'payroll_accrual':('code','status','release_id','release_version','release_summary_sha256','payroll_period','posting_date','gross','deductions','net','withheld_due','total','references','business_participants'),
            'payroll_settlement':('code','status','accrual_id','accrual_version','release_code','payroll_period','direction','liability','total','posting_date','bank_account','references','business_participants'),
        }.get(actual,())
        if not isinstance(data,dict) or row.get('kind')!=PREFIX+actual or any(data.get(key) is None for key in required):
            raise Conflict('历史工资财务单缺少原批次、金额、来源版本、归属或审批关系快照，请保留原记录并核对。')
        if data['status'] not in {'draft','returned','pending','approved','posted','cancelled'} or not isinstance(data['references'],dict) or not isinstance(data['business_participants'],list):
            raise Conflict('历史工资财务单状态或归属结构无法确认，请保留原记录并核对。')
        if actual=='payroll_settlement' and (data.get('direction') not in {'pay','refund'}
                                             or data.get('liability') not in {'salary','withheld','other_deductions'}):
            raise Conflict('历史工资资金的款项类别或方向无法确认，请保留原记录并核对。')
        if type(data['release_version'] if actual=='payroll_accrual' else data['accrual_version']) is not int:
            raise Conflict('历史工资财务单来源版本无法确认，请保留原记录并核对。')
        if data['status'] in {'approved','posted'} and not isinstance(data.get('approval'),dict):
            raise Conflict('已审批工资财务单缺少审批封存，请保留原记录并核对。')
        if data['status']=='posted' and not data.get('journal_id'):
            raise Conflict('已记账工资财务单缺少总账凭证，请保留原记录并核对。')
        self._require_payroll_journal_shape(row,actual,data)
        return data

    def payroll_accrual_values(self,body,*,exclude=None):
        v=fields(body,('release_id','release_version','posting_date','references'),('release_id','release_version','posting_date'))
        snapshot=self.payroll_snapshot(v['release_id']);release=snapshot['public']
        if type(v['release_version']) is not int or v['release_version']!=release['version']:
            raise Conflict('核准薪资汇总已有更新，请重新选择当前版本。')
        when=self.validate_posting_day(v['posting_date']);year,month=map(int,release['period'].split('-'))
        self.chronology(when,release['period']+'-'+str(monthrange(year,month)[1]).zfill(2))
        binding=self.payroll_binding(release['id'])
        if binding and binding['data']['active'] and binding['data'].get('document_id')!=exclude:
            raise Conflict('本核准薪资已经入账，请核对原费用凭证。')
        for row in self.rows('payroll_accrual'):
            data=row['data']
            if row['id']==exclude or data['release_id']!=release['id']:continue
            if data['status'] in {'pending','posted'}:raise Conflict('本薪资汇总已有待审批或已入账记录。')
            if data['status']=='cancelled' and data.get('void_request_id'):
                self.chronology(when,self.get(data['void_request_id'],'void_request')['data']['posting_date'])
        totals=release['totals'];gross=decimal(totals['gross'],positive=True);deductions=decimal(totals['deductions']);net=decimal(totals['net'])
        withheld,reduction,employer=(decimal(release[k]) for k in ('withheld','expense_reduction','employer_contribution'))
        if any(value<ZERO for value in (deductions,net,withheld,reduction,employer)):
            raise Conflict('薪资扣款、净额、单位承担和费用扣减不能为负数，请由人事财务重核。')
        decimal(money(gross+employer))
        extra=public_extra(release)
        if gross-deductions!=net or withheld+reduction+decimal(extra.get('other_deductions','0.00'))!=deductions:raise Conflict('核准薪资的扣款分类不一致，请由人事财务重核。')
        return {**extra,'release_id':release['id'],'release_version':release['version'],'release_code':release['code'],
            'release_summary_sha256':release['summary_sha256'],'release_approval':deepcopy(release['approval']),
            'title':release['period']+'薪资汇总入账','payroll_period':release['period'],'posting_date':when,
            'gross':money(gross),'deductions':money(deductions),'net':money(net),'withheld':money(withheld),
            'expense_reduction':money(reduction),'employer_contribution':money(employer),'withheld_due':money(withheld+employer),
            'total':money(gross+employer-reduction),'references':self.references(v.get('references',{})),
            'business_participants':deepcopy(release['participants'])}

    def create_payroll_accrual(self,body,reason):
        self.require('ADMIN','OPERATOR')
        return self.new('payroll_accrual',{**self.payroll_accrual_values(body),'status':'draft','reason':reason})

    def validate_payroll_accrual(self,row):
        d=self._require_payroll_document_shape(row,'payroll_accrual');raw={k:d[k] for k in ('release_id','release_version','posting_date')}
        raw['references']={k:v['id'] if v else None for k,v in d['references'].items()}
        actual=self.payroll_accrual_values(raw,exclude=row['id'])
        if any(actual[k]!=d[k] for k in actual):raise Conflict('薪资汇总依据已有变化，请重新保存草稿后提交。')

    def approve_payroll_accrual(self,row,reason):
        self._require_payroll_document_shape(row,'payroll_accrual')
        self.approve_actor(row)
        if row['data']['status']!='pending':raise Conflict('请先提交薪资费用入账审批。')
        self.validate_payroll_accrual(row);d=row['data'];source={**row,'data':{**d,'approval':self.identity(),'approval_reason':reason}}
        entries=[self.entry('payroll_expense',d['gross'],summary='核准工资收入总额入账',dimensions=d['references']),
            self.entry('payroll_expense',d['expense_reduction'],debit=False,summary='核准扣款减少费用',dimensions=d['references']),
            self.entry('payroll_payable',d['net'],debit=False,summary='确认应付工资净额',dimensions=d['references']),
            self.entry('payroll_deductions',d['withheld'],debit=False,summary='核准代扣待缴金额',dimensions=d['references']),
            self.entry('payroll_other_deductions',d.get('other_deductions','0.00'),debit=False,summary='其他员工扣款待结算，保留对应原业务',dimensions=d['references']),
            self.entry('payroll_social_expense',d['employer_contribution'],summary='核准单位承担部分',dimensions=d['references']),
            self.entry('payroll_deductions',d['employer_contribution'],debit=False,summary='单位承担部分待缴',dimensions=d['references'])]
        journal=self.post_journal(source,d['posting_date'],entries,reason);self.payroll_bind(source,journal,reason)
        return self.save(row,{**source['data'],'status':'posted','journal_id':journal['id']},'post',reason)

    def payroll_paid(self,accrual_id,liability,*,as_of=None):
        return sum((decimal(r['data']['total'])*(1 if r['data']['direction']=='pay' else -1)
            for r in self.rows('payroll_settlement') if r['data']['accrual_id']==accrual_id and r['data']['liability']==liability
            and (self.active_at(r,as_of) if as_of else r['data']['status']=='posted')),ZERO)

    def payroll_settlement_values(self,body,*,exclude=None):
        required=('accrual_id','accrual_version','posting_date','liability','direction','total','bank_account')
        v=fields(body,(*required,'refund_of','correction_of'),required);accrual=self.current(v['accrual_id'],'payroll_accrual',v['accrual_version']);d=accrual['data']
        if d['status']!='posted':raise Conflict('请先完成核准薪资费用入账。')
        binding=self.payroll_binding(d['release_id'])
        if not binding or not binding['data']['active'] or binding['data']['document_id']!=accrual['id'] or binding['data']['tenant_id']!=self.tenant:
            raise Conflict('原薪资入账关联已改变，请保留资料并核对。')
        direction=v['direction'];liability=v['liability']
        if not isinstance(direction,str) or direction not in {'pay','refund'} or not isinstance(liability,str) or liability not in {'salary','withheld','other_deductions'}:
            raise Conflict('请选择工资净额、待缴款或其他待结算扣款，以及付款或收回。')
        when=self.validate_posting_day(v['posting_date']);self.chronology(when,d['posting_date']);self.account(v['bank_account'],purpose='bank')
        amount=decimal(v['total'],positive=True);limit=decimal(liability_limit(d,liability))
        paid=self.payroll_paid(accrual['id'],liability)
        pending=sum((decimal(x['data']['total']) for x in self.rows('payroll_settlement') if x['id']!=exclude and
            x['data']['accrual_id']==accrual['id'] and x['data']['liability']==liability and x['data']['direction']==direction and x['data']['status'] in {'pending','approved'}),ZERO)
        if direction=='pay' and paid+pending+amount>limit or direction=='refund' and pending+amount>paid:
            raise Conflict('本次加上已办理或待审批金额超过可用余额，请核对原工资、待缴和资金记录。')
        original_id=None
        if direction=='refund':
            original=self.get(v.get('refund_of'),'payroll_settlement');od=original['data']
            if od['status']!='posted' or od['direction']!='pay' or od['accrual_id']!=accrual['id'] or od['liability']!=liability:
                raise Conflict('请选择同一薪资入账和款项类别的原付款记录。')
            used=sum((decimal(x['data']['total']) for x in self.rows('payroll_settlement') if x['id']!=exclude and
                x['data'].get('refund_of')==original['id'] and x['data']['status'] in {'pending','approved','posted'}),ZERO)
            if used+amount>decimal(od['total']):raise Conflict('本次收回超过原付款的可收回余额。')
            from core.payroll_receipt_sources import financial_capacity
            financial_capacity(self,original['id'],decimal(od['total'])-used-amount)
            self.chronology(when,od['posting_date']);original_id=original['id']
        elif v.get('refund_of'):raise Conflict('付款不要填写原付款收回来源。')
        correction=None
        if v.get('correction_of'):
            prior=self.get(v['correction_of'],'payroll_settlement');pd=prior['data']
            if pd['status']!='cancelled' or not pd.get('void_request_id') or any(pd[k]!=v[k] for k in ('accrual_id','direction','liability','bank_account')):
                raise Conflict('更正来源须为同一薪资、类别、方向及银行科目的已冲销记录。')
            if any(x['id']!=exclude and x['data'].get('correction_of')==prior['id'] and x['data']['status'] in {'pending','approved','posted'} for x in self.rows('payroll_settlement')):
                raise Conflict('该原资金记录已有待审批或有效更正。')
            self.chronology(when,self.get(pd['void_request_id'],'void_request')['data']['posting_date']);correction=prior['id']
        self.check_payroll_timeline(accrual,liability,extra=(when,amount if direction=='pay' else -amount))
        return {'accrual_id':accrual['id'],'accrual_version':accrual['version'],'accrual_code':d['code'],'release_code':d['release_code'],
            'payroll_period':d['payroll_period'],'title':d['payroll_period']+{'salary':'工资净额','withheld':'代扣及单位承担款','other_deductions':'其他待结算扣款'}[liability]+('付款' if direction=='pay' else '收回'),
            'direction':direction,'liability':liability,'total':money(amount),'posting_date':when,'bank_account':v['bank_account'],
            'refund_of':original_id,'correction_of':correction,'references':deepcopy(d['references']),
            'business_participants':deepcopy(d['business_participants'])}

    def create_payroll_settlement(self,body,reason):
        self.require('ADMIN','OPERATOR')
        return self.new('payroll_settlement',{**self.payroll_settlement_values(body),'status':'draft','reason':reason})

    def validate_payroll_settlement(self,row):
        d=self._require_payroll_document_shape(row,'payroll_settlement');actual=self.payroll_settlement_values({k:d[k] for k in
            ('accrual_id','accrual_version','posting_date','liability','direction','total','bank_account','refund_of','correction_of')},exclude=row['id'])
        if any(actual[k]!=d[k] for k in actual):raise Conflict('工资资金依据已有变化，请重新保存草稿后审批。')
        self.sale_evidence(row)

    def approve_payroll_settlement(self,row,reason):
        self._require_payroll_document_shape(row,'payroll_settlement')
        self.approve_actor(row);self.require('ADMIN')
        if row['data']['status']!='pending':raise Conflict('请先提交工资资金登记审批。')
        self.validate_payroll_settlement(row)
        return self.save(row,{**row['data'],'status':'approved','approval':self.identity(),'approval_reason':reason},'approve',reason)

    def register_payroll_settlement(self,row,body,reason):
        self._require_payroll_document_shape(row,'payroll_settlement')
        self.require('ADMIN','OPERATOR');d=row['data']
        if d['status']!='approved':raise Conflict('请先审批通过，再登记实际资金结果。')
        if d['approval']['username']==self.username:raise Conflict('请由审批人之外的财务人员登记实际资金结果。')
        self.validate_payroll_settlement(row);v=fields(body,('bank_reference',),('bank_reference',))
        reference=text(v['bank_reference'],'实际资金凭据编号',maximum=120);key=invoice_key(reference)
        self.check_cash_reference(reference,d['bank_account'],d['posting_date'],'payroll_settlement',exclude=row['id'])
        prior=[x for x in self.rows('payroll_settlement') if x['id']!=row['id'] and x['data'].get('bank_reference') and
            x['data']['bank_account']==d['bank_account'] and invoice_key(x['data']['bank_reference'])==key]
        if prior and (prior[-1]['id']!=d.get('correction_of') or prior[-1]['data']['status']!='cancelled'):
            raise Conflict('该银行凭据已有登记，请核对原单或选择已冲销的更正来源。')
        pay=d['direction']=='pay';source={**row,'data':{**d,'bank_reference':reference}}
        entries=[self.entry(liability_purpose(d['liability']),d['total'],debit=pay,
            summary='登记核准薪资付款' if pay else '登记薪资款收回',dimensions=d['references']),
            {'id':str(uuid4()),'account':d['bank_account'],'summary':'登记实际薪资资金结果','debit':'0.00' if pay else d['total'],
                'credit':d['total'] if pay else '0.00','dimensions':deepcopy(d['references'])}]
        journal=self.post_journal(source,d['posting_date'],entries,reason)
        return self.save(row,{**source['data'],'status':'posted','journal_id':journal['id'],'registered_by':self.identity()},'register',reason)

    def check_payroll_timeline(self,accrual,liability,*,extra):
        timeline=defaultdict(lambda:ZERO);d=accrual['data'];limit=decimal(liability_limit(d,liability))
        for row in self.rows('payroll_settlement'):
            value=row['data']
            if value['accrual_id']!=accrual['id'] or value['liability']!=liability or not value.get('journal_id'):continue
            amount=decimal(value['total'])*(1 if value['direction']=='pay' else -1);timeline[value['posting_date']]+=amount
            if value['status']=='cancelled' and value.get('void_request_id'):
                timeline[self.get(value['void_request_id'],'void_request')['data']['posting_date']]-=amount
        timeline[extra[0]]+=extra[1];net=ZERO
        for _when,delta in sorted(timeline.items()):
            net+=delta
            if net<0 or net>limit:raise Conflict('此日期会使后续工资付款或收回超出余额，请核对资金办理顺序。')

    def reverse_payroll(self,target,source,when,reason):
        kind=target['kind'].removeprefix(PREFIX);d=self._require_payroll_document_shape(target,kind)
        if target['kind']==PREFIX+'payroll_accrual':
            from core.payroll_zero_net import financial_accrual_guard
            financial_accrual_guard(self,target['id'])
            if any(x['data']['accrual_id']==target['id'] and x['data']['status'] in {'pending','approved','posted'} for x in self.rows('payroll_settlement')):
                raise Conflict('请先处理待审批资金申请并冲销已登记的薪资付款和收回。')
            _,native=self.payroll_people();binding=self.payroll_binding(d['release_id'])
            if not binding or not binding['data']['active'] or binding['data']['document_id']!=target['id']:
                raise Conflict('原薪资入账关联已改变，请保留记录并核对。')
            self.payroll_binding_event(native,binding,{**binding['data'],'active':False,'reversal_id':source['id'],'reversed_on':when},source,reason,'erp.payroll.reverse')
        else:
            if d['status']!='posted':raise Conflict('尚未登记资金的申请请先退回取消，无需冲销。')
            if d['direction']=='pay' and d['liability']=='salary':
                from core.payroll_receipt_sources import financial_capacity
                financial_capacity(self,target['id'],ZERO)
            if d['direction']=='pay' and any(x['data'].get('refund_of')==target['id'] and x['data']['status'] in {'pending','approved','posted'} for x in self.rows('payroll_settlement')):
                raise Conflict('原付款已有收回记录，请先取消待办理收回或冲销已登记收回。')
            amount=decimal(d['total'])*(-1 if d['direction']=='pay' else 1)
            self.check_payroll_timeline(self.get(d['accrual_id'],'payroll_accrual'),d['liability'],extra=(when,amount))

    def payroll_at(self,as_of,filters=None):
        result=[]
        for row in self.rows('payroll_accrual'):
            d=row['data']
            refs=d.get('references') or {}
            if not self.active_at(row,as_of) or filters and any((refs.get(k) or {}).get('id')!=v for k,v in filters.items() if v):continue
            salary=self.payroll_paid(row['id'],'salary',as_of=as_of);withheld=self.payroll_paid(row['id'],'withheld',as_of=as_of)
            other=self.payroll_paid(row['id'],'other_deductions',as_of=as_of);other_total=decimal(d.get('other_deductions','0.00'))
            receipts=self.payroll_receipt_position(row,as_of=as_of)
            result.append({'id':row['id'],'code':d['code'],'release_id':d['release_id'],'release_code':d['release_code'],
                'payroll_period':d['payroll_period'],'gross':d['gross'],'expense_reduction':d['expense_reduction'],'employer_contribution':d['employer_contribution'],
                'expense_total':d['total'],'net':d['net'],'withheld_due':d['withheld_due'],'salary_paid':money(salary),'withheld_paid':money(withheld),
                'salary_outstanding':money(decimal(d['net'])-salary),'withheld_outstanding':money(decimal(d['withheld_due'])-withheld),
                'other_deductions':money(other_total),'other_paid':money(other),'other_outstanding':money(other_total-other),
                 'receipt_count':receipts.get('receipt_count',0),'receipt_linked_count':receipts.get('linked_count',0),
                 'receipt_unlinked_count':receipts.get('unlinked_count',0),'receipt_linked_net_paid':receipts.get('linked_net_paid','0.00'),
                 'receipt_basis':receipts.get('basis',''),'receipt_source_available':receipts.get('available',False),
                'references':deepcopy(refs),'basis':'核准汇总确认费用及应付款；净额、待缴款和其他扣款分别对账，付款不重复计为费用；其他扣款不自动核销借款'})
        return result
