"""Trusted stdlib-only allowance snapshot verifier. Never extracts or runs ZIP code.

The expected ZIP digest must come from the authenticated export response or an
independently trusted ledger, not the ZIP itself. This proves export-time facts,
not current live data, source authorship, statutory entitlement or HR approval.
"""
import argparse
from collections import Counter
from datetime import date
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path, PurePosixPath
import re
from uuid import UUID
from zipfile import BadZipFile, ZipFile

FORMAT = 'function-leave-balance-archive/1'
MAX_BYTES = 256 * 1024 * 1024


def require(value, message):
    if not value: raise ValueError(message)


def identity(value):
    require(isinstance(value,str) and str(UUID(value))==value, 'Invalid recorded identity.')
    return value


def digest(value):
    return sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def unique(pairs):
    result={}
    for key,value in pairs:
        require(key not in result,'Duplicate JSON property.')
        result[key]=value
    return result


def loads(raw):
    def invalid(value): raise ValueError('Nonfinite JSON number.')
    return json.loads(raw.decode('utf-8'),object_pairs_hook=unique,parse_constant=invalid)


def number(value):
    require(isinstance(value,str),'Days must be recorded as decimal text.')
    try:
        result=Decimal(value)
        require(result.is_finite() and result==result.quantize(Decimal('.01')), 'Invalid day precision.')
        return result
    except InvalidOperation as error: raise ValueError('Invalid recorded days.') from error


def text(value): return format(value,'.2f')


def reference(meta):
    return {key:meta[key] for key in ('id','filename','mime','size','sha256')}


def no_private_bytes(value):
    if isinstance(value,dict):
        require(not {'content_base64','password','api_key','access_token','private_materials'}&set(value),
                'Private data is outside this allowance snapshot.')
        for child in value.values(): no_private_bytes(child)
    elif isinstance(value,list):
        for child in value: no_private_bytes(child)


def _inspect(package, manifest):
    require(manifest['format']==FORMAT and manifest['domain']=='people' and manifest['mode'] in {'production','synthetic-only'}
        and manifest['snapshot_only'] is True and manifest['live_after_export_validated'] is False
        and manifest['professional_approval_verified'] is False,'Unsupported scope or approval claim.')
    identity(manifest['archive_id'])
    payload=loads(package.read('snapshot.json')); no_private_bytes(payload)
    row,person,check=payload['account'],payload['employee'],payload['inspection']
    identity(row['id']); identity(person['id'])
    data=row['data']
    require(row['kind']=='leave_balance_account' and type(row['version']) is int and row['version']>0
        and person['id']==data['employee_id'] and type(person['version']) is int and person['version']>0
        and check['record']==row and data['status'] in {'approved','closed'},'Account or employee snapshot differs.')
    require(date.fromisoformat(data['starts_on'])<=date.fromisoformat(data['ends_on']), 'Invalid account period.')
    require(check['issues']==[] and check['credit_problems']==[], 'Incomplete current evidence is not a current archive.')
    files=manifest['files']; allowed={'snapshot.json','README.txt'}

    def originals(owner, values, group):
        result={}
        for meta in values:
            identifier=identity(meta['id'])
            require(identifier not in result and 'error' not in meta, 'Repeated or unavailable original.')
            extension=PurePosixPath(meta['filename']).suffix.lower()
            if extension not in {'.txt','.csv','.pdf','.docx','.png','.jpg','.jpeg','.webp'}: extension='.bin'
            path='originals/'+group+'/'+identifier+extension
            indexed=files[path]
            require(indexed['role']==('leave-balance-original' if group=='allowance' else 'time-request-original')
                and indexed['owner_id']==owner and indexed['original_id']==identifier
                and indexed['filename']==meta['filename'] and indexed['size']==meta['size']
                and indexed['sha256']==meta['sha256'] and type(meta['size']) is int and meta['size']>0,
                'Original owner or fixed metadata differs.')
            allowed.add(path); result[identifier]=reference(meta)
        return result

    own=originals(row['id'],check['originals'],'allowance')
    require(set(own)==set(data['originals']), 'Missing or unrelated allowance original.')

    def proof(value):
        refs=value['evidence_ids']
        require(isinstance(refs,list) and refs and len(refs)==len(set(refs)) and set(refs)<=set(own)
            and value['employee_version']==person['version'] and value['original_snapshots']==[own[ref] for ref in refs]
            and isinstance(value['actor'],str) and value['actor'] and isinstance(value['reference'],str)
            and value['reference'] and isinstance(value['note'],str) and value['note'], 'Human evidence binding differs.')

    credits=data['credits']; require(credits and len({credit['id'] for credit in credits})==len(credits),'Invalid credit history.')
    require(credits[0]['kind']=='opening' and number(credits[0]['days'])==number(data['opening_days'])
        and number(data['opening_days'])>=0,'Initial approval differs from the proposed account.')
    for index,credit in enumerate(credits):
        identity(credit['id']); proof(data['credit_reviews'].get(credit['id'],credit))
        require(index==0 or credit['kind']=='adjustment' and number(credit['days'])!=0,'Invalid subsequent credit.')
    approved=sum((number(credit['days']) for credit in credits),Decimal('0'))
    used,reserved=Decimal('0'),Decimal('0')
    active={}
    for request_id,allocation in data['allocations'].items():
        identity(request_id)
        require(allocation['state'] in {'active','released'},'Invalid allocation state.')
        if allocation['state']!='active': continue
        proof(allocation); quantity=number(allocation['days'])
        require(quantity>0 and allocation['stage'] in {'used','reserved'},'Invalid allocated days.')
        if allocation['stage']=='used': used+=quantity
        else: reserved+=quantity
        active[request_id]=allocation
    excluded={}
    for request_id,item in data['exclusions'].items():
        identity(request_id); require(item['state'] in {'active','released'},'Invalid exclusion state.')
        if item['state']=='active': proof(item); excluded[request_id]=item
    require(not set(active)&set(excluded) and approved>=used+reserved, 'Incoherent or overdrawn dispositions.')
    facts=payload['source_facts']; require(len(facts)<=500,'Too many source snapshots.')
    require(len({fact['record']['id'] for fact in facts})==len(facts),'Repeated source snapshot.')
    source_map={entry['request_id']:entry for entry in check['sources']}
    require(len(source_map)==len(check['sources']) and set(source_map)=={fact['record']['id'] for fact in facts}
        and set(source_map)==set(active)|set(excluded), 'Missing or unclassified current source.')
    sources=[{'domain':'people','kind':row['kind'],'id':row['id'],'version':row['version']}]
    for fact in facts:
        source=fact['record']; identifier=identity(source['id']); source_data=source['data']; entry=source_map[identifier]
        require(source['kind']=='time_request' and type(source['version']) is int and source['version']>0
            and source_data['employee_id']==person['id'] and source_data['category']=='leave' and source_data['unit']=='days'
            and entry['source']==source and entry['source_version']==source['version'] and entry['problems']==[],
            'Current source belongs to another object or version.')
        current_originals=originals(source['id'],fact['originals'],'time/'+identifier)
        recorded_originals=source_data['originals']
        require(isinstance(recorded_originals,list) and len(recorded_originals)==len(set(recorded_originals))
            and set(current_originals)==set(recorded_originals),'Missing or unrelated native source original.')
        fingerprint=digest({'record':source,'originals':[reference(meta) for meta in fact['originals']],'policy':fact['policy']})
        require(entry['source_fingerprint']==fingerprint, 'Current source evidence fingerprint differs.')
        source_days=number(source_data.get('actual_quantity',source_data['quantity']) if source_data['status']=='recorded' else source_data['quantity'])
        require(source_days>0 and number(entry['quantity'])==source_days, 'Current source quantity differs.')
        item=active.get(identifier) or excluded[identifier]
        require(item['source_version']==source['version'] and item['source_fingerprint']==fingerprint
            and item['source_snapshot']==source, 'Disposition is bound to stale source facts.')
        if identifier in active:
            expected_stage={'approved':'reserved','recorded':'used'}.get(source_data['status'])
            require(entry['disposition']=='assigned' and item['stage']==expected_stage
                and data['starts_on']<=item['starts_on']<=item['ends_on']<=data['ends_on']
                and source_data['starts_on']<=item['starts_on']<=item['ends_on']<=source_data['ends_on'],
                'Allocation stage or explicit period fragment differs.')
            global_entries=entry['global_allocations']
            require(len({value['account_id'] for value in global_entries})==len(global_entries), 'Repeated global allocation.')
            for value in global_entries:
                identity(value['account_id']); require(value['allocation']['state']=='active'
                    and number(value['allocation']['days'])>0, 'Invalid global allocation.')
            require(sum((number(value['allocation']['days']) for value in global_entries),Decimal('0'))<=source_days
                and [value['allocation'] for value in global_entries if value['account_id']==row['id']]==[item],
                'Cross-account ceiling or own allocation differs.')
        else: require(entry['disposition']=='excluded','Exclusion must not consume days.')
        sources.append({'domain':'people','kind':source['kind'],'id':identifier,'version':source['version']})
    balance={'approved_days':text(approved),'used_days':text(used),'reserved_days':text(reserved),
        'ledger_remaining_days':text(approved-used),'remaining_days':text(approved-used),
        'available_days':text(approved-used-reserved),'verified':True}
    require(check['balance']==balance, 'Reported balance differs from decimal recomputation.')
    basis={'account':{name:data[name] for name in ('code','employee_id','label','normalized_label','starts_on','ends_on','opening_days')},
        'credits':data['credits'],'credit_reviews':data['credit_reviews'],'allocations':data['allocations'],
        'exclusions':data['exclusions'],'employee':person,'sources':check['sources'],'issues':[]}
    fingerprint=digest(basis)
    require(check['fingerprint']==fingerprint,'Current account basis differs.')
    reconciled=isinstance(data['reconciliation'],dict) and data['reconciliation'].get('fingerprint')==fingerprint
    closed=data['status']=='closed' and isinstance(data['close_review'],dict) and data['close_review'].get('fingerprint')==fingerprint
    require(check['reconciliation_current'] is reconciled and check['close_review_current'] is closed
        and manifest['closed_current'] is closed and (data['status']!='closed' or closed), 'Stale close or reconciliation claimed current.')
    if closed: require(reserved==0 and reconciled,'Closed account retains unresolved occupation.')
    events=payload['events']
    require([event['version'] for event in events]==list(range(1,row['version']+1))
        and all(event['object_id']==row['id'] and digest(['people',event['object_id'],event['action'],event['version'],event['at'],event['previous']])==event['digest'] for event in events),
        'Account commit history differs.')
    require(files['snapshot.json']['role']=='leave-balance-snapshot' and files['README.txt']['role']=='instructions'
        and set(files)==allowed and Counter(digest(value) for value in manifest['sources'])==Counter(digest(value) for value in sources),
        'Unrelated archive member or source relationship.')
    return {'result':'PASS','account_id':row['id'],'available_days':balance['available_days'],
        'reconciliation_current':reconciled,'closed_current':closed,'sources':len(facts),'originals':len(allowed)-2,
        'live_after_export_validated':False,'professional_approval_verified':False,'snapshot_only':True}


def verify_bytes(raw, expected_sha256):
    require(isinstance(raw,bytes) and len(raw)<=MAX_BYTES+10*1024*1024,'Archive size exceeds the bound.')
    require(isinstance(expected_sha256,str) and re.fullmatch('[a-f0-9]{64}',expected_sha256)
        and sha256(raw).hexdigest()==expected_sha256,'Independent export digest differs or is missing.')
    try:
        with ZipFile(BytesIO(raw)) as package:
            infos=package.infolist(); names=[info.filename for info in infos]
            require(len(infos)<=5001 and len(names)==len(set(names)) and sum(info.file_size for info in infos)<=MAX_BYTES,
                'Repeated member or archive expansion exceeds the bound.')
            for info in infos:
                name=info.filename
                require(name and not PurePosixPath(name).is_absolute() and all(part not in {'','.','..'} for part in name.split('/'))
                    and '\\' not in name and ':' not in name and not info.is_dir() and not info.flag_bits&1
                    and (info.external_attr>>16)&0o170000!=0o120000,'Unsafe ZIP member.')
            manifest=loads(package.read('manifest.json'))
            require(set(manifest['files'])==set(names)-{'manifest.json'},'Manifest member coverage differs.')
            for name,meta in manifest['files'].items():
                content=package.read(name)
                require(type(meta['size']) is int and len(content)==meta['size'] and sha256(content).hexdigest()==meta['sha256'],
                    'Archived bytes differ.')
            return _inspect(package,manifest)
    except (BadZipFile,KeyError,TypeError,AttributeError,UnicodeError,OverflowError) as error:
        raise ValueError('Malformed allowance archive.') from error


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive',type=Path)
    parser.add_argument('--expected-sha256',required=True,help='Trusted digest obtained outside the ZIP.')
    args=parser.parse_args()
    try:
        require(args.archive.stat().st_size<=MAX_BYTES+10*1024*1024,'Archive exceeds the bound.')
        print(json.dumps(verify_bytes(args.archive.read_bytes(),args.expected_sha256),ensure_ascii=False)); return 0
    except (ValueError,OSError):
        print(json.dumps({'result':'FAIL','reason':'Archive or trusted export digest failed verification.'})); return 1


if __name__=='__main__': raise SystemExit(main())
