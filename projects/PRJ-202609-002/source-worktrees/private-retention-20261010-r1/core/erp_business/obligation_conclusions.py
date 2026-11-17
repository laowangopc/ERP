"""Independent cancellation of unperformed promises and final native closure.

Cancellation never creates expense, receivable/payable or cash. Final approval
requires complete posted native cash, zero financial balances/advances and no
open work, then retains one native receipt in the same attached transaction.
"""
from collections import defaultdict
from copy import deepcopy
from hashlib import sha256
from uuid import uuid4

from core import obligation_authority as access,obligation_conclusion as native_conclusion
from core import obligation_noncash
from core.store import Conflict,Store,encoded
from .repository import PREFIX,fields,text,unique_lines,timestamp
from .upstream_rules import ZERO,decimal,money

FINANCIAL={'service_accrual','service_credit','obligation_cash','service_advance_apply','settlement_adjustment'}
CONCLUSION='obligation_conclusion'


def digest(value):return sha256(encoded(value).encode()).hexdigest()


class ObligationConclusions:
    def _require_conclusion_shape(self,row):
        """Refuse writes that would have to infer an old conclusion's facts."""
        data=row.get('data') if isinstance(row,dict) else None
        if not isinstance(data,dict) or row.get('kind')!=PREFIX+CONCLUSION:
            raise Conflict('历史往来终结记录类型或内容无法确认，请保留原记录并核对。')
        required=('code','status','native_obligation_id','native_obligation_version','native_obligation_code',
                  'native_basis','posting_date','decision','reference','reference_key','lines','total',
                  'financial_ready','financial_digest','native_check_fingerprint','position','document_ids',
                  'business_participants','accounting_effect','evidence_not_before')
        missing=[key for key in required if key not in data]
        if missing:
            raise Conflict('历史往来终结记录缺少'+ '、'.join(missing) +'，不能重新提交、审批或冲销，请先核对原记录。')
        if data['status'] not in {'draft','returned','pending','approved','cancelled'}:
            raise Conflict('历史往来终结状态无法确认，不能继续办理，请保留原记录。')
        if data['decision'] not in {'cancel_unperformed','final_settlement'}:
            raise Conflict('历史往来终结类型无法确认，不能继续办理，请保留原记录。')
        if type(data['native_obligation_version']) is not int or data['native_obligation_version']<1:
            raise Conflict('历史往来终结缺少有效原往来版本，不能继续办理，请先核对原记录。')
        if type(data['financial_ready']) is not bool or data['accounting_effect']!='no_amount':
            raise Conflict('历史往来终结财务影响标记无法确认，不能继续办理，请先核对原记录。')
        if not isinstance(data['lines'],list) or not data['lines']:
            raise Conflict('历史往来终结缺少分期取消明细，不能继续办理，请先核对原记录。')
        seen=set()
        for line in data['lines']:
            if not isinstance(line,dict) or not isinstance(line.get('id'),str) or line.get('id') in seen:
                raise Conflict('历史往来终结分期明细缺失或重复，不能继续办理，请先核对原记录。')
            if line.get('term_key')!=line.get('id') or line.get('amount') is None or not isinstance(line.get('description'),str):
                raise Conflict('历史往来终结分期明细依据不完整，不能继续办理，请先核对原记录。')
            seen.add(line['id'])
        position=data['position']
        if not isinstance(position,dict) or position.get('source_id')!=data['native_obligation_id'] or position.get('source_basis')!=data['native_basis']:
            raise Conflict('历史往来终结财务核对来源与原往来不一致，不能继续办理，请先核对原记录。')
        if not isinstance(position.get('terms'),list) or not isinstance(data['document_ids'],list) or not data['document_ids']:
            raise Conflict('历史往来终结缺少原业务或分期核对范围，不能继续办理，请先核对原记录。')
        if data['status']=='approved':
            approval=data.get('approval')
            if not isinstance(approval,dict) or not approval.get('username') or not isinstance(data.get('approval_source_version'),int):
                raise Conflict('历史往来终结缺少独立审批或审批观察版本，不能冲销，请先核对原记录。')
        return data

    def conclusion_source_id(self,row):
        d=row['data']
        if row['kind']==PREFIX+'void_request':return self.conclusion_source_id(self.get(d['target_id']))
        return d.get('native_obligation_id')

    def conclusion_guard(self,row):
        source_id=self.conclusion_source_id(row)
        if not source_id:return
        own=row['data']['target_id'] if row['kind']==PREFIX+'void_request' else row['id']
        existing=self.rows(CONCLUSION)
        for candidate in existing:
            self._require_conclusion_shape(candidate)
        if any(x['id']!=own and x['data']['native_obligation_id']==source_id and x['data']['decision']=='final_settlement' and x['data']['status'] in {'pending','approved'} for x in existing):
            raise Conflict('本往来已有最终结清审批或已批准终结，请先撤回或重开并撤销终结，再调整相关业务。')

    def conclusion_cancelled(self,source_id,term_key,*,exclude=None,reserve=True):
        rows=self.rows(CONCLUSION)
        for row in rows:self._require_conclusion_shape(row)
        return sum((decimal(x['amount']) for r in rows if r['id']!=exclude and r['data']['native_obligation_id']==source_id and
            r['data']['status'] in ({'pending','approved'} if reserve else {'approved'}) for x in r['data']['lines'] if x['term_key']==term_key),ZERO)

    def conclusion_position(self,source_id,*,exclude=None):
        snap=self.service_snapshot(source_id);check=snap.get('noncash_check')
        if check is None:raise Conflict('请重新读取原往来、履约、资金和终结依据。')
        if check['problems']:raise Conflict(check['problems'][0])
        native=snap['row'];facts=native['data']['facts'];documents=[];problems=[];positions=[];advances=[]
        for kind in sorted(FINANCIAL):
            for row in self.rows(kind):
                if self.conclusion_source_id(row)!=source_id:continue
                documents.append(row)
                if row['data']['status'] in {'draft','returned','pending','approved'}:problems.append(row['data']['code']+' 尚未办结，请先完成或取消。')
                if row['data']['status']=='posted' and (self.get(row['data']['accrual_id'],'service_accrual')['data']['native_basis'] if kind in {'service_advance_apply','service_credit'} else row['data'].get('native_basis'))!=snap['basis']:
                    problems.append(row['data']['code']+' 的原约定依据需要重新核对。')
        self.checked_gl(max([facts['booked_on'],*[x['data']['posting_date'] for x in documents if x['data'].get('journal_id')]]))
        controls=defaultdict(lambda:ZERO)
        accounts={x['data']['code']:x['data'] for x in self.rows('account')}
        posted={x['id']:x for x in documents if x['data']['status']=='posted'}
        bindings=snap.get('accounting_bindings',[])
        for row in posted.values():
            d=row['data'];kind=row['kind'].removeprefix(PREFIX);journal=self.get(d['journal_id'],'journal')['data']
            if (journal['status']!='posted' or journal['source_id']!=row['id']
                    or journal.get('source_kind')!=row['kind'] or journal.get('source_code')!=d.get('code')
                    or journal['posting_date']!=d['posting_date']):
                raise Conflict('往来实际业务与凭证未完整对应，请先核对原单。')
            entries=journal.get('entries') or []
            if sum((decimal(entry.get('debit','0')) for entry in entries),ZERO)!=sum((decimal(entry.get('credit','0')) for entry in entries),ZERO):
                raise Conflict('往来实际业务凭证借贷合计不平，请先核对原凭证。')
            for entry in entries:
                account=accounts.get(entry.get('account'))
                if account is None:
                    problems.append(d['code']+' 的凭证引用了不存在的会计科目。')
                    continue
                if account['purpose'] in {'payable','receivable','advance','customer_advance'}:
                    controls[entry['account']]+=decimal(entry['debit'])-decimal(entry['credit'])
            if kind=='obligation_cash':
                net=sum((decimal(x['debit'])-decimal(x['credit']) for x in entries if x.get('account')==d['bank_account']),ZERO)
                if net!=decimal(d['total'])*(1 if d['direction'] in {'receipt','refund_in'} else -1):problems.append(d['code']+' 的原资金与银行凭证金额不一致。')
            expected={'service_accrual':access.ACCRUAL_KIND,'obligation_cash':access.SETTLEMENT_KIND,'settlement_adjustment':access.NONCASH_KIND}.get(kind)
            if expected:
                found=[b['data'] for b in bindings if b['kind']==expected and b['data'].get('document_id')==row['id'] and b['data'].get('active')]
                valid=len(found)==1 and found[0]['journal_id']==d['journal_id'] and found[0]['posting_date']==d['posting_date']
                if valid and kind=='service_accrual':valid=found[0]['basis']==snap['basis']
                if valid and kind=='obligation_cash':valid=found[0]['allocation_id']==d['native_allocation_id']
                if valid and kind=='settlement_adjustment':valid=found[0]['accrual_id']==d['target_id'] and found[0]['native_basis']==snap['basis'] and found[0]['total']==d['total']
                if not valid:problems.append(d['code']+' 缺少有效原业务入账关联。')
            if kind=='service_accrual':
                for line in self.service_line_positions(row):
                    positions.append({'document_id':row['id'],'code':d['code'],**line})
                    if decimal(line['balance'],signed=True):problems.append(d['code']+' 的 '+line['description']+' 仍有未付、未收或待退款。')
            elif kind=='obligation_cash' and not self.cash_refund(row):
                remaining=self.obligation_cash_position(row)['advance'];advances.append({'id':row['id'],'code':d['code'],'term_key':d['term_key'],'remaining':remaining})
                if decimal(remaining):problems.append(d['code']+' 仍有未核销或未退回的预付、预收款。')
        for account,value in controls.items():
            if value:problems.append(account+' 科目在本往来仍有账面净额，请核对原履约、结算和预付款凭证。')
        for allocation in snap['settlements']:
            if allocation['data']['status']!='active':continue
            matches=[r for r in posted.values() if r['kind']==PREFIX+'obligation_cash' and r['data']['native_allocation_id']==allocation['id']]
            if len(matches)!=1 or any(matches[0]['data'][key]!=allocation['data'][native_key] for key,native_key in (('native_cash_id','entry_id'),('term_key','term_key'),('direction','direction'),('total','amount'))) or matches[0]['data']['native_allocation']!=allocation['data']:
                problems.append(allocation['data']['reference']+' 的原资金归属尚未完整入账。')
        for binding in bindings:
            b=binding['data']
            if not b['active']:continue
            if binding['kind']==native_conclusion.KIND:
                original=self.get(b['document_id'],CONCLUSION)
                if original['data']['status']!='approved' or original['data']['native_basis']!=snap['basis']:raise Conflict('原终结与往来关联不一致，请先核对。')
            elif b.get('document_id') not in posted:problems.append('部分原生会计关联缺少有效原凭证，请先核对。')
        terms=[]
        for term in check['terms']:
            used=self.service_claimed(source_id,term['key']);cancelled=self.conclusion_cancelled(source_id,term['key'],exclude=exclude)
            pending=sum((decimal(x['amount']) for r in self.rows(CONCLUSION,status='pending') if r['id']!=exclude and r['data']['native_obligation_id']==source_id for x in r['data']['lines'] if x['term_key']==term['key']),ZERO)
            financial_room=decimal(term['remaining'],signed=True)-pending
            performance_room=decimal(term['amount'])-used-cancelled-decimal(term['refund_waived'])
            room=min(financial_room,performance_room)
            if room<0:raise Conflict('已取消余量、待审批取消、实际履约或资金金额超过原分期，请先核对。')
            terms.append({'term_key':term['key'],'title':term['title'],'original':term['amount'],'performance_and_reserved':money(used),
                'already_cancelled':term['unperformed_cancelled'],'pending_cancellation':money(pending),'cash_net':term['net'],
                'non_cash':term['non_cash'],'refund_waived':term['refund_waived'],'remaining':term['remaining'],'cancellable':money(room)})
        financial_dates=[facts['booked_on']]
        for row in documents:
            if row['data'].get('journal_id'):
                financial_dates.append(row['data']['posting_date'])
                if row['data'].get('void_request_id'):financial_dates.append(self.get(row['data']['void_request_id'],'void_request')['data']['posting_date'])
        conclusion_rows=self.rows(CONCLUSION)
        for conclusion in conclusion_rows:self._require_conclusion_shape(conclusion)
        other_conclusions=[x for x in conclusion_rows if x['id']!=exclude and x['data']['native_obligation_id']==source_id and x['data']['status'] in {'pending','approved'}]
        related={x['id'] for x in documents+other_conclusions}
        requests=[x for x in self.rows('void_request',status='pending') if x['data']['target_id'] in related]
        for x in requests:problems.append(x['data']['code']+' 的撤销申请尚未处理，请先完成或撤回。')
        proofs=[{'id':x['id'],'version':x['version'],'kind':x['kind'],'data':deepcopy(x['data'])} for x in sorted(documents+other_conclusions+requests,key=lambda x:x['id'])]
        basis={'native_basis':snap['basis'],'native_check':check['fingerprint'],'documents':proofs,'bindings':deepcopy(bindings),'terms':terms,'control_balances':{k:money(v) for k,v in sorted(controls.items())}}
        return {'source_id':source_id,'code':facts['code'],'terms':terms,'positions':positions,'advances':advances,'financial_ready':not problems,
            'problems':list(dict.fromkeys(problems)),'financial_digest':digest(basis),'document_ids':[x['id'] for x in documents+other_conclusions+requests],
            'document_codes':[x['data']['code'] for x in documents+other_conclusions+requests],'last_financial_date':max(financial_dates),
            'native_check_fingerprint':check['fingerprint'],'source_version':native['version'],'source_basis':snap['basis'],
            'basis':'取消尚未履行余量不新增收入、费用或资金；实际履约、退款、预付预收和非现金差额另按原单核对。'}

    def conclusion_values(self,body,*,exclude=None):
        v=fields(body,('source_id','source_version','posting_date','decision','reference','lines'),('source_id','source_version','posting_date','decision','reference','lines'))
        snap=self.service_snapshot(v['source_id']);native=snap['row'];facts=native['data']['facts']
        if native['data']['status']!='active':raise Conflict('请先在原公司往来审批重开，再申请取消余量或最终结清。')
        if type(v['source_version']) is not int or v['source_version']!=native['version']:raise Conflict('原往来已有更新，请重新读取来源。')
        when=self.validate_posting_day(v['posting_date']);check=snap['noncash_check']
        obligation_noncash.ensure_open(native,when,last_date=max(check['noncash_last_date'],check['conclusion_last_date']))
        if v['decision'] not in {'cancel_unperformed','final_settlement'}:raise Conflict('请选择取消未履行余量或最终结清。')
        position=self.conclusion_position(native['id'],exclude=exclude);self.chronology(when,position['last_financial_date']);terms={x['term_key']:x for x in position['terms']};selected={}
        for item in unique_lines(v['lines'],maximum=36):
            item=fields(item,('id','term_key','amount','description'),('id','term_key','amount','description'));key=item['term_key']
            if key not in terms or key in selected:raise Conflict('请选择不重复的原约定分期。')
            value=decimal(item['amount'])
            if value>decimal(terms[key]['cancellable']):raise Conflict('本次取消超过该分期尚未履行且未占用的余量，请先核对实际资金与履约。')
            selected[key]={'id':key,'term_key':key,'amount':money(value),'description':text(item['description'],'分期终结依据',maximum=300)}
        lines=[selected.get(k,{'id':k,'term_key':k,'amount':'0.00','description':'保留原约定及已核准处理'}) for k in terms]
        total=sum((decimal(x['amount']) for x in lines),ZERO);decimal(money(total))
        if v['decision']=='cancel_unperformed' and not total:raise Conflict('取消未履行余量至少需要一项实际取消金额。')
        if v['decision']=='final_settlement':
            if not position['financial_ready']:raise Conflict(position['problems'][0])
            for x in lines:
                if decimal(x['amount'])!=decimal(terms[x['term_key']]['remaining']):raise Conflict('最终结清需逐期处理全部剩余约定；有实际财务余额时应先在原业务结算。')
        reference=text(v['reference'],'终结协议或确认编号',maximum=120)
        reference_key=''.join(reference.split()).casefold()
        for old in self.rows(CONCLUSION):
            self._require_conclusion_shape(old)
            d=old['data']
            if old['id']==exclude or d['native_obligation_id']!=native['id']:continue
            if d.get('reference_key',''.join(d['reference'].split()).casefold())==reference_key and d['status']!='cancelled':raise Conflict('本往来已有该终结依据编号，请打开原单。')
            if d.get('void_request_id'):self.chronology(when,self.get(d['void_request_id'],'void_request')['data']['posting_date'])
        participants={snap['owner']['actor']}
        for object_id in position['document_ids']:
            d=self.get(object_id)['data'];participants.update({d['business_owner'],*d.get('business_participants',[]),*d.get('fact_editors',[])})
        return {'native_obligation_id':native['id'],'native_obligation_version':native['version'],'native_obligation_code':facts['code'],
            'native_basis':snap['basis'],'posting_date':when,'decision':v['decision'],'reference':reference,'reference_key':reference_key,'title':'往来终结 · '+facts['code'],
            'lines':lines,'total':money(total),'financial_ready':position['financial_ready'],'financial_digest':position['financial_digest'],
            'native_check_fingerprint':position['native_check_fingerprint'],'position':position,'document_ids':position['document_ids'],
            'business_participants':sorted(participants),'accounting_effect':'no_amount','evidence_not_before':timestamp()}

    def create_obligation_conclusion(self,body,reason):
        self.require('ADMIN','OPERATOR');return self.new(CONCLUSION,{**self.conclusion_values(body),'status':'draft','reason':reason})

    def validate_obligation_conclusion(self,row):
        self._require_conclusion_shape(row)
        d=row['data'];snap=self.service_snapshot(d['native_obligation_id']);v={k:deepcopy(d[k]) for k in ('posting_date','decision','reference','lines')}
        v.update(source_id=d['native_obligation_id'],source_version=snap['row']['version'])
        actual=self.conclusion_values(v,exclude=row['id'])
        if any(actual[k]!=d[k] for k in actual if k not in {'native_obligation_version','evidence_not_before','position'}):raise Conflict('原约定、履约、资金或待办已有变化，请重新保存终结草稿后提交。')
        # Source version alone can advance on follow-up; the source facts and
        # all financial inputs above must still match. Evidence is post-read.
        originals=self.period_review_originals(row)
        if not any(x['at']>=d['evidence_not_before'] for x in originals):raise Conflict('请补充本次核对后的终结协议或未履行确认原件，再提交其他审批人。')
        return snap,actual

    def approve_obligation_conclusion(self,row,reason):
        self._require_conclusion_shape(row)
        self.approve_actor(row)
        if row['data']['status']!='pending':raise Conflict('请先提交往来终结审批。')
        snap,actual=self.validate_obligation_conclusion(row);d={**row['data'],'approval':self.identity(),'approval_reason':reason,'approval_source_version':actual['native_obligation_version']}
        if any(x['actor']==self.username for x in self.period_review_originals(row)):raise Conflict('不能审批本人提供终结依据的申请，请交由其他审批人。')
        native=self.service_finance();event={'action':'erp.obligation.conclusion','at':timestamp(),'posting_date':d['posting_date'],'actor':self.identity(),'reason':reason,'document_id':row['id']}
        values={'schema':native_conclusion.SCHEMA,'tenant_id':self.tenant,'obligation_id':d['native_obligation_id'],'document_id':row['id'],'document_code':d['code'],
            'active':True,'decision':d['decision'],'native_basis':d['native_basis'],'posting_date':d['posting_date'],'reference':d['reference'],
            'lines':deepcopy(d['lines']),'total':d['total'],'financial_ready':d['financial_ready'],'financial_digest':d['financial_digest'],
            'document_ids':deepcopy(d['document_ids']),'approval':deepcopy(d['approval']),'prepared_by':d['created_by']['username'],
            'submitted_by':(d.get('submitted_by') or {}).get('username'),'business_participants':deepcopy(d['business_participants']),
            'fact_editors':deepcopy(d.get('fact_editors',[])),'reversal_id':None,'reversed_on':None,'history':[event]}
        self.service_binding_limit(values);native.insert(str(uuid4()),native_conclusion.KIND,values,dedupe='erp-obligation-conclusion:'+row['id'])
        check=native_conclusion.apply(snap['row'],deepcopy(snap['noncash_check']),native_conclusion.summary(snap['row'],self.db,schema=native.alias))
        if check['problems']:raise Conflict(check['problems'][0])
        if d['decision']=='final_settlement':
            if decimal(check['remaining'],signed=True):raise Conflict('终结后仍有原约定未结金额，请保留原记录并重新核对。')
            nd=deepcopy(snap['row']['data']);summary={k:check[k] for k in ('fingerprint','net','cash_remaining','non_cash','refund_waived','unperformed_cancelled','remaining','final_conclusion_id')}
            closing={'action':'close','actor':self.username,'actor_identity':deepcopy(d['approval']),'at':timestamp(),'occurred_on':d['posting_date'],'note':reason,
                'evidence_ids':deepcopy(snap['confirmation']['evidence_ids']),'erp_document_id':row['id'],'erp_document_code':d['code'],'settlement_summary':summary}
            if len(nd['history'])>=2000:raise Conflict('原往来办理历史较多，请先核对归档安排。')
            nd['history'].append(closing);nd.update(status='closed',closing={**closing,**summary});native.change(snap['row'],nd,'erp.obligation.final.close')
        return self.save(row,{**d,'status':'approved'},'approve',reason)

    def reverse_obligation_conclusion(self,row,request,when,reason):
        self._require_conclusion_shape(row)
        d=row['data'];snap=self.service_snapshot(d['native_obligation_id']);native=self.service_finance()
        state=native_conclusion.summary(snap['row'],self.db,schema=native.alias)
        obligation_noncash.ensure_open(snap['row'],when,last_date=state['last_date'])
        previous=next((x for x in state['records'] if x['data']['document_id']==row['id']),None)
        if not previous or not previous['data']['active'] or previous['data']['tenant_id']!=self.tenant:raise Conflict('原往来终结关联已变化，请保留原记录并核对。')
        data=deepcopy(previous['data']);data.update(active=False,reversal_id=request['id'],reversed_on=when)
        data['history'].append({'action':'erp.obligation.conclusion.reverse','at':timestamp(),'posting_date':when,'actor':self.identity(),'reason':reason,'request_id':request['id']})
        self.service_binding_limit(data);native.change(previous,data,'erp.obligation.conclusion.reverse')

    def conclusion_report_sheets(self,snapshot):
        from decimal import Decimal
        from .reporting import STATES
        rows=[['终结单','原往来','类型','办理日期','终结依据','取消未履行金额','状态','核对依据','审批人','审批意见','排除原因']]
        terms=[['终结单','原分期','原约定','实际履约与待审批','原资金净额','原未结款减免','原退款减免','以前已取消','其他待取消','本次取消','分期依据']]
        finance=[['终结单','原履约单','原分期','实际履约金额','抵减','实际资金净额','非现金结算差额','待收待付或退款净额']]
        for row in snapshot.get('obligation_conclusion_records',[]):
            d=row['data'];rows.append([d['code'],d['native_obligation_code'],'最终结清' if d['decision']=='final_settlement' else '取消未履行余量',d['posting_date'],d['reference'],Decimal(d['total']),
                STATES[d['status']],d['position']['basis'],(d.get('approval') or {}).get('display_name',''),d.get('approval_reason',''),
                '' if d['status']=='approved' else '尚未生效或已撤销；原合同、实际业务与审批历史保留'])
            before={x['term_key']:x for x in d['position']['terms']}
            for line in d['lines']:
                t=before[line['term_key']];terms.append([d['code'],t['title'],*[Decimal(t[k]) for k in ('original','performance_and_reserved','cash_net','non_cash','refund_waived','already_cancelled','pending_cancellation')],Decimal(line['amount']),line['description']])
            for x in d['position']['positions']:finance.append([d['code'],x['code'],x['term_key'],*[Decimal(x[k]) for k in ('gross','credit','paid','settlement','balance')]])
        return [('往来终结审批',rows),('原分期终结核对',terms),('终结时实际财务核对',finance)]
