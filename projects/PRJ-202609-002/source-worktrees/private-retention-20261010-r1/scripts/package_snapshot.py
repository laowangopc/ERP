"""Offline release assembly from explicitly pinned inputs, never an ambient Git index."""
from hashlib import sha256
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import unicodedata
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

RUNTIME = Path('D:/CodexRuntime/function-agents-integration')
ARCHIVE = Path('Z:/mingshu/01-研发与技术负责人/项目/PRJ-202609-002/deliverables')
SOURCE_SUFFIXES = {'.py', '.js', '.mjs', '.json', '.html', '.css', '.ps1', '.cmd',
                   '.txt', '.md', '.toml', '.ini'}
SOURCE_PREFIXES = ('projects/PRJ-202609-002/integration/',
                   'projects/PRJ-202609-003/integration/legal_domain/',
                   'projects/PRJ-202609-004/integration/people_domain/',
                   'projects/PRJ-202608-006/source/finance-receipts/app/',
                   'projects/PRJ-202608-006/source/finance-receipts/operations/finance_operations/')
INPUT_NAMES = {'finance_archive', 'upstream_reference_pins', 'finance_third_party_inventory',
               'ocr_runtime', 'harness_runtime', 'caddy_archive'}
HARNESS_TOOLCHAIN = {'node': '26.11.1', 'harness_sdk': '0.1.0-rc.8', 'cordis': '4.0.1'}


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate release manifest key.')
        result[key] = value
    return result


def ordinary(path, *, directory=False):
    path = Path(os.path.abspath(path))
    for item in (path, *path.parents):
        if item.is_symlink() or (hasattr(item, 'is_junction') and item.is_junction()):
            raise ValueError('Linked release input refused.')
        if item.exists() and getattr(item.lstat(), 'st_file_attributes', 0) & 0x400:
            raise ValueError('Reparse release input refused.')
    if directory:
        if not path.is_dir():
            raise ValueError('Release input directory is missing.')
    elif not path.is_file():
        raise ValueError('Release input file is missing.')
    return path


def name(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 300 or '\\' in value or ':' in value:
        raise ValueError('Unsafe release member name.')
    relative = PurePosixPath(value)
    if relative.is_absolute() or relative.as_posix() != value:
        raise ValueError('Noncanonical release member name.')
    for part in value.split('/'):
        if (part in {'', '.', '..'} or part.endswith(('.', ' '))
                or unicodedata.normalize('NFC', part) != part
                or len(part.encode('utf-16-le')) > 510
                or any(char in '<>:"/\\|?*' or unicodedata.category(char) in
                       {'Cc', 'Cf', 'Cs', 'Zl', 'Zp'} for char in part)
                or unicodedata.normalize('NFKC', part.split('.')[0]).upper() in {'CON', 'PRN', 'AUX', 'NUL',
                   *('COM' + str(i) for i in range(1, 10)), *('LPT' + str(i) for i in range(1, 10))}):
            raise ValueError('Unsafe Windows release member name.')
    return value


def digest_pin(value):
    if not isinstance(value, str) or re.fullmatch(r'[a-f0-9]{64}', value) is None:
        raise ValueError('Explicit SHA256 release input pin required.')
    return value


def pinned_json(path, expected):
    digest_pin(expected)
    path = ordinary(path)
    if path.stat().st_size > 2_000_000:
        raise ValueError('Release manifest is too large.')
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != expected:
        raise ValueError('Release manifest integrity mismatch.')
    try:
        value = json.loads(raw, object_pairs_hook=unique_object)
    except (ValueError, UnicodeError):
        raise ValueError('Invalid release manifest JSON.') from None
    if not isinstance(value, dict):
        raise ValueError('Release manifest must be an object.')
    return value, raw


def size_hash(row, *, size_key='size', limit=500_000_000):
    if (not isinstance(row, dict) or type(row.get(size_key)) is not int
            or not 0 <= row[size_key] <= limit):
        raise ValueError('Invalid release input size.')
    digest_pin(row.get('sha256'))


def file_bytes(path, row, *, size_key='size'):
    size_hash(row, size_key=size_key)
    path = ordinary(path)
    if path.stat().st_size != row[size_key]:
        raise ValueError('Release input size changed.')
    raw = path.read_bytes()
    if len(raw) != row[size_key] or sha256(raw).hexdigest() != row['sha256']:
        raise ValueError('Release input content changed.')
    return raw


def source_files(root, manifest_path, expected):
    """Read only declared bytes; never discover adjacent files or trust a manifest's path."""
    root = ordinary(root, directory=True)
    manifest, _ = pinned_json(manifest_path, expected)
    rows = manifest.get('source_pins')
    if not isinstance(rows, dict) or not 1 <= len(rows) <= 5000:
        raise ValueError('Pinned source inventory required.')
    files, folded, total = {}, set(), 0
    for relative, row in rows.items():
        name(relative)
        if not relative.startswith(SOURCE_PREFIXES) or Path(relative).suffix not in SOURCE_SUFFIXES:
            raise ValueError('Source outside release source boundaries.')
        if relative.casefold() in folded or not isinstance(row, dict) or set(row) != {'bytes', 'sha256'}:
            raise ValueError('Duplicate or invalid source pin.')
        folded.add(relative.casefold())
        size_hash(row, size_key='bytes', limit=10_000_000)
        total += row['bytes']
        if total > 50_000_000:
            raise ValueError('Source snapshot exceeds release limit.')
        files[relative] = file_bytes(root / relative, row, size_key='bytes')
    count = manifest.get('source_files', len(rows))
    if type(count) is not int or count != len(rows):
        raise ValueError('Source count differs from inventory.')
    return files


def release_inputs(path, expected):
    value, raw = pinned_json(path, expected)
    if value.get('schema') != 'function-release-inputs/1' or set(value) != {'schema', *INPUT_NAMES}:
        raise ValueError('Explicit complete release input inventory required.')
    return value, raw


def artifact(row, *, required_sha256=None):
    if not isinstance(row, dict) or set(row) != {'path', 'size', 'sha256'}:
        raise ValueError('Invalid release artifact locator.')
    if not isinstance(row['path'], str) or not Path(row['path']).is_absolute():
        raise ValueError('Absolute explicit release input required.')
    if required_sha256 is not None and row['sha256'] != required_sha256:
        raise ValueError('Release artifact differs from approved baseline.')
    return file_bytes(row['path'], row)


def runtime_files(locator, *, harness=False, model_hashes=None):
    if not isinstance(locator, dict) or set(locator) != {'root', 'manifest'}:
        raise ValueError('Invalid offline runtime locator.')
    if not isinstance(locator['root'], str) or not Path(locator['root']).is_absolute():
        raise ValueError('Absolute offline runtime root required.')
    root = ordinary(locator['root'], directory=True)
    size_hash(locator['manifest'], limit=2_000_000)
    raw = artifact(locator['manifest'])
    # Harness keeps its existing self-contained runtime contract. OCR inventory
    # can be archived separately, so building never writes into a shared cache.
    if harness and ordinary(locator['manifest']['path']).parent != root:
        raise ValueError('Runtime manifest must belong to its declared root.')
    try:
        manifest = json.loads(raw, object_pairs_hook=unique_object)
    except (ValueError, UnicodeError):
        raise ValueError('Invalid offline runtime manifest.') from None
    schema = 'function-harness-runtime/1' if harness else 'function-ocr-runtime/1'
    if not isinstance(manifest, dict) or manifest.get('schema') != schema:
        raise ValueError('Unexpected offline runtime schema.')
    if harness and (manifest.get('platform') != 'win32-x64' or manifest.get('toolchain') != HARNESS_TOOLCHAIN):
        raise ValueError('Unsupported Harness runtime toolchain.')
    rows = manifest.get('files')
    if not isinstance(rows, dict) or not 1 <= len(rows) <= 5000:
        raise ValueError('Complete offline runtime inventory required.')
    output, folded, total = {}, set(), 0
    for relative, row in rows.items():
        name(relative)
        if (relative.casefold() in folded or relative.casefold() == Path(locator['manifest']['path']).name.casefold()
                or not isinstance(row, dict) or set(row) != {'size', 'sha256'}):
            raise ValueError('Colliding or invalid offline runtime member.')
        folded.add(relative.casefold())
        size_hash(row, limit=160_000_000)
        total += row['size']
        if total > (210_000_000 if harness else 500_000_000):
            raise ValueError('Offline runtime exceeds release limit.')
        output[relative] = file_bytes(root / relative, row)
    if harness:
        if not {'node/node.exe', 'node/LICENSE.txt'} <= output.keys():
            raise ValueError('Harness Node runtime and license required.')
        for package, version in {'cordis': '4.0.1', **{item: '0.1.0-rc.8' for item in
                ('dsh-system-prompt', 'dsh-tools', 'dsh-scope', 'dsh-agent', 'dsh-session', 'dsh-agent-loop', 'dsh-llm')}}.items():
            key = 'node_modules/@deepseek-ai/' + package + '/package.json'
            try:
                metadata = json.loads(output[key], object_pairs_hook=unique_object)
            except (KeyError, ValueError, UnicodeError):
                raise ValueError('Harness SDK package metadata missing or invalid.') from None
            if metadata.get('name') != '@deepseek-ai/' + package or metadata.get('version') != version:
                raise ValueError('Harness SDK package version mismatch.')
    else:
        for relative, expected in (model_hashes or {}).items():
            if relative not in output or sha256(output[relative]).hexdigest() != expected:
                raise ValueError('Pinned offline OCR model missing or changed.')
    return output, raw


def finance_files(raw, expected_manifest):
    """Retain every frozen finance byte and verify its own pinned inventory."""
    output, folded = {}, set()
    with ZipFile(io.BytesIO(raw)) as archive:
        for item in archive.infolist():
            if item.is_dir():
                name(item.filename.rstrip('/'))
                continue
            relative = name(item.filename)
            if relative.casefold() in folded or stat.S_ISLNK(item.external_attr >> 16):
                raise ValueError('Unsafe or duplicate finance ZIP entry.')
            folded.add(relative.casefold())
            output[relative] = archive.read(item)
    manifest_raw = output.get('release-manifest.json', b'')
    if sha256(manifest_raw).hexdigest() != expected_manifest:
        raise ValueError('Frozen finance manifest changed.')
    manifest = json.loads(manifest_raw, object_pairs_hook=unique_object)
    for relative, row in manifest['files'].items():
        name(relative)
        size_hash(row)
        content = output.get(relative)
        if content is None or len(content) != row['size'] or sha256(content).hexdigest() != row['sha256']:
            raise ValueError('Frozen finance payload changed.')
    if set(output) != {'release-manifest.json', *manifest['files']}:
        raise ValueError('Undeclared frozen finance payload.')
    return output


def assemble(root, source_manifest, source_manifest_sha256, inputs_manifest, inputs_manifest_sha256,
             *, finance_zip_sha256, finance_manifest_sha256, ocr_model_hashes):
    sources = source_files(root, source_manifest, source_manifest_sha256)
    inputs, _ = release_inputs(inputs_manifest, inputs_manifest_sha256)
    files = dict(sources)

    def add(relative, content):
        name(relative)
        if relative.casefold() in {key.casefold() for key in files}:
            raise ValueError('Duplicate assembled package entry.')
        files[relative] = content

    finance = finance_files(artifact(inputs['finance_archive'], required_sha256=finance_zip_sha256), finance_manifest_sha256)
    for relative, content in finance.items():
        add('finance/' + relative, content)
        # ReplayRegistry resolves fixtures beside the CURRENT app, not beside
        # the frozen baseline app. Derive these immutable synthetic assets only
        # from the fully verified original finance archive; do not rewrite it.
        if relative.startswith('fixtures/'):
            add('projects/PRJ-202608-006/source/finance-receipts/' + relative, content)
    ocr, ocr_manifest = runtime_files(inputs['ocr_runtime'], model_hashes=ocr_model_hashes)
    for relative, content in ocr.items():
        add('ocr/python/' + relative, content)
    add('provenance/ocr-runtime-manifest.json', ocr_manifest)
    harness, harness_manifest = runtime_files(inputs['harness_runtime'], harness=True)
    for relative, content in harness.items():
        add('harness/' + relative, content)
    add('harness/harness-runtime-manifest.json', harness_manifest)
    prefix = 'projects/PRJ-202609-002/integration/'
    for destination, relative in (
            ('Start-Test.ps1', 'scripts/Package-Start.ps1'), ('Stop-Test.ps1', 'scripts/Package-Stop.ps1'),
            ('Verify-Package.ps1', 'scripts/Verify-Package.ps1'), ('README.md', 'README.md'),
            ('THIRD_PARTY_NOTICES.md', 'THIRD_PARTY_NOTICES.md'),
            ('licenses/restic-LICENSE.txt', 'scripts/RESTIC-LICENSE.txt')):
        if prefix + relative not in sources:
            raise ValueError('Required package entry absent from source snapshot: ' + relative)
        add(destination, sources[prefix + relative])
    for field, destination in (
            ('upstream_reference_pins', 'provenance/upstream-reference-pins.json'),
            ('finance_third_party_inventory', 'provenance/finance-rc2-third-party-inventory.json')):
        add(destination, artifact(inputs[field]))
    manifest = {'schema': 'function-lab-package/1', 'version': '0.1.0-alpha.1',
                'mode': 'SYNTHETIC_LOCAL_INTEGRATION_ONLY',
                'build_revision': 'snapshot-' + source_manifest_sha256[:16],
                'source_snapshot_sha256': source_manifest_sha256,
                'release_inputs_sha256': inputs_manifest_sha256,
                'source_sha256': {key: sha256(raw).hexdigest() for key, raw in sorted(sources.items())},
                'finance_zip_sha256': finance_zip_sha256,
                'ocr_vendor_sha256': {'ocr/python/' + key: sha256(raw).hexdigest() for key, raw in sorted(ocr.items())},
                'ocr_models_sha256': ocr_model_hashes,
                'harness_manifest_sha256': sha256(harness_manifest).hexdigest(),
                'harness_toolchain': HARNESS_TOOLCHAIN,
                'files': {key: {'size': len(raw), 'sha256': sha256(raw).hexdigest()} for key, raw in sorted(files.items())}}
    files['integration-manifest.json'] = json.dumps(manifest, ensure_ascii=False, indent=2).encode('utf-8')
    return files, manifest


def output_target(output):
    output = Path(output)
    if not output.is_absolute():
        raise ValueError('Absolute release output required.')
    output = Path(os.path.abspath(output))
    if (not any(output.is_relative_to(root) for root in (RUNTIME, ARCHIVE))
            or output.suffix.lower() != '.zip' or os.path.lexists(output)):
        raise ValueError('New dedicated runtime or owned project archive output required.')
    name(output.name)
    ordinary(output.parent, directory=True)
    return output


def write_archive(output, files):
    """Stable metadata; an archived package needs no second D: binary copy."""
    output = output_target(output)
    with ZipFile(output, 'x', compression=ZIP_DEFLATED, compresslevel=6) as archive:
        for key, raw in sorted(files.items()):
            entry = ZipInfo(name(key), date_time=(1980, 1, 1, 0, 0, 0))
            entry.compress_type = ZIP_DEFLATED
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, raw, compresslevel=6)
    with ZipFile(output) as archive:
        if archive.testzip() is not None or set(archive.namelist()) != set(files):
            raise ValueError('Snapshot package verification failed.')
    return output


def build(output, *args, **kwargs):
    output = output_target(output)
    files, manifest = assemble(*args, **kwargs)
    write_archive(output, files)
    result = {'zip': str(output), 'sha256': sha256(output.read_bytes()).hexdigest(),
              'size': output.stat().st_size, 'files': len(files),
              'source_files': len(manifest['source_sha256']),
              'source_snapshot_sha256': manifest['source_snapshot_sha256'],
              'harness_manifest_sha256': manifest['harness_manifest_sha256'],
              'status': 'BUILT_NOT_YET_SMOKE_TESTED'}
    print(json.dumps(result))
    return result
