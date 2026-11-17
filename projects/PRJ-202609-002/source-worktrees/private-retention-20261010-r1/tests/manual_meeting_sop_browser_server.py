"""Fresh task-owned loopback fixture for meeting SOP browser/recovery validation."""
import argparse
from datetime import date
import json
from pathlib import Path
import socket
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import create_app
from core.mode import data_root
from tests.conftest import PASSWORD
import uvicorn

BASE = Path(r'D:\CodexRuntime\function-agents-integration')
ORIGINAL = BASE / 'meeting-sop-browser-data-20260928-01'
RESTORED = BASE / 'meeting-sop-browser-restored-20260928-01'
BACKUP = ORIGINAL / 'browser-backup.json'


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--resume', action='store_true')
    parser.add_argument('--restore', action='store_true')
    args = parser.parse_args()
    if args.resume and args.restore:
        raise SystemExit('Choose resume or restore, not both.')
    root = RESTORED if args.restore else ORIGINAL
    for path in (BASE, root):
        if path.is_symlink() or path.is_junction() or path.resolve() != path.absolute():
            raise SystemExit('Owned runtime links refused.')
    if root.parent != BASE:
        raise SystemExit('Unexpected runtime.')
    with socket.socket() as check:
        check.bind(('127.0.0.1', 18889))
    if args.resume:
        if not (root / 'browser-fixture.json').is_file():
            raise SystemExit('Complete owned fixture required, no reset.')
        data_root(root, 'synthetic-only')
    else:
        if root.exists():
            raise SystemExit('Fresh owned directory required, no overwrite.')
        if args.restore and not BACKUP.is_file():
            raise SystemExit('Explicit complete synthetic backup required.')
        data_root(root, 'synthetic-only', initialize=True)
    application = create_app(root, password=PASSWORD, today=date.today, reminder_interval=3600)
    if args.restore:
        backup = json.loads(BACKUP.read_text(encoding='utf-8'))
        application.state.domains['people_admin'].admin.restore_empty(backup['admin'])
        application.state.workflows['admin'].store.restore_empty(backup['workflow'])
        (root / 'browser-fixture.json').write_text(json.dumps(backup['fixture'], ensure_ascii=False),
                                                 encoding='utf-8')
    elif not args.resume:
        (root / 'browser-fixture.json').write_text('{"synthetic":true}', encoding='utf-8')
    print(json.dumps({'owned_fixture_ready': True, 'restored': args.restore,
                      'resumed': args.resume, 'host': '127.0.0.1', 'port': 18889}), flush=True)
    uvicorn.run(application, host='127.0.0.1', port=18889, log_level='warning')


if __name__ == '__main__':
    main()
