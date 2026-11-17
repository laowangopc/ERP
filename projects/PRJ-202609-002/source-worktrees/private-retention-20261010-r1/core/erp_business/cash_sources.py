"""Scoped native cash snapshots and same-transaction ERP reservations/links."""
from contextlib import ExitStack
from copy import deepcopy
from uuid import uuid4

from core import cash_attribution
from core.attached_store import AttachedStore
from core.erp_office_policy import purchase_basis
from core.reimbursement_summary import _snapshot
from core.store import Conflict,Missing,Store,encoded
from .expense_sources import audit_head
from .repository import STAFF,PREFIX,identifier,timestamp
from .upstream_rules import ZERO,decimal,money

CASH_DOCUMENTS={'native_cash_journal','native_cash_link'}


class CashSourceReader:
    def __init__(self,finance,mode):self.finance,self.mode=finance,mode

    def require(self,actor):
        if not set(actor['roles'])&STAFF:raise Missing('请由财务或审批人员核对原资金来源。')
        if not self.finance or self.finance.store.mode!=self.mode:raise Conflict('原资金来源暂不可用，请先核对财务工作区。')

    def choices(self,actor,q='',before=None,limit=50):
        self.require(actor);where="kind='cash_entry' AND json_extract(data,'$.status')='confirmed' AND (json_extract(data,'$.office_tenant_id')=? OR json_extract(data,'$.office_tenant_id') IS NULL)";args=[actor['tenant_id']]
        store=self.finance.store;expected='finance'+(':production' if store.mode=='production' else '')+':cashbook'
        with _snapshot(store,expected) as db:
            if before:
                cursor=db.execute('SELECT rowid FROM records WHERE id=? AND '+where,[identifier(before),*args]).fetchone()
                if not cursor:raise Conflict('资金查询位置已有变化，请重新查询。')
                where+=' AND rowid<?';args.append(cursor['rowid'])
            if q.strip():where+=" AND instr(lower(json_extract(data,'$.facts.reference')||' '||json_extract(data,'$.facts.party')||' '||json_extract(data,'$.facts.purpose')),lower(?))>0";args.append(q.strip())
            rows=[Store.row(x) for x in db.execute('SELECT * FROM records WHERE '+where+' ORDER BY rowid DESC LIMIT ?',[*args,limit+1])]
            return {'items':[{'id':r['id'],'version':r['version'],'company_assigned':r['data'].get('office_tenant_id')==actor['tenant_id'],**{k:r['data']['facts'][k] for k in ('reference','direction','occurred_on','amount','party','purpose')},
                'available':money(self.finance.available(r,db))} for r in rows[:limit]],'next':rows[limit-1]['id'] if len(rows)>limit else None}

    def load(self,cash_id,actor,*,correction=False,document_id=None):
        self.require(actor);store=self.finance.store;expected='finance'+(':production' if store.mode=='production' else '')+':cashbook'
        with ExitStack() as stack:
            db=stack.enter_context(_snapshot(store,expected));cash=self.finance.entry(identifier(cash_id),db);d=cash['data'];f=d['facts']
            if d.get('office_tenant_id',actor['tenant_id'])!=actor['tenant_id']:raise Missing('未找到当前工作区的原资金。')
            attrs=cash_attribution.rows(db,cash['id'])
            if any(x['data']['active'] and x['data']['tenant_id']!=actor['tenant_id'] for x in attrs):raise Conflict('原资金归属需要重新核对，请由管理员处理原关联。')
            attrs=[x for x in attrs if x['data']['tenant_id']==actor['tenant_id']]
            original=[];parent=None;parent_fp=None
            if not correction:
                source_fp=self.finance.source(cash,db)
                if f['currency']!='CNY':raise Conflict('本账套只处理人民币，请先核对原资金币种。')
                for ref in d['confirmation']['evidence_ids']:original.append(self.finance.files.read(cash['id'],ref,db)[0])
                if f.get('parent_id'):
                    parent=self.finance.entry(f['parent_id'],db);pf=parent['data']['facts']
                    if parent['data'].get('office_tenant_id',actor['tenant_id'])!=actor['tenant_id']:raise Missing('原退款不属于本工作区的原款。')
                    parent_fp=self.finance.source(parent,db)
                    if pf['direction']!=('payment' if f['direction']=='refund_in' else 'receipt') or pf['currency']!=f['currency'] or pf['party']!=f['party'] or pf['occurred_on']>f['occurred_on']:
                        raise Conflict('退款方向、对方、币种或日期与原款不符，请核对原资金。')
                    refunded=sum((decimal(x['data']['facts']['amount']) for x in self.finance.refunds(db,parent['id'])),ZERO)
                    if refunded>decimal(pf['amount']):raise Conflict('原款累计退款超过实际金额，请先核对原记录。')
                available=money(self.finance.available(cash,db))
            else:
                source_fp=None;available=None
                if document_id:
                    owned=[x for x in attrs if x['data']['document_id']==identifier(document_id)]
                    if len(owned)>1:raise Conflict('本单原资金关联重复，请保留记录并核对。')
            allocations=[];purchases=[];admin_head=None
            if not correction:
                allocated=self.finance.allocations(db,entry=cash['id'],active=True)
                if allocated:
                    admin=self.finance.people.admin
                    if admin.mode!=self.mode:raise Conflict('原采购资金工作区不符，请先核对。')
                    adb=stack.enter_context(_snapshot(admin,'admin'+(':production' if admin.mode=='production' else '')))
                    for allocation in allocated:
                        ad=allocation['data'];purchase=self.finance.purchase(ad['purchase_id'],admin_view(admin,adb));p=purchase['data'];proc=p['procurement']
                        if p.get('office_schema')!=1 or (p.get('office_owner') or {}).get('tenant_id')!=actor['tenant_id']:continue
                        if ad['source_fingerprint']!=source_fp:raise Conflict('原采购分配资金依据已变化，请先在原采购核对。')
                        linked=cash_attribution.allocation_usage(db,allocation['id'])
                        if linked>decimal(ad['amount']):raise Conflict('原采购分配已重复关联会计凭证，请先核对。')
                        allocations.append({'row':allocation,'purchase_id':purchase['id'],'purchase_code':p['code'],
                            'purchase_basis':purchase_basis(p),'owner':deepcopy(p['office_owner']),
                            'supplier':(proc.get('order') or {}).get('supplier'),'unlinked':money(decimal(ad['amount'])-linked)})
                        purchases.append(purchase)
                    admin_head=audit_head(adb)
            return {'cash':cash,'source_id':cash['id'],'source_fp':source_fp,'finance_head':audit_head(db),'admin_head':admin_head,
                'available':available,'attributions':attrs,'allocations':allocations,'purchases':purchases,'originals':original,
                'parent':parent,'parent_fp':parent_fp,'correction':correction,'actor':actor['username'],'tenant_id':actor['tenant_id']}

    @staticmethod
    def public(snapshot):
        row=snapshot['cash'];d=row['data'];f=d['facts'];account=d.get('account_snapshot') or {}
        return {'source':{'id':row['id'],'version':row['version'],**deepcopy(f),
            'account_name':account.get('name',f['account']),'account_tail':account.get('tail','')},
            'available':snapshot['available'],'originals':deepcopy(snapshot['originals']),
            'allocations':[{'id':x['row']['id'],'version':x['row']['version'],'purchase_id':x['purchase_id'],'purchase_code':x['purchase_code'],
                'amount':x['row']['data']['amount'],'unlinked':x['unlinked']} for x in snapshot['allocations']],
            'accounting':[{'id':x['data']['document_id'],'kind':x['data']['document_kind'],'code':x['data']['document_code'],
                'amount':x['data']['amount'],'active':x['data']['active'],'state':x['data']['state'],'coverage':x['data']['coverage']} for x in snapshot['attributions']]}


def admin_view(store,db):
    class View:
        def get(self,object_id):return store.get(object_id,db)
    return View()


class CashNative:
    def cash_snapshot(self,source_id,*,correction=False):
        snap=getattr(self,'cash_source_snapshot',None)
        if not snap or snap['source_id']!=identifier(source_id) or snap['tenant_id']!=self.tenant or snap['actor']!=self.username or snap['correction']!=correction:
            raise Conflict('请重新读取原资金来源，再办理本次分类、关联或更正。')
        finance=self.finance_service
        if not finance or finance.store.mode!=self.store.mode:raise Conflict('原资金工作区不符，请核对。')
        participant=AttachedStore(self.db,finance.store)
        if not getattr(self,'_cash_snapshot_checked',False):
            if audit_head(self.db,participant.alias)!=snap['finance_head'] or participant.get(snap['cash']['id'])!=snap['cash']:
                raise Conflict('原资金或分配刚被更新，请刷新来源后再办理。')
            if snap['admin_head'] is not None:
                admin=AttachedStore(self.db,finance.people.admin)
                if audit_head(self.db,admin.alias)!=snap['admin_head']:raise Conflict('原采购资料刚被更新，请重新核对关联。')
                for row in snap['purchases']:
                    if admin.get(row['id'])!=row:raise Conflict('原采购依据已改变，请重新核对。')
            self._cash_snapshot_checked=True
        return snap,participant

    def cash_attribution(self,document,participant):
        raw=self.db.execute('SELECT * FROM '+participant.alias+'.records WHERE kind=? AND dedupe=?',
            (cash_attribution.KIND,'erp-cash-attribution:'+document['id'])).fetchone()
        return Store.row(raw) if raw else None

    def cash_reservation(self,row,state,reason,*,journal_id=None):
        snap,participant=self.cash_snapshot(row['data']['native_cash_id']);d=row['data'];prior=self.cash_attribution(row,participant)
        if prior and (prior['data']['tenant_id']!=self.tenant or prior['data']['document_id']!=row['id']):raise Conflict('本单原资金归属不一致，请核对。')
        if state=='posted' and (not prior or not prior['data']['active'] or prior['data']['state']!='reserved' or prior['data']['entry_id']!=d['native_cash_id'] or prior['data']['amount']!=d['total'] or prior['data']['bank_account']!=d['bank_account'] or prior['data']['coverage']!=d['coverage']):
            raise Conflict('本单原资金待审批占用已变化，请保留记录并重新核对。')
        values={'tenant_id':self.tenant,'entry_id':d['native_cash_id'],'document_id':row['id'],'document_kind':row['kind'].removeprefix(PREFIX),
            'document_code':d['code'],'amount':d['total'],'bank_account':d['bank_account'],'active':True,'state':state,
            'coverage':d.get('coverage','free'),'native_allocation_id':d.get('native_purchase_allocation_id'),
            'purchase_id':d.get('native_purchase_id'),'source_fingerprint':d['native_cash_basis'],'journal_id':journal_id,
            'posting_date':d.get('linked_posting_date',d['posting_date']),'recorded_on':d['posting_date'],
            'target_document_id':d.get('target_document_id'),'target_journal_id':d.get('linked_journal_id'),'released_on':None,'reversal_id':None}
        if d.get('employee_advance_request_id'):
            from core.employee_advance_funding import PUBLIC
            values.update({k:d[k] for k in PUBLIC})
        if d.get('employee_advance_return_of'):
            values.update(employee_advance_return_of=d['employee_advance_return_of'],
                employee_advance_return_request_id=d.get('employee_advance_return_request_id'),
                employee_advance_loan_id=d.get('employee_advance_loan_id'),
                employee_advance_loan_basis=d.get('employee_advance_loan_basis'),
                employee_advance_return_of_funding=d['employee_advance_return_of'])
        event={'action':'erp.cash.'+state,'at':timestamp(),'actor':self.identity(),'reason':reason,'document_id':row['id'],
            'posting_date':values['posting_date'],'journal_id':journal_id,'basis':deepcopy(values)}
        history=deepcopy(prior['data']['history']) if prior else []
        if len(history)>=2000:raise Conflict('原资金会计关联历史较多，请先核对归档安排，原记录继续保留。')
        data={**(prior['data'] if prior else {}),**values,'history':[*history,event]}
        if prior:return participant.change(prior,data,'erp.cash.'+state)
        return participant.insert(str(uuid4()),cash_attribution.KIND,data,dedupe='erp-cash-attribution:'+row['id'])

    def cash_release(self,row,reason,*,request=None):
        _,participant=self.cash_snapshot(row['data']['native_cash_id'],correction=True);prior=self.cash_attribution(row,participant)
        if not prior or not prior['data']['active'] or prior['data']['tenant_id']!=self.tenant or prior['data']['document_id']!=row['id']:
            raise Conflict('原资金会计关联已改变，请保留原单并重新核对。')
        data=deepcopy(prior['data']);data.update(active=False,state='released',reversal_id=request['id'] if request else None,
            released_on=request['data']['posting_date'] if request else self.finance_service.today().isoformat())
        data['history'].append({'action':'erp.cash.release','at':timestamp(),'actor':self.identity(),'reason':reason,
            'document_id':row['id'],'request_id':request['id'] if request else None,'posting_date':data['released_on']})
        if len(data['history'])>2000:raise Conflict('原资金关联历史较多，请先核对归档安排。')
        return participant.change(prior,data,'erp.cash.release')
