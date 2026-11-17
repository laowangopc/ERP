"""Build an explicit real/synthetic LAN candidate from allowlisted sources."""
import argparse, io, json, tempfile
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
import importlib.util
_spec = importlib.util.spec_from_file_location('build_integration', Path(__file__).with_name('Build-Integration.py'))
_builder = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(_builder)
build = _builder.build

BASE = Path(__file__).resolve().parents[1]
RUNTIME = Path('D:/CodexRuntime/function-agents-integration')
CADDY_ZIP = RUNTIME / 'lan-gateway/caddy_2.11.4_windows_amd64.zip'
CADDY_SHA = '1708333f79e274c7697285afe6d592ab39314e0b131e9ec6bea08ad27df62ebf'

def main(output, *, source_manifest=None, source_manifest_sha256=None,
         inputs_manifest=None, inputs_manifest_sha256=None):
    snapshot = None
    snapshot_options = (source_manifest, source_manifest_sha256, inputs_manifest, inputs_manifest_sha256)
    if any(value is not None for value in snapshot_options):
        if any(value is None for value in snapshot_options):
            raise ValueError('Source and release-input manifests both require explicit SHA256 pins')
        snapshot = _builder.snapshot_builder()
        output = snapshot.output_target(output)
        inputs, _ = snapshot.release_inputs(inputs_manifest, inputs_manifest_sha256)
        caddy_raw = snapshot.artifact(inputs['caddy_archive'], required_sha256=CADDY_SHA)
    else:
        if not output.is_absolute() or not output.is_relative_to(RUNTIME) or output.exists(): raise ValueError('new D: output required')
        if not CADDY_ZIP.is_file() or sha256(CADDY_ZIP.read_bytes()).hexdigest() != CADDY_SHA: raise ValueError('pinned Caddy archive missing or changed')
        caddy_raw = CADDY_ZIP.read_bytes()
    temp = None if snapshot else RUNTIME / ('lan-build-' + output.stem)
    if temp is not None:
        if temp.exists(): raise ValueError('temporary build path exists')
        temp.mkdir()
    try:
        if snapshot:
            # Keep the verified payload in memory, without a duplicate binary
            # ZIP on D: merely to reopen it for the LAN envelope.
            files, _ = snapshot.assemble(_builder.PROJECTS.parent, source_manifest, source_manifest_sha256,
                inputs_manifest, inputs_manifest_sha256, finance_zip_sha256=_builder.FINANCE_ZIP_HASH,
                finance_manifest_sha256=_builder.FINANCE_MANIFEST_HASH, ocr_model_hashes=_builder.OCR_MODEL_HASHES)
        else:
            base = temp / 'base.zip'
            build(base)
            files = {}
            with ZipFile(base) as archive:
                for info in archive.infolist(): files[info.filename] = archive.read(info)
        # Windows PowerShell 5.1 treats UTF-8 without a BOM as the active
        # system code page.  Deployment scripts contain Chinese diagnostics
        # and therefore must carry an explicit UTF-8 BOM in the LAN package.
        utf8_bom = b'\xef\xbb\xbf'
        transforms = {}
        for name, content in list(files.items()):
            # Keep the frozen finance rc.2 payload byte-for-byte identical;
            # only the Windows PowerShell scripts owned by this integration
            # project need a BOM for Windows PowerShell 5.1.
            if name.startswith('projects/') and name.lower().endswith('.ps1') and not content.startswith(utf8_bom):
                files[name] = utf8_bom + content
                transforms[name] = 'utf8-bom-for-windows-powershell-5.1'
        with ZipFile(io.BytesIO(caddy_raw)) as archive:
            members = [info for info in archive.infolist() if info.filename == 'caddy.exe']
            if len(members) != 1: raise ValueError('Caddy archive member mismatch')
            files['gateway/caddy.exe'] = archive.read(members[0])
            files['licenses/caddy-LICENSE.txt'] = archive.read('LICENSE')
        manifest = json.loads(files['integration-manifest.json'])
        for name in ('Install-Center.cmd', 'Install-Center.ps1', 'Upgrade-Center.cmd', 'Upgrade-Center.ps1',
                     'Configure-Models.cmd', 'Configure-Models.ps1'):
            files[name] = (files['projects/PRJ-202609-002/integration/scripts/' + name]
                           if source_manifest is not None else (BASE / 'scripts' / name).read_bytes())
            if name.lower().endswith('.ps1') and not files[name].startswith(utf8_bom):
                files[name] = utf8_bom + files[name]
        files['START-HERE.md'] = (files['projects/PRJ-202609-002/integration/deploy/START-HERE.md']
                                 if source_manifest is not None else (BASE / 'deploy/START-HERE.md').read_bytes())
        for name in ('Start-Lan', 'Stop-Lan', 'Check-Lan', 'Backup-Lan'):
            # Package-root convenience entry; the implementation resolves paths from deploy/.
            files[name + '.ps1'] = utf8_bom + ("#requires -Version 5.1\n$ErrorActionPreference = 'Stop'\n& (Join-Path $PSScriptRoot 'projects\\PRJ-202609-002\\integration\\deploy\\" + name + ".ps1') @args\n").encode('utf-8')
        manifest['version'] = '0.1.0-rc.1-lan'
        if source_manifest is None:
            manifest['build_revision'] = 'ocr-offline-candidate.1-20260928'
        else:
            manifest['source_transforms'] = transforms
        manifest['mode'] = 'EXPLICIT_REAL_OR_SYNTHETIC'
        manifest['caddy_version'] = '2.11.4'
        manifest['caddy_archive_sha256'] = CADDY_SHA
        manifest['files'] = {name: {'sha256': sha256(content).hexdigest(), 'size': len(content)} for name, content in sorted(files.items()) if name != 'integration-manifest.json'}
        files['integration-manifest.json'] = json.dumps(manifest, ensure_ascii=False, indent=2).encode('utf8')
        if snapshot:
            snapshot.write_archive(output, files)
        else:
            with ZipFile(output, 'x', compression=ZIP_DEFLATED, compresslevel=6) as archive:
                for name, content in sorted(files.items()): archive.writestr(name, content)
            with ZipFile(output) as archive:
                if archive.testzip() is not None or set(archive.namelist()) != set(files): raise ValueError('candidate ZIP verification failed')
        print(json.dumps({'zip':str(output),'sha256':sha256(output.read_bytes()).hexdigest(),'size':output.stat().st_size,
            'files':len(files),'version':'0.1.0-rc.1-lan','build_revision':manifest['build_revision'],
            'status':'BUILT_NOT_YET_SMOKE_TESTED'}))
    finally:
        # Retain this uniquely named runtime build input for inspection.
        # Cleanup is an explicit, separately validated operator action.
        pass

if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--source-manifest', type=Path)
    parser.add_argument('--source-manifest-sha256')
    parser.add_argument('--inputs-manifest', type=Path)
    parser.add_argument('--inputs-manifest-sha256')
    main(**vars(parser.parse_args()))
