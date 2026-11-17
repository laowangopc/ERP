"""Trusted source checks of real owned-browser packages, never ZIP extraction."""
import argparse
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sys
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.archive_verify import verify
from core.meeting_archive_verify import verify as verify_meeting

BASE = Path(r'D:\CodexRuntime\function-agents-integration')
BROWSER = BASE / 'meeting-sop-browser-20260928-01'


def owned(path):
    value = Path(path).resolve()
    if not value.is_relative_to(BASE) or value.is_symlink() or value.is_junction():
        raise ValueError('Explicit owned runtime path required.')
    return value


def check(log):
    text = owned(log).read_text(encoding='utf-8')
    proof = json.loads(text.split('### Result\n', 1)[1].split('\n', 1)[0])
    if proof['status'] != 'PASS' or not proof['closed_current']:
        raise ValueError('Actual successful closed browser proof required.')
    path = owned(BROWSER / proof['zip'])
    raw = path.read_bytes(); digest = sha256(raw).hexdigest()
    if len(raw) != proof['bytes'] or digest != proof['httpSHA'] or digest != proof['headerSHA']:
        raise ValueError('Saved bytes differ from the exact UI response.')
    outer = verify(path)
    with ZipFile(BytesIO(raw)) as package:
        workflow = json.loads(package.read('workflow/record.json'))['payload']
        nested = package.read('meeting/' + proof['meeting_id'] + '/materials.zip')
        inner = verify_meeting(BytesIO(nested))
        with ZipFile(BytesIO(nested)) as meeting:
            native = json.loads(meeting.read('meeting/record.json'))
            metadata = json.loads(meeting.read('meeting/originals.json'))
            originals = {name: sha256(meeting.read(name)).hexdigest()
                         for name in meeting.namelist() if name.startswith('meeting/originals/')}
            if not originals or len(originals) != len(native['data']['originals']):
                raise ValueError('Actual native original bytes required for comparison.')
    if (outer['meeting_id'] != proof['meeting_id'] or native['id'] != proof['meeting_id']
            or native['version'] != proof['meeting_version']
            or workflow['case']['id'] != proof['case_id']
            or workflow['case']['version'] != proof['case_version']):
        raise ValueError('Browser proof and exported source identities differ.')
    return {'log': str(Path(log)), 'zip': str(path), 'sha256': digest, 'bytes': len(raw),
            'outer': outer, 'nested': inner}, {'native': native, 'originals': originals, 'metadata': metadata,
               'case': workflow['case']['data'], 'events': workflow['events']}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--logs', nargs='+', required=True)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    output = owned(args.output)
    if output.exists():
        raise ValueError('Fresh output required; no overwrite.')
    results, stable = [], None
    for path in args.logs:
        result, state = check(path)
        if stable is not None and state != stable:
            raise ValueError('Native records, originals, workflow facts or history changed across runs.')
        stable = state; results.append(result)
    report = {'result': 'PASS', 'downloads': results, 'stable_source_and_workflow': True,
              'comparison_scope': 'Native meeting, original bytes, workflow case facts and selected case events; '
                                  'not ZIP identity, cached reminders or complete company data.'}
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'result': 'PASS', 'downloads': len(results), 'report': str(output)}))


if __name__ == '__main__':
    main()
