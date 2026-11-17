"""One bounded fault injection in the owned synthetic fixture; never production."""
import base64
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import sys


def main():
    if sys.argv[1:]:
        raise SystemExit('No alternate fixture or record allowed')
    root = Path('D:/CodexRuntime/function-agents-integration/recruitment-evidence-browser-20261007-r1')
    db_path = root / 'people' / 'test.sqlite3'
    evidence = Path('Z:/mingshu/01-研发与技术负责人/项目/PRJ-202609-002/deliverables/recruitment-evidence-20261007-r1/browser-fault-injection.json')
    for path in (db_path, evidence.parent):
        for item in (path, *path.parents):
            if item.is_symlink() or item.is_junction():
                raise RuntimeError('Linked synthetic fixture refused')
    fixture = json.loads((root / 'fixture.json').read_text(encoding='utf-8'))
    if (fixture['synthetic_only'] is not True or fixture['port'] != 18877
            or db_path.stat().st_nlink != 1 or evidence.exists() or not (root / 'SYNTHETIC_ONLY').is_file()
            or (root / 'people' / 'records.sqlite3').exists()):
        raise RuntimeError('Not an unused bounded synthetic fault injection')
    candidate_id = '6d03248f-6eb0-4762-972c-e4d05515eaa5'
    original_id = '94eee4fb-3442-4d28-9900-04ea4756bd48'
    with sqlite3.connect(db_path, timeout=10) as db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN IMMEDIATE')
        if [row[0] for row in db.execute('SELECT domain FROM identity')] != ['people']:
            raise RuntimeError('Synthetic people database identity mismatch')
        row = db.execute('SELECT * FROM records WHERE id=?', (candidate_id,)).fetchone()
        candidate = json.loads(row['data'])
        if (row['kind'] != 'recruitment_candidate' or row['version'] != 7
                or candidate['code'] != 'TEST-C-RECHECK-H11' or candidate['status'] != 'accepted'
                or candidate['name'] != '测试候选人重新核对' or candidate['role'] != '测试行政岗位'
                or candidate['source_reference'] != 'TEST-RECHECK-SETUP'
                or candidate['originals'][-1] != original_id):
            raise RuntimeError('Unexpected candidate or stage')
        original = db.execute('SELECT * FROM records WHERE id=?', (original_id,)).fetchone()
        data = json.loads(original['data'])
        raw = base64.b64decode(data['content_base64'], validate=True)
        if (original['kind'] != 'recruitment_original' or data['candidate_id'] != candidate_id
                or data['purpose'] != 'offer_response' or sha256(raw).hexdigest() != data['sha256']
                or len(raw) != data['size']):
            raise RuntimeError('Original not the intended valid synthetic response')
        record = {'state':'PREPARED_SYNTHETIC_FAULT','at':datetime.now(timezone.utc).isoformat(),
            'fixture':str(root),'candidate_id':candidate_id,'original_id':original_id,
            'before_record':dict(original),'fault':'Alter only content_base64; preserve pinned hash and history',
            'model_requests':0,'production_data_used':False}
        with evidence.open('x', encoding='utf-8') as stream:
            json.dump(record, stream, ensure_ascii=False, indent=2)
        data['content_base64'] = base64.b64encode(b'Fictional damaged response for browser QA').decode('ascii')
        changed = db.execute('UPDATE records SET data=? WHERE id=? AND kind=? AND version=?',
            (json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(',',':')),
             original_id,'recruitment_original',original['version']))
        if changed.rowcount != 1:
            raise RuntimeError('Fault update did not affect exactly one original')
    print('INJECTED_ONE_SYNTHETIC_RESPONSE_FAULT; original history and pinned metadata preserved')


if __name__ == '__main__':
    main()
