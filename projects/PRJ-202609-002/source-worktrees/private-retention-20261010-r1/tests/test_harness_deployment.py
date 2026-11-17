"""Portable project deployment tests. Supply the pinned public runtime via environment.

All writes use pytest's task-local --basetemp. No service installation, model
request, credential store, system ACL change, restart or data recovery is used.
"""
import ast
from dataclasses import asdict
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import pytest
from deploy import harness_bundle as bundle

BASE = Path(__file__).resolve().parents[1]
DEPLOY = BASE / 'deploy'
TASK = BASE / 'tests/fixtures/harness-distribution'
PYTHON = Path(sys.executable)
ROOT = UNITS = PAYLOAD = None


def safe(path):
    path = Path(path).absolute()
    assert all(not parent.is_symlink() and not parent.is_junction()
               for parent in (path, *path.parents)), str(path)
    return path


def read(path):
    path = safe(path)
    assert path.is_file() and path.stat().st_nlink == 1, str(path)
    return path.read_bytes()


def pin(raw):
    return dict(bytes=len(raw), sha256=sha256(raw).hexdigest())


def put(path, raw):
    path = safe(path)
    assert ROOT is not None and path.is_relative_to(ROOT)
    assert not path.exists(), str(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('xb') as stream:
        stream.write(raw)
    assert read(path) == raw


class TestHarnessDeployment(unittest.TestCase):
    @pytest.fixture(autouse=True)
    def deployment_workspace(self, tmp_path, monkeypatch):
        task_root = tmp_path / 'deployment-unit'
        assert task_root.is_absolute() and task_root.is_relative_to(bundle.ALLOWED)
        task_root.mkdir()
        unit_root = task_root / 'units'
        unit_root.mkdir()
        module = sys.modules[__name__]
        monkeypatch.setattr(module, 'ROOT', task_root)
        monkeypatch.setattr(module, 'UNITS', unit_root)
        value = os.environ.get('PRJ002_TEST_HARNESS_BUNDLE')
        needs_runtime = self._testMethodName in {
            'test_authentic_materialized_runtime_is_complete',
            'test_real_preflight_cli_has_no_model_network_or_install_step'}
        if needs_runtime:
            assert value, 'Provide PRJ002_TEST_HARNESS_BUNDLE; see the pinned test asset descriptor.'
            assert Path(value).is_absolute() and Path(value).is_dir()
        monkeypatch.setattr(module, 'PAYLOAD', Path(value) if value else None)

    def fixture(self, label='fixture', *, omit=None, duplicate=False):
        root = UNITS / self._testMethodName / label
        root.mkdir(parents=True)
        payload = root / 'release/harness'
        files = {'node/node.exe': b'SYNTHETIC NOT AN EXECUTABLE',
                 'node/LICENSE.txt': b'SYNTHETIC LICENSE FIXTURE ONLY\n'}
        versions = {'cordis': '4.0.1', **{name: '0.1.0-rc.8' for name in
            ('dsh-system-prompt', 'dsh-tools', 'dsh-scope', 'dsh-agent', 'dsh-session', 'dsh-agent-loop', 'dsh-llm')}}
        for name, version in versions.items():
            parent = 'node_modules/@deepseek-ai/' + name + '/'
            files[parent + 'package.json'] = json.dumps(dict(name='@deepseek-ai/' + name, version=version)).encode()
            files[parent + 'lib/index.js'] = b'// SYNTHETIC, NEVER EXECUTED\n'
        manifest = dict(schema='function-harness-runtime/1', platform='win32-x64',
            toolchain=dict(node='26.11.1', harness_sdk='0.1.0-rc.8', cordis='4.0.1'),
            files={name: dict(size=len(raw), sha256=sha256(raw).hexdigest()) for name, raw in files.items()})
        for name, raw in files.items():
            if name != omit:
                put(payload / name, raw)
        raw = json.dumps(manifest).encode()
        if duplicate:
            raw = b'{"schema":"ignored",' + raw[1:]
        put(payload / bundle.MANIFEST, raw)
        (root / 'state').mkdir()
        return root, payload, manifest, sha256(raw).hexdigest()

    def configuration(self, digest, **changes):
        return dict(enable_harness=True, harness_model_origin='http://127.0.0.1:50123',
            harness_model_id='synthetic-unit-model', harness_local_only_confirmed=True,
            harness_manifest_sha256=digest, portal_backend=50124, finance_backend=50125, **changes)

    def repin(self, payload, manifest):
        path = payload / bundle.MANIFEST
        raw = json.dumps(manifest).encode()
        # Test-owned synthetic fixture update, not a product/configuration repair.
        path.write_bytes(raw)
        return sha256(raw).hexdigest()

    def test_disabled_legacy_configuration_has_no_file_or_model_side_effect(self):
        with patch.object(bundle, 'verify_runtime_bundle', side_effect=AssertionError('must not read a bundle')):
            self.assertEqual(bundle.prepare_harness_arguments(ROOT, {}), [])
            self.assertEqual(bundle.prepare_harness_arguments(ROOT, {'enable_harness': False}), [])

    def test_non_boolean_enablement_is_rejected(self):
        for value in (None, 0, 1, 'true', [], {}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                bundle.validate_harness_settings(ROOT, {'enable_harness': value})

    def test_supplied_but_disabled_settings_are_not_silently_ignored(self):
        for key in bundle.SETTINGS - {'enable_harness'}:
            with self.subTest(key=key), self.assertRaises(ValueError):
                bundle.validate_harness_settings(ROOT, {key: 'unexpected'})

    def test_confirmation_is_explicit_true_only(self):
        root, _, _, digest = self.fixture()
        for value in (False, None, 0, 1, 'true'):
            cfg = self.configuration(digest);cfg['harness_local_only_confirmed'] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                bundle.validate_harness_settings(root, cfg)

    def test_public_dns_userinfo_path_and_ambiguous_model_origins_are_rejected(self):
        root, _, _, digest = self.fixture()
        origins = ('https://127.0.0.1:50123', 'http://localhost:50123', 'http://192.168.1.10:50123',
            'https://api.example.test', 'http://127.0.0.1:50123/v1', 'http://127.0.0.1:50123/',
            'http://user@127.0.0.1:50123', 'http://127.0.0.1:80', 'http://127.0.0.1:99999',
            'http://[::1]:50123', None, 123)
        for origin in origins:
            cfg = self.configuration(digest);cfg['harness_model_origin'] = origin
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                bundle.validate_harness_settings(root, cfg)

    def test_model_cannot_be_an_application_backend(self):
        root, _, _, digest = self.fixture()
        for port in (50124, 50125):
            cfg = self.configuration(digest);cfg['harness_model_origin'] = f'http://127.0.0.1:{port}'
            with self.subTest(port=port), self.assertRaises(ValueError):
                bundle.validate_harness_settings(root, cfg)

    def test_model_identity_is_bounded_not_arbitrary_text(self):
        root, _, _, digest = self.fixture()
        for model in ('', 'a' * 129, 'model\nnew instruction', None, 1):
            cfg = self.configuration(digest);cfg['harness_model_id'] = model
            with self.subTest(model=model), self.assertRaises(ValueError):
                bundle.validate_harness_settings(root, cfg)

    def test_port_boolean_privileged_and_out_of_range_are_rejected(self):
        root, _, _, digest = self.fixture()
        for port in (True, None, 80, 65536, '50124'):
            cfg = self.configuration(digest);cfg['portal_backend'] = port
            with self.subTest(port=port), self.assertRaises(ValueError):
                bundle.validate_harness_settings(root, cfg)

    def test_dedicated_runtime_root_is_a_boundary_not_an_installation(self):
        for root in (bundle.ALLOWED, Path(os.environ.get('SYSTEMROOT', 'C:/Windows'))):
            with self.subTest(root=root), self.assertRaises(ValueError):
                bundle.local_root(root)

    def test_required_digest_is_lowercase_and_exact_length(self):
        root, _, _, digest = self.fixture()
        for value in (None, '', digest.upper(), 'a' * 63, 'a' * 65, 123):
            cfg = self.configuration(digest);cfg['harness_manifest_sha256'] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                bundle.validate_harness_settings(root, cfg)

    def test_complete_synthetic_inventory_is_accepted_without_executing_it(self):
        _, payload, manifest, digest = self.fixture()
        result = bundle.verify_runtime_bundle(payload, digest)
        self.assertEqual(result['payload_files'], len(manifest['files']) + 1)

    def test_manifest_hash_tampering_is_rejected(self):
        _, payload, _, _ = self.fixture()
        with self.assertRaisesRegex(ValueError, 'manifest integrity'):
            bundle.verify_runtime_bundle(payload, '0' * 64)

    def test_duplicate_json_fields_are_rejected(self):
        _, payload, _, digest = self.fixture(duplicate=True)
        with self.assertRaisesRegex(ValueError, 'manifest is invalid'):
            bundle.verify_runtime_bundle(payload, digest)

    def test_same_size_modified_payload_is_rejected(self):
        _, payload, _, digest = self.fixture()
        target = payload / 'node/node.exe';raw = read(target)
        target.write_bytes(b'X' + raw[1:])
        with self.assertRaisesRegex(ValueError, 'checksum changed'):
            bundle.verify_runtime_bundle(payload, digest)

    def test_changed_size_payload_is_rejected(self):
        _, payload, _, digest = self.fixture()
        target = payload / 'node/node.exe';target.write_bytes(read(target) + b'!')
        with self.assertRaisesRegex(ValueError, 'size changed'):
            bundle.verify_runtime_bundle(payload, digest)

    def test_declared_but_missing_file_is_rejected(self):
        _, payload, _, digest = self.fixture(omit='node/LICENSE.txt')
        with self.assertRaises(ValueError):
            bundle.verify_runtime_bundle(payload, digest)

    def test_undeclared_file_is_rejected(self):
        _, payload, _, digest = self.fixture()
        put(payload / 'unlisted-config.txt', b'SYNTHETIC UNDECLARED FILE')
        with self.assertRaisesRegex(ValueError, 'undeclared or missing'):
            bundle.verify_runtime_bundle(payload, digest)

    def test_unsafe_relative_names_are_rejected(self):
        for name in ('../escape', '/absolute', 'a//b', 'a/./b', 'a/../b', 'D:/file',
                     'a\\b', 'a/file:stream', 'CON', 'a/AUX.txt', 'a/LPT1', 'a/name.', 'a/name '):
            with self.subTest(name=name), self.assertRaises(ValueError):
                bundle.relative_name(name)

    def test_case_collisions_are_rejected(self):
        _, payload, manifest, _ = self.fixture()
        manifest['files']['NODE/node.exe'] = dict(manifest['files']['node/node.exe'])
        digest = self.repin(payload, manifest)
        with self.assertRaisesRegex(ValueError, 'Colliding'):
            bundle.verify_runtime_bundle(payload, digest)

    def test_manifest_metadata_cannot_masquerade_as_a_payload(self):
        _, payload, manifest, _ = self.fixture()
        manifest['files'][bundle.MANIFEST] = dict(size=0, sha256='0' * 64)
        digest = self.repin(payload, manifest)
        with self.assertRaisesRegex(ValueError, 'Colliding'):
            bundle.verify_runtime_bundle(payload, digest)

    def test_non_integer_sizes_and_invalid_pins_are_rejected(self):
        for label, entry in (('bool', dict(size=True, sha256='a' * 64)),
                ('negative', dict(size=-1, sha256='a' * 64)),
                ('large', dict(size=161 * 1024 * 1024, sha256='a' * 64)),
                ('extra', dict(size=1, sha256='a' * 64, ignored=True)),
                ('badpin', dict(size=1, sha256='A' * 64))):
            _, payload, manifest, _ = self.fixture(label)
            manifest['files']['node/node.exe'] = entry;digest = self.repin(payload, manifest)
            with self.subTest(label=label), self.assertRaisesRegex(ValueError, 'integrity entry'):
                bundle.verify_runtime_bundle(payload, digest)

    def test_unsupported_toolchain_is_rejected(self):
        _, payload, manifest, _ = self.fixture()
        manifest['toolchain']['harness_sdk'] = '0.1.0-rc.7';digest = self.repin(payload, manifest)
        with self.assertRaisesRegex(ValueError, 'runtime contract'):
            bundle.verify_runtime_bundle(payload, digest)

    def test_missing_required_entrypoint_is_rejected(self):
        _, payload, manifest, _ = self.fixture(omit='node_modules/@deepseek-ai/dsh-tools/lib/index.js')
        del manifest['files']['node_modules/@deepseek-ai/dsh-tools/lib/index.js']
        digest = self.repin(payload, manifest)
        with self.assertRaisesRegex(ValueError, 'SDK component is missing'):
            bundle.verify_runtime_bundle(payload, digest)

    def test_reparse_flags_are_rejected(self):
        _, payload, _, digest = self.fixture()
        original = Path.is_junction
        def flagged(path):
            return path == payload / 'node' or original(path)
        with patch.object(Path, 'is_junction', flagged), self.assertRaisesRegex(ValueError, 'Linked'):
            bundle.verify_runtime_bundle(payload, digest)

    def test_real_hardlink_on_synthetic_fixture_is_rejected(self):
        root, payload, _, digest = self.fixture()
        os.link(payload / 'node/node.exe', root / 'synthetic-hardlink.bin')
        with self.assertRaisesRegex(ValueError, 'Independent'):
            bundle.verify_runtime_bundle(payload, digest)

    def test_configuration_is_created_once_and_reads_back_with_exact_origins(self):
        root, payload, _, digest = self.fixture()
        cfg = self.configuration(digest)
        args = bundle.prepare_harness_arguments(root, cfg)
        self.assertEqual(args, ['--harness-config', str(root / 'state/harness-runtime.json')])
        current = bundle.HarnessRuntimeConfig.from_file(args[1])
        self.assertEqual(current.node, str(payload / 'node/node.exe'))
        self.assertEqual(current.sdk_root, str(payload / 'node_modules'))
        self.assertEqual(current.native_origin, 'http://127.0.0.1:50124')
        self.assertTrue(current.local_only_confirmed)
        before = Path(args[1]).stat().st_mtime_ns
        self.assertEqual(bundle.prepare_harness_arguments(root, cfg), args)
        self.assertEqual(Path(args[1]).stat().st_mtime_ns, before)

    def test_different_existing_configuration_is_not_overwritten(self):
        root, _, _, digest = self.fixture()
        target = root / 'state/harness-runtime.json';put(target, b'{"synthetic":"keep"}\n')
        with self.assertRaisesRegex(ValueError, 'preserve it'):
            bundle.prepare_harness_arguments(root, self.configuration(digest))
        self.assertEqual(read(target), b'{"synthetic":"keep"}\n')

    def test_authentic_materialized_runtime_is_complete(self):
        build = json.loads(read(TASK / 'RUNTIME-BUILD.json'))
        result = bundle.verify_runtime_bundle(PAYLOAD, build['runtime_manifest']['sha256'])
        self.assertEqual(result['payload_files'], 418)
        self.assertEqual(result['payload_bytes'], build['sdk_and_node_payload_bytes'])

    def test_powershell_51_parses_installer_without_execution(self):
        powershell = Path(os.environ.get('SYSTEMROOT', 'C:/Windows')) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        path = str(DEPLOY / 'Install-Lan.ps1').replace("'", "''")
        script = "$e=$null;$t=$null;[void][System.Management.Automation.Language.Parser]::ParseFile('" + path + "',[ref]$t,[ref]$e);if($e.Count){exit 2};Write-Output 'PARSE_OK'"
        result = subprocess.run([str(powershell), '-NoProfile', '-Command', script],
            cwd=ROOT, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(b'PARSE_OK', result.stdout)

    def test_real_preflight_cli_has_no_model_network_or_install_step(self):
        build = json.loads(read(TASK / 'RUNTIME-BUILD.json'))
        command = [str(PYTHON), '-I', '-B', str(DEPLOY / 'harness_bundle.py'), '--bundle', str(PAYLOAD),
            '--expected-sha256', build['runtime_manifest']['sha256'], '--model-origin', 'http://127.0.0.1:50123',
            '--model-id', 'synthetic-unit-model', '--confirm-local-only']
        environment = {key: value for key, value in os.environ.items()
                       if key.upper() in {'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'PATH', 'PATHEXT'}}
        result = subprocess.run(command, cwd=ROOT, env=environment, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['payload_files'], 418)

    def test_unreadable_unlisted_directory_refuses_verification(self):
        _, payload, _, digest = self.fixture()
        blocked = payload / 'unreadable-extra'
        put(blocked / 'not-in-manifest.txt', b'SYNTHETIC UNLISTED FIXTURE')
        original_walk = bundle.os.walk
        callbacks = []

        def denied_walk(top, *, followlinks=False, onerror=None):
            for parent, directories, names in original_walk(top, followlinks=followlinks):
                if Path(parent) == blocked:
                    if onerror is not None:
                        callbacks.append(True)
                        onerror(PermissionError('synthetic directory enumeration denied'))
                    continue
                yield parent, directories, names

        with patch.object(bundle.os, 'walk', denied_walk), self.assertRaisesRegex(ValueError, 'cannot be inspected'):
            bundle.verify_runtime_bundle(payload, digest)
        self.assertEqual(callbacks, [True])


class TestDeploymentWiring(unittest.TestCase):
    def test_host_validates_explicit_settings(self):
        tree = ast.parse(read(DEPLOY / 'host.py'))
        function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'config')
        calls = [node for node in ast.walk(function) if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Name) and node.func.id == 'validate_harness_settings']
        self.assertEqual(len(calls), 1)
        self.assertEqual(ast.unparse(calls[0]), 'validate_harness_settings(root, value)')

    def test_host_preflights_before_decryption_and_passes_arguments(self):
        source = read(DEPLOY / 'host.py').decode('utf-8')
        self.assertIn('harness_arguments = prepare_harness_arguments(root, cfg)', source)
        self.assertLess(source.index('harness_arguments = prepare_harness_arguments(root, cfg)'),
                        source.index('password = unprotect(root / "secrets/password.dpapi")'))
        self.assertLess(source.index('command.extend(harness_arguments)'),
                        source.index('app_process = spawn(command, "application")'))

    def test_installer_requires_explicit_scope_and_component_preflight(self):
        source = read(DEPLOY / 'Install-Lan.ps1').decode('utf-8')
        for expected in ('[switch]$EnableHarness', '[string]$HarnessModelOrigin',
                         '[string]$HarnessModelId', '[switch]$ConfirmLocalModelOnly',
                         'if (-not $ConfirmLocalModelOnly)', '--expected-sha256 $harnessManifestHash',
                         'if ($LASTEXITCODE -ne 0)'):
            self.assertIn(expected, source)
        self.assertLess(source.index('--expected-sha256 $harnessManifestHash'),
                        source.index("if (-not $Install)"))

    def test_installer_persists_all_five_runtime_fields(self):
        source = read(DEPLOY / 'Install-Lan.ps1').decode('utf-8')
        for field in ('enable_harness', 'harness_model_origin', 'harness_model_id',
                      'harness_local_only_confirmed', 'harness_manifest_sha256'):
            self.assertIn('$configuration.' + field + ' = ', source)
        self.assertLess(source.index('$configuration.harness_manifest_sha256'),
                        source.index("Write-NewUtf8 (Join-Path $root 'install.json')"))
