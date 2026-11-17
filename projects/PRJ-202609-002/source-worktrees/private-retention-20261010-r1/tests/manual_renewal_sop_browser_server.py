"""Fresh loopback synthetic fixture; resume/empty restore only, never reset data."""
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
PORT = 18890


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--resume', action='store_true')
    parser.add_argument('--restore', action='store_true')
    parser.add_argument('--run', choices=['01', '02', '03'], default='01')
    parser.add_argument('--backup', choices=['browser-backup.json', 'browser-backup-after-scan.json'], default='browser-backup.json')
    args = parser.parse_args()
    if args.resume and args.restore:
        raise SystemExit('Choose resume or restore, not both.')
    original = BASE / ('renewal-sop-browser-data-20260928-' + args.run)
    restored = BASE / ('renewal-sop-browser-restored-20260928-' + args.run)
    backup_path = original / args.backup
    root = restored if args.restore else original
    for path in (BASE, root):
        if path.is_symlink() or path.is_junction() or path.resolve() != path.absolute():
            raise SystemExit('Owned runtime links refused.')
    if root.parent != BASE:
        raise SystemExit('Unexpected owned runtime.')
    with socket.socket() as check:
        check.bind(('127.0.0.1', PORT))
    if args.resume:
        if not (root / 'browser-fixture.json').is_file():
            raise SystemExit('Complete owned fixture required; no reset.')
        data_root(root, 'synthetic-only')
    else:
        if root.exists():
            raise SystemExit('Fresh owned directory required; no overwrite.')
        if args.restore and not backup_path.is_file():
            raise SystemExit('Explicit full synthetic store backup required.')
        data_root(root, 'synthetic-only', initialize=True)
    application = create_app(root, password=PASSWORD, today=date.today, reminder_interval=3600)
    if args.restore:
        backup = json.loads(backup_path.read_text(encoding='utf-8'))
        application.state.domains['people_admin'].admin.restore_empty(backup['admin'])
        application.state.workflows['admin'].store.restore_empty(backup['workflow'])
        (root / 'browser-fixture.json').write_text(json.dumps(backup['fixture'], ensure_ascii=False), encoding='utf-8')
    elif not args.resume:
        (root / 'browser-fixture.json').write_text('{"synthetic":true}', encoding='utf-8')
    print(json.dumps({'owned_fixture_ready': True, 'run': args.run, 'restored': args.restore, 'resumed': args.resume,
                      'host': '127.0.0.1', 'port': PORT}), flush=True)
    uvicorn.run(application, host='127.0.0.1', port=PORT, log_level='warning')


if __name__ == '__main__':
    main()
