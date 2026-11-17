"""Native cash classification and explicit existing-voucher association.

No bank instruction is generated. A link owns metadata only, never the target
journal. Native reservations and ERP changes share the attached transaction.
"""
from copy import deepcopy
from uuid import uuid5,NAMESPACE_URL

from core.store import Conflict,Missing,encoded
from .cash_sources import CashNative,CASH_DOCUMENTS
from .repository import fields,text,identifier,day,unique_lines,DIMENSIONS,PREFIX
from .upstream_rules import ZERO,decimal,money,balanced_entries
from core.employee_advance_funding import EmployeeAdvanceFunding,PURPOSE as ADVANCE_PURPOSE
from core.employee_advance_returns import EmployeeAdvanceReturns

CONTROL={'inventory','grni','payable','receivable','advance','customer_advance','fixed_asset',
    'depreciation','expense_payable','payroll_payable','payroll_deductions','payroll_other_deductions','employee_advance_receivable','profit_result'}
TARGETS={'payment','payroll_settlement','sale_collection','sale_advance','purchase_advance','asset_disposal','manual_journal'}
INCOMING={'receipt','refund_in'}


def ref_key(refs):return tuple((refs.get(k) or {}).get('id') for k in DIMENSIONS)


class NativeCash(EmployeeAdvanceReturns,EmployeeAdvanceFunding,CashNative):
    def _require_native_cash_shape(self,row):
        """New classification/link writes must not infer missing legacy cash facts."""
        data=row.get('data') or {};kind=row.get('kind','').removeprefix(PREFIX)
        required=('native_cash_id','native_cash_version','native_cash_reference','native_cash_account','native_cash_amount','native_occurred_on','posting_date','bank_account','direction','total','party_relation')
        if any(data.get(key) is None for key in required):
            raise Conflict('历史原资金分类缺少资金或归属快照，不能重新提交或关联，请先核对原台账。')
        slots=data.get('cash_slots')
        if not isinstance(slots,list) or not slots or any(not isinstance(slot,dict) or not slot.get('id') or slot.get('account') is None or slot.get('amount') is None for slot in slots):
            raise Conflict('历史原资金分类缺少分类明细，不能重新提交或关联，请先核对原台账。')
        if not isinstance(data.get('native_originals'),list) or not data.get('native_originals'):
            raise Conflict('历史原资金分类缺少已确认原件依据，不能重新提交或关联，请先补齐原台账依据。')
        if kind=='native_cash_journal':
            if not isinstance(data.get('references'),dict) or not isinstance(data.get('entries'),list) or not data.get('entries'):
                raise Conflict('历史原资金分类缺少归属或凭证分录快照，不能重新提交，请先核对原记录。')
        elif not data.get('target_document_id') or not data.get('linked_journal_id'):
            raise Conflict('历史原资金关联缺少目标原单或目标凭证，不能重新提交，请先核对原记录。')
        # A posted classification owns one new journal; a posted link owns no
        # journal and must point at the exact already-posted target voucher.
        # Keep this check here as a write/reversal guard so malformed legacy
        # rows cannot be treated as valid merely because their scalar fields
        # happen to be present.
        if data.get('status')=='posted':
            try:
                if kind=='native_cash_journal':
                    if data.get('target_document_id') or data.get('linked_journal_id') or not data.get('journal_id'):
                        raise Conflict('已记账原资金分类的凭证归属不完整，请保留原记录并核对。')
                    journal=self.get(data['journal_id'],'journal');jd=journal.get('data') or {}
                    if journal.get('kind')!='erp_business_journal' or any(key not in jd for key in ('status','posting_date','entries','total','source_id','source_kind','source_code','source_version')) or jd.get('status')!='posted' or type(jd.get('source_version')) is not int:
                        raise Conflict('已记账原资金分类关联的总账凭证结构不完整，请保留原记录并核对。')
                    if decimal(balanced_entries(jd.get('entries') or []))!=decimal(jd.get('total')):
                        raise Conflict('已记账原资金分类关联的总账凭证借贷不平，请保留原记录并核对。')
                    if (jd.get('source_id')!=row['id'] or jd.get('source_kind')!=row['kind']
                            or jd.get('source_code')!=data.get('code') or jd.get('posting_date')!=data.get('posting_date')
                            or jd.get('source_version')!=row.get('version')):
                        raise Conflict('已记账原资金分类凭证与办理单来源或版本不一致，请保留原记录并核对。')
                    signature=lambda x:(x.get('id'),x.get('account'),x.get('debit'),x.get('credit'),x.get('summary'),encoded(x.get('dimensions',{})))
                    if sorted(signature(x) for x in jd['entries']) != sorted(signature(x) for x in data['entries']):
                        raise Conflict('已记账原资金分类保存分录与总账凭证不一致，请保留原记录并核对。')
                    expected=decimal(data['total']);debit=sum((decimal(x.get('debit','0')) for x in jd['entries']),ZERO);credit=sum((decimal(x.get('credit','0')) for x in jd['entries']),ZERO)
                    if debit!=expected or credit!=expected:
                        raise Conflict('已记账原资金分类凭证借贷合计与资金金额不一致，请保留原记录并核对。')
                    bank_net=sum((decimal(x.get('debit','0'))-decimal(x.get('credit','0')) for x in jd['entries'] if x.get('account')==data.get('bank_account')),ZERO)
                    incoming=data.get('direction') in INCOMING
                    if bank_net != (expected if incoming else -expected):
                        raise Conflict('已记账原资金分类银行科目方向或金额不一致，请保留原记录并核对。')
                else:
                    if data.get('journal_id') or not data.get('linked_journal_id'):
                        raise Conflict('已记账原资金关联不应新建凭证，且必须保存目标凭证。')
                    target=self.get(data['target_document_id']);td=target['data']
                    if target['kind'].removeprefix(PREFIX) not in TARGETS or td.get('status')!='posted' or td.get('journal_id')!=data.get('linked_journal_id'):
                        raise Conflict('已记账原资金关联的目标单据或目标凭证不可确认，请保留原记录并核对。')
                    journal=self.get(data['linked_journal_id'],'journal');jd=journal.get('data') or {}
                    if journal.get('kind')!='erp_business_journal' or any(key not in jd for key in ('status','posting_date','entries','total','source_id','source_kind','source_code','source_version')) or jd.get('status')!='posted' or type(jd.get('source_version')) is not int:
                        raise Conflict('已记账原资金关联的目标总账凭证结构不完整，请保留原记录并核对。')
                    if decimal(balanced_entries(jd.get('entries') or []))!=decimal(jd.get('total')):
                        raise Conflict('已记账原资金关联的目标总账凭证借贷不平，请保留原记录并核对。')
                    if (jd.get('source_id')!=target['id'] or jd.get('source_kind')!=target['kind']
                            or jd.get('source_code')!=td.get('code') or jd.get('posting_date')!=data.get('linked_posting_date')
                            or jd.get('source_version')!=target.get('version')):
                        raise Conflict('已记账原资金关联目标凭证来源或版本不一致，请保留原记录并核对。')
                    expected=decimal(data['total']);bank_net=sum((decimal(x.get('debit','0'))-decimal(x.get('credit','0')) for x in jd['entries'] if x.get('account')==data.get('bank_account')),ZERO)
                    incoming=data.get('direction') in INCOMING
                    if bank_net != (expected if incoming else -expected):
                        raise Conflict('已记账原资金关联目标凭证的银行方向或金额不一致，请保留原记录并核对。')
            except (Conflict,Missing,TypeError,KeyError,ValueError):
                raise
        return data

    def native_cash_capacity(self,snap,amount,bank,exclude,allocation_id,when):
        d=snap['cash']['data'];prior=next((x for x in snap['attributions'] if x['data']['document_id']==exclude and x['data']['active']),None)
        for x in snap['attributions']:
            if not x['data']['active'] and x['data'].get('released_on') and (x['data'].get('journal_id') or x['data'].get('target_journal_id')):
                self.chronology(when,x['data']['released_on'])
            if x['data']['active'] and x['data']['document_id']!=exclude and x['data']['bank_account']!=bank:
                raise Conflict('同一原资金已有其他银行科目，请先核对并统一归属。')
        if allocation_id:
            allocation=next((x for x in snap['allocations'] if x['row']['id']==identifier(allocation_id)),None)
            if not allocation:raise Conflict('原采购资金分配已改变，请重新读取原资金。')
            own=decimal(prior['data']['amount']) if prior and prior['data'].get('native_allocation_id')==allocation_id else ZERO
            if amount>decimal(allocation['unlinked'])+own:raise Conflict('本次关联超过原采购分配尚未关联的金额。')
        else:
            allocation=None;own=decimal(prior['data']['amount']) if prior and prior['data']['coverage']=='free' else ZERO
            if amount>decimal(snap['available'])+own:raise Conflict('原资金可用金额不足，请核对已有业务分配和待审批分类。')
        self.check_native_cash_capacity(snap['cash']['id'],d['facts']['amount'],bank,amount,exclude=exclude)
        return allocation

    def cash_target_slots(self,target,bank):
        d=target['data'];kind=target['kind'].removeprefix(PREFIX)
        if kind not in TARGETS or d['status']!='posted' or not d.get('journal_id'):
            raise Conflict('请选择已经实际入账的收付款、处置或普通凭证。')
        journal=self.get(d['journal_id'],'journal');j=journal['data']
        if (j['status']!='posted' or j['source_id']!=target['id']
                or j.get('source_kind')!=target['kind'] or j.get('source_code')!=d.get('code')
                or j['posting_date']!=d['posting_date']):
            raise Conflict('所选原单凭证已更正，请重新核对。')
        entries=j.get('entries') or []
        if sum((decimal(e.get('debit','0')) for e in entries),ZERO)!=sum((decimal(e.get('credit','0')) for e in entries),ZERO):
            raise Conflict('所选原单凭证借贷合计不平，请先核对原凭证。')
        net=ZERO;slots=[];bank_values=[]
        for e in entries:
            account=self.account(e['account'],allow_inactive=True)['data'];value=decimal(e['debit'])-decimal(e['credit'])
            if account['purpose']=='bank':
                if e['account']!=bank:raise Conflict('所选凭证包含其他银行科目，请先核对原凭证的资金归属。')
                net+=value;bank_values.append(value)
            elif value:slots.append({'id':e['id'],'account':e['account'],'amount':money(abs(value)),
                'counter_debit':value>0,'summary':e['summary'],'references':deepcopy(e.get('dimensions',{})),
                'cost_root_id':target['id'],'cost_root_line_id':e['id']})
        if not net or any((x>0)!=(net>0) for x in bank_values if x) or any(x['counter_debit']==(net>0) for x in slots) or sum((decimal(x['amount']) for x in slots),ZERO)!=abs(net):
            raise Conflict('所选凭证的资金与对方分录不能明确对应，请先拆分核对原凭证。')
        return journal,net,slots

    def cash_refund_parent(self,snap,parent_id,when,exclude):
        f=snap['cash']['data']['facts'];refund=f['direction'] in {'refund_in','refund_out'}
        if not refund:
            if parent_id:raise Conflict('普通收付款无需选择退款原单。')
            return None,{}
        parent=self.get(identifier(parent_id));d=parent['data']
        if d.get('employee_advance_request_id'):raise Conflict('员工借款归还须核对原员工应收及资金核销，请从员工资金办理，保留原申请和原款。')
        if parent['kind'].removeprefix(PREFIX) not in CASH_DOCUMENTS or d['status']!='posted' or d.get('refund_of') or d['native_cash_id']!=f.get('parent_id'):
            raise Conflict('请选择同一原款已经入账或关联的原单，再按原分类办理退款。')
        self.chronology(when,d.get('linked_posting_date',d['posting_date']));remaining={x['id']:decimal(x['amount']) for x in d.get('cash_slots') or []}
        for kind in CASH_DOCUMENTS:
            for child in self.rows(kind):
                c=child['data']
                if child['id']==exclude or c.get('refund_of')!=parent['id']:continue
                if c['status'] in {'pending','posted'}:
                    for x in c.get('refund_slices') or []:remaining[x['parent_line_id']]-=decimal(x['amount'])
                elif c['status']=='cancelled' and c.get('void_request_id'):
                    self.chronology(when,self.get(c['void_request_id'],'void_request')['data']['posting_date'])
        if any(x<0 for x in remaining.values()):raise Conflict('原分类累计退款已超额，请保留原记录并核对。')
        return parent,remaining

    def cash_refund_slices(self,parent,remaining,slots):
        if not parent:return []
        slices=[];parents=parent['data'].get('cash_slots') or []
        for slot in slots:
            left=decimal(slot['amount'])
            for old in parents:
                if old.get('account')!=slot.get('account') or ref_key(old.get('references') or {})!=ref_key(slot.get('references') or {}) or old.get('counter_debit')==slot.get('counter_debit'):continue
                if slot.get('parent_line_id') and old['id']!=slot['parent_line_id']:continue
                value=min(left,remaining[old['id']])
                if value:
                    slices.append({'parent_line_id':old['id'],'line_id':slot['id'],'amount':money(value),
                        'account':old.get('account'),'references':deepcopy(old.get('references') or {}),
                        'cost_root_id':old['cost_root_id'],'cost_root_line_id':old['cost_root_line_id']})
                    remaining[old['id']]-=value;left-=value
                if not left:break
            if left:raise Conflict('退款科目、归属或金额超过原分类尚未退回的部分，请核对原单。')
        return slices

    def native_cash_values(self,kind,body,*,exclude=None,refresh=False):
        v=fields(body,('source_id','source_version','posting_date','bank_account','references','lines','refund_of',
            'target_document_id','native_purchase_allocation_id','party_relation','employee_advance_request_id','employee_advance_approved_version',
            'employee_advance_return_of','employee_advance_loan_basis'),('source_id','source_version','posting_date','bank_account'))
        snap,participant=self.cash_snapshot(v['source_id']);cash=snap['cash'];f=cash['data']['facts'];when=day(v['posting_date'])
        if v.get('employee_advance_return_of'):
            if kind!='native_cash_journal':raise Conflict('员工借款归还须用原资金分类入口入账。')
            return self.advance_return_values(v,snap,participant,exclude=exclude)
        advance=self.advance_context(v,snap,participant,exclude=exclude)
        if advance and kind!='native_cash_journal':raise Conflict('员工发放请按批准申请单独分类入账。')
        if type(v['source_version']) is not int or (not refresh and cash['version']!=v['source_version']):raise Conflict('原资金刚被更新，请重新选择来源。')
        if self.finance_service and when>self.finance_service.today().isoformat():raise Conflict('办理日期不能晚于今天，请按实际日期填写。')
        self.chronology(when,f['occurred_on']);self.account(v['bank_account'],purpose='bank')
        parent,remaining=self.cash_refund_parent(snap,v.get('refund_of'),when,exclude)
        incoming=f['direction'] in INCOMING;slots=[];entries=[];target=None;journal=None
        if kind=='native_cash_journal':
            if v.get('target_document_id') or v.get('native_purchase_allocation_id'):raise Conflict('原凭证或原采购分配请从关联已有入账入口办理。')
            if parent and parent['kind']==PREFIX+'native_cash_link' and parent['data']['target_kind']!='manual_journal':raise Conflict('此退款请先在原业务登记，再关联原资金，保留原往来核销关系。')
            self.validate_posting_day(when);refs=self.references(v.get('references',{})) if not parent else {}
            for raw in unique_lines(v.get('lines'),maximum=200):
                raw=fields(raw,('id','account','amount','summary','parent_line_id'),('id','amount','summary'));value=decimal(raw['amount'],positive=True)
                old=next((x for x in parent['data']['cash_slots'] if x['id']==raw.get('parent_line_id')),None) if parent else None
                if parent and not old:raise Conflict('请为每笔退款选择原分类明细。')
                account=old['account'] if old else raw.get('account');a=self.account(account,allow_inactive=bool(old))['data']
                if a['purpose'] in CONTROL|{'bank','input_tax','output_tax','purchase_variance','cost_of_sales','payroll_expense','payroll_social_expense','opening_equity'} and not (advance and a['purpose']==ADVANCE_PURPOSE):
                    raise Conflict('该科目需要沿对应业务单据办理；请先在原业务登记，再关联资金。')
                summary=text(raw['summary'],'分类说明',maximum=200);line_refs=deepcopy(old['references'] if old else refs)
                slot={'id':raw['id'],'account':account,'amount':money(value),'summary':summary,'references':line_refs,
                    'counter_debit':not incoming,'parent_line_id':old['id'] if old else None,
                    'cost_root_id':old['cost_root_id'] if old else exclude,'cost_root_line_id':old['cost_root_line_id'] if old else raw['id']}
                slots.append(slot)
                for role,code,debit in (('bank',v['bank_account'],incoming),('counter',account,not incoming)):
                    entries.append({'id':str(uuid5(NAMESPACE_URL,cash['id']+':'+raw['id']+':'+role)),'account':code,'summary':summary,
                        'debit':money(value) if debit else '0.00','credit':'0.00' if debit else money(value),'dimensions':deepcopy(line_refs)})
            total=decimal(balanced_entries(entries));allocation=None
        else:
            if v.get('lines') or v.get('references'):raise Conflict('关联凭证沿用原凭证金额和归属，请在原业务更正。')
            target=self.get(identifier(v.get('target_document_id')));self.readable(target)
            journal,net,slots=self.cash_target_slots(target,v['bank_account']);total=abs(net)
            if (net>0)!=incoming:raise Conflict('原资金方向与所选凭证不一致，请核对收款、付款或退款。')
            self.chronology(target['data']['posting_date'],f['occurred_on']);self.chronology(when,target['data']['posting_date'])
            if parent:self.cash_link_refund_target(parent,target,exclude=exclude)
            for other in self.rows('native_cash_link'):
                if other['id']!=exclude and other['data']['target_document_id']==target['id'] and other['data']['status'] in {'pending','posted'}:
                    raise Conflict('所选凭证已有原资金关联或待审批关联，请打开原记录。')
            reference=target['data'].get('bank_reference')
            if reference:
                from .payables import invoice_key
                if invoice_key(reference)!=invoice_key(f['reference']):raise Conflict('原资金凭据号与所选收付款登记不符，请核对原记录。')
            allocation=v.get('native_purchase_allocation_id')
        self.advance_check_amount(advance,slots,exclude=exclude)
        refund_slices=self.cash_refund_slices(parent,remaining,slots)
        allocated=self.native_cash_capacity(snap,total,v['bank_account'],exclude,allocation,when)
        if allocated:
            if target['kind'].removeprefix(PREFIX) not in {'payment','manual_journal'}:raise Conflict('原采购分配请关联对应采购付款或经核对的普通凭证。')
            # Legacy procurement and the new payable ledger have separate IDs.
            # Preserve both exact selections and require explicit relationship
            # evidence + independent approval; never infer equality by amount.
        relation=text(v.get('party_relation',''),'对方和业务关联依据',maximum=1000)
        if len(relation)<6:raise Conflict('请说明资金对方与分类或原凭证的对应依据，至少填写六个字。')
        participants={cash['data']['created_by'],*[x['actor'] for x in snap['originals']]}
        if advance:participants.update(advance['contributors'])
        if allocated:participants.add(allocated['owner']['actor'])
        if target:
            if target['kind']==PREFIX+'payroll_settlement':self.require('ADMIN')
            participants.update({target['data']['business_owner'],*target['data'].get('business_participants',[]),*target['data'].get('fact_editors',[])})
        result={**self.advance_public(advance),'native_cash_id':cash['id'],'native_cash_version':cash['version'],'native_cash_basis':snap['source_fp'],
            'native_cash_reference':f['reference'],'native_cash_account':f['account'],'native_cash_amount':f['amount'],
            'native_occurred_on':f['occurred_on'],'native_party':f['party'],'direction':f['direction'],
            'posting_date':when,'bank_account':v['bank_account'],'total':money(total),'cash_slots':slots,'entries':entries,
            'refund_of':parent['id'] if parent else None,'refund_slices':refund_slices,'references':refs if kind=='native_cash_journal' else {},
            'coverage':'purchase_allocation' if allocated else 'free','native_purchase_allocation_id':allocated['row']['id'] if allocated else None,
            'native_purchase_id':allocated['purchase_id'] if allocated else None,'native_purchase_basis':allocated['purchase_basis'] if allocated else None,
            'native_originals':deepcopy(snap['originals']),'party_relation':relation,'business_participants':sorted(participants)}
        if target:result.update(target_document_id=target['id'],target_code=target['data']['code'],target_kind=target['kind'].removeprefix(PREFIX),
            linked_journal_id=journal['id'],linked_posting_date=journal['data']['posting_date'],accounting_effect='linked_only')
        if target and target['kind']==PREFIX+'payroll_settlement':result['private_originals_policy']='payroll_admin'
        return result

    def cash_link_refund_target(self,parent,target,*,exclude=None):
        p=parent['data'];d=target['data'];kind=target['kind'].removeprefix(PREFIX)
        self.chronology(d['posting_date'],p.get('linked_posting_date',p['posting_date']))
        if p.get('target_kind')!=kind:raise Conflict('此类退款请沿原业务登记退款，再关联对应原资金。')
        if kind=='payroll_settlement' and d.get('refund_of')!=p['target_document_id']:raise Conflict('退款未关联同一原薪资登记。')
        if kind=='sale_collection' and any(x.get('refund_of')!=p['target_document_id'] for x in d.get('allocations') or []):raise Conflict('退款未关联同一原收款。')
        if kind=='sale_advance' and d.get('advance_id')!=p['target_document_id']:raise Conflict('客户预收退款未关联同一原预收。')
        if kind=='purchase_advance' and d.get('advance_id')!=p['target_document_id']:raise Conflict('退款未关联同一原预付款。')
        if kind=='payment':
            original=self.get(p['target_document_id'],'payment')['data'];room={}
            for x in original.get('allocations') or []:
                for s in x.get('slices') or []:room[(x['bill_id'],s['bill_line_id'])]=room.get((x['bill_id'],s['bill_line_id']),ZERO)+decimal(s['amount'])
            refund_targets=[x['data']['target_document_id'] for x in self.rows('native_cash_link') if x['id']!=exclude and x['data'].get('refund_of')==parent['id'] and x['data']['status'] in {'pending','posted'}]
            for payment in [*[self.get(x,'payment') for x in refund_targets],target]:
                for x in payment['data'].get('allocations') or []:
                    for part in x.get('slices') or []:
                        key=(x['bill_id'],part['bill_line_id']);room[key]=room.get(key,ZERO)-decimal(part['amount'])
            if any(x<0 for x in room.values()):raise Conflict('退款超过同一原付款的应付明细金额，请核对原付款和已有退款。')
        if kind=='asset_disposal':raise Conflict('资产处置退款请先更正原处置，再核对剩余原款和退款的实际性质。')

    def create_native_cash(self,kind,body,reason):
        if body.get('employee_advance_request_id'):self.advance_authority('operator')
        if body.get('employee_advance_return_of'):self.advance_authority('operator')
        self.require('ADMIN','OPERATOR');row=self.new(kind,{**self.native_cash_values(kind,body),'status':'draft','reason':reason})
        # Source IDs are generated by Repository.new; retain the exact cost lot.
        if kind=='native_cash_journal' and not row['data']['refund_of']:
            d=deepcopy(row['data'])
            for x in d['cash_slots']:x['cost_root_id']=row['id']
            row=self.save(row,d,'classify',reason)
        return row

    def validate_native_cash(self,row):
        d=self._require_native_cash_shape(row);kind=row['kind'].removeprefix(PREFIX)
        if d.get('private_originals_policy')=='payroll_admin':self.require('ADMIN')
        raw={'source_id':d['native_cash_id'],'source_version':d['native_cash_version'],'posting_date':d['posting_date'],
            'bank_account':d['bank_account'],'refund_of':d.get('refund_of'),'party_relation':d['party_relation']}
        if d.get('employee_advance_request_id'):raw.update({k:d[k] for k in ('employee_advance_request_id','employee_advance_approved_version')})
        if d.get('employee_advance_return_of'):raw.update({k:d[k] for k in ('employee_advance_return_of','employee_advance_loan_basis')})
        if kind=='native_cash_journal':raw.update(references={k:(d['references'].get(k) or {}).get('id') for k in DIMENSIONS},
            lines=[{k:x[k] for k in ('id','account','amount','summary','parent_line_id')} for x in d['cash_slots']])
        else:raw.update(target_document_id=d['target_document_id'],native_purchase_allocation_id=d.get('native_purchase_allocation_id'))
        actual=self.native_cash_values(kind,raw,exclude=row['id'],refresh=True)
        if any(actual[k]!=d[k] for k in actual if k!='native_cash_version'):raise Conflict('原资金、分类或凭证依据已变化，请重新保存草稿后提交。')
        if d.get('originals'):self.sale_evidence(row)
        if not d['native_originals']:raise Conflict('原资金缺少已确认依据，请先在原台账补齐原件。')
        if kind=='native_cash_journal':self.check_cash_reference(d['native_cash_reference'],d['bank_account'],d['posting_date'],kind,exclude=row['id'],native_cash_id=d['native_cash_id'])
        return actual

    def submit_native_cash(self,row,reason):
        if row['data'].get('employee_advance_request_id'):self.advance_authority('operator')
        if row['data'].get('employee_advance_return_of'):self.advance_authority('operator')
        self.require('ADMIN','OPERATOR');self.editable(row);self.validate_native_cash(row)
        self.cash_reservation(row,'reserved',reason)
        return self.save(row,{**row['data'],'status':'pending','submitted_by':self.identity()},'submit',reason)

    def approve_native_cash(self,row,reason):
        if row['data'].get('employee_advance_request_id'):self.advance_authority('reviewer')
        if row['data'].get('employee_advance_return_of'):self.advance_authority('reviewer')
        self.approve_actor(row)
        if row['data']['status']!='pending':raise Conflict('请先提交本次资金分类或关联审批。')
        actual=self.validate_native_cash(row);source={**row,'data':{**row['data'],'approval':self.identity(),'approval_reason':reason,
            'approval_source_version':actual['native_cash_version']}}
        journal=self.post_journal(source,source['data']['posting_date'],source['data']['entries'],reason) if row['kind']==PREFIX+'native_cash_journal' else None
        self.cash_reservation(source,'posted',reason,journal_id=journal['id'] if journal else None)
        advance_binding=self.advance_post(source,journal,reason) if source['data'].get('employee_advance_request_id') else None
        return_allocation=self.advance_return_post(source,journal,reason) if source['data'].get('employee_advance_return_of') else None
        return self.save(row,{**source['data'],'status':'posted',**({'journal_id':journal['id']} if journal else {}),
            **({'employee_advance_obligation_id':advance_binding['data']['obligation_id']} if advance_binding else {}),
            **({'employee_advance_return_allocation_id':return_allocation['id']} if return_allocation else {})},'post' if journal else 'link',reason)

    def cash_dependencies(self,row):
        for link in self.rows('native_cash_link'):
            if link['data']['target_document_id']==row['id'] and link['data']['status'] in {'pending','approved','posted'}:
                raise Conflict('本单仍有关联原资金，请先撤回、撤销或完成资金关联，再更正原凭证。')
        for kind in CASH_DOCUMENTS:
            if any(x['data'].get('refund_of')==row['id'] and x['data']['status'] in {'pending','approved','posted'} for x in self.rows(kind)):
                raise Conflict('本单仍有退款分类或关联，请先处理退款记录，再更正原款。')

    def cash_parent_choices(self,source_id):
        self.require('ADMIN','OPERATOR','REVIEWER');source_id=identifier(source_id)
        return {'items':[x for kind in sorted(CASH_DOCUMENTS) for x in self.rows(kind,status='posted')
            if x['data']['native_cash_id']==source_id and not x['data'].get('refund_of')]}

    def native_cash_report_records(self,date_from,date_to,filters=None):
        result=[]
        for kind in CASH_DOCUMENTS:
            for row in self.rows(kind):
                d=row['data'];when=d.get('linked_posting_date',d['posting_date'])
                if not (date_from<=when<=date_to or date_from<=d['posting_date']<=date_to):continue
                if filters and not any(all(((x.get('references') or {}).get(k) or {}).get('id')==v for k,v in filters.items() if v) for x in d.get('cash_slots') or []):continue
                result.append(deepcopy(row))
        return sorted(result,key=lambda x:(x['data']['posting_date'],x['data']['code']))

    def native_cash_report_sheets(self,snapshot):
        from decimal import Decimal
        from .reporting import STATES,LABELS
        rows=[['办理单','类型','原流水','对方','原资金日期','办理日期','凭证日期','金额','银行科目','状态','原资金范围','关联原单','关联凭证','退款原分类','计入依据','排除原因']]
        lines=[['办理单','分类明细','科目','金额','方向','归属','原费用明细','计入依据']]
        originals=[['办理单','资金原件','上传人','上传说明','内容校验']]
        for row in snapshot.get('native_cash_records',[]):
            d=row['data'];kind=row['kind'].removeprefix(PREFIX);posted=d['status']=='posted'
            basis='关联已有原凭证，本单不再生成资金或费用分录' if kind=='native_cash_link' else '按原资金及逐项核准分类记账；退款只调整原分类'
            rows.append([d['code'],LABELS[kind],d['native_cash_reference'],d['native_party'],d['native_occurred_on'],d['posting_date'],
                d.get('linked_posting_date',d['posting_date']),Decimal(d['total']),d['bank_account'],'已关联' if posted and kind=='native_cash_link' else STATES[d['status']],
                '原采购已分配金额（不再扣减一次）' if d['coverage']=='purchase_allocation' else '原资金未分配金额',
                d.get('target_code',''),d.get('linked_journal_id',d.get('journal_id','')),d.get('refund_of',''),basis,
                '' if posted else '尚未生效或已撤销；原单、审批及原凭证继续保留'])
            for x in d.get('cash_slots') or []:
                references=x.get('references') or {}
                lines.append([d['code'],x.get('summary',''),x.get('account',''),Decimal(x.get('amount','0')),'借方' if x.get('counter_debit') else '贷方',
                    ' · '.join(r.get('name','') for r in references.values() if r),x.get('cost_root_line_id',''),basis])
            for x in d['native_originals']:originals.append([d['code'],x['filename'],x['actor'],x['reason'],x['sha256']])
        return [('原资金分类与关联',rows),('原资金分类明细',lines),('原资金依据',originals)]
