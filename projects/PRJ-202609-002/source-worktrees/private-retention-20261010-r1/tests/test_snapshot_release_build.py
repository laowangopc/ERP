"""A pinned source export must build without Git or ambient working-tree files."""
from pathlib import Path
from hashlib import sha256
import io
import json
import runpy
from types import SimpleNamespace
from zipfile import ZipFile
import pytest

PREFIX = 'projects/PRJ-202609-002/integration/'


def pin(raw):
    return {'size': len(raw), 'sha256': sha256(raw).hexdigest()}


def write(root, relative, raw):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return path


def json_file(root, relative, value):
    raw = json.dumps(value, ensure_ascii=False, indent=2).encode('utf-8')
    path = write(root, relative, raw)
    return path, sha256(raw).hexdigest()


def source_fixture(root, files=None):
    files = files or {PREFIX + 'app.py': b'# synthetic source\n',
                      PREFIX + 'agents/harness_runtime/worker.mjs': b'export const synthetic = true;\n',
                      PREFIX + 'scripts/Install-Center.cmd': b'@echo off\r\n',
                      PREFIX + 'tests/fixtures/sample.json': b'{"synthetic":true}'}
    for relative, raw in files.items():
        write(root, relative, raw)
    rows = {key: {'bytes': len(raw), 'sha256': sha256(raw).hexdigest()} for key, raw in files.items()}
    path, digest = json_file(root, 'source-manifest.json', {'source_pins': rows, 'source_files': len(rows)})
    return path, digest, files


@pytest.fixture
def snapshot():
    return builder()['snapshot_builder']()


def builder():
    import os
    script = os.environ.get('PRJ002_SNAPSHOT_BUILD_SCRIPT')
    path = Path(script) if script else Path(__file__).resolve().parents[1] / 'scripts/Build-Integration.py'
    return runpy.run_path(str(path))


def test_export_builder_exposes_explicit_pinned_snapshot_path():
    import inspect
    parameters = inspect.signature(builder()['build']).parameters
    assert {'source_manifest', 'source_manifest_sha256', 'inputs_manifest',
            'inputs_manifest_sha256'} <= set(parameters), (
        'An archived source export has no Git index: the release builder needs an explicit pinned snapshot path.')


def test_source_export_preserves_modules_and_excludes_ambient_files(snapshot, tmp_path):
    path, digest, files = source_fixture(tmp_path)
    write(tmp_path, PREFIX + 'secrets.env', b'SYNTHETIC_UNDECLARED_NEVER_PACKAGE')
    write(tmp_path, PREFIX + 'tests/private_notes.py', b'SYNTHETIC_UNDECLARED_NEVER_PACKAGE')
    assert snapshot.source_files(tmp_path, path, digest) == files
    assert not (tmp_path / '.git').exists()


@pytest.mark.parametrize('digest', [None, '', '0' * 64, 'A' * 64, 'not-a-digest'])
def test_source_pin_is_mandatory_and_exact(snapshot, tmp_path, digest):
    path, _, _ = source_fixture(tmp_path)
    with pytest.raises(ValueError):
        snapshot.source_files(tmp_path, path, digest)


@pytest.mark.parametrize('change', ['bytes', 'removed', 'wrong-count', 'boolean-count', 'boolean-size', 'wrong-hash'])
def test_source_drift_and_invalid_inventory_are_refused(snapshot, tmp_path, change):
    path, digest, files = source_fixture(tmp_path)
    first = next(iter(files))
    value = json.loads(path.read_bytes())
    if change == 'bytes':
        write(tmp_path, first, b'CHANGED')
    elif change == 'removed':
        # Point the new test inventory at a never-created member; no deletion.
        value['source_pins'][PREFIX + 'missing.py'] = value['source_pins'].pop(first)
    elif change == 'wrong-count':
        value['source_files'] += 1
    elif change == 'boolean-count':
        value['source_files'] = True
    elif change == 'boolean-size':
        value['source_pins'][first]['bytes'] = True
    else:
        value['source_pins'][first]['sha256'] = 'f' * 64
    if change != 'bytes':
        path, digest = json_file(tmp_path, 'modified-source-manifest.json', value)
    with pytest.raises(ValueError):
        snapshot.source_files(tmp_path, path, digest)


@pytest.mark.parametrize('relative', ['../outside.py', '/absolute.py', 'C:/outside.py',
    PREFIX + 'core/../secret.py', PREFIX + 'core\\secret.py', PREFIX + 'CON.txt',
    PREFIX + 'core/file.py ', PREFIX + 'core//file.py', 'projects/PRJ-209901-999/app.py',
    PREFIX + 'data.sqlite3', PREFIX + 'COM¹.txt', PREFIX + 'ＬＰＴ１.py', PREFIX + 'ＡＵＸ.txt'])
def test_snapshot_member_boundaries(snapshot, tmp_path, relative):
    value = {'source_pins': {relative: {'bytes': 0, 'sha256': sha256(b'').hexdigest()}}}
    path, digest = json_file(tmp_path, 'unsafe-source.json', value)
    with pytest.raises(ValueError):
        snapshot.source_files(tmp_path, path, digest)


def test_duplicate_json_and_case_collisions_are_refused(snapshot, tmp_path):
    raw = b'{"source_pins":{},"source_pins":{}}'
    path = write(tmp_path, 'duplicate.json', raw)
    with pytest.raises(ValueError, match='JSON'):
        snapshot.source_files(tmp_path, path, sha256(raw).hexdigest())
    path, _, files = source_fixture(tmp_path)
    value = json.loads(path.read_bytes())
    first = next(iter(files))
    # Ensure this is a true same-name case alias, not another file.
    value['source_pins'] = {first: value['source_pins'][first], first.replace('app.py', 'APP.py'): value['source_pins'][first]}
    value['source_files'] = 2
    path, digest = json_file(tmp_path, 'case-collision.json', value)
    with pytest.raises(ValueError, match='Duplicate'):
        snapshot.source_files(tmp_path, path, digest)


def test_source_manifest_cannot_choose_another_root(snapshot, tmp_path):
    path, _, files = source_fixture(tmp_path)
    value = json.loads(path.read_bytes())
    value['source'] = 'C:/must-not-be-read/credentials'
    path, digest = json_file(tmp_path, 'portable.json', value)
    assert snapshot.source_files(tmp_path, path, digest) == files


@pytest.mark.parametrize('kind', ['symlink', 'junction', 'reparse'])
def test_link_refusal_branches_without_creating_links(snapshot, tmp_path, monkeypatch, kind):
    path, digest, _ = source_fixture(tmp_path)
    original = Path.is_symlink if kind == 'symlink' else Path.is_junction
    if kind in {'symlink', 'junction'}:
        monkeypatch.setattr(Path, 'is_symlink' if kind == 'symlink' else 'is_junction',
                            lambda item: item == tmp_path or original(item))
    else:
        original_stat = Path.lstat
        def metadata(item):
            result = original_stat(item)
            return SimpleNamespace(st_mode=result.st_mode, st_file_attributes=0x400) if item == tmp_path else result
        monkeypatch.setattr(Path, 'lstat', metadata)
    with pytest.raises(ValueError, match='[Ll]inked|Reparse'):
        snapshot.source_files(tmp_path, path, digest)


def runtime_fixture(root, *, harness):
    if harness:
        files = {'node/node.exe': b'SYNTHETIC_NOT_AN_EXECUTABLE', 'node/LICENSE.txt': b'SYNTHETIC_LICENSE',
                 'node_modules/synthetic-session.mjs': b'export const testOnly = true;'}
        for package, version in {'cordis': '4.0.1', **{item: '0.1.0-rc.8' for item in
                ('dsh-system-prompt', 'dsh-tools', 'dsh-scope', 'dsh-agent', 'dsh-session', 'dsh-agent-loop', 'dsh-llm')}}.items():
            files['node_modules/@deepseek-ai/' + package + '/package.json'] = json.dumps(
                {'name': '@deepseek-ai/' + package, 'version': version}).encode()
        manifest = {'schema': 'function-harness-runtime/1', 'platform': 'win32-x64',
                    'toolchain': {'node': '26.11.1', 'harness_sdk': '0.1.0-rc.8', 'cordis': '4.0.1'}}
        filename = 'harness-runtime-manifest.json'
    else:
        files = {'rapidocr/models/synthetic.onnx': b'SYNTHETIC_NOT_A_MODEL', 'LICENSE.txt': b'SYNTHETIC_LICENSE'}
        manifest = {'schema': 'function-ocr-runtime/1'}
        filename = 'ocr-runtime-manifest.json'
    for relative, raw in files.items():
        write(root, relative, raw)
    manifest['files'] = {key: pin(raw) for key, raw in files.items()}
    path, _ = json_file(root, filename, manifest)
    return {'root': str(root), 'manifest': {'path': str(path), **pin(path.read_bytes())}}, files


@pytest.mark.parametrize('harness', [True, False])
def test_offline_runtime_exact_inventory(snapshot, tmp_path, harness):
    locator, files = runtime_fixture(tmp_path, harness=harness)
    write(tmp_path, 'unlisted.txt', b'PRIVATE_SYNTHETIC_UNLISTED')
    models = None if harness else {key: sha256(raw).hexdigest() for key, raw in files.items() if key.endswith('.onnx')}
    actual, raw = snapshot.runtime_files(locator, harness=harness, model_hashes=models)
    assert actual == files and sha256(raw).hexdigest() == locator['manifest']['sha256']


@pytest.mark.parametrize('harness', [True, False])
def test_explicit_external_ocr_inventory_does_not_mutate_shared_runtime(snapshot, tmp_path, harness):
    locator, files = runtime_fixture(tmp_path / 'shared-read-only-runtime', harness=harness)
    original_manifest = Path(locator['manifest']['path']).read_bytes()
    external = write(tmp_path, 'separate-inventory/runtime-manifest.json', original_manifest)
    locator['manifest'] = {'path': str(external), **pin(original_manifest)}
    if harness:
        with pytest.raises(ValueError, match='belong'):
            snapshot.runtime_files(locator, harness=True)
    else:
        assert snapshot.runtime_files(locator)[0] == files
    assert all((Path(locator['root']) / key).read_bytes() == raw for key, raw in files.items())


@pytest.mark.parametrize('harness', [True, False])
def test_oversized_runtime_inventory_is_rejected_before_read(snapshot, tmp_path, harness):
    locator = {'root': str(tmp_path), 'manifest': {'path': str(tmp_path / 'never-read.json'),
               'size': 2_000_001, 'sha256': '0' * 64}}
    with pytest.raises(ValueError, match='size'):
        snapshot.runtime_files(locator, harness=harness)


@pytest.mark.parametrize('change', ['payload', 'toolchain', 'sdk-version', 'missing-license', 'manifest-pin', 'collision'])
def test_harness_runtime_integrity_and_versions(snapshot, tmp_path, change):
    locator, _ = runtime_fixture(tmp_path, harness=True)
    path = Path(locator['manifest']['path'])
    value = json.loads(path.read_bytes())
    if change == 'payload':
        write(tmp_path, 'node/node.exe', b'TAMPERED')
    elif change == 'toolchain':
        value['toolchain']['harness_sdk'] = '0.0.0'
    elif change == 'sdk-version':
        key = 'node_modules/@deepseek-ai/cordis/package.json'
        raw = json.dumps({'name': '@deepseek-ai/cordis', 'version': '0.0.0'}).encode()
        write(tmp_path, key, raw)
        value['files'][key] = pin(raw)
    elif change == 'missing-license':
        value['files'].pop('node/LICENSE.txt')
    elif change == 'manifest-pin':
        locator['manifest']['sha256'] = '0' * 64
    else:
        value['files']['node/NODE.exe'] = value['files']['node/node.exe']
    if change not in {'payload', 'manifest-pin'}:
        path, _ = json_file(tmp_path, path.name, value)
        locator['manifest'] = {'path': str(path), **pin(path.read_bytes())}
    with pytest.raises(ValueError):
        snapshot.runtime_files(locator, harness=True)


def complete_fixture(snapshot, tmp_path):
    source = tmp_path / 'source'
    names = ['scripts/Package-Start.ps1', 'scripts/Package-Stop.ps1', 'scripts/Verify-Package.ps1',
             'README.md', 'THIRD_PARTY_NOTICES.md', 'scripts/RESTIC-LICENSE.txt',
             'scripts/Install-Center.cmd', 'scripts/Install-Center.ps1', 'scripts/Upgrade-Center.cmd',
             'scripts/Upgrade-Center.ps1', 'scripts/Configure-Models.cmd', 'scripts/Configure-Models.ps1',
             'deploy/START-HERE.md', 'agents/harness_runtime/worker.mjs', 'app.py', 'run.py']
    files = {PREFIX + item: ('# SYNTHETIC ' + item + '\n').encode() for item in names}
    sm, sm_pin, files = source_fixture(source, files)
    finance_data = {'python/synthetic.txt': b'SYNTHETIC_PYTHON_NOT_EXECUTABLE',
                    'app/src/synthetic.py': b'# frozen synthetic finance\n'}
    fm = json.dumps({'files': {key: pin(raw) for key, raw in finance_data.items()}}, indent=2).encode()
    data = io.BytesIO()
    with ZipFile(data, 'w') as archive:
        for key, raw in finance_data.items():
            archive.writestr(key, raw)
        archive.writestr('release-manifest.json', fm)
    finance_raw = data.getvalue()
    archive = write(tmp_path, 'inputs/finance.zip', finance_raw)
    upstream = write(tmp_path, 'inputs/upstream.json', b'{"synthetic":true}')
    inventory = write(tmp_path, 'inputs/finance-inventory.json', b'{"synthetic":true}')
    ocr, ocr_files = runtime_fixture(tmp_path / 'ocr', harness=False)
    harness, harness_files = runtime_fixture(tmp_path / 'harness', harness=True)
    data = io.BytesIO()
    with ZipFile(data, 'w') as gateway:
        gateway.writestr('caddy.exe', b'SYNTHETIC_CADDY_NOT_EXECUTABLE')
        gateway.writestr('LICENSE', b'SYNTHETIC_CADDY_LICENSE')
    caddy = write(tmp_path, 'inputs/caddy.zip', data.getvalue())
    value = {'schema': 'function-release-inputs/1',
             'finance_archive': {'path': str(archive), **pin(finance_raw)},
             'upstream_reference_pins': {'path': str(upstream), **pin(upstream.read_bytes())},
             'finance_third_party_inventory': {'path': str(inventory), **pin(inventory.read_bytes())},
             'ocr_runtime': ocr, 'harness_runtime': harness,
             'caddy_archive': {'path': str(caddy), **pin(caddy.read_bytes())}}
    im, im_pin = json_file(tmp_path, 'inputs/release-inputs.json', value)
    options = {'finance_zip_sha256': sha256(finance_raw).hexdigest(),
               'finance_manifest_sha256': sha256(fm).hexdigest(),
               'ocr_model_hashes': {key: sha256(raw).hexdigest() for key, raw in ocr_files.items() if key.endswith('.onnx')}}
    return SimpleNamespace(source=source, sm=sm, sm_pin=sm_pin, im=im, im_pin=im_pin, files=files,
        finance=finance_data, fm=fm, ocr=ocr_files, harness=harness_files, inputs=value, options=options)


def test_assembled_snapshot_keeps_every_pinned_source_and_frozen_finance_byte(snapshot, tmp_path):
    f = complete_fixture(snapshot, tmp_path)
    files, manifest = snapshot.assemble(f.source, f.sm, f.sm_pin, f.im, f.im_pin, **f.options)
    assert all(files[key] == raw for key, raw in f.files.items())
    assert all(files['finance/' + key] == raw for key, raw in f.finance.items())
    assert files['finance/release-manifest.json'] == f.fm
    assert all(files['harness/' + key] == raw for key, raw in f.harness.items())
    assert all(files['ocr/python/' + key] == raw for key, raw in f.ocr.items())
    assert manifest['source_snapshot_sha256'] == f.sm_pin
    assert manifest['build_revision'] == 'snapshot-' + f.sm_pin[:16]
    assert manifest['release_inputs_sha256'] == f.im_pin
    assert set(manifest['source_sha256']) == set(f.files)
    for key, row in manifest['files'].items():
        assert pin(files[key]) == row
    assert set(files) == set(manifest['files']) | {'integration-manifest.json'}


@pytest.mark.parametrize('which', ['finance_archive', 'upstream_reference_pins', 'finance_third_party_inventory'])
def test_assembly_rejects_any_changed_artifact_before_creating_output(snapshot, tmp_path, which):
    f = complete_fixture(snapshot, tmp_path)
    write(Path(f.inputs[which]['path']).parent, Path(f.inputs[which]['path']).name, b'CHANGED')
    output = tmp_path / 'must-not-exist.zip'
    with pytest.raises(ValueError):
        snapshot.build(output, f.source, f.sm, f.sm_pin, f.im, f.im_pin, **f.options)
    assert not output.exists()


def test_assembly_requires_the_fixed_finance_baseline(snapshot, tmp_path):
    f = complete_fixture(snapshot, tmp_path)
    with pytest.raises(ValueError, match='approved baseline'):
        snapshot.assemble(f.source, f.sm, f.sm_pin, f.im, f.im_pin,
                          **{**f.options, 'finance_zip_sha256': '0' * 64})


def test_release_manifest_pin_and_complete_schema(snapshot, tmp_path):
    f = complete_fixture(snapshot, tmp_path)
    with pytest.raises(ValueError):
        snapshot.release_inputs(f.im, '0' * 64)
    value = dict(f.inputs)
    value.pop('harness_runtime')
    path, digest = json_file(tmp_path, 'incomplete.json', value)
    with pytest.raises(ValueError):
        snapshot.release_inputs(path, digest)


@pytest.mark.parametrize('missing', ['source_manifest_sha256', 'inputs_manifest', 'inputs_manifest_sha256'])
def test_integration_builder_does_not_fall_back_to_git_for_partial_pins(tmp_path, missing):
    options = dict(source_manifest=tmp_path / 'source.json', source_manifest_sha256='0' * 64,
                   inputs_manifest=tmp_path / 'inputs.json', inputs_manifest_sha256='0' * 64)
    options.pop(missing)
    with pytest.raises(ValueError, match='both require'):
        builder()['build'](tmp_path / 'never.zip', **options)


@pytest.mark.parametrize('location', ['runtime', 'archive'])
def test_real_integration_and_lan_build_code_with_synthetic_inputs(snapshot, tmp_path, monkeypatch, location):
    """Actual ZIP assembly, no OS services, real executables, network or model calls."""
    f = complete_fixture(snapshot, tmp_path)
    integration = builder()
    scope = integration['build'].__globals__
    monkeypatch.setitem(scope, 'PROJECTS', f.source / 'projects')
    monkeypatch.setitem(scope, 'FINANCE_ZIP_HASH', f.options['finance_zip_sha256'])
    monkeypatch.setitem(scope, 'FINANCE_MANIFEST_HASH', f.options['finance_manifest_sha256'])
    monkeypatch.setitem(scope, 'OCR_MODEL_HASHES', f.options['ocr_model_hashes'])
    monkeypatch.setitem(scope, 'snapshot_builder', lambda: snapshot)
    destination = tmp_path
    if location == 'archive':
        destination = tmp_path / 'formal-archive'
        destination.mkdir()
        monkeypatch.setattr(snapshot, 'ARCHIVE', destination)
        monkeypatch.setattr(snapshot, 'RUNTIME', tmp_path / 'not-the-output-runtime')
    integration_output = destination / 'integration.zip'
    options = dict(source_manifest=f.sm, source_manifest_sha256=f.sm_pin,
                   inputs_manifest=f.im, inputs_manifest_sha256=f.im_pin)
    integration['build'](integration_output, **options)
    script = Path(scope['BASE']) / 'scripts/Build-Lan.py'
    lan = runpy.run_path(str(script))
    lan_scope = lan['main'].__globals__
    monkeypatch.setitem(lan_scope, 'RUNTIME', tmp_path)
    monkeypatch.setitem(lan_scope, 'BASE', tmp_path / 'UNDECLARED_AMBIENT_SOURCE_MUST_NOT_BE_READ')
    monkeypatch.setitem(lan_scope, 'CADDY_SHA', f.inputs['caddy_archive']['sha256'])
    monkeypatch.setitem(lan_scope, '_builder', SimpleNamespace(snapshot_builder=lambda: snapshot,
        PROJECTS=f.source / 'projects', FINANCE_ZIP_HASH=f.options['finance_zip_sha256'],
        FINANCE_MANIFEST_HASH=f.options['finance_manifest_sha256'], OCR_MODEL_HASHES=f.options['ocr_model_hashes']))
    monkeypatch.setitem(lan_scope, 'build', integration['build'])
    lan_output = destination / 'lan.zip'
    lan['main'](lan_output, **options)
    assert not (tmp_path / 'lan-build-lan').exists()
    with ZipFile(lan_output) as archive:
        assert archive.testzip() is None
        manifest = json.loads(archive.read('integration-manifest.json'))
        assert manifest['build_revision'] == 'snapshot-' + f.sm_pin[:16]
        assert manifest['source_snapshot_sha256'] == f.sm_pin
        for key, raw in f.files.items():
            expected = b'\xef\xbb\xbf' + raw if key.endswith('.ps1') else raw
            assert archive.read(key) == expected
        for key, raw in f.finance.items():
            assert archive.read('finance/' + key) == raw
        assert archive.read('finance/release-manifest.json') == f.fm
        for key, raw in f.harness.items():
            assert archive.read('harness/' + key) == raw
        assert archive.read('Install-Center.ps1') == b'\xef\xbb\xbf' + f.files[PREFIX + 'scripts/Install-Center.ps1']
        assert archive.read('gateway/caddy.exe') == b'SYNTHETIC_CADDY_NOT_EXECUTABLE'
        assert set(archive.namelist()) == set(manifest['files']) | {'integration-manifest.json'}
        for key, row in manifest['files'].items():
            assert pin(archive.read(key)) == row
        assert all(item.date_time == (1980, 1, 1, 0, 0, 0) for item in archive.infolist())


def test_lan_bad_gateway_pin_fails_before_temporary_build(snapshot, tmp_path, monkeypatch):
    f = complete_fixture(snapshot, tmp_path)
    script = Path(builder()['BASE']) / 'scripts/Build-Lan.py'
    main = runpy.run_path(str(script))['main']
    monkeypatch.setitem(main.__globals__, 'RUNTIME', tmp_path)
    monkeypatch.setitem(main.__globals__, '_builder', SimpleNamespace(snapshot_builder=lambda: snapshot))
    monkeypatch.setitem(main.__globals__, 'CADDY_SHA', '0' * 64)
    with pytest.raises(ValueError, match='approved baseline'):
        main(tmp_path / 'bad-gateway.zip', source_manifest=f.sm, source_manifest_sha256=f.sm_pin,
             inputs_manifest=f.im, inputs_manifest_sha256=f.im_pin)
    assert not (tmp_path / 'bad-gateway.zip').exists()
    assert not (tmp_path / 'lan-build-bad-gateway').exists()


@pytest.mark.parametrize('output', ['relative.zip', 'C:/outside/package.zip',
    'D:/CodexRuntime/outside-package.zip', 'Z:/mingshu/08-财税法务与合规监督/package.zip',
    'Z:/mingshu/01-研发与技术负责人/项目/PRJ-202609-002/deliverables/../../outside.zip',
    '//192.168.1.10/g/deploy/package.zip'])
def test_output_scope_does_not_expand_to_other_roles_or_network_aliases(snapshot, output):
    with pytest.raises(ValueError):
        snapshot.output_target(Path(output))


def test_existing_output_is_not_overwritten(snapshot, tmp_path):
    output = write(tmp_path, 'existing.zip', b'SYNTHETIC_KEEP_EXISTING')
    with pytest.raises(ValueError):
        snapshot.write_archive(output, {'synthetic.txt': b'NEW'})
    assert output.read_bytes() == b'SYNTHETIC_KEEP_EXISTING'


def test_same_manifest_payload_has_repeatable_archive_bytes(snapshot, tmp_path):
    payload = {'synthetic/worker.mjs': b'export const synthetic = true;', 'synthetic/LICENSE.txt': b'TEST_ONLY'}
    first, second = tmp_path / 'first.zip', tmp_path / 'second.zip'
    snapshot.write_archive(first, payload)
    snapshot.write_archive(second, payload)
    assert first.read_bytes() == second.read_bytes()
    with ZipFile(first) as archive:
        assert all(item.date_time == (1980, 1, 1, 0, 0, 0) for item in archive.infolist())


def test_chinese_fixture_names_survive_snapshot_and_archive(snapshot, tmp_path):
    files = {PREFIX + 'tests/fixtures/meetings/虚构纪要-v1.txt': '仅合成测试资料\n'.encode('utf-8')}
    manifest, digest, _ = source_fixture(tmp_path, files)
    assert snapshot.source_files(tmp_path, manifest, digest) == files
    archive_path = tmp_path / 'chinese-fixture.zip'
    snapshot.write_archive(archive_path, files)
    with ZipFile(archive_path) as archive:
        assert set(archive.namelist()) == set(files)
        assert archive.read(next(iter(files))) == next(iter(files.values()))
        assert archive.infolist()[0].flag_bits & 0x800


@pytest.mark.parametrize('relative', [PREFIX + 'core/name\u202e.py', PREFIX + 'core/e\u0301.py',
                                      PREFIX + 'core/name\u200d.py'])
def test_unicode_controls_and_noncanonical_names_are_not_package_members(snapshot, relative):
    with pytest.raises(ValueError):
        snapshot.name(relative)


@pytest.mark.parametrize('relative', ['python/tcl/tcl8.6/tzdata/Etc/GMT+0',
    'python/tcl/tcl8.6/tzdata/Etc/GMT+14', 'licenses/example license (MIT).txt',
    'synthetic/name,version.txt', 'synthetic/合法-é.txt'])
def test_legal_runtime_filename_forms_are_preserved(snapshot, tmp_path, relative):
    assert snapshot.name(relative) == relative
    output = tmp_path / 'legal-name.zip'
    snapshot.write_archive(output, {relative: b'SYNTHETIC_EXACT_BYTES'})
    with ZipFile(output) as archive:
        assert archive.namelist() == [relative]
        assert archive.read(relative) == b'SYNTHETIC_EXACT_BYTES'


@pytest.mark.parametrize('part', ['bad<name.py', 'bad>name.py', 'bad|name.py', 'bad?name.py',
    'bad*name.py', 'bad"name.py', 'bad\x00name.py', 'bad\x7fname.py', 'bad\nname.py', 'x' * 256 + '.py'])
def test_windows_invalid_or_log_control_names_are_refused(snapshot, part):
    with pytest.raises(ValueError):
        snapshot.name('synthetic/' + part)
