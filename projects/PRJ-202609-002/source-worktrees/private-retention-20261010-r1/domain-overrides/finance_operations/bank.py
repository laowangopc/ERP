"""CSV statement evidence and explicit reconciliation, never a bank connection."""
import base64
import csv
import io
import re
from copy import deepcopy
from datetime import date
from decimal import Decimal
from hashlib import sha256
from pathlib import PureWindowsPath
from typing import Literal
from urllib.parse import quote
from uuid import UUID, uuid4, uuid5, NAMESPACE_URL
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response
from pydantic import Field, model_validator
from itsdangerous import BadSignature
from core.contracts import Input, Command
from core.record_evidence import RecordEvidence
from core.write_authority import protected_write
from core.store import Conflict, Missing, encoded
from core.finance_accounts import selection_payload, selection_facts, paired_selection
from .service import Amount, CashFacts, digest, money, now

MAX_BYTES=256*1024
MAX_ROWS=500
# Explicit discovery budget covers usage/source/original scans, not merely page size.
MAX_CANDIDATE_RECORDS=20000
MAX_CANDIDATE_BYTES=64*1024*1024
MAX_CANDIDATE_RECORD_BYTES=2*1024*1024
CANDIDATE_PAGE_AGE=300
FIELDS={'occurred_on','reference','party','amount','direction','income','expense','purpose','currency'}


class Import(Input):
    key:str=Field(min_length=8,max_length=128)
    account:str=Field(min_length=2,max_length=80)
    account_id:UUID|None=None
    account_version:int|None=Field(default=None,ge=1,strict=True)
    filename:str=Field(min_length=1,max_length=160)
    encoding:Literal['utf-8-sig','gb18030']='utf-8-sig'
    content_base64:str=Field(min_length=4,max_length=4*((MAX_BYTES+2)//3))
    mapping:dict[str,str]=Field(default_factory=dict,max_length=9)
    synthetic:bool=False
    confirmed:bool=False

    @model_validator(mode='after')
    def selected_account(self):
        paired_selection(self.account_id,self.account_version)
        return self


class Decision(Command):
    note:str=Field(min_length=2,max_length=1000)
    confirmed:Literal[True]


class Match(Decision):
    entry_id:UUID
    entry_version:int=Field(ge=1)
    amount:Amount|None=None
    difference_reason:str=Field(default='',max_length=1000)


class PageMatch(Match):
    selection_token:str=Field(min_length=8,max_length=4096)


class Unmatch(Decision):
    match_id:UUID|None=None


class Exclude(Decision):
    reason:str=Field(min_length=2,max_length=1000)


class Entry(Decision):
    direction:Literal['payment','receipt','refund_in','refund_out']
    purpose:str=Field(min_length=2,max_length=500)
    parent_id:UUID|None=None
    amount:Amount|None=None
    reference:str|None=Field(default=None,min_length=2,max_length=120)


class Close(Decision):
    check_fingerprint:str=Field(pattern=r'^[0-9a-f]{64}$')


def normal(value):return ' '.join(value.split()).casefold()
def outflow(direction):return direction in {'payment','refund_out'}


class BankStatements:
    def __init__(self,finance,auth):
        self.finance=finance;self.store=finance.store;self.lock=finance.lock;self.auth=auth
        self.files=RecordEvidence(self.store,'bank_import',self.lock)
        router=self.router=APIRouter(prefix='/bank',dependencies=[Depends(auth.read)])
        @router.post('/preview')
        def preview(body:Import,identity=Depends(auth.write)):
            with self.lock,self.store.connect() as db:
                snapshot=self.finance.accounts.resolve(selection_payload(body.model_dump(mode='json')),db)
                result=self.parse(body)[1]
                if snapshot is not None:result['account_snapshot']=snapshot
                return result
        @router.post('/imports')
        def create(body:Import,identity=Depends(auth.write)):return self.create(body,identity['username'])
        @router.get('/imports')
        def listing():
            return self.store.list('bank_import')
        @router.get('/imports/{identifier}')
        def detail(identifier:str):
            with self.lock,self.store.connect() as db:return self.detail(identifier,db)
        @router.get('/imports/{identifier}/original')
        def original(identifier:str):
            with self.store.connect() as db:
                b=self.batch(identifier,db);meta,raw=self.files.read(identifier,b['data']['originals'][0],db)
            return Response(raw,media_type='text/csv',headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff',
                'Content-Disposition':"attachment; filename*=UTF-8''"+quote(meta['filename'],safe='')})
        @router.get('/rows/{identifier}/candidates')
        def candidates(identifier:str):
            with self.lock,self.store.connect() as db:return self.candidates(identifier,db)
        @router.get('/rows/{identifier}/candidate-page')
        def candidate_page(identifier:str,request:Request,query:str=Query(default='',max_length=200),
                           offset:int=Query(default=0,ge=0,le=MAX_CANDIDATE_RECORDS),
                           limit:int=Query(default=50,ge=1,le=50)):
            with self.lock,self.store.connect() as db:
                page=self.candidate_page(identifier,db,query,offset,limit)
                auth.read(request)
                claim={'scope':'bank-candidate-page','sid':request.state.sid,'row_id':identifier,
                       'row_version':page['row_version'],'query':page['query'],'offset':offset,
                       'limit':limit,'fingerprint':page.pop('_fingerprint')}
                page['selection_token']=auth.signer.dumps(claim,salt='bank-candidate-page')
                page['expires_in_seconds']=CANDIDATE_PAGE_AGE
                return page
        @router.post('/rows/{identifier}/match-page')
        def match_page(identifier:str,body:PageMatch,request:Request,identity=Depends(auth.write)):
            sid=request.state.sid;new_write=[False]
            def guard():
                # The exact previously committed UUID/body is not a new approval.
                # Replays authenticate + verify the original scoped signature,
                # while every new mutation (and its final commit) still needs TTL.
                return self.page_claim(request,body.selection_token,identifier,sid,
                    max_age=CANDIDATE_PAGE_AGE if new_write[0] else None)
            def selected(row,db):
                new_write[0]=True
                claim=guard()
                page=self.candidate_page(identifier,db,claim['query'],claim['offset'],claim['limit'])
                if (claim['row_version']!=row['version'] or claim['fingerprint']!=page['_fingerprint']
                        or not any(item['entry']['id']==str(body.entry_id)
                                   and item['entry']['version']==body.entry_version for item in page['items'])):
                    raise Conflict('候选页或收付款依据已变化，或未展示所选记录；请重新查询并核对后确认。')
            return protected_write(auth,self.lock,request,identity,
                lambda transaction_guard:self.change(identifier,'match',body,identity['username'],
                    guard=transaction_guard,selection_guard=selected),extra_guard=guard)
        def register(action,model):
            @router.post('/rows/{identifier}/'+action)
            def change(identifier:str,body:model,identity=Depends(auth.write)):
                return self.change(identifier,action,body,identity['username'])
        for action,model in [('match',Match),('unmatch',Unmatch),('exclude',Exclude),('restore',Decision),('create-entry',Entry)]:register(action,model)
        @router.post('/imports/{identifier}/close')
        def close(identifier:str,body:Close,identity=Depends(auth.write)):return self.finish(identifier,body,identity['username'])
        @router.post('/imports/{identifier}/reopen')
        def reopen(identifier:str,body:Decision,identity=Depends(auth.write)):return self.finish(identifier,body,identity['username'],reopen=True)

    def parse(self,b):
        filename=b.filename
        if (PureWindowsPath(filename).suffix.lower()!='.csv' or re.search(r'[<>:"/\\|?*\x00-\x1f\x7f]',filename)
                or filename.startswith('.') or filename.endswith('.') or PureWindowsPath(filename).is_reserved()):
            raise ValueError('请上传不含路径或特殊符号的 CSV 文件。')
        try:
            raw=base64.b64decode(b.content_base64,validate=True)
            if not 0<len(raw)<=MAX_BYTES:raise ValueError()
            text=raw.decode(b.encoding)
            if any(ord(c)<32 and c not in '\n\r\t' for c in text):raise ValueError()
            reader=csv.reader(io.StringIO(text,newline=''),strict=True)
            headers=[h.strip() for h in next(reader)]
            if not headers or len(headers)>40 or any(not h or len(h)>100 for h in headers) or len(set(headers))!=len(headers):raise ValueError()
            lines=[]
            for values in reader:
                if len(lines)>=MAX_ROWS:raise ValueError()
                lines.append(values)
            if not lines:raise ValueError()
        except (ValueError,UnicodeError,csv.Error,StopIteration):
            raise ValueError('流水文件无法完整读取。请检查编码、唯一列名及内容；每次最多 500 笔、256 KB。') from None
        result={'headers':headers,'sample':lines[:3],'rows':[],'errors':[]}
        mapping=b.mapping
        if (not {'occurred_on','reference','party'}<=mapping.keys() or not mapping.keys()<=FIELDS
                or not set(mapping.values())<=set(headers) or len(set(mapping.values()))!=len(mapping)
                or not (({'amount','direction'}<=mapping.keys() and not {'income','expense'}&mapping.keys())
                    or ({'income','expense'}<=mapping.keys() and not {'amount','direction'}&mapping.keys()))):
            result['errors']=['请选择日期、流水号、对方及金额列；金额用“方向和金额”或“收入和支出”其中一种。']
            return raw,result
        seen=set()
        for number,values in enumerate(lines,2):
            try:
                if len(values)!=len(headers):raise ValueError('列数与表头不一致')
                source=dict(zip(headers,values));f={k:source[v].strip() for k,v in mapping.items()}
                ref=f['reference'];party=f['party']
                if not 2<=len(ref)<=120 or not 2<=len(party)<=160:raise ValueError('流水号或对方为空或过长')
                if not re.fullmatch(r'\d{4}[-/]\d{2}[-/]\d{2}|\d{8}',f['occurred_on']):raise ValueError('日期须为年月日')
                occurred=date.fromisoformat(f['occurred_on'].replace('/','-'))
                if occurred>self.finance.today():raise ValueError('日期晚于今天')
                currency=f.get('currency','CNY')
                if currency not in {'CNY','人民币','RMB'}:raise ValueError('当前仅支持人民币')
                if 'amount' in f:
                    amount=self.decimal(f['amount']);direction=f['direction']
                    if direction in {'支出','付款','借','payment','out'}:direction='payment'
                    elif direction in {'收入','收款','贷','receipt','in'}:direction='receipt'
                    else:raise ValueError('收支方向无法识别')
                else:
                    income=self.decimal(f['income'] or '0');expense=self.decimal(f['expense'] or '0')
                    if bool(income)==bool(expense):raise ValueError('收入支出必须且只能有一项大于零')
                    direction='receipt' if income else 'payment';amount=income or expense
                if amount<=0:raise ValueError('金额必须大于零')
                if self.store.mode=='synthetic-only' and (not b.synthetic or not party.startswith('测试')):raise ValueError('测试工作区仅接收以测试开头的虚构对方')
                if self.store.mode=='production' and b.synthetic:raise ValueError('真实工作区不能混入测试资料')
                if len(f.get('purpose',''))>500:raise ValueError('摘要超过 500 字')
                facts={'account':b.account,'reference':ref,'party':party,'occurred_on':occurred.isoformat(),
                    'direction':direction,'amount':money(amount),'currency':'CNY','purpose':f.get('purpose','')}
                if b.account_id is not None:facts['account_id']=str(b.account_id)
                identity=self.finance.identity(facts)
                if identity in seen:raise ValueError('文件内流水编号重复')
                seen.add(identity);result['rows'].append({'number':number,'facts':facts})
            except ValueError as error:
                result['errors'].append(f'第 {number} 条记录：{error}。请核对原文件后重新预览。')
        return raw,result

    @staticmethod
    def decimal(value):
        if not re.fullmatch(r'(?:\d{1,12}|\d{1,3}(?:,\d{3}){1,3})(?:\.\d{1,2})?',value):raise ValueError('金额格式不正确')
        return Decimal(value.replace(',',''))

    def batch(self,identifier,db):return self.files.owner(identifier,db)
    def row(self,identifier,db):
        row=self.store.get(identifier,db)
        if row['kind']!='bank_row':raise Missing('未找到这笔导入流水，请刷新。')
        return row

    def source(self,row,db,cache=None):
        d=row['data'];batch=self.batch(d['import_id'],db)
        if cache is not None and batch['id'] in cache:
            meta,raw,parsed=cache[batch['id']]
        else:
            meta,raw=self.files.read(batch['id'],batch['data']['originals'][0],db)
            payload=Import(key='verify-original',account=batch['data']['account'],filename=meta['filename'],encoding=batch['data']['encoding'],
                content_base64=base64.b64encode(raw).decode(),mapping=batch['data']['mapping'],synthetic=self.store.mode=='synthetic-only',
                account_id=batch['data'].get('account_snapshot',{}).get('id'),
                account_version=batch['data'].get('account_snapshot',{}).get('version'))
            _,parsed=self.parse(payload)
            if cache is not None:cache[batch['id']]=(meta,raw,parsed)
        found=next((r for r in parsed['rows'] if r['number']==d['number']),None)
        if parsed['errors'] or not found or found['facts']!=d['facts']:raise Conflict('流水与原文件不一致，请保留资料并重新核对。')
        self.finance.accounts.check_snapshot(batch['data'].get('account_snapshot'),d['facts'])
        return meta,raw

    def insert(self,db,kind,data,dedupe=None):
        identifier=str(uuid4());db.execute('INSERT INTO records VALUES(?,?,?,?,?)',(identifier,kind,1,encoded(data),dedupe))
        self.store.event(db,identifier,'created',1);return self.store.get(identifier,db)

    def create(self,b,actor):
        raw,parsed=self.parse(b)
        if not b.confirmed or parsed['errors']:raise ValueError('请先修正预览中的问题并确认列对应关系，整份文件未导入。')
        filehash=sha256(raw).hexdigest();filekey='bank-file:'+digest([normal(b.account),filehash])
        def operation(db):
            snapshot=self.finance.accounts.resolve(selection_payload(b.model_dump(mode='json')),db)
            if db.execute('SELECT 1 FROM records WHERE dedupe=?',(filekey,)).fetchone():raise Conflict('这份账户流水已经导入，请打开原批次，不要重复导入。')
            previous={self.finance.identity(r['data']['facts']):r for r in self.finance.all(db,'bank_row')}
            for r in parsed['rows']:
                old=previous.get(self.finance.identity(r['facts']))
                if old and old['data']['facts']!=r['facts']:raise Conflict('同账户同流水号已有不同内容，整份文件未导入。请核对原银行文件与既有记录。')
            batch=self.insert(db,'bank_import',{'account':b.account,'filename':b.filename,'encoding':b.encoding,'mapping':b.mapping,
                'status':'open','originals':[],'row_ids':[],'duplicate_ids':[],'created_by':actor,'created_at':now(),'history':[]},filekey)
            data=batch['data']
            if snapshot is not None:data['account_snapshot']=snapshot
            original=self.insert(db,self.files.kind,{'owner_id':batch['id'],'filename':b.filename,'mime':'text/csv',
                'size':len(raw),'sha256':filehash,'content_base64':base64.b64encode(raw).decode(),'actor':actor,'at':now(),'reason':'银行流水原文件'})
            data['originals']=[original['id']]
            for r in parsed['rows']:
                identity=self.finance.identity(r['facts']);old=previous.get(identity)
                if old:data['row_ids'].append(old['id']);data['duplicate_ids'].append(old['id'])
                else:
                    row=self.insert(db,'bank_row',{'import_id':batch['id'],'number':r['number'],'facts':r['facts'],
                        'status':'pending','match':None,'draft_entry_id':None,'history':[]},'bank-row:'+identity)
                    data['row_ids'].append(row['id'])
            # Creation payload is finalized inside the same transaction, still version 1.
            db.execute('UPDATE records SET data=? WHERE id=?',(encoded(data),batch['id']))
            return self.store.get(batch['id'],db)
        with self.lock:return self.store.command(b.key,['bank.import',selection_payload(b.model_dump(mode='json',exclude={'key','content_base64'})),filehash,actor],operation)

    @staticmethod
    def matches(data):
        """Read old full matches without migration or invalidating old closing hashes."""
        value=data.get('match')
        if not value:return []
        values=value.get('allocations',[value])
        return [{**m,'amount':m.get('amount',data['facts']['amount']),
            'id':m.get('id',str(uuid5(NAMESPACE_URL,f"bank:{data['import_id']}:{data['number']}:{m['entry_id']}")))} for m in values]

    @staticmethod
    def drafts(data):
        return list(dict.fromkeys([*data.get('draft_entry_ids',[]),*([data['draft_entry_id']] if data.get('draft_entry_id') else [])]))

    def usage(self,db):
        used={}
        for row in self.finance.all(db,'bank_row'):
            for m in self.matches(row['data']):used[m['entry_id']]=used.get(m['entry_id'],Decimal(0))+Decimal(m['amount'])
        return used

    def remaining(self,data):
        return Decimal(data['facts']['amount'])-sum((Decimal(m['amount']) for m in self.matches(data)),Decimal(0))

    def pending_drafts(self,data,db,except_id=None):
        used=self.usage(db)
        for identifier in self.drafts(data):
            if identifier==except_id:continue
            entry=self.finance.entry(identifier,db)
            if entry['data']['status']!='void' and used.get(identifier,Decimal(0))<Decimal(entry['data']['facts']['amount']):return True
        return False

    def set_matches(self,data,matches):
        data['match']=None if not matches else matches[0] if len(matches)==1 else {'allocations':matches}
        data['status']='matched' if self.remaining(data)==0 else 'partial' if matches else 'pending'

    def assert_unmatched(self,entry_id,db):
        if any(m['entry_id']==entry_id for r in self.finance.all(db,'bank_row') for m in self.matches(r['data'])):
            raise Conflict('收付款已与银行流水核对，请先重开相关批次并解除匹配，再办理更正。')

    @staticmethod
    def compare(f,g):
        hard=[]
        if normal(f['account'])!=normal(g['account']):hard.append('账户不一致')
        if f['currency']!=g['currency']:hard.append('币种不一致')
        if outflow(f['direction'])!=outflow(g['direction']):hard.append('收支方向不一致')
        differences=[]
        for name,label in [('reference','流水号'),('party','对方'),('occurred_on','发生日期')]:
            if normal(f[name])!=normal(g[name]):differences.append(label+'不一致')
        return hard,differences

    def candidates(self,identifier,db):
        row=self.row(identifier,db);self.source(row,db);results=[]
        used=self.usage(db);already={m['entry_id'] for m in self.matches(row['data'])};remaining=self.remaining(row['data'])
        if row['data']['status'] not in {'pending','partial'} or remaining<=0:return []
        for entry in self.finance.all(db,'cash_entry'):
            if entry['data']['status']!='confirmed' or entry['id'] in already:continue
            available=Decimal(entry['data']['facts']['amount'])-used.get(entry['id'],Decimal(0))
            if available<=0:continue
            hard,differences=self.compare(row['data']['facts'],entry['data']['facts'])
            if hard:continue
            try:self.finance.source(entry,db)
            except (Conflict,Missing):continue
            if Decimal(row['data']['facts']['amount'])!=Decimal(entry['data']['facts']['amount']):differences.append('总额不同，需要拆分或合并核对')
            results.append({'entry':entry,'differences':differences,'available_amount':money(available),'suggested_amount':money(min(available,remaining))})
        return sorted(results,key=lambda r:(len(r['differences']),r['entry']['id']))[:50]

    def page_claim(self,request,token,identifier,sid,*,max_age=CANDIDATE_PAGE_AGE):
        # Repeated by Store.command after transaction acquisition and before commit;
        # identical replays retain their original result without rematching a row.
        self.auth.write(request)
        try:
            claim=self.auth.signer.loads(token,salt='bank-candidate-page',max_age=max_age)
            if (not isinstance(claim,dict) or set(claim)!={'scope','sid','row_id','row_version','query','offset','limit','fingerprint'}
                    or claim['scope']!='bank-candidate-page' or claim['sid']!=sid or request.state.sid!=sid
                    or claim['row_id']!=identifier or type(claim['row_version']) is not int or claim['row_version']<1
                    or not isinstance(claim['query'],str) or len(claim['query'])>200
                    or type(claim['offset']) is not int or not 0<=claim['offset']<=MAX_CANDIDATE_RECORDS
                    or type(claim['limit']) is not int or not 1<=claim['limit']<=50
                    or not isinstance(claim['fingerprint'],str) or not re.fullmatch('[0-9a-f]{64}',claim['fingerprint'])):
                raise ValueError()
        except (BadSignature,ValueError,KeyError,TypeError):
            raise Conflict('候选页确认已失效，请重新查询并逐项核对；不会自动匹配。') from None
        return claim

    def candidate_budget(self,db):
        kinds=('cash_entry','bank_row','bank_import',self.files.kind,self.finance.files.kind,'finance_account')
        marks=','.join('?' for _ in kinds)
        count,size,largest=db.execute(
            'SELECT COUNT(*),COALESCE(SUM(length(CAST(data AS BLOB))),0),COALESCE(MAX(length(CAST(data AS BLOB))),0)'
            +' FROM records WHERE kind IN ('+marks+')',kinds).fetchone()
        if count>MAX_CANDIDATE_RECORDS or size>MAX_CANDIDATE_BYTES or largest>MAX_CANDIDATE_RECORD_BYTES:
            raise Conflict('候选核对资料超过本次读取限量，结果未知；请先整理资料后重新核对，不表示没有收付款。')

    def candidate_page(self,identifier,db,query='',offset=0,limit=50):
        # No SQL OFFSET-before-validation shortcut: accurately filter genuine,
        # confirmed, unused sources and then page within a bounded same snapshot.
        if (not isinstance(query,str) or len(query)>200 or any(ord(c)<32 or ord(c)==127 for c in query)
                or type(offset) is not int or not 0<=offset<=MAX_CANDIDATE_RECORDS
                or type(limit) is not int or not 1<=limit<=50):
            raise ValueError('请使用有效查询和分页参数。')
        query=' '.join(query.split())
        self.candidate_budget(db)
        row=self.row(identifier,db);meta,raw=self.source(row,db)
        used=self.usage(db);already={m['entry_id'] for m in self.matches(row['data'])}
        remaining=self.remaining(row['data']);results=[];unavailable=0
        if row['data']['status'] in {'pending','partial'} and remaining>0:
            for entry in self.finance.all(db,'cash_entry'):
                data=entry['data'];facts=data['facts']
                if data['status']!='confirmed' or entry['id'] in already:continue
                available=Decimal(facts['amount'])-used.get(entry['id'],Decimal(0))
                if available<=0:continue
                hard,differences=self.compare(row['data']['facts'],facts)
                if hard:continue
                if normal(query) not in normal(' '.join(str(facts.get(k,'')) for k in
                        ('reference','party','purpose','amount','occurred_on'))):continue
                try:fingerprint=self.finance.source(entry,db)
                except (Conflict,Missing):
                    unavailable+=1;continue
                if Decimal(row['data']['facts']['amount'])!=Decimal(facts['amount']):
                    differences.append('总额不同，需要拆分或合并核对')
                results.append({'entry':entry,'differences':differences,'available_amount':money(available),
                                'suggested_amount':money(min(available,remaining)),'_source':fingerprint})
        results.sort(key=lambda item:(len(item['differences']),item['entry']['id']))
        selected=results[offset:offset+limit];total=len(results)
        basis={'row_id':identifier,'row_version':row['version'],'row':row['data'],
               'original_sha256':sha256(raw).hexdigest(),'original':meta,
               'query':query,'offset':offset,'limit':limit,'total':total,'unavailable_count':unavailable,
               'items':selected}
        return {'row_id':identifier,'row_version':row['version'],'query':query,'offset':offset,'limit':limit,
                'total':total,'unavailable_count':unavailable,'coverage_complete':unavailable==0,
                'has_previous':offset>0,'has_next':offset+limit<total,
                'items':[{k:v for k,v in item.items() if k!='_source'} for item in selected],
                '_fingerprint':digest(basis)}

    def change(self,identifier,action,b,actor,*,guard=None,selection_guard=None):
        def mutate(row,db):
            self.row(identifier,db);d=deepcopy(row['data']);meta,raw=self.source(row,db)
            if selection_guard is not None:selection_guard(row,db)
            if any(r['data']['status']=='closed' and identifier in r['data']['row_ids'] for r in self.finance.all(db,'bank_import')):
                raise Conflict('包含此流水的批次已结案，请先重开相关批次再办理。')
            if len(d['history'])>=2000:raise Conflict('本流水办理历史已达上限，请先核对。')
            before={k:deepcopy(d.get(k)) for k in ['status','match','excluded_reason','draft_entry_id','draft_entry_ids']}
            event={'action':action,'actor':actor,'at':now(),'note':b.note,'before':before}
            if action=='match':
                if d['status'] not in {'pending','partial'}:raise Conflict('请先解除匹配或恢复核对，再选择收付款。')
                cash=self.finance.entry(str(b.entry_id),db)
                matches=self.matches(d);matched_ids={m['entry_id'] for m in matches}
                if self.pending_drafts(d,db,except_id=cash['id']):
                    raise Conflict('本流水生成的收付款仍有未核对金额，请先完成其匹配，或解除后更正作废，避免重复登记资金。')
                if cash['id'] in matched_ids:raise Conflict('已存在与这条收付款的匹配，请先解除该项后重新填写金额。')
                if len(matches)>=100:raise Conflict('本流水匹配项已达上限，请先核对。')
                if cash['version']!=b.entry_version:raise Conflict('收付款已变化，请重新打开并核对。')
                fingerprint=self.finance.source(cash,db);hard,differences=self.compare(d['facts'],cash['data']['facts'])
                if hard:raise Conflict('、'.join(hard)+'，不能确认匹配。请核对正确的收付款。')
                amount=b.amount if b.amount is not None else self.remaining(d)
                available=Decimal(cash['data']['facts']['amount'])-self.usage(db).get(cash['id'],Decimal(0))
                if not 0<amount<=self.remaining(d) or amount>available:
                    raise Conflict('匹配金额超过银行流水剩余金额或收付款未匹配金额，请刷新后核对。')
                if amount!=Decimal(d['facts']['amount']) or amount!=Decimal(cash['data']['facts']['amount']):differences.append('拆分或合并匹配，须核对金额分配')
                if differences and len(b.difference_reason)<2:raise Conflict('、'.join(differences)+'，请记录核对差异的依据。')
                matches.append({'id':str(uuid4()),'entry_id':cash['id'],'amount':money(amount),'source_fingerprint':fingerprint,'differences':differences,
                    'difference_reason':b.difference_reason,'actor':actor,'at':now()})
                self.set_matches(d,matches)
            elif action=='unmatch':
                matches=self.matches(d)
                if not matches or d['status'] not in {'matched','partial'}:raise Conflict('本笔尚未匹配，请刷新核对。')
                if b.match_id is None and len(matches)>1:raise Conflict('此流水有多项匹配，请明确选择要解除的一项。')
                match_id=str(b.match_id) if b.match_id else matches[0]['id']
                if match_id not in {m['id'] for m in matches}:raise Conflict('这项匹配不属于本流水或已解除，请刷新。')
                event['released_match_id']=match_id
                self.set_matches(d,[m for m in matches if m['id']!=match_id])
            elif action=='exclude':
                if d['status']!='pending':raise Conflict('请先解除匹配或恢复核对，再登记排除依据。')
                if any(self.finance.entry(i,db)['data']['status']!='void' for i in self.drafts(d)):
                    raise Conflict('本流水已建立收付款，请先核对或更正作废该记录，再排除流水。')
                d.update(status='excluded',excluded_reason=b.reason)
            elif action=='restore':
                if d['status']!='excluded':raise Conflict('只有已排除流水可以恢复核对。')
                d.update(status='pending',excluded_reason=None)
            elif action=='create-entry':
                if d['status'] not in {'pending','partial'} or self.pending_drafts(d,db):
                    raise Conflict('本流水已经处理或已生成收付款仍有未核对金额，请先查看既有记录。')
                amount=b.amount if b.amount is not None else self.remaining(d)
                if not 0<amount<=self.remaining(d):raise Conflict('登记金额超过本笔尚未核对金额，请先核对。')
                facts={**d['facts'],'direction':b.direction,'purpose':b.purpose,'amount':money(amount),
                    'reference':b.reference or d['facts']['reference'],'parent_id':str(b.parent_id) if b.parent_id else None}
                snapshot=self.batch(d['import_id'],db)['data'].get('account_snapshot')
                if snapshot is not None:facts['account_version']=snapshot['version']
                facts=selection_facts(CashFacts(**facts).model_dump(mode='json'));facts['amount']=money(facts['amount'])
                if outflow(facts['direction'])!=outflow(d['facts']['direction']):raise Conflict('资金方向与银行流水不同，请核对。')
                identity=self.finance.reserve_check(facts,db)
                if facts['parent_id']:self.finance.parent_check(facts,db)
                cash=self.insert(db,'cash_entry',{'facts':facts,'identity_keys':[identity],'status':'draft','originals':[],
                    'created_by':actor,'created_at':now(),'history':[],'bank_origin':{'row_id':identifier,'import_id':d['import_id'],'number':d['number']}},identity)
                if snapshot is not None:cash['data']['account_snapshot']=deepcopy(snapshot)
                proof=self.insert(db,self.finance.files.kind,{**{k:v for k,v in meta.items() if k!='id'},'owner_id':cash['id'],
                    'content_base64':base64.b64encode(raw).decode(),'actor':actor,'at':now(),'reason':'导入流水原件副本；须核对本笔资金事实',
                    'copy_source':{'import_id':d['import_id'],'original_id':meta['id']}})
                cash['data']['originals']=[proof['id']];db.execute('UPDATE records SET data=? WHERE id=?',(encoded(cash['data']),cash['id']))
                d['draft_entry_ids']=[*self.drafts(d),cash['id']];d['draft_entry_id']=cash['id']
            else:raise ValueError('不支持此流水办理动作。')
            event['after']={k:deepcopy(d.get(k)) for k in before};d['history'].append(event);return d
        with self.lock:return self.store.change(identifier,b.version,'bank.'+action,b.key,[b.model_dump(mode='json'),actor],mutate,guard=guard)

    def detail(self,identifier,db):
        batch=self.batch(identifier,db);d=batch['data'];rows=[self.row(i,db) for i in d['row_ids']]
        totals={k:Decimal(0) for k in ['income','expense','matched','excluded','pending']};problems=[];source_cache={};used=self.usage(db)
        try:original,_=self.files.read(identifier,d['originals'][0],db)
        except (Conflict,Missing) as error:original={'error':str(error)};problems.append(str(error))
        for row in rows:
            data=row['data'];f=data['facts'];amount=Decimal(f['amount']);totals['expense' if outflow(f['direction']) else 'income']+=amount
            matches=self.matches(data);remaining=self.remaining(data)
            if data['status']=='excluded':totals['excluded']+=amount
            else:totals['matched']+=amount-remaining;totals['pending']+=remaining
            row['matching']={'matched':money(amount-remaining),'remaining':money(remaining),'allocations':deepcopy(matches),
                'draft_entry_ids':self.drafts(data)}
            try:
                self.source(row,db,source_cache)
                if not 0<=remaining<=amount:raise Conflict('本流水匹配金额不一致，请先核对。')
                for match in matches:
                    entry=self.finance.entry(match['entry_id'],db)
                    if self.finance.source(entry,db)!=match['source_fingerprint']:raise Conflict('关联收付款依据已变化，请重新核对。')
                    if used[entry['id']]>Decimal(entry['data']['facts']['amount']):raise Conflict('关联收付款的累计匹配超过原金额，请核对。')
                    for view in row['matching']['allocations']:
                        if view['id']==match['id']:
                            view['entry_reference']=entry['data']['facts']['reference'];view['entry_available']=money(Decimal(entry['data']['facts']['amount'])-used[entry['id']])
            except (Conflict,Missing,ValueError) as error:
                row['matching']['problem']=str(error)
                problems.append(f"第 {data['number']} 条：{error}")
            if data['status'] in {'pending','partial'} or (data['status']=='matched' and remaining):
                problems.append(f"第 {data['number']} 条：还有未核对流水或剩余金额，请继续匹配收付款。")
        fingerprint=digest([d['originals'],[(r['id'],r['version'],r['data']['status'],r['data'].get('match')) for r in rows]])
        return {'batch':batch,'original':original,'rows':rows,'totals':{k:money(v) for k,v in totals.items()},'problems':problems,
            'fingerprint':fingerprint,'closed_current':d['status']=='closed' and not problems and d.get('closing',{}).get('fingerprint')==fingerprint}

    def finish(self,identifier,b,actor,reopen=False):
        def mutate(row,db):
            self.batch(identifier,db);d=deepcopy(row['data'])
            event={'actor':actor,'at':now(),'note':b.note,'action':'reopen' if reopen else 'close'}
            if len(d['history'])>=2000:raise Conflict('本批次历史已达上限，请先核对。')
            if reopen:
                if d['status']!='closed':raise Conflict('本批次尚未结案。')
                d['status']='open'
            else:
                if d['status']!='open':raise Conflict('本批次已结案，请勿重复办理。')
                check=self.detail(identifier,db)
                if check['problems']:raise Conflict('仍有未处理或失效流水，请逐笔核对后再结案。')
                if check['fingerprint']!=b.check_fingerprint:raise Conflict('流水核对结果已变化，请刷新检查后再结案。')
                event.update(fingerprint=check['fingerprint'],totals=check['totals']);d.update(status='closed',closing=event)
            d['history'].append(event);return d
        with self.lock:return self.store.change(identifier,b.version,'bank.reopen' if reopen else 'bank.close',b.key,[b.model_dump(mode='json'),actor],mutate)
