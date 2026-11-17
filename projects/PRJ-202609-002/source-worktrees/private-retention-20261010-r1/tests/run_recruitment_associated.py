"""Bounded, fresh-root associated regression; preserve terminal logs and source hashes."""
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET

HERE = Path(__file__).resolve().parents[1]
FORMAL = HERE.parent / 'deliverables' / 'recruitment-evidence-20261007-r1'
RUNTIME = Path('D:/CodexRuntime/function-agents-integration/recruitment-evidence-associated-20261007-r1')
TESTS = [
    'test_recruitment.py', 'test_recruitment_evidence.py', 'test_recruitment_ui_ownership.py',
    'test_employee_materials.py', 'test_employee_materials_ui_ownership.py',
    'test_employee_material_agent.py', 'test_employee_confirmed_history.py',
    'test_people_confirmed_archive.py', 'test_people_workflow_archive.py',
    'test_reminders.py', 'test_labor_sop_link.py', 'test_production_readiness.py',
    'test_production_policy.py',
]


def stamp():
    return datetime.now(timezone.utc).isoformat()


def save(name, data):
    with (FORMAL / name).open('x', encoding='utf-8') as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)


def sources():
    paths = [HERE / 'app.py', HERE / 'tests' / 'conftest.py']
    paths += [HERE / 'tests' / name for name in TESTS]
    for folder in [HERE / 'core', HERE / 'web', HERE.parent.parent / 'PRJ-202609-004' / 'integration' / 'people_domain']:
        paths += [path for path in folder.rglob('*') if path.is_file() and path.suffix in {'.py', '.js', '.html', '.css'} and '__pycache__' not in path.parts]
    return {str(path):sha256(path.read_bytes()).hexdigest() for path in sorted(set(paths))}


def main():
    if sys.argv[1:] or RUNTIME.exists():
        raise SystemExit('Fresh fixed regression root required; no deletion or alternate target')
    for ancestor in RUNTIME.parents:
        if ancestor.is_symlink() or ancestor.is_junction():
            raise SystemExit('Linked runtime ancestor refused')
    for name in ('associated-r2.xml', 'associated-r2.stdout.log', 'associated-r2.stderr.log', 'ASSOCIATED-R2-START.json', 'ASSOCIATED-R2-TERMINAL.json'):
        if (FORMAL / name).exists():
            raise SystemExit('Existing evidence preserved')
    before = sources()
    RUNTIME.mkdir()
    command = [sys.executable, '-B', '-m', 'pytest', *['tests/' + name for name in TESTS],
               '-q', '--tb=short', '-p', 'no:cacheprovider',
               '--basetemp=' + str(RUNTIME / 'pytest-tmp'),
               '--junitxml=' + str(FORMAL / 'associated-r2.xml')]
    save('ASSOCIATED-R2-START.json', {'state':'STARTING', 'at':stamp(), 'runtime':str(RUNTIME),
        'command':command, 'source_sha256':before, 'source_guard_scope':'Listed tests, setup, app, core, web and people domain; not a complete four-domain release snapshot',
        'synthetic_only':True, 'center_modified':False, 'cloud_requests':0})
    with (FORMAL / 'associated-r2.stdout.log').open('x', encoding='utf-8') as out, (FORMAL / 'associated-r2.stderr.log').open('x', encoding='utf-8') as err:
        child = subprocess.Popen(command, cwd=HERE, stdout=out, stderr=err)
        print('ASSOCIATED_PID', child.pid, flush=True)
        code = child.wait()
    counts = {'tests':0, 'failures':0, 'errors':0, 'skipped':0}
    result = FORMAL / 'associated-r2.xml'
    if result.exists():
        for suite in ET.parse(result).getroot().iter('testsuite'):
            for name in counts:
                counts[name] += int(suite.get(name, '0'))
    unchanged = sources() == before
    save('ASSOCIATED-R2-TERMINAL.json', {'state':'TERMINAL', 'at':stamp(), 'actual_exit_code':code,
        'counts':counts, 'guarded_sources_unchanged':unchanged, 'pid':child.pid,
        'passed':code == 0 and unchanged and counts['tests'] > 0 and all(counts[name] == 0 for name in ('failures','errors','skipped'))})
    print(json.dumps({'exit_code':code, 'counts':counts, 'guarded_sources_unchanged':unchanged}), flush=True)
    raise SystemExit(code if unchanged else 2)


if __name__ == '__main__':
    main()
