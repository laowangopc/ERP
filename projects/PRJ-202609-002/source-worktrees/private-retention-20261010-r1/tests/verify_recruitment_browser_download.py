"""Verify only the owned synthetic browser download, using its standalone checker."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile


def plain(path):
    for item in (path, *path.parents):
        if item.is_symlink() or item.is_junction():
            raise RuntimeError('Linked browser evidence path refused')
    return path


def main():
    if sys.argv[1:]:
        raise SystemExit('Fixed synthetic fixture only')
    root = plain(Path('D:/CodexRuntime/function-agents-integration/recruitment-evidence-browser-20261007-r1'))
    fixture = json.loads((root / 'fixture.json').read_text(encoding='utf-8'))
    if fixture['synthetic_only'] is not True or fixture['port'] != 18877:
        raise RuntimeError('Not the owned synthetic fixture')
    candidate_id = '8d4b1058-db2d-4060-9882-2587265fdf82'
    package = plain(root / '.playwright-cli' / ('recruitment-' + candidate_id + '.zip'))
    interview = plain(root / '.playwright-cli' / 'interview.txt')
    formal = plain(Path('Z:/mingshu/01-研发与技术负责人/项目/PRJ-202609-002/deliverables/recruitment-evidence-20261007-r1'))
    expected_interview = (formal / 'fixtures' / 'interview.txt').read_bytes()
    if interview.read_bytes() != expected_interview:
        raise RuntimeError('Browser original download differs from uploaded fixture')
    with ZipFile(package) as archive:
        names = archive.namelist()
        if len(names) != 7 or len(names) != len(set(names)):
            raise RuntimeError('Unexpected download members')
        row = json.loads(archive.read('candidate.json'))
        manifest = json.loads(archive.read('manifest.json'))
        if (row['id'] != candidate_id or row['data']['code'] != 'TEST-C-BROWSER-H11'
                or row['data']['status'] != 'handed_off'
                or manifest['evidence_mode'] != 'originals_required'
                or manifest['handoff_snapshot_status'] != 'recorded_at_handoff'
                or len(manifest['originals']) != 3):
            raise RuntimeError('Browser flow did not export the intended handoff')
        verifier_bytes = archive.read('Verify-Recruitment-Archive.py')
        metadata = json.loads(archive.read('originals.json'))
        interview_meta = next(item for item in metadata if item['purpose'] == 'interview_result')
        if archive.read('originals/' + interview_meta['id'] + '.bin') != expected_interview:
            raise RuntimeError('Packaged original differs from actual browser download')
        if manifest['handoff_receipt'] != row['data']['history'][-1]:
            raise RuntimeError('No exact frozen handoff receipt')
    verifier = plain(root / 'output' / 'playwright' / 'Verify-Downloaded-Recruitment-Archive.py')
    with verifier.open('xb') as stream:
        stream.write(verifier_bytes)
    checked = subprocess.run([sys.executable, '-I', '-B', str(verifier), str(package)],
        capture_output=True, text=True, encoding='utf-8', timeout=30)
    result = {'state': 'PASS' if checked.returncode == 0 else 'FAIL',
        'synthetic_only': True, 'browser_download': str(package),
        'package_sha256': sha256(package.read_bytes()).hexdigest(),
        'package_bytes': package.stat().st_size, 'candidate_id': candidate_id,
        'candidate_version': row['version'], 'originals': 3,
        'handoff_snapshot_status': manifest['handoff_snapshot_status'],
        'actual_original_download_matches_upload': True,
        'standalone_verifier_exit': checked.returncode,
        'standalone_stdout': checked.stdout, 'standalone_stderr': checked.stderr,
        'professional_acceptance': False, 'model_requests': 0}
    with (formal / 'browser-download-verification.json').open('x', encoding='utf-8') as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
    print(json.dumps(result, ensure_ascii=False))
    raise SystemExit(checked.returncode)


if __name__ == '__main__':
    main()
