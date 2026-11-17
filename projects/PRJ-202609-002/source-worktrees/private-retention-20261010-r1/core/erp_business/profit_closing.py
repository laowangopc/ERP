"""Explicit, peer-approved transfer of retained income/expense balances.

No statutory chart is invented. The company supplies its result-equity account;
original turnover, cost budgets and retained report bytes are never rewritten.
Amount transfer delegates to the pinned MIT buildProfitLossEntries port.
"""
from calendar import monthrange
from collections import defaultdict
from copy import deepcopy
from decimal import Decimal
from hashlib import sha256
from uuid import uuid5,NAMESPACE_URL

from core.store import Conflict,encoded
from .repository import PREFIX,DIMENSIONS,fields,text,day
from .upstream_rules import ZERO,decimal,money,balanced_entries,profit_transfer_amounts


def month_end(month):
    month=text(month,'结转月份',maximum=7)
    if len(month)!=7 or day(month+'-01')[:7]!=month:raise Conflict('请选择完整结转月份。')
    y,m=map(int,month.split('-'))
    return month+'-'+str(monthrange(y,m)[1]).zfill(2)


class ProfitClosing:
    def _require_profit_close_shape(self,row):
        data=row.get('data') if isinstance(row,dict) else None
        required=('code','status','month','posting_date','result_account','basis_sha256','source_ids','source_journal_ids','lines','entries','total','profit','basis','created_by')
        if not isinstance(data,dict) or row.get('kind')!=PREFIX+'profit_close' or any(data.get(key) is None for key in required):
            raise Conflict('历史损益结转缺少月份、来源、分录或审批关系快照，请保留原记录并核对。')
        if data['status'] not in {'draft','returned','pending','posted','cancelled'} or not isinstance(data['source_ids'],list) or not isinstance(data['source_journal_ids'],list) or not isinstance(data['lines'],list) or not isinstance(data['entries'],list):
            raise Conflict('历史损益结转状态或来源结构无法确认，请保留原记录并核对。')
        if data['status']=='posted' and (not isinstance(data.get('approval'),dict) or not data.get('journal_id')):
            raise Conflict('已记账损益结转缺少审批或总账凭证，不能冲销或参与结账。')
        return data

    def profit_posting_guard(self,posting_date,source):
        kind=source['kind'].removeprefix(PREFIX);excluded=None
        if kind=='void_request' and source['data'].get('target_kind')=='profit_close':
            target=self.get(source['data']['target_id'],'profit_close');excluded=target['id']
            if posting_date!=target['data']['posting_date']:
                raise Conflict('损益结转更正须先反结账，并在原结转月份最后一天冲销；原结转和报告保留。')
        locks=[x for x in self.rows('profit_close',status='posted') if x['id']!=excluded and x['data']['posting_date']>=posting_date]
        if locks:raise Conflict('该日期已有后续损益结转，请先从最后一份结转依次申请冲销，再更正原业务。')

    def profit_transfer(self,data):
        kind=data['source_kind'].removeprefix(PREFIX)
        return kind=='profit_close' or kind=='void_request' and self.get(data['source_id'],'void_request')['data']['target_kind']=='profit_close'

    def profit_close_values(self,body,*,exclude=None):
        v=fields(body,('month',),('month',));cutoff=month_end(v['month']);self.period(cutoff)
        if any(x['id']!=exclude and x['data']['month']==v['month'] and x['data']['status'] in {'pending','posted'} for x in self.rows('profit_close')):
            raise Conflict('本月已有待审批或已记账结转，请先处理原申请。')
        account=self.mapping('profit_result');self.account(account,purpose='profit_result')
        accounts={x['data']['code']:x['data'] for x in self.rows('account')}
        groups={};sources=set();journals=set();basis=[]
        for row in self.checked_gl(cutoff):
            d=row['data'];basis.append({'id':row['id'],'version':row['version'],'data':d})
            a=accounts[d['account']]
            if a['category'] not in {'income','expense'}:continue
            refs=d.get('dimensions',{});scope=tuple((refs.get(k) or {}).get('id') for k in DIMENSIONS)
            key=(d['account'],scope)
            group=groups.setdefault(key,{'account':d['account'],'name':a['name'],'category':a['category'],
                'references':deepcopy(refs),'net':ZERO})
            group['net']+=decimal(d['debit'])-decimal(d['credit']);sources.add(d['source_id']);journals.add(d['journal_id'])
        entries=[];lines=[];result_by_scope=defaultdict(lambda:ZERO);scope_refs={};balances=[]
        def entry_id(code,scope):return str(uuid5(NAMESPACE_URL,'erp-profit-close:'+encoded([self.tenant,v['month'],code,scope])))
        for (code,scope),group in sorted(groups.items(),key=lambda x:encoded(x[0])):
            value=group.pop('net');result_by_scope[scope]+=value;scope_refs[scope]=group['references']
            if not value:continue
            self.account(code,allow_inactive=True)
            lines.append({**group,'id':entry_id(code,scope),'balance':money(value)})
            balances.append({'account':code,'scope':scope,'balance':money(value)})
        transfers=profit_transfer_amounts(balances)
        for transfer in transfers['sources']:
            code,scope=transfer['account'],transfer['scope'];group=groups[(code,scope)]
            entries.append({'id':entry_id(code,scope),'account':code,'summary':'损益结转：'+group['name'],
                'debit':transfer['debit'],'credit':transfer['credit'],'dimensions':deepcopy(group['references'])})
        for transfer in transfers['targets']:
            scope=transfer['scope']
            entries.append({'id':entry_id(account,scope),'account':account,'summary':'结转至公司核准损益权益科目',
                'debit':transfer['debit'],'credit':transfer['credit'],'dimensions':deepcopy(scope_refs[scope])})
        if len(entries)>1000:raise Conflict('本次结转科目与归属过多，请联系财务核对账套分组后办理。')
        total=balanced_entries(entries) if entries else '0.00'
        fingerprint=sha256(encoded({'month':v['month'],'result_account':account,'ledger':basis,
            'categories':{k:a['category'] for k,a in accounts.items()}}).encode()).hexdigest()
        return {'month':v['month'],'posting_date':cutoff,'result_account':account,'result_account_name':accounts[account]['name'],
            'basis_sha256':fingerprint,'source_ids':sorted(sources),'source_journal_ids':sorted(journals),
            'lines':lines,'entries':entries,'total':total,'profit':money(-sum(result_by_scope.values(),ZERO)),
            'basis':'按本月末已记账的收入、费用未结转净余额逐科目、逐归属结转；包含以前未结转余额。只转权益，不新增营业收支或释放费用预算。'}

    def create_profit_close(self,body,reason):
        self.require('ADMIN','OPERATOR')
        return self.new('profit_close',{**self.profit_close_values(body),'status':'draft','reason':reason})

    def validate_profit_close(self,row):
        d=self._require_profit_close_shape(row);self.validate_posting_day(d['posting_date']);self.profit_posting_guard(d['posting_date'],row)
        current=self.profit_close_values({'month':d['month']},exclude=row['id'])
        if any(current[k]!=d[k] for k in ('basis_sha256','entries','lines','result_account','profit','total')):
            raise Conflict('原记账来源或结转科目已有变化，请撤回或退回，重新保存并核对结转后再提交。')
        self.period_pending(d['month'],exclude=row['id'])
        return self.period_require_ready(d['month'])

    def period_pending(self,month,*,exclude=None):
        from .service import DOCUMENTS
        for kind in DOCUMENTS-{'period_request','asset_operation','requisition','quotation','order','order_change','sale_order'}:
            for row in self.rows(kind):
                d=row['data']
                if row['id']==exclude or d.get('posting_date','')[:7]!=month:continue
                if d.get('status')=='pending' or kind in {'payment','purchase_advance','sale_collection','sale_advance','payroll_settlement'} and d.get('status')=='approved':
                    raise Conflict('本月还有待审批或待登记资金的业务，请先处理后再结转或结账。')
        if any(x['data']['month']==month for kind in ('budget','budget_adjustment') for x in self.rows(kind,status='pending')):
            raise Conflict('本月还有待审批预算或调整，请先处理后再结转或结账。')

    def approve_profit_close(self,row,reason):
        self._require_profit_close_shape(row)
        self.approve_actor(row)
        if row['data']['status']!='pending':raise Conflict('请先提交损益结转审批。')
        position=self.validate_profit_close(row);receipt=self.save_period_source_receipt(position,reason)
        source={**row,'data':{**row['data'],'approval':self.identity(),'period_source_receipt_id':receipt['id']}}
        journal=self.post_business_journal(source,row['data']['posting_date'],row['data']['entries'],reason)
        return self.save(row,{**source['data'],'status':'posted',**self.journal_fields(journal)},'post',reason)

    def profit_close_for_period(self,month):
        rows=[x for x in self.rows('profit_close',status='posted') if x['data']['month']==month]
        for row in rows:self._require_profit_close_shape(row)
        if len(rows)!=1:raise Conflict('请先完成本月损益结转审批，再申请月份结账；无损益月份也保留一份核对记录。')
        # No untransferred income/expense may remain, including net-zero
        # category totals split across different accounts or dimensions.
        cutoff=month_end(month);accounts={x['data']['code']:x['data'] for x in self.rows('account')};values=defaultdict(lambda:ZERO)
        for row in self.checked_gl(cutoff):
            d=row['data']
            if accounts[d['account']]['category'] in {'income','expense'}:
                scope=tuple((d.get('dimensions',{}).get(k) or {}).get('id') for k in DIMENSIONS)
                values[(d['account'],scope)]+=decimal(d['debit'])-decimal(d['credit'])
        if any(values.values()):raise Conflict('仍有未结转损益余额，请先核对结转与原分录。')
        return rows[0]

    def profit_close_report_sheets(self,snapshot):
        rows=[['结转单号','月份','记账日期','状态','权益科目','结转净利润','原科目','科目名称','原借方净余额','归属','来源校验','说明']]
        from .reporting import STATES
        for row in snapshot.get('profit_close_records',[]):
            d=row['data']
            for line in d['lines'] or [None]:
                rows.append([d['code'],d['month'],d['posting_date'],STATES.get(d['status'],'待核对'),d['result_account'],
                    Decimal(d['profit']),line['account'] if line else '',line['name'] if line else '',Decimal(line['balance']) if line else Decimal(0),
                    '、'.join(x.get('name','') for x in (line.get('references') or {}).values() if x) if line else '',d['basis_sha256'],d['basis']])
        return [('损益结转原单',rows)]
