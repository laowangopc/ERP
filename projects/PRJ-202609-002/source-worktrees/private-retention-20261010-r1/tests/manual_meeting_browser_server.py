"""Owned loopback-only fictional browser fixture; no center-host deployment."""
import argparse
from datetime import date, datetime, timezone
import json
from pathlib import Path
import sys
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import create_app
from core.mode import data_root
from tests.conftest import PASSWORD
import uvicorn

BASE = Path(r'D:\CodexRuntime\function-agents-integration')
ORIGINAL = BASE / 'meeting-formal-browser-data-20260928-01'
RESTORED = BASE / 'meeting-formal-browser-restored-20260928-01'
EXPORT = ORIGINAL / 'browser-admin-export.json'


def safe_runtime(path):
    if path.parent != BASE or path.name not in {ORIGINAL.name, RESTORED.name}:
        raise SystemExit('Unexpected task-owned runtime path.')
    for part in [BASE, path]:
        if part.is_symlink() or part.is_junction() or part.resolve() != part.absolute():
            raise SystemExit('Runtime links or redirection refused.')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--resume', action='store_true')
    parser.add_argument('--restore', action='store_true')
    args = parser.parse_args()
    if args.resume and args.restore:
        raise SystemExit('Choose resume or empty-store restoration, not both.')
    root = RESTORED if args.restore else ORIGINAL
    safe_runtime(root)
    fixture = root / 'browser-fixture.json'
    if args.resume:
        if not root.is_dir() or not fixture.is_file():
            raise SystemExit('Complete owned fixture required. No reset allowed.')
        data_root(root, 'synthetic-only')
    else:
        if root.exists():
            raise SystemExit('Owned fixture exists; explicit resume required. No reset allowed.')
        if args.restore and (not EXPORT.is_file() or not (ORIGINAL / 'browser-fixture.json').is_file()):
            raise SystemExit('Original export and fixture required for empty restoration.')
        data_root(root, 'synthetic-only', initialize=True)
    application = create_app(root, password=PASSWORD, today=date.today, reminder_interval=3600)
    if not args.resume:
        store = application.state.domains['people_admin'].admin
        if args.restore:
            store.restore_empty(json.loads(EXPORT.read_text(encoding='utf-8')))
            values = json.loads((ORIGINAL / 'browser-fixture.json').read_text(encoding='utf-8'))
        else:
            legacy = store.create('meeting', {
                'meeting_schema': 1, 'code': 'TEST-LEGACY-MEETING', 'title': '虚构旧文本会议',
                'held_on': date.today().isoformat(), 'chair': '虚构主持人', 'agenda': '核对旧文本记录',
                'status': 'draft', 'minutes': None, 'decisions': [],
                'history': [{'action': 'created', 'actor': 'admin',
                             'at': datetime.now(timezone.utc).isoformat()}],
            }, str(uuid4()), dedupe='TEST-LEGACY-MEETING')
            values = {'mode': 'synthetic-only', 'legacy_id': legacy['id']}
        fixture.write_text(json.dumps(values, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'owned_fixture_ready': True, 'restored': args.restore,
                      'resumed': args.resume, 'host': '127.0.0.1', 'port': 18888}), flush=True)
    try:
        uvicorn.run(application, host='127.0.0.1', port=18888, log_level='warning')
    finally:
        # Generated private backup stays in D, including identities/command receipts.
        if root == ORIGINAL:
            EXPORT.write_text(json.dumps(application.state.domains['people_admin'].admin.export(),
                                        ensure_ascii=False), encoding='utf-8')


if __name__ == '__main__':
    main()
