"""Explicit, peer-approved non-cash settlement adjustments.

Original invoice/recognition/tax/cash facts remain intact. A distinct gain or
loss purpose must be configured by the company administrator before use.
"""
from collections import defaultdict
from copy import deepcopy
from hashlib import sha256

from core.store import Conflict,encoded
from .repository import fields,text,unique_lines,PREFIX
from .upstream_rules import ZERO,decimal,money
from .payables import invoice_key

SETTLEMENT_TARGETS={'bill','service_accrual','sale_delivery'}
SETTLEMENT_EVENTS=('bill','return','payment','purchase_advance','purchase_advance_apply','service_accrual',
    'service_credit','obligation_cash','service_advance_apply','sale_delivery','sale_return','sale_collection','settlement_adjustment')
SETTLEMENT_REASONS={'rounding':'结算抹零','agreement':'结算协议减免','uncollectible':'经核准不再追收'}


class Settlements:
    def _require_settlement_shape(self,row):
        """Do not rebuild an AP settlement from incomplete legacy fields."""
        data=row.get('data') if isinstance(row,dict) else None
        if not isinstance(data,dict) or row.get('kind')!=PREFIX+'settlement_adjustment':
            raise Conflict('历史结算差额记录类型或内容无法确认，请保留原记录并核对。')
        required=('code','status','target_kind','target_id','target_code','target_version','target_basis','domain','direction',
                  'reason_kind','reference','reference_key','posting_date','confirmed_non_cash','difference_purpose',
                  'difference_account','difference_account_name','lines','total','title','references','business_participants')
        missing=[key for key in required if key not in data]
        if missing:
            raise Conflict('历史结算差额记录缺少'+ '、'.join(missing) +'，不能重新提交、审批或冲销。')
        if data['status'] not in {'draft','returned','pending','posted','cancelled'} or data['target_kind'] not in SETTLEMENT_TARGETS:
            raise Conflict('历史结算差额状态或原单类型无法确认，不能继续办理。')
        if type(data['target_version']) is not int or data['target_version']<1 or data['direction'] not in {'reduce_due','waive_refund'}:
            raise Conflict('历史结算差额原单版本或方向无法确认，不能继续办理。')
        if data['confirmed_non_cash'] is not True or data['reason_kind'] not in SETTLEMENT_REASONS or data['difference_purpose'] not in {'settlement_gain','settlement_loss'}:
            raise Conflict('历史结算差额依据或会计影响标记无法确认，不能继续办理。')
        if not isinstance(data['references'],dict) or not isinstance(data['business_participants'],list):
            raise Conflict('历史结算差额归属或参与人快照缺失，不能继续办理。')
        if not isinstance(data['lines'],list) or not data['lines']:
            raise Conflict('历史结算差额缺少明细，不能继续办理。')
        seen=set();total=ZERO
        for line in data['lines']:
            if (not isinstance(line,dict) or not isinstance(line.get('id'),str) or line['id'] in seen
                    or not isinstance(line.get('source_line_id'),str) or not isinstance(line.get('description'),str)
                    or not isinstance(line.get('references'),dict)):
                raise Conflict('历史结算差额明细来源或归属不完整，不能继续办理。')
            seen.add(line['id']);total+=decimal(line.get('amount'),positive=True)
        if total!=decimal(data['total'],positive=True):
            raise Conflict('历史结算差额合计与明细不一致，不能继续办理。')
        if data['status']=='posted' and (not isinstance(data.get('approval'),dict) or not data['approval'].get('username') or type(data.get('approval_target_version')) is not int or not data.get('journal_id')):
            raise Conflict('历史结算差额缺少独立审批、审批观察版本或原凭证，不能冲销。')
        return data

    @staticmethod
    def settlement_direction_label(data):
        if data['direction']=='reduce_due':return '对方减免应付款' if data['domain']=='payable' else '本方减免应收款'
        return '本方放弃待收退款' if data['domain']=='payable' else '对方减免待退客户款'

    def settlement_totals(self,target_id,*,as_of=None,reserve=False,exclude=None):
        result=defaultdict(lambda:ZERO)
        for row in self.rows('settlement_adjustment'):
            d=row['data']
            if not isinstance(d.get('lines'),list) or not isinstance(d.get('target_id'),str) or d.get('direction') not in {'reduce_due','waive_refund'}:
                continue
            if row['id']==exclude or d['target_id']!=target_id:continue
            active=self.active_at(row,as_of) if as_of else d['status'] in ({'pending','posted'} if reserve else {'posted'})
            if not active:continue
            sign=1 if d['direction']=='reduce_due' else -1
            for line in d['lines']:result[line['source_line_id']]+=sign*decimal(line['amount'])
        return result

    def settlement_sidecars(self,target_id,*,as_of=None):
        """Return the source-bound non-cash settlement sidecars for a service accrual.

        The sidecar remains an ERP settlement document.  This projection keeps
        its source version/basis and posting period visible to the workbench,
        while the cash and original obligation amounts continue to come from
        the native company-obligation projection.
        """
        target=self.get(target_id,'service_accrual')
        target_data=target['data'];target_period=(target_data.get('posting_date') or '')[:7]
        result=[]
        for row in self.rows('settlement_adjustment'):
            d=row['data']
            if d.get('target_kind')!='service_accrual' or d.get('target_id')!=target['id']:
                continue
            self._require_settlement_shape(row)
            active=self.active_at(row,as_of) if as_of else d.get('status')=='posted'
            result.append({'id':row['id'],'version':row['version'],'code':d['code'],'target_id':d['target_id'],
                'target_version':d['target_version'],'target_basis':d['target_basis'],
                'native_obligation_id':d.get('native_obligation_id'),'native_basis':d.get('native_basis'),
                'direction':d['direction'],'domain':d['domain'],'reason_kind':d['reason_kind'],
                'reference':d['reference'],'posting_date':d['posting_date'],'posting_period':d['posting_date'][:7],
                'source_period':target_period,'same_as_source_period':d['posting_date'][:7]==target_period,
                'status':d['status'],'active_as_of':active,'total':d['total'],'lines':deepcopy(d['lines']),
                'journal_id':d.get('journal_id'),'approval':deepcopy(d.get('approval')),
                'approval_target_version':d.get('approval_target_version'),'void_request_id':d.get('void_request_id'),
                'reversal_journal_id':d.get('reversal_journal_id'),'计入依据':'独立非现金结算差额；不改原履约、原合同或银行收付款',
                '排除原因':'' if active else ('已冲销，保留原审批与处理轨迹' if d['status']=='cancelled' else '尚未过账，不计入当前余额')})
        if len(result)>2000:raise Conflict('本原履约结算差额较多，请先核对归档安排。')
        return result

    def settlement_reserved(self,target_id,direction,*,exclude=None):
        totals=defaultdict(lambda:ZERO)
        for row in self.rows('settlement_adjustment',status='pending'):
            d=row['data']
            if not isinstance(d.get('lines'),list) or not isinstance(d.get('target_id'),str) or d.get('direction') not in {'reduce_due','waive_refund'}:
                continue
            if row['id']!=exclude and d['target_id']==target_id and d['direction']==direction:
                for line in d['lines']:totals[line['source_line_id']]+=decimal(line['amount'])
        return totals

    def settlement_target(self,kind,object_id):
        if not isinstance(kind,str) or kind not in SETTLEMENT_TARGETS:raise Conflict('请选择原应付发票、实际服务履约或交付应收。')
        row=self.get(object_id,kind);self.readable(row)
        if row['data']['status']!='posted':raise Conflict('请选择尚未冲销的已入账原单。')
        self.purchase_no_pending_void(row['id']);return row

    def settlement_lines(self,target,*,exclude=None):
        kind=target['kind'].removeprefix(PREFIX);d=target['data'];result=[]
        if kind=='bill':
            paid_res=self.purchase_bill_reservations(target['id'],'pay',exclude=exclude)
            refund_res=self.purchase_bill_reservations(target['id'],'refund',exclude=exclude)
            for line in d['lines']:
                credit=d.get('credited_lines',{}).get(line['id'],{})
                balance=decimal(line['net'])+decimal(line['tax'])-decimal(credit.get('net','0'))-decimal(credit.get('tax','0'))-decimal(d['paid_lines'].get(line['id'],'0'))-decimal(d.get('settlement_lines',{}).get(line['id'],'0'),signed=True)
                result.append({'id':line['id'],'description':line['item_name'],'balance':money(balance),'references':deepcopy(line['references']),
                    'available_due':money(max(balance-paid_res[line['id']],ZERO)),'available_refund':money(max(-balance-refund_res[line['id']],ZERO))})
        elif kind=='service_accrual':
            positions=self.service_line_positions(target);pending_due=self.settlement_reserved(target['id'],'reduce_due',exclude=exclude)
            pending_refund=self.settlement_reserved(target['id'],'waive_refund',exclude=exclude)
            for p in positions:
                due=self.service_application_room(target,p['term_key'],exclude=exclude,include_adjustments=False)
                cash_refund=sum((decimal(part['amount']) for row in self.rows('obligation_cash',status='pending') if row['id']!=exclude and row['data']['direction'] in {'refund_in','refund_out'}
                    for part in row['data']['applications'] if part['accrual_id']==target['id'] and part['term_key']==p['term_key']),ZERO)
                result.append({'id':p['line_id'],'description':p['description'],'balance':p['balance'],'references':deepcopy(d['references']),
                    'available_due':money(max(due-pending_due[p['line_id']],ZERO)),
                    'available_refund':money(max(decimal(p['refund_due'])-pending_refund[p['line_id']]-cash_refund,ZERO))})
        else:
            position=self.sale_position(target);reserved=defaultdict(lambda:ZERO)
            for row in self.rows('sale_collection'):
                r=row['data']
                if row['id']==exclude or r['status'] not in {'pending','approved'}:continue
                for part in r['allocations']:
                    if part['delivery_id']==target['id']:reserved[r['direction']]+=decimal(part['amount'])
            due=self.settlement_reserved(target['id'],'reduce_due',exclude=exclude)['balance']
            refund=self.settlement_reserved(target['id'],'waive_refund',exclude=exclude)['balance']
            result.append({'id':'balance','description':'本次交付应收整体余额','balance':position['balance'],'references':deepcopy(d['references']),
                'available_due':money(max(decimal(position['outstanding'])-reserved['receipt']-due,ZERO)),
                'available_refund':money(max(decimal(position['refund_due'])-reserved['refund']-refund,ZERO))})
        return result

    def settlement_effects(self,row):
        kind=row['kind'].removeprefix(PREFIX);d=row['data'];result=[]
        if kind=='bill':result=[('bill',row['id'],x['id'],decimal(x['net'])+decimal(x['tax'])) for x in d['lines']]
        elif kind=='return':result=[('bill',x['bill_id'],x['bill_line_id'],-decimal(x['net'])-decimal(x['tax'])) for x in d['lines'] if x.get('bill_id')]
        elif kind in {'payment','purchase_advance','purchase_advance_apply'}:
            result=[('bill',bid,lid,-amount) for bid,lid,amount in self.purchase_paid_effects(row)]
        elif kind=='service_accrual':result=[('service_accrual',row['id'],x['id'],decimal(x['gross'])) for x in d['lines']]
        elif kind=='service_credit':result=[('service_accrual',d['accrual_id'],x['accrual_line_id'],-decimal(x['gross'])) for x in d['lines']]
        elif kind=='obligation_cash':
            sign=-1 if d['direction'] in {'refund_in','refund_out'} else 1
            result=[('service_accrual',x['accrual_id'],x['accrual_line_id'],-sign*decimal(x['amount'])) for x in d['applications']]
        elif kind=='service_advance_apply':
            source=self.get(d['accrual_id'],'service_accrual');line=next(x for x in source['data']['lines'] if x['term_key']==d['term_key'])
            result=[('service_accrual',source['id'],line['id'],-decimal(d['total']))]
        elif kind=='sale_delivery':result=[('sale_delivery',row['id'],'balance',decimal(d['totals']['total']))]
        elif kind=='sale_return':result=[('sale_delivery',x['delivery_id'],'balance',-decimal(x['net'])-decimal(x['tax'])) for x in d['lines']]
        elif kind=='sale_collection':
            sign=1 if d['direction']=='receipt' else -1
            result=[('sale_delivery',x['delivery_id'],'balance',-sign*decimal(x['amount'])) for x in d['allocations']]
        elif kind=='settlement_adjustment':
            sign=1 if d['direction']=='reduce_due' else -1
            result=[(d['target_kind'],d['target_id'],x['source_line_id'],-sign*decimal(x['amount'])) for x in d['lines']]
        return result

    def settlement_guard_event(self,row,when=None,*,reverse=False):
        if row['kind']==PREFIX+'settlement_adjustment':self._require_settlement_shape(row)
        effects=self.settlement_effects(row);targets={(k,i) for k,i,_,_ in effects}
        history=[r for r in self.rows('settlement_adjustment') if r['data'].get('journal_id') and (r['data']['target_kind'],r['data']['target_id']) in targets]
        is_adjustment=row['kind']==PREFIX+'settlement_adjustment' and not reverse
        if not history and not is_adjustment:return
        ranks={}
        for raw in self.db.execute("SELECT r.id,e.seq FROM records r JOIN events e ON e.object_id=r.id AND e.action='created' AND e.version=1 WHERE r.kind=? AND json_extract(r.data,'$.tenant_id')=?",(PREFIX+'journal',self.tenant)):
            if raw['id'] in ranks:raise Conflict('会计凭证创建顺序无法确认，请保留记录并核对。')
            ranks[raw['id']]=raw['seq']
        extra_rank=max(ranks.values(),default=0)+1;events=[]
        for kind in SETTLEMENT_EVENTS:
            for old in self.rows(kind):
                d=old['data']
                if kind=='settlement_adjustment':self._require_settlement_shape(old)
                if not d.get('journal_id'):continue
                old_effects=[x for x in self.settlement_effects(old) if (x[0],x[1]) in targets]
                if not old_effects:continue
                if d['journal_id'] not in ranks:raise Conflict('原会计凭证顺序缺失，请保留记录并核对。')
                events.append((d['posting_date'],ranks[d['journal_id']],old_effects,kind=='settlement_adjustment',d.get('direction'),False))
                if d['status']=='cancelled' and d.get('void_request_id'):
                    reverse_id=d.get('reversal_journal_id')
                    if reverse_id not in ranks:raise Conflict('原冲销凭证顺序缺失，请保留记录并核对。')
                    events.append((self.get(d['void_request_id'],'void_request')['data']['posting_date'],ranks[reverse_id],[(k,i,l,-v) for k,i,l,v in old_effects],False,None,False))
        date_value=when or row['data']['posting_date']
        events.append((date_value,extra_rank,[(k,i,l,-v if reverse else v) for k,i,l,v in effects],is_adjustment,row['data'].get('direction'),True))
        balances=defaultdict(lambda:ZERO)
        cash_kind=row['kind'].removeprefix(PREFIX) in {'payment','purchase_advance','purchase_advance_apply','obligation_cash','service_advance_apply','sale_collection'}
        active_waivers=defaultdict(set)
        for old in history:
            if self.active_at(old,date_value):
                for line in old['data']['lines']:active_waivers[(old['data']['target_kind'],old['data']['target_id'],line['source_line_id'])].add(old['data']['direction'])
        for _,_,parts,adjust,direction,extra in sorted(events,key=lambda x:(x[0],x[1])):
            changes=defaultdict(lambda:ZERO)
            for k,i,l,value in parts:changes[(k,i,l)]+=value
            if adjust:
                groups=defaultdict(lambda:ZERO)
                for key,value in changes.items():
                    if direction=='reduce_due' and balances[key]<-value or direction=='waive_refund' and balances[key]>-value:
                        raise Conflict('本次日期或更正会使历史结算差额超过当时余额，请先核对后续差额、付款与冲销。')
                    groups[key[:2]]+=value
                for group,value in groups.items():
                    if group[0]=='service_accrual':continue  # agreed terms are separate claims
                    before=sum((v for key,v in balances.items() if key[:2]==group),ZERO)
                    if direction=='reduce_due' and before<-value or direction=='waive_refund' and before>-value:
                        raise Conflict('原单整体余额不足以支持该日期的结算差额，请核对同票其他明细与处理顺序。')
            if extra and cash_kind:
                for key,value in changes.items():
                    after=balances[key]+value
                    if value<0 and after<0 and 'reduce_due' in active_waivers[key] or value>0 and after>0 and 'waive_refund' in active_waivers[key]:
                        raise Conflict('本次资金或更正会越过已减免余额，请先核对并冲销关联差额，再登记实际结果。')
            for key,value in changes.items():balances[key]+=value

    def settlement_guard_credit(self,kind,object_id,line_ids=None):
        for row in self.rows('settlement_adjustment'):
            self._require_settlement_shape(row)
            d=row['data']
            if d['target_kind']==kind and d['target_id']==object_id and d['status'] in {'pending','posted'} and (line_ids is None or any(x['source_line_id'] in line_ids for x in d['lines'])):
                raise Conflict('原单仍有结算差额，请先核对并冲销或取消差额，再办理退货、红字抵减或原单更正。')

    def settlement_values(self,body,*,exclude=None):
        v=fields(body,('target_kind','target_id','source_version','direction','reason_kind','reference','posting_date','confirmed_non_cash','lines'),
            ('target_kind','target_id','source_version','direction','reason_kind','reference','posting_date','confirmed_non_cash','lines'))
        target=self.settlement_target(v['target_kind'],v['target_id']);d=target['data'];kind=v['target_kind']
        if type(v['source_version']) is not int or v['source_version']!=target['version']:raise Conflict('原单已更新，请重新读取并核对结算依据。')
        direction=v['direction'];reason_kind=v['reason_kind']
        if not isinstance(direction,str) or direction not in {'reduce_due','waive_refund'} or not isinstance(reason_kind,str) or reason_kind not in SETTLEMENT_REASONS:raise Conflict('请选择差额方向和依据类型。')
        if v['confirmed_non_cash'] is not True:raise Conflict('请确认本次只按核对后的结算依据办理非现金差额，不代替付款或修改原票。')
        when=self.validate_posting_day(v['posting_date']);self.chronology(when,d['posting_date'])
        reference=text(v['reference'],'结算协议或差额核对编号',maximum=120);key=invoice_key(reference)
        for old in self.rows('settlement_adjustment'):
            self._require_settlement_shape(old)
            if old['id']==exclude or old['data']['target_id']!=target['id'] or old['data']['reference_key']!=key:continue
            if old['data']['status']!='cancelled':raise Conflict('本原单已登记这份结算依据，请查看原差额单，避免重复核销。')
            if old['data'].get('void_request_id'):self.chronology(when,self.get(old['data']['void_request_id'],'void_request')['data']['posting_date'])
        available={x['id']:x for x in self.settlement_lines(target,exclude=exclude)};lines=[];seen=set()
        for item in unique_lines(v['lines']):
            item=fields(item,('id','source_line_id','amount'),('id','source_line_id','amount'));source=available.get(item['source_line_id']) if isinstance(item['source_line_id'],str) else None
            if not source or source['id'] in seen:raise Conflict('请选择不重复的原结算明细。')
            seen.add(source['id']);amount=decimal(item['amount'],positive=True)
            if amount>decimal(source['available_due' if direction=='reduce_due' else 'available_refund']):raise Conflict('本次差额超过原明细可核销余额，请核对付款、退款和待审批占用。')
            line={'id':item['id'],'source_line_id':source['id'],'description':source['description'],'amount':money(amount),'references':deepcopy(source['references'])}
            if kind=='service_accrual':line['term_key']=next(x['term_key'] for x in d['lines'] if x['id']==source['id'])
            lines.append(line)
        total=sum((decimal(x['amount']) for x in lines),ZERO);net=sum((decimal(x['balance'],signed=True) for x in available.values()),ZERO)
        all_room=sum((decimal(x['available_due' if direction=='reduce_due' else 'available_refund']) for x in available.values()),ZERO)
        reserved_total=ZERO
        if kind=='bill':reserved_total=sum(self.purchase_bill_reservations(target['id'],'pay' if direction=='reduce_due' else 'refund',exclude=exclude).values(),ZERO)
        elif kind=='sale_delivery':
            reserved_total=self.settlement_reserved(target['id'],direction,exclude=exclude)['balance']
            reserved_total+=sum((decimal(p['amount']) for r in self.rows('sale_collection') if r['id']!=exclude and r['data']['status'] in {'pending','approved'} and r['data']['direction']==('receipt' if direction=='reduce_due' else 'refund') for p in r['data']['allocations'] if p['delivery_id']==target['id']),ZERO)
        whole_room=all_room if kind=='service_accrual' else max((net if direction=='reduce_due' else -net)-reserved_total,ZERO)
        if total>min(whole_room,all_room):raise Conflict('本次差额超过原单净余额扣除待办后的可用金额，请核对其他明细和待办。')
        domain='payable' if kind=='bill' or kind=='service_accrual' and d['direction']=='payable' else 'receivable'
        gain=(domain=='payable')==(direction=='reduce_due');purpose='settlement_gain' if gain else 'settlement_loss'
        if reason_kind=='uncollectible' and gain:raise Conflict('本方不再追收只用于应收债权或待收退款；对方减免应付款请选择结算协议。')
        native_fields={}
        if kind=='service_accrual':
            snap,check=self.service_noncash_check(target,when)
            if direction=='reduce_due':
                room={x['key']:decimal(x['remaining'],signed=True) for x in check['terms']}
                proposed=defaultdict(lambda:ZERO)
                for line in lines:proposed[line['term_key']]+=decimal(line['amount'])
                for pending in self.rows('settlement_adjustment',status='pending'):
                    other=pending['data']
                    if pending['id']!=exclude and other.get('native_obligation_id')==d['native_obligation_id'] and other['direction']=='reduce_due':
                        for line in other['lines']:room[line['term_key']]-=decimal(line['amount'])
                for term_key,value in proposed.items():
                    if value>room[term_key]:raise Conflict('本次减免超过原约定分期扣除实际资金及已有减免后的余额，请先核对原往来。')
            native_fields={'native_obligation_id':d['native_obligation_id'],'native_basis':snap['basis']}
        try:account=self.mapping(purpose)
        except Conflict:raise Conflict('请先由管理员按本公司口径创建并映射结算差额收入或费用科目，再办理差额。') from None
        facts={k:deepcopy(d.get(k)) for k in ('code','posting_date','references','lines','totals','total','customer','native_basis','direction')}
        participants=set(d.get('business_participants',[]))|set(d.get('fact_editors',[]))|{d['business_owner'],d['created_by']['username']}
        party=d['references']['supplier'] if kind=='bill' else d.get('customer') if kind=='sale_delivery' else {'id':d['party_id'],'name':d['party_name']}
        return {**native_fields,'target_kind':kind,'target_id':target['id'],'target_code':d['code'],'target_version':target['version'],
            'target_basis':sha256(encoded(facts).encode()).hexdigest(),'domain':domain,'party':deepcopy(party),'direction':direction,
            'reason_kind':reason_kind,'reference':reference,'reference_key':key,'posting_date':when,'confirmed_non_cash':True,
            'difference_purpose':purpose,'difference_account':account,'difference_account_name':self.account(account)['data']['name'],
            'lines':lines,'total':money(total),'title':'结算差额 · '+d['code'],'references':deepcopy(d['references']),'business_participants':sorted(participants)}

    def create_settlement_adjustment(self,body,reason):
        self.require('ADMIN','OPERATOR');return self.new('settlement_adjustment',{**self.settlement_values(body),'status':'draft','reason':reason})

    def validate_settlement_adjustment(self,row):
        self._require_settlement_shape(row)
        d=row['data'];target=self.settlement_target(d['target_kind'],d['target_id']);raw={k:deepcopy(d[k]) for k in ('target_kind','target_id','direction','reason_kind','reference','posting_date','confirmed_non_cash')}
        raw.update(source_version=target['version'],lines=[{k:x[k] for k in ('id','source_line_id','amount')} for x in d['lines']])
        actual=self.settlement_values(raw,exclude=row['id'])
        if any(actual[k]!=d.get(k) for k in actual if k!='target_version'):raise Conflict('原单、归属或差额科目已改变，请重新保存草稿后提交。')
        self.sale_evidence(row);self.settlement_guard_event(row);return target

    def settlement_bill_counter(self,target,adjustment,sign,reason):
        d=deepcopy(target['data']);lines=deepcopy(d.get('settlement_lines',{}));direction=1 if adjustment['data']['direction']=='reduce_due' else -1
        for line in adjustment['data']['lines']:
            lines[line['source_line_id']]=money(decimal(lines.get(line['source_line_id'],'0'),signed=True)+sign*direction*decimal(line['amount']))
        d.update(settlement_lines=lines,settlement_total=money(sum((decimal(x,signed=True) for x in lines.values()),ZERO)))
        return self.save(target,d,'settlement_adjustment' if sign>0 else 'settlement_reverse',reason)

    def approve_settlement_adjustment(self,row,reason):
        self._require_settlement_shape(row)
        self.approve_actor(row)
        if row['data']['status']!='pending':raise Conflict('请先提交结算差额审批。')
        target=self.validate_settlement_adjustment(row);d=row['data'];control_debit=(d['domain']=='payable')==(d['direction']=='reduce_due');entries=[]
        for line in d['lines']:
            entries.extend([self.entry('payable' if d['domain']=='payable' else 'receivable',line['amount'],debit=control_debit,summary='核准非现金结算差额',dimensions=line['references']),
                {'id':line['id'],'account':d['difference_account'],'summary':SETTLEMENT_REASONS[d['reason_kind']],
                    'debit':'0.00' if control_debit else line['amount'],'credit':line['amount'] if control_debit else '0.00','dimensions':deepcopy(line['references'])}])
        if d['target_kind']=='bill':self.settlement_bill_counter(target,row,1,reason)
        source={**row,'data':{**d,'approval':self.identity(),'approval_reason':reason,'approval_target_version':target['version']}}
        journal=self.post_journal(source,d['posting_date'],entries,reason)
        if d['target_kind']=='service_accrual':self.bind_service_noncash(source,target,journal,reason)
        return self.save(row,{**source['data'],'status':'posted','journal_id':journal['id']},'post',reason)

    def reverse_settlement_adjustment(self,target,request,when,reason):
        self._require_settlement_shape(target)
        self.settlement_guard_event(target,when,reverse=True);d=target['data'];source=self.get(d['target_id'],d['target_kind'])
        if source['data']['status']!='posted':raise Conflict('原结算单已更正，请先核对原差额依赖。')
        if d['target_kind']=='bill':self.settlement_bill_counter(source,target,-1,reason)
        elif d['target_kind']=='service_accrual':self.unbind_service_noncash(target,request,when,reason)

    def settlement_basis(self,target_kind,target_id):
        self.require('ADMIN','OPERATOR','REVIEWER');target=self.settlement_target(target_kind,target_id)
        return {'record':deepcopy(target),'lines':self.settlement_lines(target),'reasons':deepcopy(SETTLEMENT_REASONS)}

    def settlement_report_sheets(self,snapshot):
        from decimal import Decimal
        from .reporting import STATES
        rows=[['差额单','原单','原单类型','生成时状态','差额方向','差额依据','核对编号','记账日期','原核准非现金金额','截止日筛选范围有效净额','差额科目','审批账号','来源版本','审批观察版本','统计依据']]
        lines=[['差额单','原单','原明细','原核准非现金金额','截止日筛选范围有效净额','组织','供应商','项目','成本中心','计入依据']]
        for row in snapshot.get('settlement_records',[]):
            selected=lambda line:all((((line.get('references') or {}).get(k) or {}).get('id')==v) for k,v in snapshot.get('filters',{}).items() if v)
            active=row.get('report_active_as_of',False);sign=1 if row['data']['direction']=='reduce_due' else -1
            value=sum((Decimal(x['amount']) for x in row['data']['lines'] if selected(x)),Decimal('0'))*sign if active else Decimal('0')
            d=row['data'];rows.append([d['code'],d['target_code'],{'bill':'应付发票','service_accrual':'实际履约','sale_delivery':'交付应收'}[d['target_kind']],STATES.get(d['status'],'待核对'),
                self.settlement_direction_label(d),SETTLEMENT_REASONS[d['reason_kind']],d['reference'],d['posting_date'],Decimal(d['total']),value,
                d['difference_account']+' · '+d['difference_account_name'],(d.get('approval') or {}).get('username',''),d['target_version'],d.get('approval_target_version',''),
                '非现金差额；不改原价、税额、实物和实际资金；按原凭证及冲销日期统计'])
            for line in d['lines']:lines.append([d['code'],d['target_code'],line['description'],Decimal(line['amount']),sign*Decimal(line['amount']) if active and selected(line) else Decimal('0'),
                *[(((line.get('references') or {}).get(k) or {}).get('name','')) for k in ('organization','supplier','project','cost_center')],
                '所选截止日及归属的有效差额，未作为银行收付款' if active and selected(line) else '仅保留原核准依据；截止日无有效余额影响或不属于所选归属'])
        return [('结算差额原单',rows),('结算差额归属',lines)]
