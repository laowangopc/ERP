"""Snapshot finance source selection; all roots and credentials are synthetic."""
from hashlib import sha256
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
from types import SimpleNamespace
from contextlib import nullcontext

import pytest

PREFIX = 'projects/PRJ-202608-006/source/finance-receipts/app/'
INTEGRATION = Path(__file__).resolve().parents[1]


def write(root, name, raw):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return path


def repin(root, value):
    raw = json.dumps(value, indent=2).encode('utf-8')
    write(root, 'integration-manifest.json', raw)
    return sha256(raw).hexdigest()


@pytest.fixture
def release(tmp_path):
    root = tmp_path / 'release'
    root.mkdir()
    reference = Path(os.environ.get('PRJ002_FINANCE_REFERENCE_APP',
        str(INTEGRATION.parents[1] / 'PRJ-202608-006/source/finance-receipts/app')))
    assert reference.is_dir()
    current = {}
    for path in sorted(reference.rglob('*')):
        if not path.is_file() or '__pycache__' in path.parts:
            continue
        relative = path.relative_to(reference).as_posix()
        current[PREFIX + relative] = b'# SYNTHETIC, NEVER A REAL FINANCE DOCUMENT\n'
    assert PREFIX + 'src/finance_receipts/runtime/service.py' in current
    current[PREFIX + 'src/finance_receipts/runtime/service.py'] = (
        b'def serve_runtime(*args, **kwargs):\n return {"marker":"CURRENT", "module":__file__, "offline":kwargs.get("offline_preview",False)}\n')
    frozen = {
        'finance/app/src/finance_receipts/__init__.py': b'# SYNTHETIC FROZEN\n',
        'finance/app/src/finance_receipts/runtime/__init__.py': b'# SYNTHETIC FROZEN\n',
        'finance/app/src/finance_receipts/runtime/service.py':
            b'def serve_runtime(*args, **kwargs):\n return {"marker":"FROZEN", "module":__file__}\n',
        'finance/fixtures/manifest.json': b'{"synthetic_test_fixture":true}',
    }
    assets = {'projects/PRJ-202608-006/source/finance-receipts/' + name[len('finance/'):]: raw
              for name, raw in frozen.items() if name.startswith('finance/fixtures/')}
    files = {**current, **frozen, **assets}
    for name, raw in files.items():
        write(root, name, raw)
    manifest = dict(schema='function-lab-package/1', version='0.1.0-rc.1-lan',
        source_snapshot_sha256='a' * 64,
        source_sha256={name: sha256(raw).hexdigest() for name, raw in current.items()},
        files={name: dict(size=len(raw), sha256=sha256(raw).hexdigest()) for name, raw in files.items()})
    digest = repin(root, manifest)
    return root, manifest, digest


CHILD = r'''
import json,os,runpy,socket,sqlite3,sys
from pathlib import Path
entry,root,pin,expected=sys.argv[1:]
root=Path(root)
def forbidden(*args,**kwargs):raise AssertionError('No network or SQLite in source-selection probe')
socket.socket.connect=forbidden
sqlite3.connect=forbidden
scope=runpy.run_path(entry)
g=scope['main'].__globals__
g['verify_finance']=lambda value:root/'finance'
class SyntheticCredentials:
 def __init__(self,*args,**kwargs):pass
g['ServiceCredentials']=SyntheticCredentials
sys.argv=[entry,'--package',str(root/'finance'),'--data-root',str(root/'NEVER-CREATE-DATA'),
 '--identity-root',str(root/'NEVER-CREATE-IDENTITY'),'--port','59001','--instance-id','synthetic-source-probe',
 '--release-manifest-sha256',pin]
result=scope['main']()
assert result['marker']==expected,result
assert Path(result['module']).is_relative_to(root/'projects/PRJ-202608-006/source/finance-receipts/app/src')
assert not (root/'NEVER-CREATE-DATA').exists() and not (root/'NEVER-CREATE-IDENTITY').exists()
print(json.dumps(result))
'''


def test_actual_finance_entry_uses_verified_current_source_not_frozen(release):
    root, manifest, digest = release
    entry = Path(os.environ.get('PRJ002_FINANCE_ENTRY', str(INTEGRATION / 'deploy/finance_live.py')))
    environment = {key: value for key, value in os.environ.items() if key.upper() in
        {'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'PATH', 'PATHEXT', 'TEMP', 'TMP'}}
    environment.update(FUNCTION_LAB_PASSWORD='Synthetic-Test-2026!',
                       FUNCTION_SILICONFLOW_API_KEY='synthetic-not-a-real-provider-key', PYTHONDONTWRITEBYTECODE='1')
    child = subprocess.run([sys.executable, '-I', '-B', '-X', 'utf8', '-c', CHILD,
        str(entry), str(root), digest, 'CURRENT'], env=environment, capture_output=True, timeout=45,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    assert child.returncode == 0, child.stderr.decode('utf-8', errors='replace')
    assert json.loads(child.stdout)['marker'] == 'CURRENT'


ENTRY_GUARD_CHILD = r'''
import json,os,runpy,socket,sqlite3,sys
from pathlib import Path
entry,root,pin,mode=sys.argv[1:]
root=Path(root)
def forbidden(*args,**kwargs):raise AssertionError('No network or SQLite in entry guard probe')
socket.socket.connect=forbidden
sqlite3.connect=forbidden
scope=runpy.run_path(entry)
g=scope['main'].__globals__
g['verify_finance']=lambda value:root/'finance'
class NoCredentials:
 def __init__(self,*a,**k):raise AssertionError('Credential initialization must not occur')
g['ServiceCredentials']=NoCredentials
data=root/'NEVER-CREATE-DATA'
if mode.startswith('offline'):
 owner=root/'synthetic-owner'
 owner.mkdir()
 (owner/'SYNTHETIC_ONLY').write_bytes(b'function-agents-integration/1\n')
 data=owner/'finance'
 os.environ['WZ_FINANCE_OFFLINE_PREVIEW_PASSWORD']='Synthetic-Offline-2026!'
sys.argv=[entry,'--package',str(root/'finance'),'--data-root',str(data),
 '--identity-root',str(root/'NEVER-CREATE-IDENTITY'),'--port','59001','--instance-id','synthetic-guard',
 '--release-manifest-sha256',pin]
if mode.startswith('offline'):sys.argv.append('--offline-preview')
if mode=='offline-good':
 os.environ.pop('FUNCTION_SILICONFLOW_API_KEY',None)
 result=scope['main']()
 assert result['marker']=='CURRENT' and result['offline'] is True,result
else:
 try:scope['main']()
 except ValueError:pass
 else:raise AssertionError('Unsafe entry was not refused')
assert not data.exists() and not (root/'NEVER-CREATE-IDENTITY').exists()
print(json.dumps({'mode':mode,'no_credentials':True,'no_data':True}))
'''


@pytest.mark.parametrize('mode', ['tampered', 'wrong-pin', 'offline-cloud-refused', 'offline-good'])
def test_actual_entry_guards_before_credentials_and_offline_isolation(release, mode):
    root, _, digest = release
    if mode == 'tampered':
        (root / PREFIX / 'src/finance_receipts/runtime/service.py').write_bytes(b'# modified\n')
    elif mode == 'wrong-pin':
        digest = 'b' * 64
    entry = Path(os.environ.get('PRJ002_FINANCE_ENTRY', str(INTEGRATION / 'deploy/finance_live.py')))
    environment = {key: value for key, value in os.environ.items() if key.upper() in
        {'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'PATH', 'PATHEXT', 'TEMP', 'TMP'}}
    environment.update(FUNCTION_LAB_PASSWORD='Synthetic-Test-2026!',
                       FUNCTION_SILICONFLOW_API_KEY='synthetic-not-a-real-provider-key', PYTHONDONTWRITEBYTECODE='1')
    child = subprocess.run([sys.executable, '-I', '-B', '-X', 'utf8', '-c', ENTRY_GUARD_CHILD,
        str(entry), str(root), digest, mode], env=environment, capture_output=True, timeout=45,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    assert child.returncode == 0, child.stderr.decode('utf-8', errors='replace')
    assert json.loads(child.stdout)['no_credentials'] is True


@pytest.fixture
def helper():
    path = Path(os.environ.get('PRJ002_FINANCE_SOURCE_HELPER', str(INTEGRATION / 'deploy/finance_source.py')))
    return SimpleNamespace(**runpy.run_path(str(path)))


def test_current_snapshot_selection_checks_all_files(release, helper):
    root, _, digest = release
    assert helper.select_finance_source(root / 'finance', digest) == root / PREFIX / 'src'


@pytest.mark.parametrize('pin', [None, '', 'a' * 64, 'A' * 64, '../manifest'])
def test_outer_manifest_requires_exact_trusted_pin(release, helper, pin):
    root, _, _ = release
    with pytest.raises(ValueError):
        helper.select_finance_source(root / 'finance', pin)


@pytest.mark.parametrize('mutation', [
    'schema', 'snapshot-digest', 'sources-type', 'files-type', 'required-file',
    'source-digest', 'path-traversal', 'backslash-path', 'size-bool', 'size-negative',
    'size-huge', 'digest-disagreement', 'files-omit', 'files-extra', 'case-collision',
])
def test_invalid_binding_is_never_silently_downgraded(release, helper, mutation):
    root, manifest, _ = release
    name = PREFIX + 'src/finance_receipts/runtime/service.py'
    if mutation == 'schema':
        manifest['schema'] = 'not-a-release'
    elif mutation == 'snapshot-digest':
        manifest['source_snapshot_sha256'] = 'unknown'
    elif mutation == 'sources-type':
        manifest['source_sha256'] = []
    elif mutation == 'files-type':
        manifest['files'] = []
    elif mutation == 'required-file':
        del manifest['source_sha256'][name]
        del manifest['files'][name]
    elif mutation == 'source-digest':
        manifest['source_sha256'][name] = 'unknown'
    elif mutation in {'path-traversal', 'backslash-path'}:
        bad = PREFIX + ('../outside.py' if mutation == 'path-traversal' else 'src\\outside.py')
        manifest['source_sha256'][bad] = 'a' * 64
    elif mutation.startswith('size-'):
        manifest['files'][name]['size'] = {'size-bool': True, 'size-negative': -1, 'size-huge': 10_000_001}[mutation]
    elif mutation == 'digest-disagreement':
        manifest['files'][name]['sha256'] = 'b' * 64
    elif mutation == 'files-omit':
        del manifest['files'][name]
    elif mutation == 'files-extra':
        manifest['files'][PREFIX + 'unlisted.py'] = dict(size=0, sha256=sha256(b'').hexdigest())
    elif mutation == 'case-collision':
        other = PREFIX + 'src/finance_receipts/runtime/SERVICE.py'
        manifest['source_sha256'][other] = manifest['source_sha256'][name]
        manifest['files'][other] = manifest['files'][name].copy()
    digest = repin(root, manifest)
    with pytest.raises(ValueError):
        helper.select_finance_source(root / 'finance', digest)


@pytest.mark.parametrize('mutation', ['changed', 'missing', 'extra', 'hardlink'])
def test_actual_tree_must_match_sealed_source(release, helper, mutation):
    root, _, digest = release
    path = root / PREFIX / 'src/finance_receipts/runtime/service.py'
    if mutation == 'changed':
        path.write_bytes(b'# altered current source\n')
    elif mutation == 'missing':
        path.unlink()
    elif mutation == 'extra':
        write(root, PREFIX + 'src/finance_receipts/undocumented.py', b'# not in snapshot\n')
    else:
        os.link(path, root / 'synthetic-hardlink')
    with pytest.raises((ValueError, FileNotFoundError)):
        helper.select_finance_source(root / 'finance', digest)


@pytest.mark.parametrize('raw', [b'{"schema":1,"schema":2}', b'{"schema":NaN}', b'[]', b'{broken'])
def test_strict_manifest_json(release, helper, raw):
    root, _, _ = release
    write(root, 'integration-manifest.json', raw)
    with pytest.raises(ValueError):
        helper.select_finance_source(root / 'finance', sha256(raw).hexdigest())


def test_bare_legacy_finance_is_explicit_not_a_source_fallback(tmp_path, helper):
    finance = tmp_path / 'bare/finance'
    finance.mkdir(parents=True)
    assert helper.select_finance_source(finance) is None
    with pytest.raises(ValueError):
        helper.select_finance_source(finance, 'a' * 64)


@pytest.mark.parametrize('mutation', ['manifest-absent', 'snapshot-absent'])
def test_complete_current_app_cannot_lose_its_binding(release, helper, mutation):
    root, manifest, _ = release
    if mutation == 'manifest-absent':
        (root / 'integration-manifest.json').unlink()
        digest = None
    else:
        del manifest['source_snapshot_sha256']
        digest = repin(root, manifest)
    with pytest.raises(ValueError):
        helper.select_finance_source(root / 'finance', digest)


def test_incomplete_historical_outer_package_keeps_legacy_compatibility(tmp_path, helper):
    root = tmp_path / 'historical'
    (root / 'finance').mkdir(parents=True)
    write(root, PREFIX + 'src/finance_receipts/__init__.py', b'# historical partial source\n')
    digest = repin(root, dict(schema='function-lab-package/1', files={}))
    assert helper.select_finance_source(root / 'finance', digest) is None


def test_preimported_other_generation_is_not_purged_or_reused(release, helper, monkeypatch):
    root, _, digest = release
    selected = helper.select_finance_source(root / 'finance', digest)
    stale = SimpleNamespace(__file__=str(root / 'finance/app/src/finance_receipts/__init__.py'))
    monkeypatch.setitem(sys.modules, 'finance_receipts', stale)
    before = sys.path[:]
    with pytest.raises(ValueError, match='already imported'):
        helper.activate_finance_source(selected)
    assert sys.modules['finance_receipts'] is stale and sys.path == before


def test_current_generation_can_activate_without_deleting_cached_modules(release, helper, monkeypatch):
    root, _, digest = release
    # A complete suite legitimately has other finance submodules imported.
    # Model this positive case in a fresh process instead of mixing a synthetic
    # top-level package with the suite's real, already-imported generation.
    # No production cache is purged or reloaded to make this test pass.
    helper_path = Path(os.environ.get('PRJ002_FINANCE_SOURCE_HELPER', str(INTEGRATION / 'deploy/finance_source.py')))
    program = r'''
import json,runpy,sys
from pathlib import Path
from types import SimpleNamespace
helper,root,digest=sys.argv[1:]
scope=runpy.run_path(helper)
selected=scope['select_finance_source'](Path(root)/'finance',digest)
module=SimpleNamespace(__file__=str(selected/'finance_receipts/__init__.py'),
 __path__=[str(selected/'finance_receipts')])
child=SimpleNamespace(__file__=str(selected/'finance_receipts/runtime/service.py'))
sys.modules['finance_receipts']=module
sys.modules['finance_receipts.runtime.service']=child
before={name:value for name,value in sys.modules.items() if name=='finance_receipts' or name.startswith('finance_receipts.')}
scope['activate_finance_source'](selected)
assert sys.path[0]==str(selected) and sys.modules['finance_receipts'] is module
assert all(sys.modules.get(name) is value for name,value in before.items())
print(json.dumps({'same_generation':True,'cached_modules_kept':len(before)}))
'''
    environment = {key: value for key, value in os.environ.items() if key.upper() in
        {'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'PATH', 'PATHEXT', 'TEMP', 'TMP'}}
    child = subprocess.run([sys.executable, '-I', '-B', '-X', 'utf8', '-c', program,
        str(helper_path), str(root), digest], env=environment, capture_output=True, timeout=45,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    assert child.returncode == 0, child.stderr.decode('utf-8', errors='replace')
    assert json.loads(child.stdout) == {'same_generation': True, 'cached_modules_kept': 2}


@pytest.mark.parametrize('mutation', ['missing', 'wrong', 'real-data', 'hardlink', 'wrong-child'])
def test_offline_child_requires_existing_synthetic_owner(tmp_path, helper, mutation):
    owner = tmp_path / 'owner'
    owner.mkdir()
    marker = write(owner, 'SYNTHETIC_ONLY', b'function-agents-integration/1\n')
    target = owner / 'finance'
    if mutation == 'missing':
        marker.unlink()
    elif mutation == 'wrong':
        marker.write_bytes(b'not-synthetic\n')
    elif mutation == 'real-data':
        write(owner, 'REAL_DATA', b'function-agents-real-data/1\n')
    elif mutation == 'hardlink':
        os.link(marker, owner / 'synthetic-marker-link')
    else:
        target = owner / 'other-child'
    with pytest.raises((ValueError, FileNotFoundError)):
        helper.require_offline_root(target)
    assert not target.exists()


def test_offline_owner_validation_never_initializes_data(tmp_path, helper):
    owner = tmp_path / 'synthetic'
    write(owner, 'SYNTHETIC_ONLY', b'function-agents-integration/1\n')
    root = owner / 'finance'
    assert helper.require_offline_root(root) == root
    assert not root.exists()


@pytest.mark.parametrize('production', [False, True])
def test_parent_rejects_unbound_source_before_data_initialization(release, tmp_path, monkeypatch, production):
    root, _, _ = release
    entry = Path(os.environ.get('PRJ002_FINANCE_ENTRY', str(INTEGRATION / 'deploy/finance_live.py')))
    scope = runpy.run_path(str(entry.parents[1] / 'run.py'))
    globals_ = scope['run'].__globals__
    monkeypatch.setitem(globals_, 'verify_finance', lambda value: root / 'finance')
    monkeypatch.setenv('FUNCTION_LAB_PASSWORD', 'Synthetic-Parent-2026!')
    target = tmp_path / 'NEVER-INITIALIZE'
    args = SimpleNamespace(production=production, synthetic_only=not production,
        finance_package=root / 'finance', release_manifest_sha256=None, data_root=target)
    with pytest.raises(ValueError, match='pin required'):
        scope['run'](args)
    assert not target.exists()


@pytest.mark.parametrize('production', [False, True])
def test_parent_forwards_pin_to_current_child_and_isolates_offline_credentials(
        release, tmp_path, monkeypatch, production):
    root, _, digest = release
    entry = Path(os.environ.get('PRJ002_FINANCE_ENTRY', str(INTEGRATION / 'deploy/finance_live.py')))
    scope = runpy.run_path(str(entry.parents[1] / 'run.py'))
    globals_ = scope['run'].__globals__
    captured = {}
    monkeypatch.setitem(globals_, 'verify_finance', lambda value: root / 'finance')
    monkeypatch.setitem(globals_, 'instance_lock', lambda value: nullcontext())
    monkeypatch.setitem(globals_, 'free_port', lambda value: None)
    monkeypatch.setitem(globals_, 'create_app', lambda *a, **k: object())
    monkeypatch.setenv('FUNCTION_LAB_PASSWORD', 'Synthetic-Parent-2026!')
    monkeypatch.setenv('FUNCTION_SILICONFLOW_API_KEY', 'synthetic-not-a-provider-key')

    class Child:
        pid = 59001
        def poll(self): return None
        def terminate(self): captured['terminated_owned_child'] = True
        def wait(self, timeout): return 0

    def spawn(command, **kwargs):
        captured.update(command=command, environment=kwargs['env'])
        return Child()

    class Client:
        def __init__(self, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def get(self, url):
            command = captured['command']
            instance = command[command.index('--instance-id') + 1]
            return SimpleNamespace(status_code=200, json=lambda: {'instance_id': instance})

    monkeypatch.setattr(globals_['subprocess'], 'Popen', spawn)
    monkeypatch.setattr(globals_['httpx'], 'Client', Client)
    monkeypatch.setattr(globals_['uvicorn'], 'Config', lambda *a, **k: object())
    monkeypatch.setattr(globals_['uvicorn'], 'Server', lambda *a: SimpleNamespace(run=lambda: None))
    target = tmp_path / ('production-fixture' if production else 'synthetic-fixture')
    args = SimpleNamespace(production=production, synthetic_only=not production,
        finance_package=root / 'finance', release_manifest_sha256=digest, data_root=target,
        port=59002, finance_port=59003, knowledge_url=None, knowledge_root=None,
        local_model_origin=None, local_model_id=None, harness_config=None)
    scope['run'](args)
    command, environment = captured['command'], captured['environment']
    assert command[3] == str(entry)
    assert command[command.index('--release-manifest-sha256') + 1] == digest
    assert ('--offline-preview' in command) is not production
    assert ('FUNCTION_SILICONFLOW_API_KEY' in environment) is production
    assert ('WZ_FINANCE_OFFLINE_PREVIEW_PASSWORD' in environment) is not production
    assert captured['terminated_owned_child'] is True


def test_installed_supervisor_passes_its_existing_trusted_manifest_pin():
    import ast
    entry = Path(os.environ.get('PRJ002_FINANCE_ENTRY', str(INTEGRATION / 'deploy/finance_live.py')))
    tree = ast.parse((entry.parent / 'host.py').read_text(encoding='utf-8'))
    commands = [node.value for node in ast.walk(tree) if isinstance(node, ast.Assign)
                and any(isinstance(target, ast.Name) and target.id == 'command' for target in node.targets)]
    assert len(commands) == 1
    values = commands[0].elts
    position = next(i for i, node in enumerate(values)
                    if isinstance(node, ast.Constant) and node.value == '--release-manifest-sha256')
    assert ast.dump(values[position + 1]) == ast.dump(ast.parse('cfg["manifest_sha256"]', mode='eval').body)


def test_current_replay_assets_are_bound_to_both_sealed_inventories(release, helper):
    root, _, digest = release
    selected = helper.verify_offline_replay(root / 'finance', digest)
    assert selected == root / 'projects/PRJ-202608-006/source/finance-receipts/fixtures'


@pytest.mark.parametrize('mutation', ['changed', 'missing', 'unlisted', 'manifest-disagrees', 'wrong-pin', 'hardlink'])
def test_current_replay_cannot_adopt_other_fixtures(release, helper, mutation):
    root, manifest, digest = release
    name = 'projects/PRJ-202608-006/source/finance-receipts/fixtures/manifest.json'
    path = root / name
    if mutation == 'changed': path.write_bytes(b'{"other":true}')
    elif mutation == 'missing': path.unlink()
    elif mutation == 'unlisted': write(root, 'projects/PRJ-202608-006/source/finance-receipts/fixtures/other.pdf', b'not registered')
    elif mutation == 'manifest-disagrees':
        manifest['files'][name]['sha256'] = 'a' * 64
        digest = repin(root, manifest)
    elif mutation == 'wrong-pin': digest = 'c' * 64
    else: os.link(path, root / 'synthetic-replay-hardlink')
    with pytest.raises((ValueError, FileNotFoundError)):
        helper.verify_offline_replay(root / 'finance', digest)
