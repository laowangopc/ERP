"""Trusted stdlib-only, read-only B-08 packet integrity and native evidence linkage."""
from hashlib import sha256
import json
from pathlib import PurePosixPath
import sys
from zipfile import ZipFile


def digest(value):
    return sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode('utf-8')).hexdigest()


def verify(archive):
    with ZipFile(archive) as z:
        names=z.namelist()
        if len(names)!=len(set(names)) or len(names)>5000 or sum(i.file_size for i in z.infolist())>256*1024*1024:
            raise ValueError('Duplicate or excessive packet entries.')
        if any(PurePosixPath(n).is_absolute() or any(p in {'','.','..'} for p in n.split('/')) or '\\' in n or ':' in n for n in names):
            raise ValueError('Unsafe packet entry.')
        manifest=json.loads(z.read('manifest.json'));files=manifest['files']
        if set(names)!=set(files)|{'manifest.json'}:raise ValueError('Packet file set differs.')
        for name,pin in files.items():
            raw=z.read(name)
            if len(raw)!=pin['size'] or sha256(raw).hexdigest()!=pin['sha256']:raise ValueError('Packet bytes differ.')
        envelope=json.loads(z.read('workflow/record.json'));payload=envelope['payload'];row=payload['case'];data=row['data']
        selected=json.loads(z.read('lifecycle/current.json'));kind=manifest['lifecycle_kind'];binding=data['binding']
        if (digest(payload)!=envelope['sha256'] or manifest['format']!='function-workflow-archive/1'
            or manifest['domain']!=payload['domain'] or manifest['domain']!='people' or manifest['closed_at_export'] is not True
            or manifest['source_authenticity_verified'] is not False or manifest['professional_approval_verified'] is not False
            or kind not in {'probation','assignment','labor'} or kind!=selected['kind'] or kind!=binding['subtype']
            or manifest['scope']!='workflow-record-and-direct-evidence'
            or manifest['business']!={'id':binding['id'],'kind':binding['kind'],'version':binding['version'],'workflow_binding':binding}
            or data['definition']['code']!='B-08-'+kind.upper() or data['status']!='completed'
            or manifest['workflow']!={'id':row['id'],'version':row['version'],'status':'completed'}
            or manifest['business']['workflow_binding']!=binding or row['missing_materials']):raise ValueError('Workflow identity or state differs.')
        check=row['business_check']
        if not check['closed_current'] or not check['current'] or check['stale_steps'] or check['problems']:raise ValueError('Stale native observations.')
        if payload['business_snapshot']['snapshot']!=selected:raise ValueError('Native snapshot differs.')
        definitions=data['definition']['steps'];keys=('prepare','decision','effective','follow')
        if len(definitions)!=4 or {s['key'] for s in definitions}!=set(keys) or data['definition']['materials']:
            raise ValueError('Native lifecycle definition differs.')
        by_key={s['key']:s for s in definitions}
        for index,key in enumerate(keys):
            definition=by_key[key]
            if (definition['action']!='people.lifecycle_'+key or definition['depends_on']!=([keys[index-1]] if index else [])
                    or definition['materials'] or definition['optional'] is not False
                    or definition.get('when') is not None or definition.get('action_input') is not None):
                raise ValueError('Native lifecycle definition weakened or changed.')
        proofs=[]
        for key in ('prepare','decision','effective','follow'):
            state=data['steps'][key];proof=state['result']['business'];snapshot=proof['snapshot'];native={k:v for k,v in snapshot.items() if k!='reminders'}
            if (state['status']!='done' or not state['evidence'] or proof['observational'] is not True or proof['domain']!='people'
                or state['result']['method']!='human-confirmed' or state['result']['actor']!=proof['actor']
                or proof['id']!=binding['id'] or proof['action']!='people.lifecycle_'+key
                or proof['fingerprint']!=digest(snapshot) or native!=selected
                or check['stages'][key]['snapshot']!=snapshot or check['stages'][key]['fingerprint']!=proof['fingerprint']):raise ValueError('Human observation differs from native snapshot.')
            proofs.append(snapshot)
        originals={ref['id']:ref for ref in selected['originals']}
        if not originals or len(originals)!=len(selected['originals']):raise ValueError('Missing or duplicate originals.')
        for ref in originals.values():
            matches=[(n,p) for n,p in files.items() if p.get('role')=='source-original' and p.get('id')==ref['id']]
            if len(matches)!=1:raise ValueError('Native original is missing.')
            name,pin=matches[0]
            extension=PurePosixPath(ref['filename']).suffix.lower()
            if extension not in {'.txt','.csv','.pdf','.docx','.png','.jpg','.jpeg','.webp'}:extension='.bin'
            if name!='lifecycle/originals/'+ref['domain']+'/'+ref['id']+extension:
                raise ValueError('Native original path differs from its record identity.')
            if any(pin.get(k)!=ref[k] for k in ('owner_id','domain','filename','mime','sha256','size')):raise ValueError('Native original ownership or bytes differ.')
        if kind=='labor':
            old,new=selected['labor'];person=selected['employee']['id']
            if (old['data']['status']!='renewed' or new['data']['status']!='current' or old['data']['renewed_by']!=new['id']
                or new['data']['previous_id']!=old['id'] or any(r['data']['employee_id']!=person for r in (old,new))):raise ValueError('Renewal chain differs.')
            for record in (old,new):
                for ref in record['data']['legal']['originals']:
                    linked=originals[ref['id']]
                    if linked['domain']!='legal' or linked['owner_id']!=record['data']['legal']['id'] or any(linked[k]!=ref[k] for k in ('sha256','size','filename')):raise ValueError('Signed original linkage differs.')
        else:
            event=selected['event'];events=[event['root'],*event['corrections']] if kind=='assignment' else [event]
            latest=events[-1]
            if latest['status']!='applied' or not latest.get('approval_reference') or not latest.get('actor'):raise ValueError('Decision was not applied.')
            for e in events:
                if not e['evidence_ids']:raise ValueError('Decision evidence missing.')
                for ref in e['evidence_ids']:
                    if originals[ref]['domain']!='people' or originals[ref]['owner_id']!=selected['employee']['id']:raise ValueError('Decision original belongs to another employee.')
            if kind=='probation' and (not latest.get('evaluation') or latest['kind']=='probation.extend' and not latest.get('compliance_reference')):raise ValueError('Probation decision evidence incomplete.')
        if not proofs[-1].get('reminders') or any(
                r['status'] not in ({'open','scheduled','snoozed'} if r['pending'] else {'closed','not-issued'})
                or r['status']=='not-issued' and r['record_id'] is not None
                or r['status']!='not-issued' and not r['record_id'] for r in proofs[-1]['reminders']):
            raise ValueError('Follow-up not reconciled.')
        return dict(passed=True,kind=kind,workflow_id=row['id'],files=len(files),native_originals=len(originals),read_only=True,professional_approval_verified=False)


if __name__=='__main__':
    try:
        if len(sys.argv)!=2:raise ValueError('Provide one archive path.')
        print(json.dumps(verify(sys.argv[1]),ensure_ascii=False))
    except (ValueError,KeyError,TypeError,OSError) as exc:
        print('FAIL: '+str(exc),file=sys.stderr);raise SystemExit(1)
