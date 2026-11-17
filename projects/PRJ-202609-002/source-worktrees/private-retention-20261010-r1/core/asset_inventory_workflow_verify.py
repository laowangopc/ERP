"""Trusted standalone stdlib inventory packet verifier. Never extracts or executes ZIP code."""
import argparse
from datetime import date, datetime
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import re
from uuid import UUID
from zipfile import ZipFile, BadZipFile
_inv_FORMAT = 'function-asset-inventory-archive/1'
_inv_RECORD_FORMAT = 'function-asset-inventory-record/1'
_inv_SCOPE = 'historical-native-inventory-and-direct-originals'
_inv_MAX_BYTES = 256 * 1024 * 1024
_inv_MAX_RECORD_BYTES = 16 * 1024 * 1024
_inv_MAX_FILES = 5000

def _inv_require(value, message):
    if not value:
        raise ValueError(message)

def _inv_identifier(value):
    try:
        valid = isinstance(value, str) and str(UUID(value)) == value
    except (ValueError, TypeError, AttributeError):
        valid = False
    _inv_require(valid, 'Noncanonical record identifier')
    return value

def _inv_text(value, limit=1000):
    _inv_require(isinstance(value, str) and 0 < len(value.strip()) <= limit, 'Missing or oversized text')

def _inv_day(value):
    _inv_require(isinstance(value, str) and date.fromisoformat(value).isoformat() == value, 'Invalid business date')
    return date.fromisoformat(value)

def _inv_instant(value):
    _inv_require(isinstance(value, str) and datetime.fromisoformat(value).tzinfo is not None, 'Invalid recorded instant')

def _inv_facts(value):
    _inv_require(isinstance(value, dict) and set(value) == {'status', 'employee_id', 'location', 'condition'}, 'Invalid inventory facts')
    _inv_require(value['status'] in {'available', 'loaned', 'repair', 'lost'} and value['condition'] in {'working', 'damaged', 'lost'}, 'Invalid historical asset state')
    _inv_require(isinstance(value['location'], str) and len(value['location']) <= 160, 'Invalid custody location')
    if value['employee_id'] is not None:
        _inv_identifier(value['employee_id'])
    _inv_require(value['status'] != 'loaned' or value['employee_id'] is not None, 'Missing historical custodian')

def _inv_evidence(value):
    _inv_require(isinstance(value, list) and 1 <= len(value) <= 10 and (len(set(value)) == len(value)), 'Missing or duplicate original reference')
    return [_inv_identifier(ref) for ref in value]

def _inv_original_path(owner, ref):
    return 'originals/' + _inv_identifier(owner) + '/' + _inv_identifier(ref) + '.bin'

def _inv_validate_record(record, checked_on):
    _inv_require(isinstance(record, dict) and set(record) == {'format', 'inventory', 'originals'}, 'Invalid inventory record envelope')
    _inv_require(record['format'] == _inv_RECORD_FORMAT, 'Wrong inventory record format')
    row = record['inventory']
    _inv_require(isinstance(row, dict) and set(row) == {'id', 'kind', 'version', 'data'} and (row['kind'] == 'asset_inventory'), 'Wrong native record kind')
    _inv_identifier(row['id'])
    data = row['data']
    _inv_require(isinstance(data, dict) and data.get('status') == 'closed', 'Inventory is not completed')
    for key in ('title', 'actor', 'finished_by', 'result'):
        _inv_text(data.get(key))
    _inv_day(data['due'])
    _inv_instant(data['at'])
    _inv_instant(data['finished_at'])
    history = data.get('history')
    _inv_require(isinstance(history, list) and len(history) == 1, 'Invalid native closure history')
    close = history[0]
    _inv_require(close.get('action') == 'close' and close.get('actor') == data['finished_by'] and (close.get('note') == data['result']), 'Closure result or actor differs')
    _inv_instant(close['at'])
    items = data.get('items')
    _inv_require(isinstance(items, dict) and 1 <= len(items) <= 200, 'Invalid batch scope')
    needed = set()
    total = 0
    for owner, item in items.items():
        _inv_identifier(owner)
        _inv_text(item.get('title'))
        _inv_text(item.get('code'), 160)
        _inv_facts(item['initial'])
        _inv_facts(item['final'])
        counts = item.get('counts')
        _inv_require(isinstance(counts, list) and counts and (len(counts) <= 10000), 'Missing or oversized physical count history')
        total += len(counts)
        _inv_require(total <= 50000, 'Count history exceeds controlled packet scope')
        mismatch_indexes = [index for index, count in enumerate(counts) if count.get('mismatch') is True]
        for index, count in enumerate(counts):
            _inv_text(count.get('actor'))
            _inv_text(count.get('note'))
            _inv_instant(count['at'])
            _inv_require(_inv_day(count['occurred_on']) <= _inv_day(checked_on), 'Count date exceeds checked business day')
            _inv_facts(count['expected'])
            observed = count['observed']
            _inv_require(isinstance(observed, dict) and set(observed) == {'location', 'employee_id', 'condition'}, 'Invalid physical observation')
            _inv_require(observed['condition'] in {'working', 'damaged', 'missing'} and isinstance(observed['location'], str) and (len(observed['location']) <= 160), 'Invalid observed condition or location')
            if observed['employee_id'] is not None:
                _inv_identifier(observed['employee_id'])
            _inv_require(observed['condition'] != 'missing' or (not observed['location'] and observed['employee_id'] is None), 'Missing asset cannot assert observed custody')
            _inv_require(observed['condition'] == 'missing' or bool(observed['location']), 'Observed asset has no location')
            mismatch = observed['condition'] == 'missing' or any((count['expected'][key] != value for key, value in observed.items()))
            _inv_require(type(count['mismatch']) is bool and count['mismatch'] == mismatch, 'Discrepancy marker differs from facts')
            needed.update(((owner, ref) for ref in _inv_evidence(count['evidence_ids'])))
            resolution = count.get('resolution')
            if mismatch:
                if resolution is None and index == mismatch_indexes[-1]:
                    resolution = item.get('resolution')
                _inv_require(isinstance(resolution, dict) and resolution.get('status') == 'resolved', 'Historical discrepancy decision was not retained')
                _inv_identifier(resolution['id'])
                _inv_require(resolution.get('inventory_id') == row['id'] and resolution.get('expected') == count['expected'] and (resolution.get('observed') == observed), 'Discrepancy decision belongs to different facts or batch')
                _inv_require(resolution.get('resolution') in {'working', 'damaged', 'lost'}, 'Invalid accepted discrepancy outcome')
                for key in ('actor', 'note', 'approval_reference'):
                    _inv_text(resolution.get(key))
                _inv_instant(resolution['at'])
                _inv_facts(resolution['resolved_facts'])
                needed.update(((owner, ref) for ref in _inv_evidence(resolution['evidence_ids'])))
                following = counts[index + 1]['expected'] if index + 1 < len(counts) else item['final']
                _inv_require(resolution['resolved_facts'] == following, 'Following count or closure replaced the accepted decision')
            else:
                _inv_require(resolution is None, 'An unchanged count cannot invent a discrepancy decision')
        last = counts[-1]
        final_expected = (last.get('resolution') or item.get('resolution'))['resolved_facts'] if last['mismatch'] else last['expected']
        _inv_require(item['final'] == final_expected, 'Final inventory facts differ from the completed count')
        if mismatch_indexes:
            final_decision = counts[mismatch_indexes[-1]].get('resolution') or item.get('resolution')
            _inv_require(item.get('resolution') == final_decision, 'Final retained decision does not match the last discrepancy')
        else:
            _inv_require(item.get('resolution') is None, 'No discrepancy occurred for the retained decision')
    _inv_require(type(row['version']) is int and row['version'] == total + 2, 'Native inventory version differs from count and closure history')
    originals = record['originals']
    _inv_require(isinstance(originals, list) and len(originals) <= _inv_MAX_FILES - 3, 'Invalid direct-original scope')
    actual = set()
    ids = set()
    for original in originals:
        owner, ref = (_inv_identifier(original['owner_id']), _inv_identifier(original['id']))
        _inv_require((owner, ref) not in actual and ref not in ids, 'Duplicate original ownership')
        actual.add((owner, ref))
        ids.add(ref)
        _inv_require(original['path'] == _inv_original_path(owner, ref), 'Original path differs from ownership')
        _inv_require(type(original['size']) is int and 0 < original['size'] <= 8 * 1024 * 1024, 'Invalid original size')
        _inv_require(isinstance(original['sha256'], str) and re.fullmatch('[0-9a-f]{64}', original['sha256']), 'Invalid original digest')
        _inv_text(original['filename'], 160)
        _inv_text(original['reason'])
        _inv_text(original['mime'], 160)
        _inv_text(original['actor'])
        _inv_instant(original['at'])
        _inv_require('content_base64' not in original, 'Embedded original bytes exceed the declared graph')
    _inv_require(actual == needed, 'Missing, unrelated or foreign-owned original evidence')
    return (row, originals)

def _inv_sources(row, originals):
    return [{'domain': 'admin', 'kind': 'asset_inventory', 'id': row['id'], 'version': row['version']}] + [{'domain': 'admin', 'kind': 'asset_original', 'id': item['id'], 'owner_id': item['owner_id'], 'sha256': item['sha256']} for item in originals]

def _inv_unique(pairs):
    result = {}
    for key, value in pairs:
        _inv_require(key not in result, 'Duplicate JSON key')
        result[key] = value
    return result

def _inv_load(raw):
    return json.loads(raw.decode('utf-8'), object_pairs_hook=_inv_unique, parse_constant=lambda value: (_ for _ in ()).throw(ValueError('Nonfinite JSON value')))

def _inv_verify(path):
    with ZipFile(path) as packet:
        infos = packet.infolist()
        names = [item.filename for item in infos]
        _inv_require(4 <= len(names) <= _inv_MAX_FILES and len(names) == len(set(names)), 'Invalid member count or duplicates')
        _inv_require(sum((item.file_size for item in infos)) <= _inv_MAX_BYTES, 'Expanded packet exceeds bound')
        for info in infos:
            name = info.filename
            _inv_require(not info.is_dir() and (not info.flag_bits & 1) and (info.external_attr >> 16 & 61440 != 40960), 'Directory, encrypted or linked member')
            _inv_require(not PurePosixPath(name).is_absolute() and ':' not in name and ('\\' not in name) and all((part not in {'', '.', '..'} for part in name.split('/'))), 'Unsafe member path')
        manifest = _inv_load(packet.read('manifest.json'))
        _inv_require(manifest.get('format') == _inv_FORMAT and manifest.get('scope') == _inv_SCOPE and (manifest.get('domain') == 'admin'), 'Invalid packet boundary')
        _inv_require(manifest.get('mode') in {'real', 'synthetic-only'}, 'Invalid mode')
        for key, value in (('historical_only', True), ('current_asset_validated', False), ('professional_approval_verified', False), ('source_authenticity_verified', False)):
            _inv_require(manifest.get(key) is value, 'Unverified claim in packet header')
        _inv_day(manifest['checked_on'])
        _inv_identifier(manifest['archive_id'])
        _inv_instant(manifest['created_at'])
        files = manifest['files']
        _inv_require(isinstance(files, dict) and set(files) == set(names) - {'manifest.json'}, 'Member inventory mismatch')
        for name, metadata in files.items():
            raw = packet.read(name)
            _inv_require(type(metadata.get('size')) is int and len(raw) == metadata['size'] and (sha256(raw).hexdigest() == metadata.get('sha256')), 'Member integrity differs')
        _inv_require(files['inventory/record.json']['size'] <= _inv_MAX_RECORD_BYTES, 'Inventory JSON exceeds bound')
        record = _inv_load(packet.read('inventory/record.json'))
        row, originals = _inv_validate_record(record, manifest['checked_on'])
        _inv_require(manifest['inventory'] == {'id': row['id'], 'version': row['version'], 'status': 'closed'} and type(manifest['asset_count']) is int and (manifest['asset_count'] == len(row['data']['items'])), 'Inventory header differs')
        _inv_require(manifest['sources'] == _inv_sources(row, originals), 'Source graph differs')
        _inv_require(set(files) == {'inventory/record.json', 'README.md', 'Verify-Archive.py', *[item['path'] for item in originals]}, 'Unrelated or missing members')
        _inv_require(files['inventory/record.json'].get('role') == 'asset-inventory-record', 'Wrong inventory role')
        _inv_require(files['README.md'].get('role') == 'instructions' and files['Verify-Archive.py'].get('role') == 'verification-tool', 'Wrong supporting roles')
        for item in originals:
            metadata = files[item['path']]
            _inv_require(metadata.get('role') == 'asset-inventory-original' and metadata.get('owner_id') == item['owner_id'] and (metadata.get('id') == item['id']), 'Original role or owner differs')
            _inv_require(metadata['size'] == item['size'] and metadata['sha256'] == item['sha256'], 'Original metadata differs')
        return {'result': 'PASS', 'inventory_id': row['id'], 'inventory_version': row['version'], 'assets': len(row['data']['items']), 'originals': len(originals), 'files': len(files), 'historical_only': True, 'warning': 'Integrity and retained relationships only; not source authenticity, current custody or professional approval.'}

def _inv_source():
    return Path(__file__).read_bytes()


# Shared pure facts used by live checks and the trusted standalone archive helper.
from copy import deepcopy as _inventory_deepcopy
from io import BytesIO as _inventory_bytes
import base64 as _inventory_base64

WORKFLOW_CODE='B-11-INVENTORY'
WORKFLOW_STEPS=('scope','counts','differences','closure')


def _inventory_digest(value):
    return sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode('utf-8')).hexdigest()


def _inventory_originals(catalog,needed):
    found={}
    for item in catalog:
        pair=(item['owner_id'],item['id'])
        _inv_identifier(pair[0]);_inv_identifier(pair[1])
        _inv_require(pair not in found,'Duplicate owned original')
        _inv_require(item['path']==_inv_original_path(*pair),'Wrong original ownership path')
        _inv_require(type(item['size']) is int and 0<item['size']<=8*1024*1024,'Invalid original size')
        _inv_require(isinstance(item['sha256'],str) and re.fullmatch('[0-9a-f]{64}',item['sha256']),'Invalid original digest')
        found[pair]=item
    _inv_require(needed<=set(found),'Missing selected original')
    return [_inventory_deepcopy(found[pair]) for pair in sorted(needed)]


def inventory_basis(key,row,originals,*,live_decisions=None,checked_on=None):
    _inv_require(key in WORKFLOW_STEPS and row['kind']=='asset_inventory','Wrong inventory scope')
    _inv_identifier(row['id']);data=row['data']
    _inv_require(data['status'] in {'open','closed'},'Cancelled inventory')
    _inv_text(data['title']);_inv_day(data['due']);_inv_instant(data['at']);_inv_text(data['actor'])
    items=data['items'];_inv_require(isinstance(items,dict) and 1<=len(items)<=200,'Invalid batch selection')
    initial={}
    for owner,item in sorted(items.items()):
        _inv_identifier(owner);_inv_text(item['title']);_inv_text(item['code']);_inv_facts(item['initial'])
        initial[owner]={name:_inventory_deepcopy(item[name]) for name in ('code','title','initial')}
    scope=dict(inventory_id=row['id'],title=data['title'],due=data['due'],started_at=data['at'],started_by=data['actor'],items=initial)
    if key=='scope':return scope
    counts={};needed=set()
    for owner,item in sorted(items.items()):
        rows=item['counts'];_inv_require(isinstance(rows,list) and rows,'Physical count is missing')
        counts[owner]=[]
        for entry in rows:
            _inv_require(type(entry['mismatch']) is bool,'Invalid mismatch marker')
            _inv_facts(entry['expected']);_inv_text(entry['actor']);_inv_text(entry['note']);_inv_day(entry['occurred_on']);_inv_instant(entry['at'])
            observed=entry['observed']
            _inv_require(isinstance(observed,dict) and set(observed)=={'location','employee_id','condition'},'Wrong physical observation')
            _inv_require(observed['condition'] in {'working','damaged','missing'},'Wrong observed condition')
            mismatch=observed['condition']=='missing' or any(entry['expected'][name]!=value for name,value in observed.items())
            _inv_require(entry['mismatch']==mismatch,'Mismatch marker contradicts facts')
            counts[owner].append({name:_inventory_deepcopy(value) for name,value in entry.items() if name!='resolution'})
            needed.update((owner,ref) for ref in _inv_evidence(entry['evidence_ids']))
    count_basis=dict(inventory_id=row['id'],counts=counts,originals=_inventory_originals(originals,needed))
    if key=='counts':return count_basis
    decisions={};live_decisions=live_decisions or {}
    for owner,item in sorted(items.items()):
        rows=item['counts'];indices=[index for index,entry in enumerate(rows) if entry['mismatch']]
        decisions[owner]=[]
        for index in indices:
            entry=rows[index];decision=entry.get('resolution')
            if decision is None and index==indices[-1]:
                decision=item.get('resolution')
                if decision is None and data['status']=='open' and index==len(rows)-1:decision=live_decisions.get(owner)
            _inv_require(isinstance(decision,dict) and decision.get('status')=='resolved','Retained human decision is missing')
            _inv_identifier(decision['id'])
            _inv_require(decision['inventory_id']==row['id'] and decision['expected']==entry['expected'] and decision['observed']==entry['observed'],'Human decision belongs to different count')
            _inv_require(decision['resolution'] in {'working','damaged','lost'},'Invalid accepted outcome')
            for name in ('actor','note','approval_reference'):_inv_text(decision[name])
            _inv_instant(decision['at']);_inv_facts(decision['resolved_facts'])
            if index+1<len(rows):_inv_require(decision['resolved_facts']==rows[index+1]['expected'],'Following count changed accepted facts')
            elif data['status']=='closed':_inv_require(decision['resolved_facts']==item['final'],'Closure changed accepted facts')
            needed.update((owner,ref) for ref in _inv_evidence(decision['evidence_ids']))
            decisions[owner].append(dict(count_index=index,decision=_inventory_deepcopy(decision)))
    difference_basis=dict(inventory_id=row['id'],counts=counts,decisions=decisions,originals=_inventory_originals(originals,needed))
    if key=='differences':return difference_basis
    _inv_require(data['status']=='closed','Native inventory is unfinished')
    retained=_inventory_originals(originals,needed)
    _inv_validate_record(dict(format=_inv_RECORD_FORMAT,inventory=row,originals=retained),checked_on or data['due'])
    return dict(inventory_id=row['id'],inventory=_inventory_deepcopy(row),originals=retained)


def verify_asset_inventory_workflow(package,manifest,payload,names):
    envelope=_inv_load(package.read('workflow/record.json'))
    _inv_require(envelope['payload']==payload and _inv_load(package.read('manifest.json'))==manifest,'Ambiguous outer JSON')
    row=payload['case'];data=row['data'];binding=data['binding']
    _inv_require(manifest['domain']==payload['domain']=='admin' and data['definition']['code']==WORKFLOW_CODE,'Wrong workflow domain or template')
    _inv_require(binding['domain']=='admin' and binding['kind']=='asset_inventory','Wrong native inventory binding')
    _inv_require(manifest['historical_only'] is True and manifest['current_asset_validated'] is False,'Workflow archive cannot claim current custody')
    raw=package.read('inventory/native.zip');_inv_verify(_inventory_bytes(raw))
    with ZipFile(_inventory_bytes(raw)) as native:
        native_manifest=_inv_load(native.read('manifest.json'));record=_inv_load(native.read('inventory/record.json'))
    inventory=record['inventory'];originals=record['originals']
    _inv_require(native_manifest['mode']==manifest['mode']==payload['mode'],'Cross-mode native packet')
    _inv_require(inventory['id']==binding['id'],'Native packet is for another batch')
    _inv_require(manifest['native_inventory']==dict(id=inventory['id'],version=inventory['version'],status='closed',path='inventory/native.zip'),'Native declaration differs from retained batch')
    _inv_require(manifest['files']['inventory/native.zip']['role']=='asset-inventory-native-archive','Wrong native packet role')
    _inv_require(manifest['sources']==[dict(domain='admin',kind='workflow_case',id=row['id'],version=row['version']),*native_manifest['sources']],'Native or workflow source graph changed')
    definitions={step['key']:step for step in data['definition']['steps']}
    _inv_require(list(definitions)==list(WORKFLOW_STEPS) and set(data['steps'])==set(WORKFLOW_STEPS) and data['definition']['materials']==[],'Required inventory stages changed')
    for index,key in enumerate(WORKFLOW_STEPS):
        definition=definitions[key];state=data['steps'][key]
        _inv_require(definition['action']=='admin.asset_inventory_'+key and definition['depends_on']==([WORKFLOW_STEPS[index-1]] if index else [])
            and not definition['optional'] and definition['when'] is None and not definition['materials'] and definition['action_input'] is None,'Native observation guard was weakened')
        _inv_require(state['status']=='done' and state['evidence'] and row.get('applicability',{}).get(key)=='active','Required observed stage is incomplete')
        proof=state['result']['business'];expected=inventory_basis(key,inventory,originals,checked_on=native_manifest['checked_on'])
        _inv_require(proof['domain']=='admin' and proof['id']==inventory['id'] and proof['action']==definition['action'] and proof['observational'] is True,'Wrong observed receipt')
        _inv_require(type(proof['version']) is int and 1<=proof['version']<=inventory['version'],'Invalid retained receipt version')
        _inv_require(proof['snapshot']==expected and proof['fingerprint']==_inventory_digest(expected),'Observed receipt does not match native facts')
    expected_files={'manifest.json','workflow/record.json','inventory/native.zip','README.md','Verify-Archive.py'}
    for attachment in payload['attachments']:
        identifier=_inv_identifier(attachment['id']);meta=attachment['data']
        _inv_require(meta['case_id']==row['id'],'Foreign workflow original')
        matches=[name for name in names if name.startswith('workflow/originals/'+identifier+'.')]
        _inv_require(len(matches)==1,'Missing or duplicate workflow original')
        original=package.read(matches[0]);encoded_original=_inventory_base64.b64decode(meta['content_base64'],validate=True)
        _inv_require(original==encoded_original and len(original)==meta['size'] and sha256(original).hexdigest()==meta['sha256'],'Workflow original does not match recorded bytes')
        expected_files.add(matches[0])
    _inv_require(set(names)==expected_files,'Unexpected or missing SOP evidence')
    snapshot=payload.get('business_snapshot',{})
    _inv_require(snapshot.get('kind')=='asset_inventory' and snapshot.get('snapshot')==dict(inventory=inventory,originals=originals),'Business snapshot is not the selected native batch')
    _inv_require(row.get('business_check',{}).get('closed_current') is True,'Workflow is not currently reconciled')
    return dict(result='PASS',inventory_id=inventory['id'],historical_only=True)
