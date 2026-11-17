"""Generate task-owned proof from actual bytes; no production requests or overwrites."""
import argparse
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

sys.stdout.reconfigure(encoding='utf-8')
PROJECTS = Path('Z:/mingshu/01-研发与技术负责人/项目')
ROOT = PROJECTS / 'PRJ-202609-002/integration'
DOSSIER = ROOT.parent / 'deliverables/renewal-sop-integration-20260928'
RUNTIME = Path('D:/CodexRuntime/function-agents-integration')
BROWSER = RUNTIME / 'renewal-sop-browser-20260928-01'
EXTENSIONS = {'.py', '.js', '.css', '.html', '.ps1', '.cmd', '.json', '.txt'}
SCOPES = {'integration002': ROOT, 'integration003': PROJECTS / 'PRJ-202609-003/integration',
          'integration004': PROJECTS / 'PRJ-202609-004/integration',
          'finance006': PROJECTS / 'PRJ-202608-006/source/finance-receipts'}
USER_FILES = {
    'PROGRESS.md': '0ebe893c862dece400cc05501fb649afa897af10f28560de81e7a62e28441878',
    'scripts/Check-Login.cmd': '253c4bf3b71f4b0b77b05f5f3abf716c0715d773a43fb27b3b9733e5d7dfd358',
    'scripts/Check-Login.ps1': '08253bcd4471a2f5e94751e07d61ce6677864c8a2db430a58abdf2a3a3494a31',
    'scripts/Check-Login.py': '389eb29809be44d484b997c10705b8a3a3d4d15ed49d02192dabe254edaab7ff',
    'tests/test_login_diagnostic.py': '34fd7b1c801cb0fcbec653b2e13a507096d931869837c304bc7b40424c8259dc',
}


def metadata(path):
    raw = path.read_bytes()
    return {'bytes': len(raw), 'sha256': sha256(raw).hexdigest()}


def save(name, value):
    target = DOSSIER / name
    if target.exists() or target.parent.resolve() != DOSSIER.resolve():
        raise ValueError('Fresh formal proof required; no overwrite.')
    target.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def git(root, *args):
    return subprocess.run(['git', '-C', str(root), *args], check=True, capture_output=True).stdout.decode('utf-8')


def capture():
    scopes = []
    for scope, root in SCOPES.items():
        files = []
        for name in sorted(set(git(root, 'ls-files', '-c', '-o', '--exclude-standard', '-z').split('\0')) - {''}):
            path = root / name
            if path.suffix.lower() not in EXTENSIONS:
                continue
            if path.is_symlink() or path.is_junction() or not path.resolve().is_relative_to(root.resolve()):
                raise ValueError('Source link or escaped source refused.')
            files.append({'path': name, **metadata(path)})
        scopes.append({'scope': scope, 'root': str(root), 'head': git(root, 'rev-parse', 'HEAD').strip(),
                       'branch': git(root, 'branch', '--show-current').strip(), 'count': len(files), 'files': files})
    user = {name: metadata(ROOT / name)['sha256'] for name in USER_FILES}
    if user != USER_FILES:
        raise ValueError('Existing user bytes changed; stop before staging anything.')
    return {'captured_at': datetime.now(timezone.utc).isoformat(),
            'source_scope': 'Git tracked and non-ignored source/config/fixture files in four explicit repositories.',
            'extensions': sorted(EXTENSIONS), 'scopes': scopes, 'user_changes': user}


def xml_proof(path):
    xml = ET.parse(path).getroot()
    suites = [xml] if xml.tag == 'testsuite' else list(xml.findall('testsuite'))
    totals = {key: sum(int(suite.attrib.get(key, 0)) for suite in suites)
              for key in ('tests', 'failures', 'errors', 'skipped')}
    totals['seconds'] = sum(float(suite.attrib.get('time', 0)) for suite in suites)
    nodes = [case.attrib['classname'] + '::' + case.attrib['name'] for case in xml.iter('testcase')]
    if len(nodes) != totals['tests'] or len(set(nodes)) != len(nodes):
        raise ValueError('Actual XML case count or precise IDs differ.')
    return {**totals, **metadata(path), 'nodes': sorted(nodes)}


def copy_evidence(source, artifacts):
    if source.is_symlink() or not source.resolve().is_relative_to(RUNTIME.resolve()):
        raise ValueError('Only direct owned runtime evidence permitted.')
    destination = DOSSIER / 'evidence' / source.name
    destination.parent.mkdir(exist_ok=True)
    expected = metadata(source)
    if destination.exists():
        if metadata(destination) != expected:
            raise ValueError('Prior artifact differs; no overwrite.')
    else:
        shutil.copyfile(source, destination)
    if metadata(destination) != expected:
        raise ValueError('Formal copy byte mismatch.')
    artifacts[str(destination.relative_to(DOSSIER))] = {**expected, 'source': str(source)}


def reminder_initialization_proof(before, after):
    old, new = before['admin']['payload'], after['admin']['payload']
    old_rows = {row['id']: row for row in old['records']}
    new_rows = {row['id']: row for row in new['records']}
    added = set(new_rows) - set(old_rows)
    if (not set(old_rows) <= set(new_rows) or any(row != new_rows[key] for key, row in old_rows.items())
            or old['commands'] != new['commands'] or new['events'][:len(old['events'])] != old['events']
            or before['workflow'] != after['workflow'] or len(added) != 1
            or len(new['events']) != len(old['events']) + 1):
        raise ValueError('Initial reminder scan changed existing native bytes, commands, audit or workflow facts.')
    added_id = added.pop(); row = new_rows[added_id]; data = json.loads(row['data'])
    source = json.loads(new_rows[data['case_id']]['data'])
    due = (date.fromisoformat(source['valid_until']) - timedelta(days=source['lead_days'])).isoformat()
    event = new['events'][-1]
    if (row['kind'] != 'renewal_reminder' or row['version'] != 1 or source['status'] != 'active' or source['pending'] is not None
            or data['step'] != 'start' or data['source_type'] != 'renewal' or data['source_epoch'] != [due, 0, 0, source['period_no']]
            or data['status'] != 'scheduled' or data['due'] != due or data['unread'] is not False
            or data['notification_count'] != 0 or data['delivered_key'] is not None or data['history']
            or event['object_id'] != added_id or event['action'] != 'created' or event['version'] != 1):
        raise ValueError('The only added record must be the expected scheduled next-cycle start reminder.')
    return {'unchanged_existing_native_records': len(old_rows), 'unchanged_native_commands': len(old['commands']),
            'unchanged_original_audit_prefix': len(old['events']), 'unchanged_full_workflow_envelope': True,
            'only_added_record': {'id': added_id, 'kind': row['kind'], 'period_no': source['period_no'], 'due': due,
                                  'state': 'scheduled', 'notifications': 0},
            'before_adminSHA': before['admin']['sha256'], 'after_adminSHA': after['admin']['sha256']}


def collect(logs, output, diagnostics):
    sys.path.insert(0, str(ROOT))
    from core.renewal_archive_verify import verify
    artifacts, proofs, packages = {}, {}, []
    backup_path = RUNTIME / 'renewal-sop-browser-data-20260928-03/browser-backup-after-scan.json'
    backup = json.loads(backup_path.read_text(encoding='utf-8'))
    initial = json.loads((backup_path.parent / 'browser-backup.json').read_text(encoding='utf-8'))
    reminder_delta = reminder_initialization_proof(initial, backup)
    fixture = backup['fixture']
    if fixture['synthetic'] is not True:
        raise ValueError('Synthetic fixture required.')
    for name in diagnostics:
        path = BROWSER / name
        if path.parent != BROWSER:
            raise ValueError('Unexpected diagnostic log.')
        copy_evidence(path, artifacts)
    for argument in logs:
        label, name = argument.split('=', 1)
        path = BROWSER / name
        if path.parent != BROWSER:
            raise ValueError('Unexpected browser log.')
        lines = path.read_text(encoding='utf-8').splitlines()
        proof = json.loads(lines[lines.index('### Result') + 1])
        if proof.get('status') != 'PASS':
            raise ValueError('Actual complete browser PASS required.')
        if label in {'restart', 'restored'} and any(proof[key] != fixture[key] for key in ('adminSHA', 'workflowSHA')):
            raise ValueError('Actual recovery differs from the saved full envelopes.')
        proofs[label] = proof; copy_evidence(path, artifacts)
        for shot in [*proof.get('shots', []), *([proof['screenshot']] if 'screenshot' in proof else [])]:
            if not (BROWSER / shot).resolve().is_relative_to(BROWSER.resolve()):
                raise ValueError('Screenshot escaped the owned browser outputs.')
            copy_evidence(BROWSER / shot, artifacts)
        for item in proof.get('packages', proof.get('results', [])):
            if 'zip' not in item:
                continue
            path = BROWSER / item['zip']; actual = metadata(path)
            if not path.resolve().is_relative_to(BROWSER.resolve()):
                raise ValueError('ZIP escaped the owned browser outputs.')
            if actual != {'bytes': item['bytes'], 'sha256': item['httpSHA']} or item['headerSHA'] != actual['sha256']:
                raise ValueError('Saved UI ZIP/header/exact bytes differ.')
            result = verify(path)
            if result['workflow_id'] not in {case['id'] for case in fixture['cases']}:
                raise ValueError('Another fixture was included.')
            packages.append({'zip': path.name, **actual, 'trusted_source_verification': result})
            copy_evidence(path, artifacts)
    for name in ['renewal-content-red-20260928-01.xml', 'renewal-sop-red-20260928-01.xml',
                 'renewal-archive-red-20260928-01.xml', 'renewal-archive-green-20260928-01.xml',
                 'renewal-combined-green-20260928-02.xml']:
        copy_evidence(RUNTIME / name, artifacts)
    value = {'captured_at': datetime.now(timezone.utc).isoformat(), 'artifacts': artifacts,
             'browser': proofs, 'actual_ui_packages': packages,
             'expected_initial_reminder_scan': reminder_delta,
             'private_backup_metadata_only': {**metadata(backup_path), 'fixture': fixture,
                 'full_envelopes_copied_to_formal_dossier': False},
             'targeted': xml_proof(RUNTIME / 'renewal-combined-green-20260928-02.xml')}
    save(output, value)
    print(json.dumps({'result': 'PASS', 'output': output, 'artifacts': len(artifacts),
                      'actual_ui_packages': len(packages), 'targeted': value['targeted']['tests']}, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['freeze', 'final', 'collect'])
    parser.add_argument('--ui-log', action='append', default=[])
    parser.add_argument('--diagnostic-log', action='append', default=[])
    parser.add_argument('--output', default='ARTIFACTS.json')
    parser.add_argument('--full-xml')
    parser.add_argument('--full-exit', type=int)
    args = parser.parse_args()
    if args.action == 'collect':
        collect(args.ui_log, args.output, args.diagnostic_log); return
    proof = capture()
    if args.action == 'final':
        previous = json.loads((DOSSIER / 'SOURCE-REVISION-FREEZE.json').read_text(encoding='utf-8'))
        if proof['scopes'] != previous['scopes'] or proof['user_changes'] != previous['user_changes']:
            raise ValueError('Frozen inventories, bytes, SHA, heads or branches changed during the full run.')
        if args.full_exit != 0 or not args.full_xml:
            raise ValueError('Actual successful terminal result and full XML required.')
        full = xml_proof(RUNTIME / args.full_xml)
        targeted = xml_proof(RUNTIME / 'renewal-combined-green-20260928-02.xml')
        if not full['tests'] or any(full[key] for key in ('failures', 'errors', 'skipped')) or not set(targeted['nodes']) <= set(full['nodes']):
            raise ValueError('Full regression or exact targeted subset failed.')
        proof.update(matches_frozen_scope=True, declared_terminal_exit=args.full_exit,
                     full=full, targeted=targeted, exact_targeted_subset=True)
    name = 'SOURCE-REVISION-FREEZE.json' if args.action == 'freeze' else 'FULL-VERIFICATION.json'
    save(name, proof)
    print(json.dumps({'result': 'PASS', 'output': name, 'source_files': sum(item['count'] for item in proof['scopes']),
                      'full_tests': proof.get('full', {}).get('tests')}, ensure_ascii=False))


if __name__ == '__main__':
    main()
