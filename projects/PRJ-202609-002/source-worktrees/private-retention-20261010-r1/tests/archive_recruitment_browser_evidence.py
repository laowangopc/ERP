"""Seal explicit ordinary synthetic browser artifacts; never copy auth or database files."""
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys
from zipfile import ZipFile


def plain(path):
    for ancestor in (path, *path.parents):
        if ancestor.is_symlink() or ancestor.is_junction():
            raise RuntimeError('Linked artifact refused')
    return path


def main():
    if sys.argv[1:]:
        raise SystemExit('Fixed synthetic evidence only')
    root = plain(Path('D:/CodexRuntime/function-agents-integration/recruitment-evidence-browser-20261007-r1'))
    formal = plain(Path('Z:/mingshu/01-研发与技术负责人/项目/PRJ-202609-002/deliverables/recruitment-evidence-20261007-r1'))
    destination = formal / 'browser-artifacts'
    fixture = json.loads((root / 'fixture.json').read_text(encoding='utf-8'))
    if fixture['synthetic_only'] is not True or fixture['port'] != 18877 or not (root / 'STOP-BROWSER-FIXTURE-R2').is_file() or destination.exists():
        raise RuntimeError('Stopped owned fixture and fresh archive required')
    package = root / '.playwright-cli' / 'recruitment-8d4b1058-db2d-4060-9882-2587265fdf82.zip'
    verifier = root / 'output' / 'playwright' / 'Verify-Downloaded-Recruitment-Archive.py'
    with ZipFile(package) as archive:
        if archive.read('Verify-Recruitment-Archive.py') != verifier.read_bytes():
            raise RuntimeError('Downloaded checker differs')
        manifest = json.loads(archive.read('manifest.json'))
        candidate = json.loads(archive.read('candidate.json'))
        if candidate['id'] != '8d4b1058-db2d-4060-9882-2587265fdf82' or candidate['data']['code'] != 'TEST-C-BROWSER-H11' or manifest['handoff_receipt'] != candidate['data']['history'][-1]:
            raise RuntimeError('Unexpected archive relationships')
        member_hashes = {name:sha256(archive.read(name)).hexdigest() for name in archive.namelist()}
    checked = subprocess.run([sys.executable, '-I', '-B', str(verifier), str(package)], capture_output=True, text=True, encoding='utf-8', timeout=30)
    if checked.returncode:
        raise RuntimeError('Standalone downloaded verifier failed: ' + checked.stderr)
    files = [root / name for name in ('fixture.json','resume-r2.json','SYNTHETIC_ONLY','STOP-BROWSER-FIXTURE','STOP-BROWSER-FIXTURE-R2')]
    files += list((root / '.playwright-cli').glob('*.yml'))
    files += list((root / '.playwright-cli').glob('console-*.log'))
    files += [package, root / '.playwright-cli' / 'interview.txt', verifier]
    files += list((root / 'output' / 'playwright').glob('*.png'))
    if len(files) > 160 or sum(path.stat().st_size for path in files) > 16 * 1024 * 1024:
        raise RuntimeError('Unexpected artifact volume')
    destination.mkdir()
    records = []
    for source in sorted(set(files)):
        plain(source)
        before = sha256(source.read_bytes()).hexdigest()
        target = destination / source.relative_to(root)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            raise RuntimeError('Do not overwrite archived artifact')
        shutil.copyfile(source, target)
        if before != sha256(target.read_bytes()).hexdigest() or before != sha256(source.read_bytes()).hexdigest():
            raise RuntimeError('Artifact changed during copy')
        records.append({'path':str(target.relative_to(formal)), 'source':str(source), 'bytes':source.stat().st_size, 'sha256':before})
    result = {'state':'PASS', 'at':datetime.now(timezone.utc).isoformat(), 'artifacts':records,
        'download_sha256':sha256(package.read_bytes()).hexdigest(), 'download_member_sha256':member_hashes,
        'standalone_exit':checked.returncode,'standalone_stdout':checked.stdout,'standalone_stderr':checked.stderr,
        'note':'Current browser re-download sealed; ZIP timestamps may differ from the initial download hash. Current member bytes and exact handoff relationship checked independently.',
        'excluded':['identity','databases','browser profiles','cookies','credentials'],
        'd_added_bytes':0,'professional_acceptance':False,'cloud_requests':0}
    with (formal / 'BROWSER-ARTIFACTS.json').open('x', encoding='utf-8') as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
    print(json.dumps({'state':'PASS','artifacts':len(records),'bytes':sum(r['bytes'] for r in records),'standalone_exit':checked.returncode}), flush=True)


if __name__ == '__main__':
    main()
