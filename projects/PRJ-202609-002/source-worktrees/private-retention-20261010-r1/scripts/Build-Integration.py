"""Build a new allowlisted ZIP without changing the frozen finance rc.2."""
import argparse
from hashlib import sha256
import io
import json
import subprocess
from pathlib import Path, PurePosixPath
from zipfile import ZipFile, ZIP_DEFLATED

BASE = Path(__file__).resolve().parents[1]
PROJECTS = BASE.parents[1]
FINANCE_ZIP_HASH = 'd3574531896190e726a2ae99e31d2b7bf8b8a562842cdc2dc1a8fda3996dfb55'
FINANCE_MANIFEST_HASH = 'ea0b5b8dac9aad194a1a5675b2e09a6c91dc342373076dae5921601298e80cef'
OCR_VENDOR = Path('D:/CodexRuntime/function-agents-integration/ocr-vendor-20260928-02')
OCR_MODEL_HASHES = {
    'rapidocr/models/PP-OCRv6_det_small.onnx': '090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f',
    'rapidocr/models/ch_ppocr_mobile_v2.0_cls_mobile.onnx': 'e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c',
    'rapidocr/models/PP-OCRv6_rec_small.onnx': '6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884',
}

# Source additions deliberately kept outside the branch index during the LAN
# release transition.  Keeping the list named and testable prevents a runtime
# import from being silently omitted from a candidate package.
CURRENT_TREE_RUNTIME_SOURCES = (
    Path('core/strict_json.py'),
    Path('deploy/knowledge_settings.py'),
    Path('deploy/KNOWLEDGE-CONNECTION.md'),
    Path('agents/harness_step_candidate.py'),
    Path('core/meeting_acknowledgements.py'),
    Path('agents/harness_step_proposals.py'),
    Path('agents/receipt_inbox.py'),
    Path('agents/semantic_intent.py'),
    Path('agents/workflow_intent.py'),
    Path('production/monitoring.py'),
    Path('production/monitoring_state.py'),
    Path('production/release.py'),
    Path('production/usage_ledger.py'),
    Path('deploy/Upgrade-Lan.ps1'),
    Path('deploy/Rollback-Lan.ps1'),
    Path('deploy/harness_bundle.py'),
    Path('deploy/model_settings.py'),
    Path('deploy/model_migration.py'),
    Path('deploy/Configure-Models.ps1'),
    Path('deploy/MODEL-CONFIGURATION.md'),
    Path('scripts/Configure-Models.ps1'),
    Path('scripts/Configure-Models.cmd'),
    Path('scripts/Smoke-S08Incident.py'),
    Path('web/employee_materials.js'),
)

CURRENT_PEOPLE_RUNTIME_SOURCES = (Path('people_domain/employee_materials.py'),
                                 Path('people_domain/EMPLOYEE_MATERIALS.md'))


def ordinary(path):
    for part in (path, *path.parents):
        if part.is_symlink() or (hasattr(part, 'is_junction') and part.is_junction()):
            raise ValueError('linked source')
    if not path.is_file():
        raise ValueError('missing source file')
    return path.read_bytes()


def native_read_sources():
    """Ship current source for read-side checks, separately from the frozen server.

    This does not upgrade the finance server or claim its runtime is complete.
    """
    root = PROJECTS / 'PRJ-202608-006/source/finance-receipts/app/src'
    ordinary(root / 'finance_receipts/archive/handover.py')
    return [('projects/PRJ-202608-006/source/finance-receipts/app/src/' + p.relative_to(root).as_posix(), ordinary(p))
            for p in sorted((root / 'finance_receipts').rglob('*.py')) if '__pycache__' not in p.parts]


def tracked_sources(root):
    """Do not accidentally ship another worker's untracked local files."""
    result = subprocess.run(['git', 'ls-files', '-z'], cwd=root, capture_output=True, check=True)
    return {root / Path(name.decode('utf-8')) for name in result.stdout.split(b'\0') if name}


def snapshot_builder():
    """Load only this release's standard-library assembly implementation."""
    import importlib.util
    spec = importlib.util.spec_from_file_location('release_package_snapshot', BASE / 'scripts/package_snapshot.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def build(output, *, source_manifest=None, source_manifest_sha256=None,
          inputs_manifest=None, inputs_manifest_sha256=None):
    snapshot_options = (source_manifest, source_manifest_sha256, inputs_manifest, inputs_manifest_sha256)
    if any(value is not None for value in snapshot_options):
        if any(value is None for value in snapshot_options):
            raise ValueError('Source and release-input manifests both require explicit SHA256 pins')
        return snapshot_builder().build(output, PROJECTS.parent, source_manifest,
            source_manifest_sha256, inputs_manifest, inputs_manifest_sha256,
            finance_zip_sha256=FINANCE_ZIP_HASH, finance_manifest_sha256=FINANCE_MANIFEST_HASH,
            ocr_model_hashes=OCR_MODEL_HASHES)
    # Historical Git-index builds remain available for reproducing the old
    # release. New exported candidates use the explicitly pinned path above.
    allowed = Path('D:/CodexRuntime/function-agents-integration')
    if not output.is_absolute() or not output.is_relative_to(allowed) or output.exists():
        raise ValueError('new local runtime ZIP path required')
    if not output.parent.is_dir():
        raise ValueError('create the explicit output parent first')
    for part in (output.parent, *output.parents):
        if part.is_symlink() or (hasattr(part, 'is_junction') and part.is_junction()):
            raise ValueError('linked output parent')
    files = {}
    source_hashes = {}
    ocr_vendor_hashes = {}

    def add(name, content):
        if name.casefold() in {key.casefold() for key in files}:
            raise ValueError('duplicate package file')
        files[name] = content

    for project, dirs, top in (
        ('PRJ-202609-002', ('core', 'web', 'scripts', 'tests', 'deploy', 'agents', 'agent', 'production', 'provenance'), ('app.py', 'run.py', 'Start-Test.ps1', 'README.md', 'THIRD_PARTY_NOTICES.md', 'UI-PLAN.md', 'PRODUCTION-RELEASE-GATES.md')),
        ('PRJ-202609-003', ('legal_domain',), ()),
        ('PRJ-202609-004', ('people_domain',), ()),
    ):
        root = PROJECTS / project / 'integration'
        tracked = tracked_sources(root)
        paths = [root / name for name in top]
        if not set(paths) <= tracked:
            raise ValueError('required package source is not tracked')
        for directory in dirs:
            # Only tracked source text, never local diagnostics, auth/config,
            # databases or runtime files left by another task.
            paths.extend(p for p in (root / directory).rglob('*') if p in tracked and p.is_file()
                         and (p.suffix in {'.py', '.js', '.html', '.css', '.ps1', '.txt', '.md'}
                              or directory == 'provenance' and p.suffix in {'.json', '.java'})
                         and '__pycache__' not in p.parts)
        for path in sorted(paths):
            name = 'projects/' + project + '/integration/' + path.relative_to(root).as_posix()
            content = ordinary(path)
            add(name, content)
            source_hashes[name] = sha256(content).hexdigest()

        # These files are deliberate source additions from the current working
        # tree. They are not yet in the branch index, but the tracked-only rule
        # must not silently publish a package that cannot import the current
        # runtime. Keep this list explicit and reviewable; unrelated untracked
        # diagnostics (including local tests) remain excluded.
        if project == 'PRJ-202609-002':
            for relative in CURRENT_TREE_RUNTIME_SOURCES:
                path = root / relative
                if path not in tracked:
                    name = 'projects/' + project + '/integration/' + path.relative_to(root).as_posix()
                    content = ordinary(path)
                    add(name, content)
                    source_hashes[name] = sha256(content).hexdigest()

        if project == 'PRJ-202609-004':
            for relative in CURRENT_PEOPLE_RUNTIME_SOURCES:
                path = root / relative
                if path not in tracked:
                    name = 'projects/' + project + '/integration/' + path.relative_to(root).as_posix()
                    content = ordinary(path)
                    add(name, content)
                    source_hashes[name] = sha256(content).hexdigest()

    # Finance-owned cashbook code is separate from the frozen receipt app payload.
    operations = PROJECTS / 'PRJ-202608-006/source/finance-receipts/operations'
    if not (operations / 'finance_operations/service.py').is_file():
        raise ValueError('finance operations source missing')
    for path in sorted((operations / 'finance_operations').rglob('*.py')):
        if '__pycache__' in path.parts:
            continue
        name = 'projects/PRJ-202608-006/source/finance-receipts/operations/' + path.relative_to(operations).as_posix()
        content = ordinary(path)
        add(name, content)
        source_hashes[name] = sha256(content).hexdigest()

    for name, content in native_read_sources():
        add(name, content)
        source_hashes[name] = sha256(content).hexdigest()

    # Offline OCR is isolated from the immutable finance runtime. A complete
    # curated D: overlay is required; never build a package that can silently
    # download models on the center host.
    if not OCR_VENDOR.is_dir():
        raise ValueError('pinned OCR vendor overlay missing')
    for name, expected in OCR_MODEL_HASHES.items():
        if sha256(ordinary(OCR_VENDOR / name)).hexdigest() != expected:
            raise ValueError('pinned OCR model missing or changed')
    for path in sorted(OCR_VENDOR.rglob('*')):
        if not path.is_file() or '__pycache__' in path.parts or path.suffix in {'.pyc', '.pyo'}:
            continue
        name = 'ocr/python/' + path.relative_to(OCR_VENDOR).as_posix()
        content = ordinary(path)
        add(name, content)
        ocr_vendor_hashes[name] = sha256(content).hexdigest()

    archive = PROJECTS / 'PRJ-202608-006/deliverables/release-20260914/finance-receipts-0.1.0-rc.2-win64.zip'
    raw = ordinary(archive)
    if sha256(raw).hexdigest() != FINANCE_ZIP_HASH:
        raise ValueError('finance ZIP differs from approved baseline')
    with ZipFile(io.BytesIO(raw)) as source:
        seen = set()
        for info in source.infolist():
            name = info.filename
            relative = PurePosixPath(name)
            if name.casefold() in seen or relative.is_absolute() or '..' in relative.parts or ':' in name or '\\' in name or (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise ValueError('unsafe or duplicate ZIP member')
            seen.add(name.casefold())
            if not info.is_dir():
                add('finance/' + name, source.read(info))
    manifest_raw = files['finance/release-manifest.json']
    if sha256(manifest_raw).hexdigest() != FINANCE_MANIFEST_HASH:
        raise ValueError('finance manifest mismatch')
    original = json.loads(manifest_raw)['files']
    for name, expected in original.items():
        content = files['finance/' + name]
        if len(content) != expected['size'] or sha256(content).hexdigest() != expected['sha256']:
            raise ValueError('finance payload mismatch')
    for target, local in (
        ('Start-Test.ps1', BASE / 'scripts/Package-Start.ps1'),
        ('Stop-Test.ps1', BASE / 'scripts/Package-Stop.ps1'),
        ('Verify-Package.ps1', BASE / 'scripts/Verify-Package.ps1'),
        ('README.md', BASE / 'README.md'),
        ('THIRD_PARTY_NOTICES.md', BASE / 'THIRD_PARTY_NOTICES.md'),
        ('licenses/restic-LICENSE.txt', BASE / 'scripts/RESTIC-LICENSE.txt'),
        ('provenance/upstream-reference-pins.json', BASE.parent / 'deliverables/oss-20260914/upstream-reference-pins.json'),
        ('provenance/finance-rc2-third-party-inventory.json', PROJECTS / 'PRJ-202608-006/deliverables/oss-20260914/finance-rc2-third-party-inventory.json'),
    ):
        add(target, ordinary(local))
    manifest = {'schema': 'function-lab-package/1', 'version': '0.1.0-alpha.1', 'mode': 'SYNTHETIC_LOCAL_INTEGRATION_ONLY',
                'finance_zip_sha256': FINANCE_ZIP_HASH, 'source_sha256': source_hashes,
                'ocr_vendor_sha256': ocr_vendor_hashes, 'ocr_models_sha256': OCR_MODEL_HASHES,
                'files': {name: {'sha256': sha256(content).hexdigest(), 'size': len(content)} for name, content in sorted(files.items())}}
    add('integration-manifest.json', json.dumps(manifest, ensure_ascii=False, indent=2).encode('utf-8'))
    with ZipFile(output, 'x', compression=ZIP_DEFLATED, compresslevel=6) as target:
        for name, content in sorted(files.items()):
            target.writestr(name, content)
    with ZipFile(output) as checked:
        if checked.testzip() is not None or set(checked.namelist()) != set(files):
            raise ValueError('built ZIP verification failed')
    result = {'zip': str(output), 'sha256': sha256(output.read_bytes()).hexdigest(), 'size': output.stat().st_size,
              'files': len(files), 'source_files': len(source_hashes), 'ocr_vendor_files': len(ocr_vendor_hashes),
              'status': 'BUILT_NOT_YET_SMOKE_TESTED'}
    print(json.dumps(result))
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--source-manifest', type=Path)
    parser.add_argument('--source-manifest-sha256')
    parser.add_argument('--inputs-manifest', type=Path)
    parser.add_argument('--inputs-manifest-sha256')
    options = vars(parser.parse_args())
    build(**options)
