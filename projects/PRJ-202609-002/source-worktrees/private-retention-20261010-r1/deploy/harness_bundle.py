"""Explicit, integrity-pinned, same-host Harness deployment. No downloads or secrets."""
import argparse
from dataclasses import asdict
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
import sys

BASE = Path(__file__).resolve().parents[1]
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))
from agents.harness_process import HarnessRuntimeConfig
from agents.local_workflow_model import LocalWorkflowModel

ALLOWED = Path('D:/CodexRuntime/function-agents-integration')
MANIFEST = 'harness-runtime-manifest.json'
SETTINGS = {'enable_harness', 'harness_model_origin', 'harness_model_id',
            'harness_local_only_confirmed', 'harness_manifest_sha256'}
CLOUD_SETTINGS = {'harness_model_provider', 'harness_cloud_confirmed'}


def ordinary(path, *, file=False, directory=False):
    path = Path(os.path.abspath(path))
    for part in (path, *path.parents):
        if part.is_symlink() or part.is_junction():
            raise ValueError('Linked Harness path refused.')
    if file and (not path.is_file() or path.stat().st_nlink != 1):
        raise ValueError('Independent Harness file required.')
    if directory and not path.is_dir():
        raise ValueError('Harness directory is missing.')
    return path


def local_root(root):
    root = ordinary(root, directory=True)
    if root == ALLOWED or not root.is_relative_to(ALLOWED):
        raise ValueError('Harness installation must stay inside the dedicated runtime.')
    return root


def unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError('Duplicate Harness configuration field.')
        value[key] = item
    return value


def relative_name(value):
    if not isinstance(value, str) or not value or len(value) > 300:
        raise ValueError('Invalid Harness payload name.')
    parts = value.split('/')
    for part in parts:
        if (not re.fullmatch(r'[A-Za-z0-9@._-]+', part) or part in {'.', '..'}
                or part.endswith('.') or part.split('.')[0].upper() in
                {'CON', 'PRN', 'AUX', 'NUL', *('COM' + str(i) for i in range(1, 10)),
                 *('LPT' + str(i) for i in range(1, 10))}):
            raise ValueError('Unsafe Harness payload name.')
    return value


def verify_runtime_bundle(bundle, expected_sha256):
    """Read exactly the declared independent files; a checksum is not a signature."""
    bundle = ordinary(bundle, directory=True)
    if not isinstance(expected_sha256, str) or not re.fullmatch('[a-f0-9]{64}', expected_sha256):
        raise ValueError('Harness manifest integrity pin is missing.')
    manifest_file = ordinary(bundle / MANIFEST, file=True)
    if manifest_file.stat().st_size > 1048576:
        raise ValueError('Harness manifest is too large.')
    raw = manifest_file.read_bytes()
    if sha256(raw).hexdigest() != expected_sha256:
        raise ValueError('Harness manifest integrity check failed.')
    try:
        manifest = json.loads(raw, object_pairs_hook=unique_object)
    except (ValueError, UnicodeError):
        raise ValueError('Harness manifest is invalid.') from None
    if (not isinstance(manifest, dict) or manifest.get('schema') != 'function-harness-runtime/1'
            or manifest.get('platform') != 'win32-x64'
            or manifest.get('toolchain') != {'node': '26.11.1', 'harness_sdk': '0.1.0-rc.8', 'cordis': '4.0.1'}):
        raise ValueError('Harness runtime contract differs from the supported version.')
    files = manifest.get('files')
    if not isinstance(files, dict) or not 1 <= len(files) <= 1000:
        raise ValueError('Harness manifest file inventory is invalid.')
    folded, total = set(), 0
    for name, row in files.items():
        relative_name(name)
        if name.casefold() in folded or name.casefold() == MANIFEST.casefold():
            raise ValueError('Colliding Harness payload names.')
        folded.add(name.casefold())
        if (not isinstance(row, dict) or set(row) != {'size', 'sha256'}
                or type(row['size']) is not int or not 0 <= row['size'] <= 160 * 1024 * 1024
                or not isinstance(row['sha256'], str) or not re.fullmatch('[a-f0-9]{64}', row['sha256'])):
            raise ValueError('Harness payload integrity entry is invalid.')
        total += row['size']
        if total > 200 * 1024 * 1024:
            raise ValueError('Harness payload exceeds the supported size.')
        path = ordinary(bundle / name, file=True)
        if path.stat().st_size != row['size']:
            raise ValueError('Harness payload size changed.')
        with path.open('rb') as stream:
            if file_digest(stream, 'sha256').hexdigest() != row['sha256']:
                raise ValueError('Harness payload checksum changed.')
    if not {'node/node.exe', 'node/LICENSE.txt'} <= set(files):
        raise ValueError('Harness Node runtime or full license is missing.')
    expected_packages = {'cordis': '4.0.1', **{name: '0.1.0-rc.8' for name in
        ('dsh-system-prompt', 'dsh-tools', 'dsh-scope', 'dsh-agent', 'dsh-session', 'dsh-agent-loop', 'dsh-llm')}}
    for name, version in expected_packages.items():
        relative = 'node_modules/@deepseek-ai/' + name + '/package.json'
        entrypoint = 'node_modules/@deepseek-ai/' + name + '/lib/index.js'
        if relative not in files or entrypoint not in files:
            raise ValueError('Required Harness SDK component is missing.')
        metadata = json.loads((bundle / relative).read_bytes(), object_pairs_hook=unique_object)
        if metadata.get('name') != '@deepseek-ai/' + name or metadata.get('version') != version:
            raise ValueError('Harness SDK component version is unsupported.')
    actual = set()
    def inventory_error(_error):
        raise ValueError('Harness runtime directory cannot be inspected.') from None
    for parent, dirs, names in os.walk(bundle, followlinks=False, onerror=inventory_error):
        for name in dirs:
            ordinary(Path(parent) / name, directory=True)
        for name in names:
            path = ordinary(Path(parent) / name, file=True)
            relative = path.relative_to(bundle).as_posix()
            if relative != MANIFEST:
                actual.add(relative)
    if actual != set(files):
        raise ValueError('Harness runtime has undeclared or missing files.')
    return {'manifest_sha256': expected_sha256, 'payload_files': len(files) + 1,
            'payload_bytes': total, 'toolchain': manifest['toolchain']}


def validate_harness_settings(root, config):
    enabled = config.get('enable_harness', False)
    if type(enabled) is not bool:
        raise ValueError('Harness enablement must be explicitly true or false.')
    if not enabled:
        if any(key in config for key in (SETTINGS | CLOUD_SETTINGS) - {'enable_harness'}):
            raise ValueError('Harness settings were supplied without explicit enablement.')
        return None
    root = local_root(root)
    provider = config.get('harness_model_provider', 'local')
    if provider not in ('local', 'siliconflow'):
        raise ValueError('Unsupported Harness model provider.')
    model_origin, model_id = config.get('harness_model_origin'), config.get('harness_model_id')
    if not isinstance(model_origin, str) or not isinstance(model_id, str):
        raise ValueError('Harness model address and model identifier are required.')
    portal_backend = config.get('portal_backend')
    if type(portal_backend) is not int or not 1024 <= portal_backend <= 65535:
        raise ValueError('Harness application backend port is invalid.')
    native_origin = f'http://127.0.0.1:{portal_backend}'
    if provider == 'local':
        if config.get('harness_local_only_confirmed') is not True:
            raise ValueError('Confirm same-host model processing before enabling Harness.')
        if 'harness_cloud_confirmed' in config:
            raise ValueError('Cloud consent must not be mixed with a local Harness model.')
        LocalWorkflowModel(model_origin, model_id)
        if model_origin in {f'http://127.0.0.1:{config.get(key)}'
                            for key in ('portal_backend', 'finance_backend')}:
            raise ValueError('Harness model must not point back at an application backend.')
    else:
        from deploy.model_settings import validate_model_settings
        models = validate_model_settings(config)
        if (config.get('harness_cloud_confirmed') is not True
                or config.get('harness_local_only_confirmed') is not False
                or models['model_provider'] != 'siliconflow'
                or model_origin != native_origin or model_id != models['model_reasoning_model']):
            raise ValueError('Cloud Harness must use the explicitly enabled gateway and its same-host broker/model.')
    value = config.get('harness_manifest_sha256')
    if not isinstance(value, str) or not re.fullmatch('[a-f0-9]{64}', value):
        raise ValueError('Harness manifest integrity pin is required.')
    bundle = root / 'release/harness'
    return HarnessRuntimeConfig(node=str(bundle / 'node/node.exe'),
        sdk_root=str(bundle / 'node_modules'), work_dir=str(root / 'state/harness-workers'),
        native_origin=native_origin, model_origin=model_origin,
        model_id=model_id, local_only_confirmed=provider == 'local', model_provider=provider)


def prepare_harness_arguments(root, config):
    """Called under the existing host lock, before credential decryption or child creation."""
    runtime = validate_harness_settings(root, config)
    if runtime is None:
        return []
    root = local_root(root)
    ordinary(root / 'state', directory=True)
    verify_runtime_bundle(root / 'release/harness', config['harness_manifest_sha256'])
    target = ordinary(root / 'state/harness-runtime.json')
    settings = asdict(runtime)
    # Preserve byte-compatible local configurations. The optional route field
    # must not make an unchanged pre-upgrade local installation look altered.
    if runtime.model_provider == 'local':settings.pop('model_provider')
    raw = (json.dumps(settings, sort_keys=True, ensure_ascii=False) + '\n').encode('utf-8')
    if target.exists():
        if ordinary(target, file=True).read_bytes() != raw:
            raise ValueError('Existing Harness configuration differs; preserve it for explicit maintenance.')
    else:
        with target.open('xb') as stream:
            stream.write(raw)
    ordinary(target, file=True)
    if HarnessRuntimeConfig.from_file(target) != runtime:
        raise ValueError('Harness configuration readback failed.')
    return ['--harness-config', str(target)]


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Read-only Harness bundle preflight; no model request.')
    parser.add_argument('--bundle', type=Path, required=True)
    parser.add_argument('--expected-sha256', required=True)
    parser.add_argument('--model-origin', required=True)
    parser.add_argument('--model-id', required=True)
    parser.add_argument('--confirm-local-only', action='store_true')
    parser.add_argument('--model-provider', choices=('local', 'siliconflow'), default='local')
    parser.add_argument('--backend-port', type=int)
    parser.add_argument('--confirm-cloud', action='store_true')
    args = parser.parse_args()
    if args.model_provider == 'local':
        if not args.confirm_local_only or args.confirm_cloud:
            raise SystemExit('Explicit same-host model confirmation is required.')
    elif (not args.confirm_cloud or args.confirm_local_only or type(args.backend_port) is not int
            or not 1024 <= args.backend_port <= 65535
            or args.model_origin != f'http://127.0.0.1:{args.backend_port}'):
        raise SystemExit('Cloud Harness requires explicit consent and the same-host application broker.')
    LocalWorkflowModel(args.model_origin, args.model_id)
    print(json.dumps(verify_runtime_bundle(args.bundle, args.expected_sha256), sort_keys=True))
