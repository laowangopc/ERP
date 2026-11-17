"""Standard-library, read-only bank ZIP consistency checker; never extracts files.

Preserved CSV facts and recorded integrity/relationships are checked. This is not a digital signature,
bank balance, evidence authenticity, professional approval or current status.
"""
import argparse, csv, json, re
from datetime import date
from decimal import Decimal
from hashlib import sha256
from io import BytesIO, StringIO
from pathlib import Path, PurePosixPath, PureWindowsPath
from uuid import UUID, uuid5, NAMESPACE_URL
from zipfile import ZipFile, BadZipFile

MAX_BYTES = 256*1024*1024
MAX_FILES = 5001


def encoded(value): return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'))
def digest(value): return sha256(encoded(value).encode('utf-8')).hexdigest()
def fail(): raise ValueError('Bank archive evidence or relationships are inconsistent.')
def pairs(items):
    result = {}
    for k,v in items:
        if k in result: fail()
        result[k] = v
    return result
def parse(raw): return json.loads(raw.decode('utf-8'), object_pairs_hook=pairs, parse_constant=lambda _:fail())
def identifier(value):
    if not isinstance(value,str) or str(UUID(value)) != value: fail()
    return value
def amount(value):
    if not isinstance(value,str) or not re.fullmatch(r'(?:0|[1-9][0-9]{0,15})\.[0-9]{2}',value): fail()
    return Decimal(value)
def money(value): return format(value,'.2f')
def matches(data):
    value = data.get('match')
    if not value: return []
    result = []
    for item in value.get('allocations',[value]):
        result.append({**item,'amount':item.get('amount',data['facts']['amount']),
            'id':item.get('id',str(uuid5(NAMESPACE_URL,f"bank:{data['import_id']}:{data['number']}:{item['entry_id']}")))})
    return result


def statement_facts(raw, data):
    """Reproduce archive/1's declared import contract using only the stdlib.

    Logical CSV records, not physical lines, determine `number`. This does not
    apply a changing "today" or access accounts: an archive is historical.
    """
    filename=data['filename'];encoding=data['encoding'];account=data['account'];mapping=data['mapping']
    if (not isinstance(filename,str) or not 1<=len(filename)<=160 or PureWindowsPath(filename).suffix.lower()!='.csv'
        or re.search(r'[<>:"/\\|?*\x00-\x1f\x7f]',filename) or filename.startswith('.') or filename.endswith('.')
        or PureWindowsPath(filename).is_reserved() or encoding not in {'utf-8-sig','gb18030'}
        or not isinstance(account,str) or not 2<=len(account)<=80 or not 0<len(raw)<=256*1024): fail()
    text=raw.decode(encoding)
    if any(ord(c)<32 and c not in '\n\r\t' for c in text): fail()
    reader=csv.reader(StringIO(text,newline=''),strict=True)
    headers=[h.strip() for h in next(reader,[])]
    if (not headers or len(headers)>40 or any(not h or len(h)>100 for h in headers)
        or len(set(headers))!=len(headers)): fail()
    fields={'occurred_on','reference','party','amount','direction','income','expense','purpose','currency'}
    if (not isinstance(mapping,dict) or not all(isinstance(v,str) for v in mapping.values())
        or not {'occurred_on','reference','party'}<=mapping.keys() or not mapping.keys()<=fields
        or not set(mapping.values())<=set(headers) or len(set(mapping.values()))!=len(mapping)
        or not (({'amount','direction'}<=mapping.keys() and not {'income','expense'}&mapping.keys())
            or ({'income','expense'}<=mapping.keys() and not {'amount','direction'}&mapping.keys()))): fail()
    snapshot=data.get('account_snapshot')
    account_id=identifier(snapshot['id']) if snapshot is not None else None
    def decimal(value):
        if not re.fullmatch(r'(?:\d{1,12}|\d{1,3}(?:,\d{3}){1,3})(?:\.\d{1,2})?',value): fail()
        return Decimal(value.replace(',',''))
    facts=[];seen=set()
    for values in reader:
        if len(facts)>=500 or len(values)!=len(headers): fail()
        source=dict(zip(headers,values));f={k:source[v].strip() for k,v in mapping.items()}
        ref=f['reference'];party=f['party']
        if not 2<=len(ref)<=120 or not 2<=len(party)<=160: fail()
        if not re.fullmatch(r'\d{4}[-/]\d{2}[-/]\d{2}|\d{8}',f['occurred_on']): fail()
        occurred=date.fromisoformat(f['occurred_on'].replace('/','-'))
        if f.get('currency','CNY') not in {'CNY','人民币','RMB'} or len(f.get('purpose',''))>500: fail()
        if 'amount' in f:
            total=decimal(f['amount']);direction=f['direction']
            if direction in {'支出','付款','借','payment','out'}:direction='payment'
            elif direction in {'收入','收款','贷','receipt','in'}:direction='receipt'
            else:fail()
        else:
            income=decimal(f['income'] or '0');expense=decimal(f['expense'] or '0')
            if bool(income)==bool(expense): fail()
            direction='receipt' if income else 'payment';total=income or expense
        if total<=0: fail()
        row={'account':account,'reference':ref,'party':party,'occurred_on':occurred.isoformat(),
             'direction':direction,'amount':money(total),'currency':'CNY','purpose':f.get('purpose','')}
        if account_id is not None:row['account_id']=account_id
        identity=(account.casefold(),ref.casefold())
        if identity in seen: fail()
        seen.add(identity);facts.append(row)
    if not facts: fail()
    return facts


def verify_csv_sources(package, records, original_paths, root):
    """Check each source once, including partial historical evidence graphs."""
    imports={rid:r for rid,r in records.items() if r['kind']=='bank_import'}
    bank_rows={rid:r for rid,r in records.items() if r['kind']=='bank_row'}
    grouped={rid:[] for rid in imports}
    for row in bank_rows.values():
        source=row['data']['import_id']
        if source not in imports: fail()
        grouped[source].append(row)
    for rid,batch in imports.items():
        data=batch['data'];ref=data['originals'][0];original=records[ref]
        if original['data']['filename']!=data['filename'] or original['data']['mime']!='text/csv': fail()
        facts=statement_facts(package.read(original_paths[ref]),data)
        row_ids=data['row_ids'];duplicates=data.get('duplicate_ids',[])
        if (not isinstance(row_ids,list) or len(row_ids)!=len(facts) or len(row_ids)!=len(set(row_ids))
            or not isinstance(duplicates,list) or len(duplicates)!=len(set(duplicates)) or not set(duplicates)<=set(row_ids)): fail()
        for value in row_ids:identifier(value)
        for row in grouped[rid]:
            number=row['data']['number']
            if (type(number) is not int or not 2<=number<=len(facts)+1 or row_ids[number-2]!=row['id']
                or row['data']['facts']!=facts[number-2]): fail()
        if rid==root['id']:
            expected_duplicates=[]
            for index,row_id in enumerate(row_ids):
                row=bank_rows[row_id]
                if row['data']['facts']!=facts[index]: fail()
                if row['data']['import_id']!=rid:expected_duplicates.append(row_id)
            if duplicates!=expected_duplicates: fail()


def inspect(package):
    entries = package.infolist(); names = [e.filename for e in entries]
    if not names or len(names)>MAX_FILES or len({n.casefold() for n in names}) != len(names): fail()
    if sum(e.file_size for e in entries)>MAX_BYTES+2*1024*1024: fail()
    for e in entries:
        n = e.filename
        if (not n or PurePosixPath(n).is_absolute() or any(p in {'','.','..'} for p in n.split('/'))
            or '\\' in n or ':' in n or e.flag_bits&1 or (e.external_attr>>16)&0o170000 == 0o120000): fail()
    if 'manifest.json' not in names or package.getinfo('manifest.json').file_size>2*1024*1024: fail()
    manifest = parse(package.read('manifest.json'))
    if manifest['format'] != 'function-bank-reconciliation-archive/1' or manifest['closed_at_export'] is not True: fail()
    if set(names)-{'manifest.json'} != set(manifest['files']): fail()
    records = {}; expected_names = set()
    for n,meta in manifest['files'].items():
        if type(meta['size']) is not int or meta['size'] < 0 or package.getinfo(n).file_size != meta['size']: fail()
        if not isinstance(meta['sha256'],str) or not re.fullmatch('[0-9a-f]{64}',meta['sha256']): fail()
        hasher = sha256()
        with package.open(n) as stream:
            while chunk := stream.read(1024*1024): hasher.update(chunk)
        if hasher.hexdigest() != meta['sha256']: fail()
        if n.endswith('/record.json'):
            r = parse(package.read(n)); rid = identifier(r['id']); kind = r['kind']
            if rid in records or type(r['version']) is not int or r['version']<1: fail()
            if kind in {'cash_entry','bank_row','bank_import'}:
                prefix = 'finance/'+kind+'/'+rid
            elif kind in {'cash_entry_original','bank_import_original'}:
                owner = identifier(r['data']['owner_id'])
                prefix = 'finance/'+kind.removesuffix('_original')+'/'+owner+'/originals/'+rid
            else: fail()
            if n != prefix+'/record.json' or meta['role'] != kind+'-record': fail()
            events_path = prefix+'/events.json'
            if manifest['files'][events_path]['role'] != kind+'-events': fail()
            events = parse(package.read(events_path))
            if not isinstance(events,list) or any(e['object_id']!=rid for e in events): fail()
            records[rid] = r; expected_names.update({n,events_path})

    original_paths={}
    for rid,r in records.items():
        data = r['data']; kind = r['kind']
        if 'content_base64' in data: fail()
        if kind.endswith('_original'):
            owner = data['owner_id']; owner_kind = kind.removesuffix('_original')
            if owner not in records or records[owner]['kind'] != owner_kind: fail()
            prefix = 'finance/'+owner_kind+'/'+owner+'/originals/'+rid
            raw_names = [n for n in names if n.startswith(prefix+'.')]
            if len(raw_names)!=1: fail()
            n = raw_names[0]; meta = manifest['files'][n]
            if (meta['role']!=owner_kind+'-original' or meta['owner_id']!=owner or meta['original_id']!=rid
                or meta['size']!=data['size'] or meta['sha256']!=data['sha256']): fail()
            expected_names.add(n)
            if kind=='bank_import_original':original_paths[rid]=n
        elif kind in {'cash_entry','bank_import'}:
            originals = data['originals']
            if not originals or len(originals)!=len(set(originals)): fail()
            for ref in originals:
                if records[ref]['kind'] != kind+'_original' or records[ref]['data']['owner_id'] != rid: fail()

    root_id = identifier(manifest['bank_import']['id']); root = records[root_id]
    if (root['kind']!='bank_import' or root['version'] != manifest['bank_import']['version']
        or root['data']['status']!='closed'): fail()
    check_path = 'finance/bank_import/'+root_id+'/check.json'
    if manifest['files'][check_path]['role']!='bank-reconciliation-check': fail()
    check = parse(package.read(check_path)); expected_names.add(check_path)
    if set(manifest['files']) != expected_names or check['batch'] != root or check['closed_current'] is not True or check['problems']: fail()
    source = {'kind':'bank_import','id':root_id,'version':root['version'],'relation':'current-batch'}
    if manifest['sources'] != [source]: fail()
    row_ids = root['data']['row_ids']
    if not row_ids or len(row_ids)!=len(set(row_ids)) or [r['id'] for r in check['rows']]!=row_ids: fail()
    verify_csv_sources(package,records,original_paths,root)
    totals = {k:Decimal(0) for k in ('income','expense','matched','excluded','pending')}
    usage = {}
    for r in records.values():
        if r['kind']=='bank_row':
            for match in matches(r['data']):
                entry_id = identifier(match['entry_id'])
                used = amount(match['amount'])
                if used<=0: fail()
                usage[entry_id] = usage.get(entry_id,Decimal(0))+used
    fingerprint_rows = []
    for view in check['rows']:
        r = records[view['id']]; data = r['data']; facts = data['facts']
        if r['kind']!='bank_row' or {k:v for k,v in view.items() if k!='matching'} != r: fail()
        origin = records[data['import_id']]
        if origin['kind']!='bank_import' or r['id'] not in origin['data']['row_ids']: fail()
        total = amount(facts['amount'])
        if total<=0 or facts['currency']!='CNY' or facts['direction'] not in {'receipt','payment'}: fail()
        totals['expense' if facts['direction']=='payment' else 'income'] += total
        allocations = matches(data); matched = sum((amount(m['amount']) for m in allocations),Decimal(0))
        matching = view['matching']
        if (matching.get('problem') or amount(matching['matched'])!=matched
            or amount(matching['remaining'])!=total-matched): fail()
        if data['status']=='excluded':
            if allocations or not isinstance(data.get('excluded_reason'),str) or len(data['excluded_reason'])<2: fail()
            totals['excluded'] += total
        elif data['status']=='matched':
            if matched!=total or not allocations: fail()
            totals['matched'] += matched
        else: fail()
        if len(allocations)!=len({a['id'] for a in allocations}) or len(allocations)!=len(matching['allocations']): fail()
        for m,v in zip(allocations,matching['allocations']):
            entry = records[m['entry_id']]; d = entry['data']; f = d['facts']
            if entry['kind']!='cash_entry' or d['status']!='confirmed': fail()
            if digest([f,d['status'],d['confirmation'],d.get('originals',[])])!=m['source_fingerprint']: fail()
            if (facts['account'].casefold()!=f['account'].casefold() or facts['currency']!=f['currency']
                or (facts['direction']=='payment')!=(f['direction'] in {'payment','refund_out'})
                or usage[entry['id']]>amount(f['amount'])): fail()
            if any(v.get(k)!=value for k,value in m.items()): fail()
            if v['entry_reference']!=f['reference'] or amount(v['entry_available'])!=amount(f['amount'])-usage[entry['id']]: fail()
            if m.get('differences') and len(m.get('difference_reason',''))<2: fail()
        for ref in data.get('draft_entry_ids',[]) + ([data['draft_entry_id']] if data.get('draft_entry_id') else []):
            if records[ref]['kind']!='cash_entry': fail()
        fingerprint_rows.append((r['id'],r['version'],data['status'],data.get('match')))
    fingerprint = digest([root['data']['originals'],fingerprint_rows])
    closing = root['data']['closing']; formatted = {k:money(v) for k,v in totals.items()}
    if (fingerprint!=manifest['check_fingerprint'] or fingerprint!=check['fingerprint'] or fingerprint!=closing['fingerprint']
        or check['totals']!=formatted or closing['totals']!=formatted): fail()
    if not closing.get('actor') or not closing.get('note') or closing['action']!='close' or closing not in root['data']['history']: fail()
    original = check['original']; ref = records[original['id']]
    if ref['kind']!='bank_import_original' or ref['data']['owner_id']!=root_id or original['id']!=root['data']['originals'][0]:
        fail()
    return {'result':'PASS','archive_id':manifest['archive_id'],'bank_import_id':root_id,
        'bank_import_version':root['version'],'rows':len(row_ids),'files':len(manifest['files']),'totals':formatted,
        'warning':'Preserved CSV facts, recorded integrity and relationships only; not a signature, bank balance, source authenticity, professional approval or current status.'}


def verify_bytes(raw):
    if not isinstance(raw,bytes) or len(raw)>MAX_BYTES+10*1024*1024: fail()
    try:
        with ZipFile(BytesIO(raw)) as package: return inspect(package)
    except (BadZipFile, KeyError, TypeError, AttributeError, UnicodeError, json.JSONDecodeError, RuntimeError,
            RecursionError, OverflowError, csv.Error) as error:
        raise ValueError('Bank archive is incomplete or unreadable.') from error


def verify(path):
    p = Path(path)
    if p.stat().st_size>MAX_BYTES+10*1024*1024: fail()
    return verify_bytes(p.read_bytes())


if __name__=='__main__':
    parser = argparse.ArgumentParser(description='Verify closed bank reconciliation evidence without extraction.')
    parser.add_argument('archive',type=Path)
    try:
        print(json.dumps(verify(parser.parse_args().archive),ensure_ascii=True))
    except (ValueError,OSError) as error:
        print(json.dumps({'result':'FAIL','reason':str(error)},ensure_ascii=True)); raise SystemExit(1)
