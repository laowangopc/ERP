"""Trusted std-lib checker for declared expense identity, owner opinions and proofs.

Integrity/semantic linkage only: a modifiable ZIP and free text are not a signed
source, proof of actual expenditure, professional approval or tax acceptance.
"""
import json as _ex_json
from decimal import Decimal as _ex_Decimal
from hashlib import sha256 as _ex_sha256
from pathlib import PurePosixPath as _ex_Path
from uuid import UUID as _ex_UUID

def _ex_require(ok,message):
    if not ok:raise ValueError('Expense source: '+message)
def _ex_object(items):
    value={}
    for k,v in items:
        _ex_require(k not in value,'duplicate JSON field');value[k]=v
    return value
def _ex_load(raw):
    _ex_require(len(raw)<=15*1024*1024,'JSON exceeds bound')
    def invalid(value):raise ValueError('Expense source: invalid constant '+value)
    return _ex_json.loads(raw.decode('utf-8'),object_pairs_hook=_ex_object,parse_constant=invalid)
def _ex_digest(value):return _ex_sha256(_ex_json.dumps(value,ensure_ascii=False,allow_nan=False,sort_keys=True,separators=(',',':')).encode('utf-8')).hexdigest()
def _ex_norm(v):return ''.join(v.split()).casefold()
def _ex_money(value):
    _ex_require(isinstance(value,str) and len(value)<=18,'invalid money')
    x=_ex_Decimal(value);_ex_require(x.is_finite() and x>=0 and x==x.quantize(_ex_Decimal('.01')),'invalid cents');return x
def _ex_id(v):
    _ex_require(isinstance(v,str) and str(_ex_UUID(v))==v,'invalid identity');return v
def _ex_identity(f,line):
    ref=line.get('source_reference','')
    return _ex_digest([_ex_norm(line['merchant']),_ex_norm(ref)]) if ref and not line['receipt_id'] else None
def _ex_fact(f,line):return {k:f[k] for k in ('claimant_kind','claimant','employee_id','currency')}|{'line':line}
def _ex_cost(f):
    l=f['line'];return [[f['claimant_kind'],f['employee_id'] or _ex_norm(f['claimant'])],_ex_norm(l['merchant']),l['expense_on'],_ex_norm(l['description']),format(_ex_money(l['amount']),'.2f'),f['currency']]
def _ex_relations(row,dc):
    result=[{'relation':'current-candidate','candidate':c} for c in dc['candidates']]
    for i,h in enumerate(row['data']['history']):
        if h['action']=='review-duplicates':result.extend({'relation':'review-history','history_index':i,'candidate':c} for c in h['candidates'])
    return result

def _ex_graph(package,manifest,row,check,prefix,current):
    files=manifest['files'];dc=check.get('duplicate_check')
    declared=any(_ex_identity(row['data']['facts'],l) for l in row['data']['facts']['lines'])
    has_history=any(h['action']=='review-duplicates' for h in row['data']['history'])
    required=declared or bool(row['data'].get('duplicate_review')) or has_history or bool(dc and dc['candidates'])
    pointer=prefix+'expense-sources.json';present=pointer in files
    if not required:
        _ex_require(not present,'unrelated expense sidecar');return set()
    _ex_require(present and isinstance(dc,dict),'required expense graph removed')
    graph=_ex_load(package.read(pointer));allowed={pointer}
    _ex_require(set(graph)=={'format','owner_id','duplicate_check','relations','originals','own_originals','declared_sources','source_authenticity_verified','professional_approval_verified'},'graph schema differs')
    _ex_require(graph['format']=='reimbursement-expense-sources/1' and graph['owner_id']==row['id'] and graph['duplicate_check']==dc
        and graph['source_authenticity_verified'] is False and graph['professional_approval_verified'] is False,'graph owner/check differs')
    relations=_ex_relations(row,dc)
    _ex_require(len(relations)<=2000 and graph['relations']==relations,'current/history candidate linkage missing or unrelated')
    f=row['data']['facts'];ownlines={l['key']:l for l in f['lines']};allrefs={}
    own=graph['own_originals']
    _ex_require(len(own)<=160 and {p['id'] for p in own}==set(row['data']['originals']),'owner proof set differs')
    metas={}
    for meta in graph['originals']:
        oid,ref=_ex_id(meta['owner_id']),_ex_id(meta['id']);key=(oid,ref)
        _ex_require(key not in metas,'duplicate original reference')
        filename=meta['filename'];_ex_require(_ex_Path(filename).name==filename and '\\' not in filename,'unsafe filename')
        expected=prefix+'expense-originals/'+oid+'/'+ref+_ex_Path(filename).suffix.lower()
        _ex_require(meta['path']==expected and expected in files,'original path or reference missing')
        raw=package.read(expected)
        _ex_require(len(raw)==meta['size'] and _ex_sha256(raw).hexdigest()==meta['sha256'],'original hash/size differs')
        if 'role' in files[expected]:_ex_require(files[expected]['role']=='reimbursement-expense-original','wrong original role')
        metas[key]={k:meta[k] for k in ('id','owner_id','filename','size','sha256')};allowed.add(expected)
    refs=[]
    for p in own:
        _ex_require(p['owner_id']==row['id'],'owner original reverse reference');refs.append(p)
    for relation in relations:
        c=relation['candidate'];basis=c['basis'];other=_ex_id(c['other_claim_id'])
        _ex_require(other!=row['id'] and basis['owner_id']==row['id'] and basis['other_claim_id']==other,'self-loop or reverse claim link')
        _ex_require(c['candidate_fingerprint']==_ex_digest(basis),'candidate basis fingerprint differs')
        _ex_require(c['line_key']==basis['own']['line']['key'] and c['other_line_key']==basis['other']['line']['key'],'line reference differs')
        _ex_require(basis['own']['currency']==basis['other']['currency']=='CNY','currency differs')
        for side,oid in (('own',row['id']),('other',other)):
            original=basis[side+'_originals'];_ex_require(len(original)<=160,'proof references exceed bound')
            _ex_require(len({p['id'] for p in original})==len(original) and all(p['owner_id']==oid for p in original),'proof owner or duplicate differs')
            refs.extend(original)
        same=bool(_ex_identity(basis['own'],basis['own']['line']) and _ex_identity(basis['own'],basis['own']['line'])==_ex_identity(basis['other'],basis['other']['line']))
        shared=sorted({p['sha256'] for p in basis['own_originals']}&{p['sha256'] for p in basis['other_originals']})
        _ex_require(c['shared_proof_sha256']==shared and (c['classification']=='same_source_split' if same else c['classification']=='suspected' and bool(shared) and _ex_cost(basis['own'])==_ex_cost(basis['other'])),'classification unsupported by recorded basis')
        _ex_require(c['source_identity']==_ex_identity(basis['own'],basis['own']['line']) and c['source_reference']==basis['own']['line'].get('source_reference','')
            and c['source_amount']==basis['own']['line'].get('source_amount') and c['other_amount']==basis['other_amount'],'source summary differs')
        if relation['relation']=='current-candidate':
            _ex_require(c['line_key'] in ownlines and basis['own']==_ex_fact(f,ownlines[c['line_key']]) and basis['own_originals']==own,'current owner basis differs')
    for p in refs:
        key=(p['owner_id'],p['id']);_ex_require(key in metas and metas[key]==p,'missing historic proof snapshot');allrefs[key]=p
    _ex_require(set(allrefs)==set(metas),'unrelated original')
    actual_paths={n for n in files if n.startswith(prefix+'expense-originals/')}
    _ex_require(actual_paths==allowed-{pointer},'unexpected or removed expense original')
    for event in row['data']['history']:
        if event['action']!='review-duplicates':continue
        _ex_require(event['confirmed'] is True and event['actor'] and event['evidence_ids']
            and all((row['id'],ref) in metas for ref in event['evidence_ids']),'historic owner review lacks attributable originals')
        expected={(c['line_key'],c['other_claim_id'],c['other_line_key']):c for c in event['candidates']};supplied=set()
        for decision in event['decisions']:
            key=(decision['line_key'],decision['other_claim_id'],decision['other_line_key'])
            _ex_require(key in expected and key not in supplied,'historic owner decision object differs');supplied.add(key)
            c=expected[key]
            _ex_require(decision['candidate_fingerprint']==c['candidate_fingerprint'] and len(decision['reason'])>=10
                and (decision['conclusion']=='same_source_split')==(c['classification']=='same_source_split'),'historic owner decision cannot waive source cap')
        _ex_require(supplied==set(expected),'historic review is truncated')
    candidates=dc['candidates'];_ex_require(len(candidates)<=200,'candidate bound exceeded')
    fingerprint=_ex_digest([f,own,[{k:v for k,v in c.items() if k!='other_version'} for c in candidates]])
    _ex_require(dc['fingerprint']==fingerprint,'duplicate check fingerprint differs')
    review=row['data'].get('duplicate_review');expected_review=review if review and review['duplicate_fingerprint']==fingerprint else None
    _ex_require(dc['current_review']==expected_review and dc['review_required']==bool(declared and candidates),'review binding differs')
    if current and dc['review_required']:
        _ex_require(expected_review and review['confirmed'] is True,'required owner review is absent/stale')
        _ex_require((row['data'].get('approval') or {}).get('duplicate_review')==review,'current review is not the actual approval basis')
        # The recorded action has explicit owner identity and owned originals.
        _ex_require(review['actor'] and set(review['evidence_ids'])<=set(row['data']['originals']),'owner opinion evidence differs')
        expected={(c['line_key'],c['other_claim_id'],c['other_line_key']):c for c in candidates};supplied=set()
        for decision in review['decisions']:
            token=(decision['line_key'],decision['other_claim_id'],decision['other_line_key'])
            _ex_require(token in expected and token not in supplied,'owner decision object differs');supplied.add(token)
            c=expected[token]
            _ex_require(decision['candidate_fingerprint']==c['candidate_fingerprint'] and len(decision['reason'])>=10
                and (decision['conclusion']=='same_source_split')==(c['classification']=='same_source_split'),'owner opinion cannot waive source capacity')
        _ex_require(supplied==set(expected),'owner decision truncated')
    declared_sources=[{'line_key':l['key'],'source_identity':_ex_identity(f,l),'source_reference':l['source_reference'],'source_amount':l['source_amount']} for l in f['lines'] if _ex_identity(f,l)]
    _ex_require(graph['declared_sources']==declared_sources,'declared sources missing/different')
    groups={};totals={};seen=set()
    for l in f['lines']:
        sid=_ex_identity(f,l)
        if not sid:continue
        _ex_require(l['receipt_id'] is None and _ex_money(l['source_amount'])>=_ex_money(l['amount']),'invalid declared source amount')
        basis=[l['expense_on'],l['source_amount'],f['currency']]
        _ex_require(sid not in groups or groups[sid]==basis,'same source conflicting metadata');groups[sid]=basis
        approved={a['key']:a['amount'] for a in (row['data'].get('approval') or {}).get('amounts',[])}
        totals[sid]=totals.get(sid,_ex_Decimal(0))+_ex_money(approved.get(l['key'],l['amount']))
    for c in candidates:
        if c['classification']!='same_source_split':continue
        token=(c['other_claim_id'],c['other_line_key']);sid=c['source_identity'];b=c['basis']['other'];l=b['line']
        _ex_require(sid in groups and groups[sid]==[l['expense_on'],l['source_amount'],b['currency']],'counterpart source metadata conflicts')
        if token not in seen:totals[sid]+=_ex_money(c['other_amount']);seen.add(token)
    _ex_require(all(totals[sid]<=_ex_money(groups[sid][1]) for sid in totals),'declared source cap exceeded')
    return allowed

def verify_reimbursement_expense_scope(package,manifest,payload=None,native=False):
    if native:
        check=_ex_load(package.read('claim.json'));row=check['reimbursement']
        _ex_require(row['id']==manifest['claim_id'] and check['fingerprint']==manifest['fingerprint'] and row['data']['status']=='closed'
            and check['closed_current'] is True and not check['problems'],'native claim not current/closed')
        _ex_require(manifest['source_authenticity_verified'] is False and manifest['professional_approval_verified'] is False,'native archive claims unsupported authority')
        data=row['data'];active=[a for a in check['settlements'] if a['data']['status']=='active']
        fp=_ex_digest([data['facts'],data['sources'],data.get('approval'),data.get('originals'),[(a['id'],a['version']) for a in active],[]])
        _ex_require(check['fingerprint']==fp and data['closing']['fingerprint']==fp,'native closing basis differs')
        approved=sum((_ex_money(a['amount']) for a in data['approval']['amounts']),_ex_Decimal(0))
        net=sum((_ex_money(a['data']['amount'])*(1 if a['data']['direction']=='payment' else -1) for a in active),_ex_Decimal(0))
        _ex_require(net==approved and check['remaining']=='0.00','native settlement does not match approval')
        allowed={'claim.json'}|_ex_graph(package,manifest,row,check,'',True)
        def originals(owner,metadata=None):
            for ref in owner['data']['originals']:
                stem='originals/'+_ex_id(owner['id'])+'/'+_ex_id(ref)
                names=[n for n in manifest['files'] if n.startswith(stem+'.')]
                _ex_require(len(names)==1,'native referenced original is missing/aliased');allowed.add(names[0])
                if metadata:
                    meta=next(p for p in metadata if p['id']==ref);raw=package.read(names[0])
                    _ex_require(len(raw)==meta['size'] and _ex_sha256(raw).hexdigest()==meta['sha256'],'native owner original differs')
        originals(row,check['originals'])
        for ref in {a['data']['entry_id'] for a in check['settlements']}:
            pointer='payments/'+_ex_id(ref)+'.json';cash=_ex_load(package.read(pointer))
            _ex_require(cash['id']==ref and cash['kind']=='cash_entry','native payment owner differs');allowed.add(pointer);originals(cash)
        for ref in {s['id'] for s in data['sources'].values()}:
            stem='receipts/'+_ex_id(ref)
            names=[n for n in manifest['files'] if n.startswith(stem+'.')];_ex_require(len(names)==1,'native invoice original missing');allowed.add(names[0])
        _ex_require(allowed==set(manifest['files']),'unrelated native file')
        return allowed
    bindings=[({'kind':manifest['business']['kind'],'id':manifest['business']['id']},True)] if payload is None else [(payload['case']['data']['binding'],True)]
    if payload:
        bindings.extend((h['previous'],False) for h in payload['case']['data']['history'] if h['action']=='binding.updated' and h.get('previous'))
    allowed=set();seen=set()
    for binding,current in bindings:
        if binding['kind']!='reimbursement' or binding['id'] in seen:continue
        seen.add(binding['id']);prefix='finance/reimbursement/'+_ex_id(binding['id'])+'/'
        row=_ex_load(package.read(prefix+'record.json'));check=_ex_load(package.read(prefix+'check.json'))
        _ex_require(row==check['reimbursement'],'finance check owner differs')
        allowed.update(_ex_graph(package,manifest,row,check,prefix,current))
    _ex_require({n for n in manifest['files'] if n.endswith('/expense-sources.json') or '/expense-originals/' in n}==allowed,'unrelated expense graph file')
    return allowed
