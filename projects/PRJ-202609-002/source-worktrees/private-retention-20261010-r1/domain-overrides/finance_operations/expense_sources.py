"""Declared non-invoice expense identities and evidence-bound owner review.

These are owner-declared business facts, not proof of authenticity or tax advice.
An attachment shared between claims is only a candidate, never certain identity.
"""
from collections import defaultdict
from copy import deepcopy
from decimal import Decimal
from pathlib import PurePosixPath
from core.store import Conflict, Store
from .service import digest, money

MAX_CLAIMS=5000
MAX_CANDIDATES=200
MAX_RECORD_BYTES=2*1024*1024
MAX_CONTEXT_BYTES=64*1024*1024

def norm(v):return ''.join(v.split()).casefold()
def claimant(f):return [f['claimant_kind'],f.get('employee_id') or norm(f['claimant'])]
def identity(f,line):
    ref=line.get('source_reference','')
    # A changed recipient cannot create extra capacity for one merchant source.
    return digest([norm(line['merchant']),norm(ref)]) if ref and not line['receipt_id'] else None
def structured(f):return any(identity(f,line) for line in f['lines'])
def rows(owner,db):
    # SQL gates large records before Python materializes JSON. Do not silently
    # omit unreadable or excess candidates and report the remainder as complete.
    bound=db.execute("SELECT count(*) AS count,COALESCE(sum(length(CAST(data AS BLOB))),0) AS bytes FROM records WHERE kind='reimbursement'").fetchone()
    if bound['count']>MAX_CLAIMS or bound['bytes']>MAX_CONTEXT_BYTES:raise Conflict('报销跨单依据超出安全读取容量，请保留记录并分批核对。')
    found=db.execute("SELECT id,kind,version,dedupe,CASE WHEN length(CAST(data AS BLOB))<=? THEN data ELSE NULL END AS data FROM records WHERE kind='reimbursement' LIMIT ?",(MAX_RECORD_BYTES,MAX_CLAIMS+1)).fetchall()
    if len(found)>MAX_CLAIMS:raise Conflict('报销跨单核对数量已达上限，请保留原单并联系维护人员分批核对。')
    if any(r['data'] is None for r in found):raise Conflict('报销来源记录超出安全读取范围，请保留记录并核对。')
    return [Store.row(r) for r in found]
def amount(row,line):
    d=row['data'];values={x['key']:x['amount'] for x in d['approval']['amounts']} if d.get('approval') else d.get('reserved_amounts',{})
    return Decimal(values.get(line['key'],line['amount']))

def capacity(owner,f,db,exclude=None,amounts=None):
    groups={};requested=defaultdict(lambda:Decimal(0))
    for line in f['lines']:
        sid=identity(f,line)
        if not sid:continue
        basis=[line['expense_on'],money(line['source_amount']),f['currency']]
        if sid in groups and groups[sid]!=basis:raise Conflict('同一商家费用来源编号的日期、币种或整笔金额不一致，请核对来源而非另作两笔。')
        groups[sid]=basis;requested[sid]+=Decimal((amounts or {}).get(line['key'],line['amount']))
    if not groups:return
    used=defaultdict(lambda:Decimal(0))
    for row in rows(owner,db):
        if row['id']==exclude or row['data']['status']=='cancelled':continue
        other=row['data']['facts']
        for line in other['lines']:
            sid=identity(other,line)
            if sid not in groups:continue
            basis=[line['expense_on'],money(line['source_amount']),other['currency']]
            if basis!=groups[sid]:raise Conflict('同一商家费用来源编号已有不同日期、币种或整笔金额，请核对原报销来源。')
            used[sid]+=amount(row,line)
    for sid,total in requested.items():
        if used[sid]+total>Decimal(groups[sid][1]):raise Conflict('无票费用同一来源可报销金额不足，跨单或同单拆分不得超过整笔费用；核对意见不能豁免此上限。')

def proof(owner,row,db,budget):
    originals=row['data'].get('originals',[])
    if len(originals)>160 or len(set(originals))!=len(originals):raise Conflict('报销来源原件引用超出范围或重复，请核对。')
    # Actual RecordEvidence.read checks ownership, bounded bytes and digest.
    result=[]
    for ref in sorted(originals):
        # Gate declared size before fetching base64. Actual read independently
        # verifies digest/size/owner and cannot turn corrupt metadata into proof.
        size=db.execute("SELECT json_extract(data,'$.size') FROM records WHERE id=? AND kind=?",(ref,owner.files.kind)).fetchone()
        if not size or type(size[0]) is not int or not 0<size[0]<=MAX_CONTEXT_BYTES-budget[0]:raise Conflict('费用来源原件超出本次核对容量或不可读，请保留原件并分批核对。')
        budget[0]+=size[0]
        meta,_=owner.files.read(row['id'],ref,db)
        result.append({k:meta[k] for k in ('id','owner_id','filename','size','sha256')})
    return result
def cost(f,line):
    return [claimant(f),norm(line['merchant']),line['expense_on'],norm(line['description']),money(line['amount']),f['currency']]
def check(owner,row,db):
    f=row['data']['facts'];budget=[0];ownproof=proof(owner,row,db,budget);result=[]
    for other in rows(owner,db):
        if other['id']==row['id'] or other['data']['status']=='cancelled':continue
        of=other['data']['facts'];pairs=[]
        for line in f['lines']:
            if line['receipt_id']:continue
            for ol in of['lines']:
                if ol['receipt_id']:continue
                sid=identity(f,line);same=bool(sid and sid==identity(of,ol))
                if same or cost(f,line)==cost(of,ol):pairs.append((line,ol,same))
        if not pairs:continue
        otherproof=proof(owner,other,db,budget)
        shared={p['sha256'] for p in ownproof}&{p['sha256'] for p in otherproof}
        for line,ol,same in pairs:
            if not same and not shared:continue
            classification='same_source_split' if same else 'suspected'
            def facts_snapshot(facts,item):
                return {k:deepcopy(facts[k]) for k in ('claimant_kind','claimant','employee_id','currency')}|{'line':deepcopy(item)}
            basis={'owner_id':row['id'],'own':facts_snapshot(f,line),'own_originals':ownproof,
                'other_claim_id':other['id'],'other':facts_snapshot(of,ol),'other_originals':otherproof,'other_amount':money(amount(other,ol))}
            result.append({'line_key':line['key'],'other_claim_id':other['id'],'other_code':of['code'],
                'other_line_key':ol['key'],'other_version':other['version'],'classification':classification,
                'source_reference':line.get('source_reference',''),'source_identity':identity(f,line),
                'source_amount':line.get('source_amount'),'other_amount':money(amount(other,ol)),
                'shared_proof_sha256':sorted(shared),'basis':basis,'candidate_fingerprint':digest(basis)})
            if len(result)>MAX_CANDIDATES:raise Conflict('疑似费用候选超出核对容量，请保留原单并分批核对。')
    result.sort(key=lambda c:(c['line_key'],c['other_claim_id'],c['other_line_key']))
    # Other claim version is informative; payment/history changes alone are not
    # expense basis changes. Proof, facts and retained occupation are bound.
    fingerprint=digest([f,ownproof,[{k:v for k,v in c.items() if k!='other_version'} for c in result]])
    review=row['data'].get('duplicate_review');current=bool(review and review['duplicate_fingerprint']==fingerprint)
    required=structured(f) and bool(result)
    return {'format':'reimbursement-duplicate-check/1','fingerprint':fingerprint,'candidates':result,
        'status':'reviewed' if current else 'pending' if result else 'clear',
        'review_required':bool(required),'current_review':review if current else None,
        'warnings':['存在跨报销单疑似同一费用，请本人对照原始费用来源核对；共享附件或同金额日期不证明重复。'] if any(c['classification']=='suspected' for c in result) else []}

def decisions(check,values):
    expected={(c['line_key'],c['other_claim_id'],c['other_line_key']):c for c in check['candidates']}
    actual={}
    for v in values:
        key=(v['line_key'],v['other_claim_id'],v['other_line_key'])
        if key in actual or key not in expected:raise Conflict('费用核对对象重复或不在当前候选中，请重新读取。')
        c=expected[key]
        if v['candidate_fingerprint']!=c['candidate_fingerprint']:raise Conflict('另一报销费用或依据已变化，请重新核对，不沿用旧意见。')
        if (v['conclusion']=='same_source_split')!=(c['classification']=='same_source_split'):
            raise Conflict('已声明同一费用来源只能按合法拆分核对，不能用不同费用意见豁免额度；疑似项请核对为不同真实费用或退回更正。')
        actual[key]=v
    if set(actual)!=set(expected):raise Conflict('请逐项核对全部当前费用候选，不要遗漏。')
    return list(actual.values())

def archive_relations(row,check):
    relations=[]
    if check:
        relations.extend({'relation':'current-candidate','candidate':deepcopy(c)} for c in check['candidates'])
    for i,event in enumerate(row['data']['history']):
        if event['action']=='review-duplicates':
            relations.extend({'relation':'review-history','history_index':i,'candidate':deepcopy(c)} for c in event['candidates'])
    return relations

def graph(owner,row,db,check,prefix=''):
    dc=check['duplicate_check']
    relations=archive_relations(row,dc)
    if not structured(row['data']['facts']) and not relations and not row['data'].get('duplicate_review'):return None,[]
    if len(relations)>2000:raise Conflict('费用核对历史超过单包范围，请保留原件并分包归档。')
    refs={};raws=[];total=0
    own_originals=proof(owner,row,db,[0])
    selected=[(row['id'],p) for p in own_originals]
    for relation in relations:
        c=relation['candidate'];basis=c['basis']
        if basis['owner_id']!=row['id'] or basis['other_claim_id']==row['id']:raise Conflict('费用来源核对关系异常，请保留记录并核对。')
        for side in ('own','other'):
            owner_id=basis['owner_id'] if side=='own' else basis['other_claim_id']
            selected.extend((owner_id,p) for p in basis[side+'_originals'])
    for owner_id,saved in selected:
                token=(owner_id,saved['id'])
                if token in refs:
                    if any(refs[token][k]!=saved[k] for k in saved):raise Conflict('费用来源原件历史引用冲突，请核对。')
                    continue
                meta,raw=owner.files.read(owner_id,saved['id'],db)
                if any(meta[k]!=saved[k] for k in saved):raise Conflict('费用核对历史原件已变化或不可读，请保留原记录并核对。')
                path=prefix+'expense-originals/'+owner_id+'/'+saved['id']+PurePosixPath(meta['filename']).suffix.lower()
                item={**saved,'path':path}
                total+=len(raw)
                if total>MAX_CONTEXT_BYTES:raise Conflict('费用核对原件超过单包容量，请分包归档。')
                refs[token]=item;raws.append((path,raw,item))
    value={'format':'reimbursement-expense-sources/1','owner_id':row['id'],'duplicate_check':deepcopy(dc),
        'relations':relations,'originals':list(refs.values()),'own_originals':own_originals,'declared_sources':[
            {'line_key':l['key'],'source_identity':identity(row['data']['facts'],l),'source_reference':l['source_reference'],'source_amount':l['source_amount']}
            for l in row['data']['facts']['lines'] if identity(row['data']['facts'],l)],
        'source_authenticity_verified':False,'professional_approval_verified':False}
    return value,raws
