"""Contract performance observes real local obligation terms, never moves money."""
from copy import deepcopy
from decimal import Decimal
from hashlib import sha256
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import Field, model_validator
from core.contracts import Input, Completion
from core.store import Conflict, Missing, encoded


def digest(value):return sha256(encoded(value).encode('utf-8')).hexdigest()


class TermRef(Input):
    obligation_id: UUID
    term_key: str = Field(pattern=r'^[a-z][a-z0-9_]{0,39}$')


class Selection(Input):
    terms: list[TermRef] = Field(min_length=1,max_length=36)

    @model_validator(mode='after')
    def unique(self):
        if len({(v.obligation_id,v.term_key) for v in self.terms})!=len(self.terms):
            raise ValueError('同一笔分期不要重复选择。')
        return self


class Link(Completion,Selection):
    evidence: list[str] = Field(min_length=1,max_length=20)
    source_fingerprint: str = Field(pattern=r'^[0-9a-f]{64}$')


class Unlink(Completion):
    evidence: list[str] = Field(min_length=1,max_length=20)


class FinancialLinks:
    def __init__(self,milestones,finance,auth):
        self.milestones,self.finance,self.store=milestones,finance,milestones.store
        if self.store.lock is not finance.lock:
            raise ValueError('contract and finance must share the same local transaction lock')
        router=self.router=APIRouter(prefix='/api/legal/records',dependencies=[Depends(auth.read)])

        @router.get('/{object_id}/obligations/{item_id}/financial-options')
        def options(object_id:str,item_id:str):
            with self.store.connect() as db:
                row=self.milestones.contract(object_id,db);item=self.milestones.find(self.milestones.plan(row),item_id)
                self.money_item(item)
                with finance.store.connect() as cash_db:
                    values=[]
                    for cash in finance.all(cash_db,'obligation'):
                        f=cash['data']['facts']
                        if f['basis_kind']!='contract' or f['basis_id']!=object_id or cash['data']['status'] not in {'active','closed'}:
                            continue
                        if f['direction']!=item['terms']['kind']:continue
                        check=finance.obligations.detail(cash,cash_db,legal_db=db)
                        for term in check['terms']:
                            ref={'obligation_id':cash['id'],'term_key':term['key']}
                            claimed=self.claimed(row,item,[ref],db)
                            values.append({**ref,'code':f['code'],'title':f['title'],'term':term,'party':f['party'],
                                'problems':check['problems']+(['已被其他履约事项关联。'] if claimed else [])})
                    return {'items':values[:200],'notice':'最多显示200个分期，请先核对往来台账。' if len(values)>200 else ''}

        @router.post('/{object_id}/obligations/{item_id}/financial-preview',dependencies=[Depends(auth.write)])
        def preview(object_id:str,item_id:str,body:Selection):
            with self.store.connect() as db:
                row=self.milestones.contract(object_id,db);item=self.milestones.find(self.milestones.plan(row),item_id)
                return self.inspect(row,item,body.model_dump(mode='json')['terms'],db)

        @router.post('/{object_id}/obligations/{item_id}/financial-link')
        def link(object_id:str,item_id:str,body:Link,actor=Depends(auth.write)):
            def change(row,db):
                data=self.milestones.plan(row);item=self.milestones.find(data,item_id)
                self.money_item(item)
                if item['status']!='pending' or item.get('financial_binding'):
                    raise Conflict('请先重开本项并解除原关联，再重新核对；历史记录会保留。')
                refs=body.model_dump(mode='json')['terms'];check=self.inspect(row,item,refs,db)
                if check['problems']:raise Conflict(check['problems'][0])
                if check['fingerprint']!=body.source_fingerprint:raise Conflict('所选往来或结算已变化，请刷新金额后重新确认关联。')
                proof=self.milestones.evidence.check(object_id,body.evidence,db)
                binding=self.milestones.history('financial_link',actor['username'],terms=refs,
                    evidence=proof,note=body.note,source=check)
                item['financial_binding']=binding;item['history'].append(deepcopy(binding))
                return data
            return self.milestones.write(object_id,body,'obligation.financial_link:'+item_id,actor,change)

        @router.post('/{object_id}/obligations/{item_id}/financial-unlink')
        def unlink(object_id:str,item_id:str,body:Unlink,actor=Depends(auth.write)):
            def change(row,db):
                data=self.milestones.plan(row);item=self.milestones.find(data,item_id)
                if item['status']!='pending' or not item.get('financial_binding'):
                    raise Conflict('请先重开本项，再解除当前财务关联。')
                proof=self.milestones.evidence.check(object_id,body.evidence,db)
                item['history'].append(self.milestones.history('financial_unlink',actor['username'],
                    previous_binding=item.pop('financial_binding'),evidence=proof,note=body.note))
                return data
            return self.milestones.write(object_id,body,'obligation.financial_unlink:'+item_id,actor,change)

    @staticmethod
    def money_item(item):
        if item['terms']['kind'] not in {'payable','receivable'}:
            raise Conflict('只有收付款履约事项需要关联财务分期。')

    def claimed(self,row,item,refs,db):
        wanted={(r['obligation_id'],r['term_key']) for r in refs}
        for raw in db.execute("SELECT * FROM records WHERE kind='contract'"):
            other=self.store.row(raw)
            if other['data']['status']=='superseded':continue
            for obligation in other['data'].get('obligations',[]):
                if other['id']==row['id'] and obligation['id']==item['id']:continue
                existing=(obligation.get('financial_binding') or {}).get('terms',[])
                if any((r['obligation_id'],r['term_key']) in wanted for r in existing):return True
        return False

    def inspect(self,row,item,refs,db):
        self.money_item(item);issues=[];snapshots=[];net=Decimal(0);amount=Decimal(0);dues=[];last_date=''
        if self.claimed(row,item,refs,db):issues.append('所选分期已经关联其他履约事项，不能重复计作合同履行。')
        with self.finance.store.connect() as cash_db:
            cache={}
            for ref in refs:
                try:
                    identifier=str(UUID(ref['obligation_id']))
                    if identifier not in cache:
                        cash=self.finance.obligations.row(identifier,cash_db);f=cash['data']['facts']
                        if f['basis_kind']!='contract' or f['basis_id']!=row['id']:
                            raise Conflict('往来不属于本合同，请从本合同的财务分期中选择。')
                        cache[identifier]=self.finance.obligations.detail(cash,cash_db,legal_db=db)
                    check=cache[identifier];cash=check['obligation'];f=cash['data']['facts']
                    if cash['data']['status'] not in {'active','closed'}:raise Conflict('往来尚未确认或已取消，请先核对财务台账。')
                    if f['direction']!=item['terms']['kind'] or f['currency']!='CNY':raise Conflict('往来方向或币种与合同事项不一致。')
                    normalize=lambda v:''.join(v.split()).casefold()
                    if normalize(f['party'])!=normalize(row['data']['fields']['party']):
                        raise Conflict('往来主体与合同对方不一致，请先核对正确主体，不能用代付关系替代合同主体。')
                    if check['problems']:raise Conflict(check['problems'][0])
                    if any(m.get('error') for m in check['originals']):raise Conflict('财务原件缺失或损坏，请先在往来台账核对。')
                    term=next((t for t in check['terms'] if t['key']==ref['term_key']),None)
                    if term is None:raise Conflict('原关联分期已经变更，请重新核对并关联。')
                    selected=[a for a in check['settlements'] if a['data']['status']=='active' and a['data']['term_key']==term['key']]
                    dates=[a['data']['occurred_on'] for a in selected]
                    for a in selected:
                        entry=self.finance.entry(a['data']['entry_id'],cash_db)
                        dates.append(entry['data']['facts']['occurred_on'])
                    last_date=max([last_date,*dates]);net+=Decimal(term['net']);amount+=Decimal(term['amount']);dues.append(term['due'])
                    snapshots.append({'obligation_id':identifier,'code':f['code'],'term_key':term['key'],'term':term,
                        'facts':f,'confirmation':cash['data']['confirmation'],'basis_fingerprint':check['basis']['fingerprint'],
                        'settlements':selected})
                except (Conflict,Missing,ValueError,KeyError) as exc:
                    issues.append(str(exc) if isinstance(exc,(Conflict,Missing)) else '财务关联资料无法核对，请刷新后检查原记录。')
        if amount!=Decimal(item['terms']['amount']):issues.append('所选分期金额合计与本项约定金额不一致，请核对合同与往来计划。')
        if dues and max(dues)!=item['terms']['due']:issues.append('所选分期的最后到期日与本项合同约定日期不一致，请先核对约定。')
        value={'terms':snapshots,'amount':format(amount,'.2f'),'net':format(net,'.2f'),
            'remaining':format(amount-net,'.2f'),'last_settlement_on':last_date,'problems':list(dict.fromkeys(issues))}
        value['fingerprint']=digest(value);value['settled_current']=not issues and amount>0 and amount==net
        return value

    def status(self,row,item,db):
        binding=item.get('financial_binding')
        if not binding:
            return {'problems':['尚未关联实际往来分期，请先核对收付款记录。'],'settled_current':False,'fingerprint':None}
        try:self.milestones.evidence.check(row['id'],binding['evidence'],db)
        except (Conflict,Missing,ValueError):
            return {'problems':['财务关联的合同原件缺失或损坏，请核对后重新关联。'],'settled_current':False,'fingerprint':None}
        return self.inspect(row,item,binding['terms'],db)

    def completion(self,row,item,db,occurred_on):
        check=self.status(row,item,db)
        if not check['settled_current']:
            raise Conflict(check['problems'][0] if check['problems'] else '还有未结或退款金额，不能登记本项已完成。')
        if occurred_on.isoformat()<check['last_settlement_on']:
            raise Conflict('履约完成日期不能早于所关联收付款或结算办理日期。')
        return check

    def problems(self,row,item,db):
        if item['terms']['kind'] not in {'payable','receivable'} or item['status']=='waived':return []
        check=self.status(row,item,db);problems=check['problems'][:]
        if item['status']=='completed':
            previous=(item.get('result') or {}).get('financial_check')
            if not check['settled_current']:problems.append('财务尚未有效结清，请重开履约项并核对收付款及退款。')
            if not previous or previous['fingerprint']!=check['fingerprint']:problems.append('实际结算已变化或旧结果未核对财务，请重开本项后重新确认。')
        return [item['terms']['title']+'：'+p for p in problems]

    def collect(self,bundle,row):
        from finance_operations.archive import FinanceArchive
        references={}
        for item in row['data'].get('obligations',[]):
            for history in item['history']:
                if history['action']=='financial_link':
                    for ref in history['terms']:references[ref['obligation_id']]='historical-contract-link'
            for ref in (item.get('financial_binding') or {}).get('terms',[]):references[ref['obligation_id']]='current-contract-link'
        collector=FinanceArchive(self.finance,bundle)
        for identifier,relation in references.items():
            collector.subject({'id':identifier,'domain':'finance'},relation=relation)
