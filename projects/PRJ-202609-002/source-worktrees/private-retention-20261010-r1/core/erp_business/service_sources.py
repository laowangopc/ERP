"""Confirmed native company obligations to source-pinned performance facts.

Finance and optional legal validation run in query-only snapshots. The ERP
write attaches the exact participants and compares their audit heads/records;
native queries are never run against the ERP main schema.
"""
from contextlib import ExitStack
from copy import deepcopy
from hashlib import sha256
from uuid import uuid4

from core import obligation_authority as access
from core import obligation_noncash
from core.attached_store import AttachedStore
from core.record_evidence import unpack_original
from core.reimbursement_summary import _snapshot
from core.store import Conflict,Missing,Store,encoded
from .expense_sources import audit_head
from .repository import identifier,timestamp

SERVICE_DOCUMENTS={'service_accrual','service_credit','obligation_cash','service_advance_apply'}


def source_basis(row):
    d=row['data']
    return sha256(encoded({k:d.get(k) for k in ('facts','basis','confirmation')}).encode()).hexdigest()


class ServiceSourceReader:
    def __init__(self,finance):self.finance=finance;self.native=finance.obligations;self.store=finance.store

    @staticmethod
    def _require_native_shape(row,*,approved=False):
        data=row.get('data') if isinstance(row,dict) else None
        facts=data.get('facts') if isinstance(data,dict) else None
        required=('tenant_id','status','facts','basis','confirmation','originals')
        fact_required=('code','title','party','direction','amount','currency','basis_kind','booked_on','terms')
        if not isinstance(data,dict) or row.get('kind')!='obligation' or any(key not in data for key in required) or not isinstance(facts,dict) or any(key not in facts for key in fact_required):
            raise Conflict('历史服务往来缺少状态、原往来事实、审批、原件或版本依据，请保留原记录并核对。')
        if data['status'] not in {'active','closed','cancelled'} or not isinstance(data.get('originals'),list) or not isinstance(data.get('terms'),list) and not isinstance(facts.get('terms'),list):
            raise Conflict('历史服务往来状态或分期结构无法确认，请保留原记录并核对。')
        confirmation=data.get('confirmation')
        if approved or confirmation:
            if not isinstance(confirmation,dict) or not isinstance(confirmation.get('actor_identity'),dict) or not isinstance(confirmation.get('evidence_ids'),list):
                raise Conflict('原核准服务往来缺少审批账号或原件封存，请保留原记录。')
        return data

    def choices(self,actor,q='',before=None,limit=50):
        if not set(actor['roles'])&access.STAFF:raise Missing('请由财务或审批人员选择公司往来。')
        where=access.scoped_sql()+" AND json_extract(data,'$.status') IN ('active','closed') AND json_extract(data,'$.facts.basis_kind')<>'purchase'"
        args=[actor['tenant_id']]*2
        with self.finance.lock,_snapshot(self.store,'finance'+(':production' if self.store.mode=='production' else '')+':cashbook') as db:
            if before:
                cursor=db.execute('SELECT rowid FROM records WHERE id=? AND '+where,[identifier(before),*args]).fetchone()
                if not cursor:raise Conflict('来源查询位置已改变，请重新查询。')
                where+=' AND rowid<?';args.append(cursor['rowid'])
            if q.strip():where+=" AND instr(lower(json_extract(data,'$.facts.code')||' '||json_extract(data,'$.facts.party')||' '||json_extract(data,'$.facts.title')),lower(?))>0";args.append(q.strip())
            rows=[self.store.row(x) for x in db.execute('SELECT * FROM records WHERE '+where+' ORDER BY rowid DESC LIMIT ?',[*args,limit+1])]
            result=[]
            for row in rows[:limit]:
                try:self._require_native_shape(row)
                except Conflict:continue
                access.require(row,actor,db);f=row['data']['facts'];signed=(row['data'].get('confirmation') or {}).get('actor_identity') or {}
                result.append({'id':row['id'],'version':row['version'],**{k:f[k] for k in ('code','title','party','direction','amount','booked_on','basis_kind')},
                    'can_select':signed.get('tenant_id')==actor['tenant_id'] and 'REVIEWER' in signed.get('roles',[]) and signed.get('actor')!=access.owner(row,db)['actor']})
            return {'items':result,'next':rows[limit-1]['id'] if len(rows)>limit else None}

    def load(self,object_id,actor,*,allocation_id=None,noncash=False):
        expected='finance'+(':production' if self.store.mode=='production' else '')+':cashbook'
        with self.finance.lock,ExitStack() as stack:
            db=stack.enter_context(_snapshot(self.store,expected));row=self.native.row(identifier(object_id),db);d=self._require_native_shape(row,approved=True);f=d['facts']
            if f.get('currency')!='CNY':raise Conflict('本账套只处理已核准人民币往来，请先核对原币种。')
            who=access.require(row,actor,db)
            if d['status'] not in {'active','closed'} or f['basis_kind']=='purchase':raise Conflict('请选择经其他审批人核准的非库存往来；库存采购仍按原收货和发票办理。')
            confirmation=d.get('confirmation') or {};signed=confirmation.get('actor_identity') or {}
            if signed.get('tenant_id')!=actor['tenant_id'] or 'REVIEWER' not in signed.get('roles',[]) or signed.get('actor')!=confirmation.get('actor') or signed.get('actor')==who['actor']:
                raise Conflict('本往来尚未由其他统一账号审批，请先在公司往来页重新核对并审批。')
            legal=None;contract=None;legal_head=None;legal_originals=[]
            if f['basis_kind']=='contract':
                store=self.finance.purchases.sources.legal
                legal=stack.enter_context(_snapshot(store,'legal'+(':production' if store.mode=='production' else '')))
                contract=store.get(f['basis_id'],legal)
            current=self.native.basis(f,db,legal_db=legal);self.native.claims(f,current,db,exclude=row['id'])
            if current['fingerprint']!=d['basis']['fingerprint']:raise Conflict('合同或往来依据已经变化，请先在原往来页核对变更。')
            if f['basis_kind']=='contract':
                grant=access.contract_grant(row,db)
                if not grant or grant['fingerprint']!=current['fingerprint']:raise Conflict('请由管理员明确提供当前合同财务摘要。')
                for original_id in contract['data'].get('originals',[]):
                    original=store.get(original_id,legal);unpack_original(original,contract['id'],'contract_original');legal_originals.append(original)
                legal_head=audit_head(legal)
            refs=self.native.files.check(row['id'],confirmation.get('evidence_ids',[]),db)
            originals=[self.store.get(original_id,db) for original_id in refs]
            settlements=self.native.allocations(db,obligation=row['id'],active=False)
            allocation=cash=None;cash_originals=[]
            if allocation_id:
                allocation=next((a for a in settlements if a['id']==identifier(allocation_id) and a['data']['status']=='active'),None)
                if not allocation:raise Conflict('请选择本往来仍然有效的资金归属。')
                check=self.native.detail(row,db,legal_db=legal)
                if check['problems']:raise Conflict(check['problems'][0])
                cash=self.finance.entry(allocation['data']['entry_id'],db);self.finance.source(cash,db)
                if cash['data'].get('office_tenant_id',actor['tenant_id'])!=actor['tenant_id']:raise Missing('原收付款不属于当前工作区。')
                for original_id in cash['data'].get('originals',[]):
                    original=self.store.get(original_id,db);unpack_original(original,cash['id'],'cash_entry_original');cash_originals.append(original)
            noncash_check=self.native.detail(row,db,legal_db=legal) if noncash else None
            binding_rows=db.execute("SELECT * FROM records WHERE kind IN ('erp_service_accrual','erp_obligation_posting','erp_obligation_noncash','erp_obligation_conclusion') AND json_extract(data,'$.obligation_id')=? AND json_extract(data,'$.tenant_id')=? ORDER BY rowid LIMIT 2001",(row['id'],actor['tenant_id'])).fetchall()
            if len(binding_rows)>2000:raise Conflict('本往来入账与终结记录较多，请先核对归档安排。')
            return {'source_id':row['id'],'row':row,'basis':source_basis(row),'source':deepcopy(current),'noncash_check':noncash_check,
                'finance_head':audit_head(db),'owner':deepcopy(who),'confirmation':deepcopy(confirmation),'originals':originals,
                'scope':access.scope_row(db,row['id']),'contract':contract,'legal_head':legal_head,'legal_originals':legal_originals,
                'accounting_bindings':[Store.row(x) for x in binding_rows],'settlements':settlements,'allocation':allocation,'cash':cash,'cash_originals':cash_originals}

    def load_cash(self,allocation_id,actor):
        with self.finance.lock,_snapshot(self.store,'finance'+(':production' if self.store.mode=='production' else '')+':cashbook') as db:
            allocation=self.store.get(identifier(allocation_id),db)
            if allocation['kind']!='obligation_settlement':raise Missing('未找到可入账的公司资金归属。')
            source_id=allocation['data']['obligation_id']
        return self.load(source_id,actor,allocation_id=allocation_id)

    def load_correction(self,object_id,actor):
        """Undo retained accounting facts without demanding a changed contract.

        Current native company scope and the complete finance audit head are
        still checked. No new/current legal details are read or published.
        """
        expected='finance'+(':production' if self.store.mode=='production' else '')+':cashbook'
        with self.finance.lock,_snapshot(self.store,expected) as db:
            row=self.native.row(identifier(object_id),db);who=access.require(row,actor,db)
            if row['data']['status'] not in {'active','closed'}:raise Conflict('请先核对原公司往来的办理状态，再更正原差额。')
            return {'source_id':row['id'],'row':row,'basis':source_basis(row),'finance_head':audit_head(db),
                'owner':deepcopy(who),'scope':access.scope_row(db,row['id']),'originals':[],'contract':None,
                'legal_head':None,'legal_originals':[],'allocation':None,'cash':None,'cash_originals':[]}

    @staticmethod
    def public(snapshot):
        r=snapshot['row'];d=r['data'];f=d['facts']
        bindings=snapshot.get('accounting_bindings',[])
        sidecars=[]
        for item in bindings:
            if item.get('kind')!=access.NONCASH_KIND:continue
            v=item.get('data') or {}
            sidecars.append({'id':item['id'],'version':item['version'],'document_id':v.get('document_id'),
                'document_code':v.get('document_code'),'accrual_id':v.get('accrual_id'),'accrual_code':v.get('accrual_code'),
                'target_version':v.get('target_version'),'target_basis':v.get('target_basis'),
                'native_obligation_id':v.get('obligation_id'),'native_basis':v.get('native_basis'),
                'direction':v.get('direction'),'reason_kind':v.get('reason_kind'),'reference':v.get('reference'),
                'posting_date':v.get('posting_date'),'posting_period':(v.get('posting_date') or '')[:7],
                'source_period':(d.get('posting_date') or d.get('booked_on') or '')[:7],
                'same_as_source_period':(v.get('posting_date') or '')[:7]==(d.get('posting_date') or d.get('booked_on') or '')[:7],
                'total':v.get('total'),'active':v.get('active'),'status':'posted' if v.get('active') else 'reversed',
                'journal_id':v.get('journal_id'),'approval':deepcopy(v.get('approval')),
                'reversal_id':v.get('reversal_id'),'reversed_on':v.get('reversed_on'),
                'lines':deepcopy(v.get('lines') or []),
                '计入依据':'独立非现金结算差额；不改原履约、原合同或银行收付款' if v.get('active') else '',
                '排除原因':'' if v.get('active') else '已冲销，原审批与处理轨迹保留'})
        check=snapshot.get('noncash_check') or {}
        return {'id':r['id'],'version':r['version'],**{k:deepcopy(f[k]) for k in ('code','title','direction','party','amount','booked_on','terms','basis_kind')},
            'basis':deepcopy(snapshot['source']),'approval':deepcopy(snapshot['confirmation']),
            'owner':deepcopy(snapshot['owner']),'source_basis':snapshot['basis'],
            'settlements':[{'id':x['id'],'version':x['version'],**{k:deepcopy(x['data'][k]) for k in ('term_key','direction','reference','amount','occurred_on','status')}}
                for x in snapshot['settlements']],
            # Distinct from native cash: consumers must not infer payment or
            # closure from this field without checking the native projection.
            'native_cash_remaining':check.get('cash_remaining'),'noncash_remaining':check.get('remaining'),
            'noncash_due_reduction':check.get('non_cash'),'noncash_refund_waived':check.get('refund_waived'),
            'settlement_adjustments':sidecars}


class ServiceNative:
    def service_noncash_check(self,accrual,when):
        snap=self.service_snapshot(accrual['data']['native_obligation_id'])
        if snap['basis']!=accrual['data']['native_basis']:raise Conflict('原公司往来或审批依据已变化，请先核对原履约。')
        check=snap.get('noncash_check')
        if not check:raise Conflict('请重新读取原公司往来与非现金结算依据。')
        obligation_noncash.ensure_open(snap['row'],when,last_date=check['noncash_last_date'])
        if check['problems']:raise Conflict(check['problems'][0])
        return snap,check

    def bind_service_noncash(self,adjustment,accrual,journal,reason):
        d=adjustment['data'];snap,check=self.service_noncash_check(accrual,d['posting_date']);native=self.service_finance()
        values={'schema':obligation_noncash.SCHEMA,'obligation_id':d['native_obligation_id'],'tenant_id':self.tenant,
            'active':True,'document_id':adjustment['id'],'document_code':d['code'],'accrual_id':accrual['id'],'accrual_code':accrual['data']['code'],
            'journal_id':journal['id'],'posting_date':d['posting_date'],'native_basis':d['native_basis'],
            'target_basis':d['target_basis'],'target_version':d['target_version'],'approval_target_version':d['approval_target_version'],
            'domain':d['domain'],'direction':d['direction'],'reference':d['reference'],'reason_kind':d['reason_kind'],
            'total':d['total'],'approval':deepcopy(d['approval']),
            'prepared_by':d['created_by']['username'],'submitted_by':(d.get('submitted_by') or {}).get('username'),
            'business_participants':deepcopy(d.get('business_participants',[])),'fact_editors':deepcopy(d.get('fact_editors',[])),
            'lines':[{k:deepcopy(x[k]) for k in ('source_line_id','term_key','description','amount')} for x in d['lines']],
            'reversal_id':None,'reversed_on':None,
            'history':[{'action':'erp.service.noncash','at':timestamp(),'actor':self.identity(),'reason':reason,'journal_id':journal['id'],'posting_date':d['posting_date']}]}
        self.service_binding_limit(values)
        binding=native.insert(str(uuid4()),access.NONCASH_KIND,values,dedupe='erp-service-noncash:'+adjustment['id'])
        # Rebuild against the same native rows after inserting, in the shared
        # transaction. A failure rolls back both the sidecar and the journal.
        rebuilt=obligation_noncash.summary(snap['row'],self.db,schema=native.alias)
        adjusted=obligation_noncash.apply(snap['row'],deepcopy(check),rebuilt)
        if adjusted['problems']:raise Conflict(adjusted['problems'][0])
        return binding

    def unbind_service_noncash(self,adjustment,request,when,reason):
        d=adjustment['data'];accrual=self.get(d['target_id'],'service_accrual');snap=self.service_snapshot(accrual['data']['native_obligation_id'])
        native=self.service_finance();state=obligation_noncash.summary(snap['row'],self.db,schema=native.alias)
        obligation_noncash.ensure_open(snap['row'],when,last_date=state['last_date'])
        raw=self.db.execute('SELECT * FROM '+native.alias+'.records WHERE kind=? AND dedupe=?',(access.NONCASH_KIND,'erp-service-noncash:'+adjustment['id'])).fetchone()
        previous=Store.row(raw) if raw else None
        if not previous or not previous['data']['active'] or previous['data']['tenant_id']!=self.tenant or previous['data']['document_id']!=adjustment['id'] or previous['data']['journal_id']!=d['journal_id']:
            raise Conflict('原非现金结算关联无法确认，请保留原记录并核对。')
        updated=deepcopy(previous['data']);updated.update(active=False,reversal_id=request['id'],reversed_on=when)
        updated['history'].append({'action':'erp.service.noncash.reverse','at':timestamp(),'actor':self.identity(),'reason':reason,'request_id':request['id'],'posting_date':when,'journal_id':d['journal_id']})
        self.service_binding_limit(updated)
        return native.change(previous,updated,'erp.service.noncash.reverse')

    def service_finance(self):
        if not self.finance_service or self.finance_service.store.mode!=self.store.mode:raise Conflict('公司往来来源暂不可用，请核对工作区。')
        return AttachedStore(self.db,self.finance_service.store)

    def service_snapshot(self,object_id):
        snap=getattr(self,'service_source_snapshot',None)
        if not snap or snap['source_id']!=identifier(object_id):raise Conflict('请重新读取当前核准往来。')
        if not getattr(self,'_service_snapshot_checked',False):
            native=self.service_finance()
            if audit_head(self.db,native.alias)!=snap['finance_head']:raise Conflict('往来或资金记录刚被更新，请刷新后重试。')
            for row in [snap['row'],snap['scope'],snap.get('allocation'),snap.get('cash'),*snap['originals'],*snap.get('cash_originals',[])]:
                if row and native.get(row['id'])!=row:raise Conflict('原往来或审批依据已变化，请重新核对。')
            if snap['contract']:
                legal=AttachedStore(self.db,self.finance_service.purchases.sources.legal)
                if audit_head(self.db,legal.alias)!=snap['legal_head']:raise Conflict('合同资料刚被更新，请重新核对来源。')
                for row in [snap['contract'],*snap['legal_originals']]:
                    if legal.get(row['id'])!=row:raise Conflict('合同或原件已变化，请重新核对来源。')
            self._service_snapshot_checked=True
        return snap

    def bind_obligation_cash(self,source,journal,reason):
        native=self.service_finance();d=source['data'];dedupe='erp-obligation-posting:'+d['native_allocation_id']
        raw=self.db.execute('SELECT * FROM '+native.alias+'.records WHERE kind=? AND dedupe=?',(access.SETTLEMENT_KIND,dedupe)).fetchone()
        prior=Store.row(raw) if raw else None
        values={'obligation_id':d['native_obligation_id'],'allocation_id':d['native_allocation_id'],'tenant_id':self.tenant,
            'active':True,'document_id':source['id'],'document_code':d['code'],'journal_id':journal['id'],'posting_date':d['posting_date'],
            'reversal_id':None,'reversed_on':None}
        event={'action':'erp.obligation.cash','at':timestamp(),'actor':self.identity(),'reason':reason,'document_id':source['id'],
            'document_code':d['code'],'journal_id':journal['id'],'posting_date':d['posting_date']}
        if prior:
            if prior['data']['active'] or prior['data']['tenant_id']!=self.tenant:raise Conflict('本资金归属已有入账，请核对原记录。')
            updated={**prior['data'],**values,'history':[*prior['data']['history'],event]};self.service_binding_limit(updated)
            return native.change(prior,updated,'erp.obligation.cash')
        return native.insert(str(uuid4()),access.SETTLEMENT_KIND,{**values,'history':[event]},dedupe=dedupe)

    def unbind_obligation_cash(self,target,request,when,reason):
        native=self.service_finance();dedupe='erp-obligation-posting:'+target['data']['native_allocation_id']
        raw=self.db.execute('SELECT * FROM '+native.alias+'.records WHERE kind=? AND dedupe=?',(access.SETTLEMENT_KIND,dedupe)).fetchone()
        prior=Store.row(raw) if raw else None
        if not prior or not prior['data']['active'] or prior['data']['tenant_id']!=self.tenant or prior['data']['document_id']!=target['id']:
            raise Conflict('原资金入账关联已变化，请保留记录并核对。')
        d=deepcopy(prior['data']);d.update(active=False,reversal_id=request['id'],reversed_on=when)
        d['history'].append({'action':'erp.obligation.cash.reverse','at':timestamp(),'actor':self.identity(),'reason':reason,'request_id':request['id'],
            'posting_date':when,'document_id':target['id'],'journal_id':target['data']['journal_id']})
        self.service_binding_limit(d)
        return native.change(prior,d,'erp.obligation.cash.reverse')

    @staticmethod
    def service_binding_limit(data):
        from finance_operations.expense_sources import MAX_RECORD_BYTES
        if len(data['history'])>2000 or len(encoded(data).encode())>MAX_RECORD_BYTES:
            raise Conflict('原资金办理历史较多，请先核对归档安排；现有记录继续保留。')

    def bind_service_accrual(self,source,journal,reason):
        native=self.service_finance();d=source['data']
        return native.insert(str(uuid4()),access.ACCRUAL_KIND,{'obligation_id':d['native_obligation_id'],'tenant_id':self.tenant,
            'active':True,'document_id':source['id'],'document_code':d['code'],'journal_id':journal['id'],
            'basis':d['native_basis'],'posting_date':d['posting_date'],'history':[{'action':'erp.service.accrue','at':timestamp(),'actor':self.identity(),'reason':reason}]},
            dedupe='erp-service-accrual:'+source['id'])

    def unbind_service_accrual(self,target,request,when,reason):
        native=self.service_finance();raw=self.db.execute('SELECT * FROM '+native.alias+'.records WHERE kind=? AND dedupe=?',(access.ACCRUAL_KIND,'erp-service-accrual:'+target['id'])).fetchone()
        binding=Store.row(raw) if raw else None
        if not binding or not binding['data']['active'] or binding['data']['tenant_id']!=self.tenant:raise Conflict('原履约入账关联无法确认，请保留资料并核对。')
        data=deepcopy(binding['data']);data.update(active=False,reversal_id=request['id'],reversed_on=when)
        data['history'].append({'action':'erp.service.reverse','at':timestamp(),'actor':self.identity(),'reason':reason,'request_id':request['id']})
        native.change(binding,data,'erp.service.reverse')
