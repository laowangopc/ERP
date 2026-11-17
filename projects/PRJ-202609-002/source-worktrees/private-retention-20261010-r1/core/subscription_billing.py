"""Owner-attested subscription bills, live native payments, no money execution.

Only administrative link history is written. Finance is read through one
mode-checked read-only snapshot under the existing shared local lock. A fee,
quote, invoice or link is never treated as an actual payment.
"""
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime,timezone
from decimal import Decimal,InvalidOperation
from hashlib import sha256
from pathlib import Path
import base64
import json
import sqlite3
from typing import Literal
from uuid import UUID,uuid4
from fastapi import APIRouter,Depends,Request
from pydantic import Field,model_validator
from core.contracts import Input,Command
from core.store import Conflict,Missing,encoded
from core.purchase_sources import PurchaseSources

MAX_HISTORY=100
MAX_OPTIONS=2000
MAX_EXPORT_BYTES=48*1024*1024
MAX_EXPORT_ORIGINALS=500

def digest(value):return sha256(encoded(value).encode('utf-8')).hexdigest()
def money(value):return format(Decimal(value).quantize(Decimal('.01')),'.2f')
def norm(value):return ''.join(value.split()).casefold()

class Selection(Input):
    period_no:int=Field(ge=1,le=1000,strict=True)
    obligation_ids:list[UUID]=Field(min_length=1,max_length=36)

    @model_validator(mode='after')
    def unique(self):
        if len(set(self.obligation_ids))!=len(self.obligation_ids):
            raise ValueError('同一张账单只需选择一次。')
        return self

class Link(Command,Selection):
    source_fingerprint:str=Field(pattern=r'^[0-9a-f]{64}$')
    note:str=Field(min_length=2,max_length=1000)
    confirmed:Literal[True]

class Unlink(Command):
    period_no:int=Field(ge=1,le=1000,strict=True)
    binding_id:UUID
    note:str=Field(min_length=2,max_length=1000)
    confirmed:Literal[True]

class SubscriptionBilling:
    def __init__(self,renewals,finance,auth):
        self.renewals,self.finance,self.auth,self.store=renewals,finance,auth,renewals.store
        if renewals.host.lock is not finance.lock:
            raise ValueError('subscription billing requires the existing shared local lock')
        r=self.router=APIRouter(prefix='/api/admin/renewals/{object_id}/billing',dependencies=[Depends(auth.read)])

        @r.get('/options')
        def options(object_id:str):
            with renewals.host.lock,self.store.connect() as db,self.finance_read() as cash:
                row=self.record(object_id,db);self.history(row,db)
                count=cash.execute("SELECT COUNT(*) FROM records WHERE kind='obligation'").fetchone()[0]
                if count>MAX_OPTIONS:raise Conflict('往来账单较多，请先在财务台账整理本服务商账单，再核对订阅关联。')
                values=[]
                for bill in finance.all(cash,'obligation'):
                    facts=bill['data']['facts']
                    if (bill['data']['status'] not in {'active','closed'} or facts['direction']!='payable'
                            or facts.get('employee_id') or norm(facts['party'])!=norm(row['data']['provider'])):continue
                    values.append(dict(id=bill['id'],code=facts['code'],title=facts['title'],amount=facts['amount'],
                        party=facts['party'],booked_on=facts['booked_on'],claimed=self.claimed([bill['id']],db)))
                return dict(items=values,notice='仅列出已确认、与服务商同主体的应付账单；仍需对照原件确认所属周期。')

        @r.post('/preview',dependencies=[Depends(auth.write)])
        def preview(object_id:str,body:Selection):
            with renewals.host.lock,self.store.connect() as db,self.finance_read() as cash:
                row=self.record(object_id,db);period=self.period(row,body.period_no,db)
                refs=body.model_dump(mode='json')['obligation_ids']
                return self.inspect(row,period,refs,db,cash)

        @r.post('/link',dependencies=[Depends(auth.write)])
        def link(object_id:str,body:Link,request:Request):
            def change(row,db,actor):
                self.record(object_id,db);history=self.history(row,db)
                if any(p['period_no']==body.period_no for p in self.active(history).values()):
                    raise Conflict('本期已有账单关联，请先核对并解除原关联；历史与实际付款会保留。')
                period=self.period(row,body.period_no,db)
                if Decimal(period['fee'])<=0:raise Conflict('本期登记费用为零，请先核对服务商费用约定，不要用付款关联代替费用变更。')
                refs=body.model_dump(mode='json')['obligation_ids']
                with self.finance_read() as cash:check=self.inspect(row,period,refs,db,cash)
                if check['problems']:raise Conflict(check['problems'][0])
                if check['source_fingerprint']!=body.source_fingerprint:
                    raise Conflict('账单依据或本期费用已改变，请重新预览核对；已填写内容保留。')
                binding=dict(schema=1,id=str(uuid4()),period_no=body.period_no,period=period,
                    obligation_ids=refs,bills=[v['source'] for v in check['bills']],
                    source_fingerprint=check['source_fingerprint'],period_attested_by_owner=True)
                event=self.event(row,actor,'linked',binding=binding,note=body.note)
                return self.append(row,history,event)
            return renewals.subscription_changes._mutate(object_id,body,request,'subscription-billing.linked',change)

        @r.post('/unlink',dependencies=[Depends(auth.write)])
        def unlink(object_id:str,body:Unlink,request:Request):
            def change(row,db,actor):
                self.record(object_id,db);history=self.history(row,db)
                binding=self.active(history).get(str(body.binding_id))
                if not binding or binding['period_no']!=body.period_no:
                    raise Conflict('这条关联已解除或不属于所选周期，请重新打开订阅核对。')
                return self.append(row,history,self.event(row,actor,'unlinked',binding_id=binding['id'],
                    period_no=body.period_no,note=body.note))
            return renewals.subscription_changes._mutate(object_id,body,request,'subscription-billing.unlinked',change)

        @r.get('')
        def detail(object_id:str):
            with renewals.host.lock,self.store.connect() as db,self.finance_read() as cash:
                return self.summary(self.record(object_id,db),db,cash)

        @r.get('/export')
        def export(object_id:str,request:Request):
            with auth.lock:
                auth.read(request)
                with renewals.host.lock,self.store.connect() as db,self.finance_read() as cash:
                    row=self.record(object_id,db);summary=self.summary(row,db,cash)
                    value=dict(schema='subscription-billing-export/1',created_at=datetime.now(timezone.utc).isoformat(),
                        export_scope='所选订阅各期关联与本机财务当前结果；含直接财务凭据，不是全系统备份、银行实时回执或会计结论。',
                        record=row,**summary,finance=self.collect(summary['history'],cash),
                        expiry='下载后离线文件无自动到期；由有权持有人保管。',redaction='不含登录信息、密钥或浏览器状态。')
                    auth.read(request)
                    return value

    @contextmanager
    def finance_read(self):
        db=None
        try:
            path=Path(self.finance.store.path).absolute();PurchaseSources.ordinary(path)
            db=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=3)
            db.row_factory=sqlite3.Row;db.execute('PRAGMA query_only=ON');db.execute('BEGIN')
            expected='finance'+(':production' if self.store.mode=='production' else '')+':cashbook'
            if self.finance.store.mode!=self.store.mode or [r[0] for r in db.execute('SELECT domain FROM identity')]!=[expected]:
                raise Conflict('财务资料与当前工作区不一致，请联系管理员检查。')
            yield db
        except (OSError,sqlite3.Error) as exc:
            raise Conflict('账单与付款资料暂不可读取，请先检查财务工作台；不能据此认定已付清。') from exc
        finally:
            if db is not None:db.close()

    def record(self,identifier,db):
        PurchaseSources.ordinary(self.store.path)
        expected='admin'+(':production' if self.store.mode=='production' else '')
        if [v[0] for v in db.execute('SELECT domain FROM identity')]!=[expected]:
            raise Conflict('行政资料与当前工作区不一致，请联系管理员检查。')
        row=self.renewals._record(identifier,db)
        self.renewals.subscription_changes._data(row,db)
        return row

    def history(self,row,db):
        try:
            history=row['data'].get('subscription_billing_history',[])
            if not isinstance(history,list) or len(history)>MAX_HISTORY:raise ValueError()
            events=[self.renewals._checked_event(dict(v)) for v in db.execute(
                'SELECT * FROM events WHERE object_id=? ORDER BY seq',(row['id'],))]
            if (len(events)!=row['version'] or [v['version'] for v in events]!=list(range(1,row['version']+1))):raise ValueError()
            selected=[v for v in events if v['action'].startswith('subscription-billing.')]
            if len(selected)!=len(history):raise ValueError()
            for i,(item,event) in enumerate(zip(history,selected)):
                if item['action'] not in {'linked','unlinked'} or item['version']!=event['version'] or event['action']!='subscription-billing.'+item['action']:
                    raise ValueError()
                reply=self.renewals._command_reply(db,row['id'],item['version'])
                if reply['data'].get('subscription_billing_history')!=history[:i+1]:raise ValueError()
                if item not in row['data']['history']:raise ValueError()
            self.active(history)
            return deepcopy(history)
        except (KeyError,ValueError,TypeError,IndexError):
            raise Conflict('账单关联历史与当时保存的记录不一致，请保留资料并联系管理员检查。') from None

    @staticmethod
    def active(history):
        result={};seen=set()
        for event in history:
            if event['action']=='linked':
                binding=event['binding'];identifier=binding['id']
                if (binding['schema']!=1 or str(UUID(identifier))!=identifier or identifier in seen
                        or any(v['period_no']==binding['period_no'] for v in result.values())
                        or binding['period_attested_by_owner'] is not True):raise ValueError('Invalid link history')
                seen.add(identifier);result[identifier]=binding
            else:
                binding=result.pop(event['binding_id'])
                if binding['period_no']!=event['period_no']:raise ValueError('Wrong period unlink')
        return result

    def periods(self,row,db):
        d=row['data'];initial=self.renewals._command_reply(db,row['id'],1)['data']['initial']
        if d['initial']!=initial or d['provider']!=initial['provider']:
            raise Conflict('订阅最初约定与保存记录不一致，请保留资料并联系管理员核对。')
        number=d['period_no'];past=d['periods']
        if (type(number) is not int or not 1<=number<=1000 or not isinstance(past,list)
                or [v['number'] for v in past]!=list(range(1,len(past)+1))
                or len(past)!=(number if d['status']=='stopped' else number-1)):
            raise Conflict('订阅周期顺序不完整，请先核对期限台账。')
        values=[]
        for n in range(1,number+1):
            observed=(dict(number=n,**{k:d[k] for k in ('valid_from','valid_until','fee')})
                      if n==number else past[n-1])
            before=self.renewals.subscription_changes.period_before_changes(row,observed,db)
            if n==1:expected={k:initial[k] for k in ('valid_from','valid_until','fee')}
            else:
                previous=past[n-2];cycle=previous['renewal']
                self.renewals.cycle_order(row['id'],cycle,db)
                result=cycle['result']
                if result['action']!='renewed':raise Conflict('旧周期没有续办结果，请先核对期限台账。')
                expected=dict(valid_from=result['new_from'],valid_until=result['new_until'],fee=result['fee'])
            if (any(before[k]!=expected[k] for k in ('valid_from','valid_until'))
                    or Decimal(before['fee'])!=Decimal(expected['fee'])):
                raise Conflict('本期费用或期限与已登记的实际结果不一致，请核对原订阅。')
            if n==number and d['status']=='stopped':
                saved=past[-1]
                if any(saved[k]!=observed[k] for k in ('valid_from','valid_until','fee')):
                    raise Conflict('停用周期与原订阅约定不一致，请核对历史。')
                self.renewals.cycle_order(row['id'],saved['renewal'],db)
            values.append(dict(number=n,valid_from=observed['valid_from'],valid_until=observed['valid_until'],
                fee=money(observed['fee']),provider=d['provider']))
        return values

    def period(self,row,number,db):
        selected=next((p for p in self.periods(row,db) if p['number']==number),None)
        if selected is None:raise Conflict('所选订阅周期不存在，请重新打开期限台账。')
        return selected

    def claimed(self,refs,db,exclude=None):
        wanted=set(refs)
        for raw in db.execute("SELECT * FROM records WHERE kind='renewal'"):
            row=self.store.row(raw)
            if row['data'].get('category')!='subscription':continue
            for binding in self.active(self.history(row,db)).values():
                if binding['id']!=exclude and wanted.intersection(binding['obligation_ids']):return True
        return False

    def bill(self,row,identifier,cash):
        bill=self.finance.obligations.row(identifier,cash);d=bill['data'];f=d['facts']
        if d['status'] not in {'active','closed'}:raise Conflict('账单尚未确认或已取消，请先在应收应付页核对。')
        if f['direction']!='payable' or f['currency']!='CNY' or f.get('employee_id'):
            raise Conflict('只能关联本服务商的人民币应付账单，员工结算不能作为订阅账单。')
        if norm(f['party'])!=norm(row['data']['provider']):
            raise Conflict('账单对方与订阅服务商不同，请选择正确主体；代付说明不能替代账单归属。')
        detail=self.finance.obligations.detail(bill,cash)
        if any(v.get('error') for v in detail['originals']):
            raise Conflict('账单原件缺失或损坏，请先在应收应付页核对。')
        refs=self.finance.obligations.files.check(identifier,d['confirmation']['evidence_ids'],cash)
        proof=[{k:self.finance.obligations.files.read(identifier,ref,cash)[0][k] for k in ('id','sha256','size')} for ref in refs]
        source=dict(id=identifier,facts=f,confirmation=d['confirmation'],basis_fingerprint=detail['basis']['fingerprint'],originals=proof)
        return dict(id=identifier,code=f['code'],title=f['title'],source=source,amount=money(f['amount']),
            paid=detail['paid'],refunded=detail['refunded'],net_paid=detail['net'],unpaid=detail['remaining'],
            closed_current=detail['closed_current'],problems=detail['problems'])

    def inspect(self,row,period,refs,db,cash,binding=None):
        self.history(row,db);issues=[];bills=[]
        if self.claimed(refs,db,exclude=binding['id'] if binding else None):
            issues.append('所选账单已关联其他订阅或周期，请先核对并解除错误关联，不能重复计算。')
        for identifier in refs:
            try:
                item=self.bill(row,identifier,cash);bills.append(item);issues.extend(item['problems'])
            except (Conflict,Missing) as exc:issues.append(str(exc))
            except (KeyError,ValueError,TypeError,InvalidOperation):issues.append('账单或付款资料无法完整核对，请先检查财务原记录。')
        total=sum((Decimal(v['amount']) for v in bills),Decimal(0))
        paid=sum((Decimal(v['paid']) for v in bills),Decimal(0));refunded=sum((Decimal(v['refunded']) for v in bills),Decimal(0))
        net=paid-refunded;fee=Decimal(period['fee'])
        if total!=fee:issues.append('所选账单合计与本期约定费用不同，请先核对账单或登记实际费用变更。')
        sources=[v['source'] for v in bills];fingerprint=digest(dict(period=period,bills=sources))
        if binding and (period!=binding['period'] or sources!=binding['bills']):
            issues.append('本期约定或关联账单已变更，请对照原件解除旧关联后重新核对；原付款不会删除。')
        value=dict(bill_total=money(total),paid=money(paid),refunded=money(refunded),net_paid=money(net),
            unpaid=money(max(fee-net,0)),overpaid=money(max(net-fee,0)),bills=bills,
            source_fingerprint=fingerprint,problems=list(dict.fromkeys(issues)))
        value['settled_current']=bool(bills) and not issues and total==net==fee and fee>0 and all(v['closed_current'] for v in bills)
        value['state']=('needs_review' if issues else 'settled' if value['settled_current'] else
            'paid_pending_close' if net==fee else 'partial' if net>0 else 'unpaid')
        return value

    def summary(self,row,db,cash):
        history=self.history(row,db);bindings=self.active(history);periods=[]
        for period in self.periods(row,db):
            binding=next((v for v in bindings.values() if v['period_no']==period['number']),None)
            check=(self.inspect(row,period,binding['obligation_ids'],db,cash,binding) if binding else
                dict(state='no_fee_recorded' if Decimal(period['fee'])==0 else 'unlinked',bill_total=None,paid=None,
                    refunded=None,net_paid=None,unpaid=None,overpaid=None,bills=[],problems=[],settled_current=False,source_fingerprint=None))
            periods.append(dict(**period,binding=binding,**check))
        return dict(owner_id=row['id'],owner_version=row['version'],periods=periods,history=history,
            payment_executed=False,scope='仅反映本机已确认账单和已分配实际收付款，不是实时银行余额或自动扣费。')

    @staticmethod
    def event(row,actor,action,**values):
        return dict(action=action,actor=actor,at=datetime.now(timezone.utc).isoformat(),version=row['version']+1,**values)

    @staticmethod
    def append(row,history,event):
        if len(history)>=MAX_HISTORY:raise Conflict('账单关联历史已达保存上限，请保留历史并联系管理员核对归档。')
        return {**row['data'],'subscription_billing_history':[*history,event],'history':[*row['data']['history'],event]}

    def collect(self,history,cash):
        obligations={};entries={};originals={}
        identifiers={identifier for event in history if event['action']=='linked'
                     for identifier in event['binding']['obligation_ids']}
        if len(identifiers)>100:
            raise Conflict('历史关联账单较多，请从财务原单分批下载；本次不会省略原件。')
        for event in history:
            if event['action']!='linked':continue
            for identifier in event['binding']['obligation_ids']:
                if identifier in obligations:continue
                row=self.finance.obligations.row(identifier,cash)
                detail=self.finance.obligations.detail(row,cash)
                obligations[identifier]=dict(record=row,settlements=detail['settlements'])
                for a in detail['settlements']:
                    entry=self.finance.entry(a['data']['entry_id'],cash);entries[entry['id']]=entry
                    parent=entry['data']['facts'].get('parent_id')
                    if parent:entries[parent]=self.finance.entry(parent,cash)
                    if len(entries)>200:raise Conflict('关联收付款较多，请从财务原单分批下载；本次不会省略凭据。')
        for row in list(entries.values()):
            for refund in self.finance.refunds(cash,row['id']):entries[refund['id']]=refund
        if len(entries)>200:raise Conflict('关联收付款较多，请从财务原单分批下载；本次不会省略凭据。')
        total_bytes=0
        for kind,rows,files in [('obligation',[v['record'] for v in obligations.values()],self.finance.obligations.files),
                                ('cash_entry',entries.values(),self.finance.files)]:
            for row in rows:
                for ref in row['data']['originals']:
                    if ref in originals:continue
                    size=self.finance.store.get(ref,cash)['data'].get('size')
                    if type(size) is not int or size<1:
                        raise Conflict('财务原件大小记录不完整，请先到原单核对。')
                    total_bytes+=size
                    if len(originals)>=MAX_EXPORT_ORIGINALS or total_bytes>MAX_EXPORT_BYTES:
                        raise Conflict('关联财务原件较多或较大，请从财务原单分别下载；本次不会省略凭据。')
                    meta,raw=files.read(row['id'],ref,cash)
                    originals[ref]=dict(owner_kind=kind,owner_id=row['id'],metadata=meta,content_base64=base64.b64encode(raw).decode('ascii'))
        return dict(obligations=list(obligations.values()),cash_entries=[dict(record=v) for v in entries.values()],originals=list(originals.values()))

    def reminder_steps(self,row,db):
        if not row['data'].get('subscription_billing_history'):return []
        with self.finance_read() as cash:summary=self.summary(row,db,cash)
        touched={v.get('period_no',v.get('binding',{}).get('period_no')) for v in summary['history']}
        return [(f"subscription_billing_{v['number']}",'核对订阅账单与实际付款',v['valid_until'],
                 not v['settled_current'],summary['history']) for v in summary['periods'] if v['number'] in touched]
