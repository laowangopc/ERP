"""Trusted standalone stdlib inventory packet verifier. Never extracts or executes ZIP code."""
import argparse
from datetime import date, datetime
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import re
from uuid import UUID
from zipfile import ZipFile, BadZipFile

FORMAT = 'function-asset-inventory-archive/1'
RECORD_FORMAT = 'function-asset-inventory-record/1'
SCOPE = 'historical-native-inventory-and-direct-originals'
MAX_BYTES = 256 * 1024 * 1024
MAX_RECORD_BYTES = 16 * 1024 * 1024
MAX_FILES = 5000


def require(value, message):
    if not value:
        raise ValueError(message)


def identifier(value):
    try:
        valid=isinstance(value,str) and str(UUID(value))==value
    except (ValueError,TypeError,AttributeError):
        valid=False
    require(valid,'Noncanonical record identifier')
    return value


def text(value, limit=1000):
    require(isinstance(value, str) and 0 < len(value.strip()) <= limit, 'Missing or oversized text')


def day(value):
    require(isinstance(value, str) and date.fromisoformat(value).isoformat() == value, 'Invalid business date')
    return date.fromisoformat(value)


def instant(value):
    require(isinstance(value, str) and datetime.fromisoformat(value).tzinfo is not None, 'Invalid recorded instant')


def facts(value):
    require(isinstance(value, dict) and set(value) == {'status','employee_id','location','condition'}, 'Invalid inventory facts')
    require(value['status'] in {'available','loaned','repair','lost'} and value['condition'] in {'working','damaged','lost'}, 'Invalid historical asset state')
    require(isinstance(value['location'], str) and len(value['location']) <= 160, 'Invalid custody location')
    if value['employee_id'] is not None:
        identifier(value['employee_id'])
    require(value['status'] != 'loaned' or value['employee_id'] is not None, 'Missing historical custodian')


def evidence(value):
    require(isinstance(value, list) and 1 <= len(value) <= 10 and len(set(value)) == len(value), 'Missing or duplicate original reference')
    return [identifier(ref) for ref in value]


def original_path(owner, ref):
    return 'originals/' + identifier(owner) + '/' + identifier(ref) + '.bin'


def validate_record(record, checked_on):
    require(isinstance(record, dict) and set(record) == {'format','inventory','originals'}, 'Invalid inventory record envelope')
    require(record['format'] == RECORD_FORMAT, 'Wrong inventory record format')
    row = record['inventory']
    require(isinstance(row, dict) and set(row) == {'id','kind','version','data'} and row['kind'] == 'asset_inventory', 'Wrong native record kind')
    identifier(row['id'])
    data = row['data']
    require(isinstance(data, dict) and data.get('status') == 'closed', 'Inventory is not completed')
    for key in ('title','actor','finished_by','result'):
        text(data.get(key))
    day(data['due']); instant(data['at']); instant(data['finished_at'])
    history = data.get('history')
    require(isinstance(history, list) and len(history) == 1, 'Invalid native closure history')
    close = history[0]
    require(close.get('action') == 'close' and close.get('actor') == data['finished_by'] and close.get('note') == data['result'], 'Closure result or actor differs')
    instant(close['at'])
    items = data.get('items')
    require(isinstance(items, dict) and 1 <= len(items) <= 200, 'Invalid batch scope')
    needed = set(); total = 0
    for owner, item in items.items():
        identifier(owner); text(item.get('title')); text(item.get('code'), 160)
        facts(item['initial']); facts(item['final'])
        counts = item.get('counts')
        require(isinstance(counts, list) and counts and len(counts) <= 10000, 'Missing or oversized physical count history')
        total += len(counts); require(total <= 50000, 'Count history exceeds controlled packet scope')
        mismatch_indexes = [index for index, count in enumerate(counts) if count.get('mismatch') is True]
        for index, count in enumerate(counts):
            text(count.get('actor')); text(count.get('note')); instant(count['at'])
            require(day(count['occurred_on']) <= day(checked_on), 'Count date exceeds checked business day')
            facts(count['expected'])
            observed = count['observed']
            require(isinstance(observed, dict) and set(observed) == {'location','employee_id','condition'}, 'Invalid physical observation')
            require(observed['condition'] in {'working','damaged','missing'} and isinstance(observed['location'],str) and len(observed['location']) <= 160, 'Invalid observed condition or location')
            if observed['employee_id'] is not None: identifier(observed['employee_id'])
            require(observed['condition'] != 'missing' or (not observed['location'] and observed['employee_id'] is None), 'Missing asset cannot assert observed custody')
            require(observed['condition'] == 'missing' or bool(observed['location']), 'Observed asset has no location')
            mismatch = observed['condition'] == 'missing' or any(count['expected'][key] != value for key,value in observed.items())
            require(type(count['mismatch']) is bool and count['mismatch'] == mismatch, 'Discrepancy marker differs from facts')
            needed.update((owner,ref) for ref in evidence(count['evidence_ids']))
            resolution = count.get('resolution')
            if mismatch:
                if resolution is None and index == mismatch_indexes[-1]:
                    # Older native batches retained their final decision at item level.
                    # This supports that exact saved decision, never today's asset facts.
                    resolution = item.get('resolution')
                require(isinstance(resolution,dict) and resolution.get('status') == 'resolved', 'Historical discrepancy decision was not retained')
                identifier(resolution['id'])
                require(resolution.get('inventory_id') == row['id'] and resolution.get('expected') == count['expected'] and resolution.get('observed') == observed, 'Discrepancy decision belongs to different facts or batch')
                require(resolution.get('resolution') in {'working','damaged','lost'}, 'Invalid accepted discrepancy outcome')
                for key in ('actor','note','approval_reference'): text(resolution.get(key))
                instant(resolution['at']); facts(resolution['resolved_facts'])
                needed.update((owner,ref) for ref in evidence(resolution['evidence_ids']))
                following = counts[index+1]['expected'] if index+1 < len(counts) else item['final']
                require(resolution['resolved_facts'] == following, 'Following count or closure replaced the accepted decision')
            else:
                require(resolution is None, 'An unchanged count cannot invent a discrepancy decision')
        last = counts[-1]
        final_expected = (last.get('resolution') or item.get('resolution'))['resolved_facts'] if last['mismatch'] else last['expected']
        require(item['final'] == final_expected, 'Final inventory facts differ from the completed count')
        if mismatch_indexes:
            final_decision = counts[mismatch_indexes[-1]].get('resolution') or item.get('resolution')
            require(item.get('resolution') == final_decision, 'Final retained decision does not match the last discrepancy')
        else:
            require(item.get('resolution') is None, 'No discrepancy occurred for the retained decision')
    require(type(row['version']) is int and row['version'] == total + 2, 'Native inventory version differs from count and closure history')
    originals = record['originals']
    require(isinstance(originals,list) and len(originals) <= MAX_FILES-3, 'Invalid direct-original scope')
    actual = set(); ids = set()
    for original in originals:
        owner, ref = identifier(original['owner_id']), identifier(original['id'])
        require((owner,ref) not in actual and ref not in ids, 'Duplicate original ownership')
        actual.add((owner,ref)); ids.add(ref)
        require(original['path'] == original_path(owner,ref), 'Original path differs from ownership')
        require(type(original['size']) is int and 0 < original['size'] <= 8*1024*1024, 'Invalid original size')
        require(isinstance(original['sha256'],str) and re.fullmatch(r'[0-9a-f]{64}',original['sha256']), 'Invalid original digest')
        text(original['filename'],160);text(original['reason']);text(original['mime'],160);text(original['actor']);instant(original['at'])
        require('content_base64' not in original, 'Embedded original bytes exceed the declared graph')
    require(actual == needed, 'Missing, unrelated or foreign-owned original evidence')
    return row, originals


def sources(row, originals):
    return [{'domain':'admin','kind':'asset_inventory','id':row['id'],'version':row['version']}] + [
        {'domain':'admin','kind':'asset_original','id':item['id'],'owner_id':item['owner_id'],'sha256':item['sha256']}
        for item in originals]


def _unique(pairs):
    result={}
    for key,value in pairs:
        require(key not in result,'Duplicate JSON key'); result[key]=value
    return result


def _load(raw):
    return json.loads(raw.decode('utf-8'),object_pairs_hook=_unique,
        parse_constant=lambda value: (_ for _ in ()).throw(ValueError('Nonfinite JSON value')))


def verify(path):
    with ZipFile(path) as packet:
        infos=packet.infolist();names=[item.filename for item in infos]
        require(4 <= len(names) <= MAX_FILES and len(names) == len(set(names)), 'Invalid member count or duplicates')
        require(sum(item.file_size for item in infos) <= MAX_BYTES, 'Expanded packet exceeds bound')
        for info in infos:
            name=info.filename
            require(not info.is_dir() and not info.flag_bits&1 and ((info.external_attr>>16)&0o170000)!=0o120000, 'Directory, encrypted or linked member')
            require(not PurePosixPath(name).is_absolute() and ':' not in name and '\\' not in name and all(part not in {'','.','..'} for part in name.split('/')), 'Unsafe member path')
        manifest=_load(packet.read('manifest.json'))
        require(manifest.get('format')==FORMAT and manifest.get('scope')==SCOPE and manifest.get('domain')=='admin', 'Invalid packet boundary')
        require(manifest.get('mode') in {'real','synthetic-only'}, 'Invalid mode')
        for key,value in (('historical_only',True),('current_asset_validated',False),('professional_approval_verified',False),('source_authenticity_verified',False)):
            require(manifest.get(key) is value,'Unverified claim in packet header')
        day(manifest['checked_on']);identifier(manifest['archive_id']);instant(manifest['created_at'])
        files=manifest['files'];require(isinstance(files,dict) and set(files)==set(names)-{'manifest.json'},'Member inventory mismatch')
        for name,metadata in files.items():
            raw=packet.read(name)
            require(type(metadata.get('size')) is int and len(raw)==metadata['size'] and sha256(raw).hexdigest()==metadata.get('sha256'),'Member integrity differs')
        require(files['inventory/record.json']['size'] <= MAX_RECORD_BYTES,'Inventory JSON exceeds bound')
        record=_load(packet.read('inventory/record.json'));row,originals=validate_record(record,manifest['checked_on'])
        require(manifest['inventory']=={'id':row['id'],'version':row['version'],'status':'closed'} and type(manifest['asset_count']) is int and manifest['asset_count']==len(row['data']['items']),'Inventory header differs')
        require(manifest['sources']==sources(row,originals),'Source graph differs')
        require(set(files)=={'inventory/record.json','README.md','Verify-Archive.py',*[item['path'] for item in originals]},'Unrelated or missing members')
        require(files['inventory/record.json'].get('role')=='asset-inventory-record','Wrong inventory role')
        require(files['README.md'].get('role')=='instructions' and files['Verify-Archive.py'].get('role')=='verification-tool','Wrong supporting roles')
        for item in originals:
            metadata=files[item['path']]
            require(metadata.get('role')=='asset-inventory-original' and metadata.get('owner_id')==item['owner_id'] and metadata.get('id')==item['id'],'Original role or owner differs')
            require(metadata['size']==item['size'] and metadata['sha256']==item['sha256'],'Original metadata differs')
        return {'result':'PASS','inventory_id':row['id'],'inventory_version':row['version'],'assets':len(row['data']['items']),
            'originals':len(originals),'files':len(files),'historical_only':True,
            'warning':'Integrity and retained relationships only; not source authenticity, current custody or professional approval.'}


def source():
    return Path(__file__).read_bytes()


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('packet');args=parser.parse_args()
    try:
        print(json.dumps(verify(args.packet),ensure_ascii=False));raise SystemExit(0)
    except (ValueError,KeyError,TypeError,UnicodeError,OSError,BadZipFile) as error:
        print(json.dumps({'result':'FAIL','error':str(error)},ensure_ascii=False));raise SystemExit(1)
