"""Trusted-source stdlib review verifier. Never execute a ZIP member."""
import argparse
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import re
import sys
from zipfile import BadZipFile
import zlib

if __name__ == '__main__':
    sys.dont_write_bytecode = True
try:
    from . import legal_document_workflow_verify as workflow
except ImportError:
    companion = Path(__file__).with_name('Verify-Contract-Workflow.py'
        if Path(__file__).name == 'Verify-Contract-Review.py' else 'legal_document_workflow_verify.py')
    spec = importlib.util.spec_from_file_location('trusted_review_workflow_companion',companion)
    workflow = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(workflow)

documents = workflow.documents
require,parse,digest = documents.require,documents.parse,documents.digest
FORMAT = 'function-legal-review-workflow-archive/1'
KEYS = ('intake','opinions','revisions','final')
ACTIONS = tuple('legal.review_'+key for key in KEYS)
KIND = 'contract_review'


def verify_bytes(raw):
    try:
        return _verify(raw)
    except (KeyError,TypeError,AttributeError,IndexError,UnicodeError,BadZipFile,OSError,
            RuntimeError,RecursionError,StopIteration,zlib.error) as error:
        raise ValueError('Malformed or incomplete contract review materials.') from error


def _verify(raw):
    files,manifest = workflow.read_zip(raw)
    require(manifest['format']==FORMAT and manifest['domain']=='legal'
        and manifest['mode'] in {'production','synthetic-only'} and manifest['closed_at_export'] is True
        and manifest['review_current_at_export'] is True
        and all(manifest[key] is False for key in ('signature_verified','fulfillment_closed_verified',
            'professional_approval_verified','source_authenticity_verified')),'Unsupported review or assurance claim.')
    envelope = parse(files['workflow/record.json']); payload = envelope['payload']
    require(envelope['sha256']==digest(payload) and payload['format']=='function-workflow-case/1'
            and payload['domain']=='legal' and payload['mode']==manifest['mode'],'Workflow envelope differs.')
    row,data = payload['case'],payload['case']['data']; identifier = documents.identity(row['id'])
    require(row['kind']=='workflow_case' and type(row['version']) is int and row['version']>=1
        and data['status']=='completed' and manifest['workflow']==dict(id=identifier,version=row['version'],status='completed'),
        'Review workflow is not completed.')
    documents.text(data['closed_by']);documents.instant(data['closed_at'])
    definition = data['definition']; steps = definition['steps']
    require(definition['code']=='B-05-LINKED' and definition['materials']==[] and data['materials']=={}
        and len(steps)==4 and tuple(item['key'] for item in steps)==KEYS
        and set(data['steps'])==set(KEYS),'Incomplete or unrelated review definition.')
    for index,step in enumerate(steps):
        require(step['action']==ACTIONS[index] and step['depends_on']==([KEYS[index-1]] if index else [])
            and step['materials']==[] and step['optional'] is False and step['when'] is None
            and step['action_input'] is None,'Review checkpoint bypassed or mixed with another action.')
    binding = data['binding']; current_id = documents.identity(binding['id'])
    require(binding['domain']=='legal' and binding['kind']==KIND,'Foreign review binding.')
    selected = {current_id}
    for event in data['history']:
        if event['action']=='binding.updated' and event.get('previous'):
            previous = event['previous']
            require(previous['domain']=='legal' and previous['kind']==KIND,'Foreign historical review binding.')
            selected.add(documents.identity(previous['id']))
    require(1<=len(selected)<=500,'Invalid review scope.')
    sources = manifest['sources']
    require(isinstance(sources,list) and len(sources)==len(selected)
        and {item['id'] for item in sources}==selected,'Missing, duplicate or unrelated review sources.')
    expected = {'manifest.json','workflow/record.json','workflow/commands.json','README.md',
                'Verify-Contract-Review.py','Verify-Contract-Workflow.py','Verify-Contract-Documents.py'}
    trusted_tools = {'Verify-Contract-Review.py':Path(__file__),
                     'Verify-Contract-Workflow.py':Path(workflow.__file__),
                     'Verify-Contract-Documents.py':Path(documents.__file__)}
    for name,path in trusted_tools.items():
        require(files[name]==path.read_bytes(),'Verification tools do not match this trusted version.')
    primary_rows,all_records,all_snapshots = {},{},{}
    for chosen in sorted(selected):
        name = 'reviews/'+chosen+'/materials.zip'; expected.add(name)
        documents.verify_bytes(files[name],historical=True)
        inner,description = workflow.read_zip(files[name])
        require(description['mode']==manifest['mode'] and description['contract']['id']==chosen,'Review source/mode differs.')
        source = next(item for item in sources if item['id']==chosen)
        require(source==dict(domain='legal',kind=KIND,id=chosen,version=description['contract']['version'],
                             relationship='current-binding' if chosen==current_id else 'previous-binding'),
                'Current/historical review relationship differs.')
        primary_rows[chosen] = parse(inner['contracts/'+chosen+'/record.json'])
        for entry in description['sources']:
            prefix = 'contracts/'+entry['id']+'/'
            native = parse(inner[prefix+'record.json'])
            coordinate = (native['id'],native['version'])
            require(coordinate not in all_snapshots or all_snapshots[coordinate]==native,'Contradictory native snapshots.')
            all_records[native['id']] = native;all_snapshots[coordinate] = native
            for command in parse(inner[prefix+'proof.json'])['commands']:
                saved = command['result']; coordinate = (saved['id'],saved['version'])
                require(coordinate not in all_snapshots or all_snapshots[coordinate]==saved,'Contradictory retained native version.')
                all_snapshots[coordinate] = saved
    current = primary_rows[current_id]
    require(current['data']['status'] in {'active','completed','archived'} and type(binding['version']) is int
        and 1<=binding['version']<=current['version'],'Current review version is not retained.')
    check = row['business_check']
    require(re.fullmatch('[0-9a-f]{64}',check['fingerprint']) and manifest['business']==dict(id=current_id,kind=KIND,
        version=current['version'],workflow_binding=binding,fingerprint=check['fingerprint']),'Business envelope differs.')
    exported = payload['business_snapshot']
    require(exported['kind']==KIND and exported['snapshot']['contract']==current,'Native review export differs.')
    facts = documents.facts(current,all_records,all_snapshots)
    final = current['data']['document_versions']['finalization']
    require(final and final['full_document_checked'] is True and final['facts']==facts
        and final['fingerprint']==digest(facts),'Current owner finalization is stale or missing.')
    original = current['data'].get('source_document')
    intake = dict(contract_id=current_id,source_sha256=current['data']['source_sha256'],fields=current['data']['fields'],
        review=current['data']['review'],source_document={key:original[key] for key in ('filename','size','sha256','text_sha256')} if original else None)
    opinions = dict(contract_id=current_id,facts=facts['risk_review'],checklist=current['data'].get('risk_review'))
    native_stages = (intake,opinions,facts,final)
    workflow.audit(payload['events'],{identifier:row})
    commands = workflow.commands_for(files,row,payload['events'])
    confirmed_versions = []
    for key,action,native in zip(KEYS,ACTIONS,native_stages):
        step = data['steps'][key]; result = step['result']; receipt = result['business']
        require(step['status']=='done' and receipt['domain']=='legal' and receipt['id']==current_id
            and receipt['action']==action and receipt['observational'] is True and receipt['actor']==result['actor']
            and type(receipt['version']) is int and (current_id,receipt['version']) in all_snapshots
            and receipt['snapshot']==native and receipt['fingerprint']==digest(native),
            'Review step is not bound to current native evidence.')
        documents.text(result['actor']);documents.text(result['note'],2,1000);documents.instant(receipt['at'])
        require(isinstance(step['evidence'],list) and step['evidence'],'Review confirmation evidence missing.')
        matches = []
        for version,item in commands.items():
            cached = item['result']['data']; history = cached['history'][-1] if cached['history'] else {}
            if history.get('action')!='complete_step' or history.get('step')!=key or cached['steps'][key]['result']!=result:
                continue
            body = dict(version=version-1,key=item['key'],action='complete_step',step=key,note=result['note'],
                evidence=step['evidence'],confirmed=True,source_fingerprint=receipt['source_fingerprint'])
            require(history['actor']==result['actor'] and history['note']==result['note']
                and item['fingerprint']==digest([identifier,version-1,'case.complete_step',[body,result['actor']]]),
                'Human review confirmation lacks matching committed proof.')
            matches.append(version)
        require(len(matches)==1,'No unique committed review confirmation.')
        confirmed_versions.append(matches[0])
        projection = check['stages'][key]
        require(projection['snapshot']==native and projection['fingerprint']==digest(native) and not projection['problems'],
                'Current review projection differs.')
    require(confirmed_versions==sorted(confirmed_versions) and len(set(confirmed_versions))==4
        and check['closed_current'] is True and not check['stale_steps'] and not check['problems'],
        'Review is stale or ordered incorrectly.')
    reviewed = exported['snapshot']['review']['document']['finalization']
    require(reviewed['current'] is True and reviewed['record']==final,'Exported finalization differs.')
    require(payload['attachments']==[] and payload['attachment_events']==[],'Unrelated review attachment.')
    for collection,kind,events in [('reminders','workflow_reminder','reminder_events'),
                                   ('feedback','workflow_feedback','feedback_events'),
                                   ('incidents','workflow_incident','incident_events')]:
        values = payload[collection]
        require(isinstance(values,list) and len({item['id'] for item in values})==len(values)
            and all(item['kind']==kind and item['data']['case_id']==identifier for item in values),
            'Foreign supporting workflow record.')
        if collection=='incidents':require(all(item['data']['status']=='resolved' for item in values),'Unresolved workflow incident.')
        workflow.audit(payload[events],{item['id']:item for item in values})
    require(set(files)==expected,'Unexpected member outside selected review.')
    return dict(workflow_id=identifier,contract_id=current_id,review_checkpoints=4,historical_bindings=len(selected)-1,
        signature_verified=False,fulfillment_closed_verified=False,professional_approval_verified=False,
        source_authenticity_verified=False)


def main():
    parser = argparse.ArgumentParser(description='Read-only contract review materials check, not professional approval.')
    parser.add_argument('archive');args = parser.parse_args()
    try:
        path = Path(args.archive)
        require(path.is_file() and not path.is_symlink() and path.stat().st_size<=documents.MAX_BYTES,'Invalid archive input.')
        result = verify_bytes(path.read_bytes())
    except (ValueError,OSError) as error:
        print('FAIL: '+str(error));return 2
    print('PASS: '+json.dumps(result,ensure_ascii=False,sort_keys=True));return 0


if __name__=='__main__':raise SystemExit(main())
