"""Build a new isolated source/runtime candidate; never starts apps or tests.

Only allowlisted code/fixture roots and the sealed archive's Python/OCR payload
are copied. Old runtime/data directories and credentials are never adopted.
"""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import stat
from zipfile import ZipFile

BASE = Path(__file__).resolve().parents[1]
SKIP = {'.git', '__pycache__', '.pytest_cache', '.mypy_cache', '.venv', 'venv', 'node_modules',
        'runtime', 'output', 'release', '.runtime', '.pip-cache'}
CODE_TYPES = {'.py', '.pyi', '.js', '.mjs', '.css', '.html', '.json', '.toml', '.ini', '.txt', '.md',
              '.yaml', '.yml', '.ps1', '.cmd', '.svg', '.png', '.jpg', '.jpeg', '.ico', '.csv', '.tsv', '.pdf', '.xlsx'}
CWORK_ORIGINALS={'LICENSE','NOTICE','roster.ts','attendance-calculator.ts','date.util.ts','kpi-scoring.ts',
    'performance.dto.ts','performance.service.ts','money.util.ts','compensation.service.ts','payroll-calculator.ts','thai-tax.ts','year-to-date.ts'}
PYTHON_PREFIX = 'package-smoke-20260930-receipt-adjustment-r3/finance/python/'
OCR_PREFIX = 'ocr-vendor-20260928-02/'
FINANCE_MANIFEST = '26280f6bff601d52b217fa01532c67e82a2e139aa9c4c3546e74e08c9c55acbe'
MODEL_HASHES = {
    'PP-OCRv6_det_small.onnx': '090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f',
    'ch_ppocr_mobile_v2.0_cls_mobile.onnx': 'e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c',
    'PP-OCRv6_rec_small.onnx': '6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884',
}


def regular(path, *, directory=False):
    info = path.lstat()
    if (path.is_symlink() or getattr(info, 'st_file_attributes', 0)&0x400 or
            (directory and not stat.S_ISDIR(info.st_mode)) or
            (not directory and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1))):
        raise ValueError('Source/runtime payload must contain ordinary files/directories')


def project_root(base=BASE):
    for parent in base.parents:
        if (parent/'PRJ-202609-003/integration/legal_domain/service.py').is_file() and (
                parent/'PRJ-202609-004/integration/people_domain/service.py').is_file() and (
                parent/'PRJ-202608-006/source/finance-receipts/app/src/finance_receipts/__init__.py').is_file():
            return parent
    raise ValueError('Explicit sibling native sources were not found')


def synthetic_fixtures(root):
    """Check native fixture declarations and original bytes without parsing PDFs."""
    checked=[]
    for directory in (root,root/'representative-v2'):
        manifest_path=directory/'manifest.json';regular(manifest_path)
        data=json.loads(manifest_path.read_text(encoding='utf-8'))
        for sample in data['samples']:
            if sample.get('authorization')!='synthetic' or sample.get('provenance')!='synthetic':
                raise ValueError('Native fixture is not explicitly synthetic')
            relative=PurePosixPath(sample['path'])
            if relative.is_absolute() or '..' in relative.parts or '\\' in str(relative) or ':' in str(relative):
                raise ValueError('Invalid synthetic fixture path')
            source=directory.joinpath(*relative.parts);regular(source)
            if sha256(source.read_bytes()).hexdigest()!=sample['sha256']:raise ValueError('Native synthetic original changed')
            checked.append({'id':sample['id'],'path':str(source),'sha256':sample['sha256']})
    return checked


def copy_code(source, target, records, provenance):
    regular(source, directory=True)
    for parent, dirs, files in os.walk(source, followlinks=False):
        dirs[:] = sorted(name for name in dirs if name not in SKIP and not name.startswith('.venv'))
        for name in dirs:regular(Path(parent)/name, directory=True)
        for name in sorted(files):
            original = Path(parent)/name
            upstream_example=((original.suffix.lower()=='.java' and
                original.is_relative_to(BASE/'provenance/erp-business')) or
                (original.parent==BASE/'provenance/hr-workforce' and name in CWORK_ORIGINALS))
            if (original.suffix.lower() not in CODE_TYPES and not upstream_example) or name.startswith('.'):
                continue
            regular(original)
            relative = original.relative_to(source)
            data = original.read_bytes()
            if len(data) > 16*1024*1024:raise ValueError('Unexpected large code/fixture file')
            destination = target/relative; destination.parent.mkdir(parents=True, exist_ok=True)
            old = records.get(str(destination))
            destination.write_bytes(data)
            records[str(destination)] = {'sha256': sha256(data).hexdigest(), 'size': len(data),
                'source': str(original), 'provenance': provenance,
                'base_sha256': old['sha256'] if old else None}


def extract_runtime(archive, target, records):
    regular(archive)
    digest = sha256()
    with archive.open('rb') as stream:
        for block in iter(lambda: stream.read(1024*1024), b''):digest.update(block)
    archive_digest = digest.hexdigest()
    required = {'python/python.exe', *{'ocr/python/rapidocr/models/'+name for name in MODEL_HASHES}}
    seen = set()
    with ZipFile(archive) as zipped:
        manifest_bytes = zipped.read(PYTHON_PREFIX.removesuffix('python/')+'release-manifest.json')
        if sha256(manifest_bytes).hexdigest()!=FINANCE_MANIFEST:
            raise ValueError('Finance runtime manifest pin mismatch')
        manifest = json.loads(manifest_bytes)
        for info in zipped.infolist():
            if info.is_dir():continue
            if info.filename.startswith(PYTHON_PREFIX):
                name = 'python/'+info.filename[len(PYTHON_PREFIX):]
            elif info.filename.startswith(OCR_PREFIX):
                name = 'ocr/python/'+info.filename[len(OCR_PREFIX):]
            else:
                continue
            relative = PurePosixPath(name)
            if (relative.is_absolute() or relative.as_posix()!=name or '..' in relative.parts or
                    '\\' in name or ':' in name or stat.S_ISLNK(info.external_attr>>16) or name in seen or
                    info.file_size > 128*1024*1024):
                raise ValueError('Invalid runtime archive member')
            seen.add(name)
            if '__pycache__' in relative.parts or name.endswith(('.pyc', '.pyo')):continue
            data = zipped.read(info)
            if len(data) != info.file_size:raise ValueError('Archive size mismatch')
            if name.startswith('python/'):
                saved = manifest['files'].get(name)
                if not saved or saved['size']!=len(data) or saved['sha256']!=sha256(data).hexdigest():
                    raise ValueError('Runtime Python differs from its pinned manifest')
            destination = target.joinpath(*relative.parts); destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)
            records[str(destination)] = {'sha256': sha256(data).hexdigest(), 'size': len(data),
                'source': info.filename, 'provenance': 'sealed-runtime-subset', 'archive_sha256': archive_digest}
    if not required <= seen:raise ValueError('Pinned Python/OCR runtime members missing')
    for name, digest in MODEL_HASHES.items():
        if sha256((target/'ocr/python/rapidocr/models'/name).read_bytes()).hexdigest()!=digest:
            raise ValueError('Pinned offline OCR model mismatch')
    return archive_digest


def assemble(output, archive, *, projects=None):
    projects = projects or project_root()
    owner = projects/'PRJ-202609-002/runtime-office'
    output = Path(os.path.abspath(output))
    if output == owner or not output.is_relative_to(owner):raise ValueError('A new project-owned candidate directory is required')
    for parent in output.parents:
        if parent.exists():regular(parent, directory=True)
    output.mkdir(parents=True, exist_ok=False)
    incomplete = output/'BUILD_INCOMPLETE'
    incomplete.write_text('No app/test execution is authorized by source assembly.\n', encoding='utf-8')
    records = {}
    portal = output/'projects/PRJ-202609-002/integration'
    copy_code(BASE, portal, records, 'canonical-portal-source')
    # Runtime Python ports must retain the precise original routines and MIT
    # attribution. Do not broaden the general code extension allowlist.
    for name in ('ErpPurchaseInServiceImpl.java','ErpStockRecordServiceImpl.java','FmsVoucherServiceImpl.java',
                 'ErpSaleOutServiceImpl.java','ErpSaleOrderServiceImpl.java','ErpFinanceReceiptServiceImpl.java',
                 'FmsClosingVoucherServiceImpl.java','FmsClosingPeriodServiceImpl.java',
                 'ruoyi-vue-pro-LICENSE.txt','upstream.json','SOURCE-MAP.json'):
        if str(portal/'provenance/erp-business'/name) not in records:
            raise ValueError('ERP business adoption provenance is missing')
    # Narrow source-only Apache attribution exception: no general TS dependency
    # or extensionless-file allowlist. This is checked only on an authorized
    # later build; source development does not execute assembly.
    cwork_manifest=BASE/'provenance/hr-workforce/UPSTREAM.json';regular(cwork_manifest)
    cwork=json.loads(cwork_manifest.read_text(encoding='utf-8'))
    if {PurePosixPath(x['local']).name for x in cwork['originals']}!=CWORK_ORIGINALS:
        raise ValueError('Cwork adoption source inventory differs from the build allowlist')
    for item in cwork['originals']:
        relative=PurePosixPath(item['local'])
        if relative.parent!=PurePosixPath('provenance/hr-workforce') or relative.name not in CWORK_ORIGINALS:
            raise ValueError('Invalid Cwork provenance path')
        saved=records.get(str(portal.joinpath(*relative.parts)))
        if not saved or saved['sha256']!=item['sha256']:raise ValueError('Cwork LICENSE/NOTICE/source provenance missing or changed')
    if str(portal/'THIRD_PARTY_NOTICES.md') not in records:raise ValueError('Third-party adoption notices are missing')
    copy_code(projects/'PRJ-202609-003/integration', output/'projects/PRJ-202609-003/integration', records, 'native-legal-source')
    copy_code(projects/'PRJ-202609-004/integration', output/'projects/PRJ-202609-004/integration', records, 'native-people-source')
    finance = projects/'PRJ-202608-006/source/finance-receipts'
    fixture_provenance=synthetic_fixtures(finance/'fixtures')
    for name in ('app', 'operations', 'fixtures'):
        copy_code(finance/name, output/'projects/PRJ-202608-006/source/finance-receipts'/name, records, 'native-finance-'+name)
    # This is an importable Python source package, not a previous deployment's
    # runtime/data tree. The generic pruning rule intentionally stays strict.
    finance_runtime = finance/'app/src/finance_receipts/runtime'
    for name in ('__init__.py', 'service.py'):
        regular(finance_runtime/name)
    copy_code(finance_runtime,
              output/'projects/PRJ-202608-006/source/finance-receipts/app/src/finance_receipts/runtime',
              records, 'native-finance-runtime-package-source')
    mappings = {
        'finance_operations': 'PRJ-202608-006/source/finance-receipts/operations/finance_operations',
        'finance_receipts': 'PRJ-202608-006/source/finance-receipts/app/src/finance_receipts',
        'people_domain': 'PRJ-202609-004/integration/people_domain',
        'legal_domain': 'PRJ-202609-003/integration/legal_domain',
    }
    for package, relative in mappings.items():
        overlay = BASE/'domain-overrides'/package
        if overlay.is_dir():copy_code(overlay, output/'projects'/relative, records, 'canonical-domain-override')
    archive_digest = extract_runtime(Path(archive), output, records)
    # Check original code again, so editing a source during assembly is visible.
    for saved in records.values():
        if saved['provenance']!='sealed-runtime-subset':
            if sha256(Path(saved['source']).read_bytes()).hexdigest()!=saved['sha256']:
                raise ValueError('Source changed during candidate assembly')
    manifest = {'schema': 'prj002-office-candidate/1', 'mode': 'synthetic-only',
        'native_synthetic_originals':fixture_provenance,
        'runtime_archive_sha256': archive_digest, 'application_started': False, 'tests_executed': False,
        'files': {Path(path).relative_to(output).as_posix(): value for path, value in sorted(records.items())}}
    (output/'source-runtime-manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    incomplete.unlink()
    return {'candidate': str(output), 'files': len(records), 'runtime': 'NOT_RUN'}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--runtime-archive', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(assemble(args.output, args.runtime_archive), ensure_ascii=False))


if __name__=='__main__':main()
