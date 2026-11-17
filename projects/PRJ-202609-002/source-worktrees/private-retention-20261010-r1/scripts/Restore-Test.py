"""Restore three synthetic exports into a NEW local root. Never overwrite/live restore."""
import argparse
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.store import Store, safe_root


def restore(target, exports):
    allowed = Path('D:/CodexRuntime')
    managed = allowed / 'function-agents-integration'
    if not target.is_absolute() or target in {allowed, managed} or not target.is_relative_to(allowed) or target.exists():
        raise ValueError('new absolute synthetic target required; existing data is never overwritten')
    bundles = {}
    for domain, file in exports.items():
        if file.is_symlink() or not file.is_file() or file.stat().st_size > 50 * 1024 * 1024:
            raise ValueError('ordinary export file under 50 MiB required')
        bundles[domain] = json.loads(file.read_text(encoding='utf-8-sig'))
        if bundles[domain]['payload']['domain'] != domain:
            raise ValueError('export domain mismatch')
    # Restore failures leave only a new, unmarked directory which the launcher refuses.
    target = safe_root(target)
    stores = {domain: Store(target / domain, domain) for domain in ('legal','people','admin')}
    for domain, store in stores.items():
        store.restore_empty(bundles[domain])
    people = {row['id']: row['data'] for row in stores['people'].list()}
    for row in stores['admin'].list('asset'):
        data = row['data']
        if data['status'] == 'loaned':
            person = people.get(data['employee_id'])
            if not person or person['status'] not in {'active','offboarding'}:
                raise ValueError('HR/admin export snapshots do not agree; test target not activated')
    with (target / 'SYNTHETIC_ONLY').open('x', encoding='utf-8', newline='\n') as file:
        file.write('function-agents-integration/1\n')
    return {'status':'PASS', 'mode':'synthetic-only', 'counts':{d:len(s.list()) for d,s in stores.items()},
            'account_restored':False, 'finance_restored':False}


if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--target',type=Path,required=True)
    for domain in ('legal','people','admin'):
        parser.add_argument('--'+domain,type=Path,required=True)
    args=parser.parse_args()
    print(json.dumps(restore(args.target,{d:getattr(args,d) for d in ('legal','people','admin')})))
