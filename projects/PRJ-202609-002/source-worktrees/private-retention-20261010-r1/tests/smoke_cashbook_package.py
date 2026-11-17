"""Verify a built ZIP then exercise its own cashbook source in a new local root."""
import argparse
from datetime import date
from hashlib import sha256
import json
from pathlib import Path,PurePosixPath
import sys
from uuid import uuid4
from zipfile import ZipFile


def smoke(package,target):
    allowed=Path('D:/CodexRuntime/function-agents-integration')
    package=package.absolute();target=target.absolute()
    if not package.is_relative_to(allowed) or not target.is_relative_to(allowed) or target==allowed or target.exists():
        raise ValueError('new explicit runtime child required')
    for path in (package,*package.parents,target.parent,*target.parents):
        if path.is_symlink() or (hasattr(path,'is_junction') and path.is_junction()):raise ValueError('linked path refused')
    with ZipFile(package) as archive:
        manifest=json.loads(archive.read('integration-manifest.json'));expected=manifest['files'];names=archive.namelist()
        if len({n.casefold() for n in names})!=len(names) or set(names)!=set(expected)|{'integration-manifest.json'}:
            raise ValueError('package inventory mismatch')
        for name in names:
            path=PurePosixPath(name)
            if path.is_absolute() or '..' in path.parts or ':' in name or '\\' in name:raise ValueError('unsafe member')
            if name in expected:
                raw=archive.read(name)
                if len(raw)!=expected[name]['size'] or sha256(raw).hexdigest()!=expected[name]['sha256']:raise ValueError('payload mismatch')
        target.mkdir()
        archive.extractall(target)
    source=target/'projects/PRJ-202609-002/integration';sys.path.insert(0,str(source))
    from app import create_app
    from core.mode import data_root
    import finance_operations.service as service
    if not Path(service.__file__).is_relative_to(target):raise ValueError('editable source leaked into package smoke')
    from fastapi.testclient import TestClient
    root=data_root(target/'smoke-data','synthetic-only',initialize=True)
    with TestClient(create_app(root,password='Synthetic-Package-2026!',today=lambda:date(2026,9,21)),base_url='http://127.0.0.1') as c:
        login=c.post('/api/login',json={'username':'admin','password':'Synthetic-Package-2026!'});login.raise_for_status()
        c.headers['x-csrf-token']=login.json()['csrf']
        response=c.post('/api/finance-operations/entries',json={'key':str(uuid4()),'synthetic':True,'direction':'receipt','account':'测试账户',
            'reference':'TEST-PACKAGE-01','party':'测试客户','occurred_on':'2026-09-21','amount':'10','purpose':'虚构包内启动核验'})
        response.raise_for_status();row=response.json()
        detail=c.get('/api/finance-operations/entries/'+row['id']);detail.raise_for_status()
        assert detail.json()['entry']==row
        assert '/static/cashbook.js' in c.get('/').text
        assert c.get('/static/cashbook.js').status_code==200
        assert c.get('/api/admin/records').status_code==200
    return {'status':'PACKAGED_CASHBOOK_SMOKE_PASSED','sha256':sha256(package.read_bytes()).hexdigest(),'files':len(names),
        'operations_source_in_package':True,'native_receipt_runtime_tested':False,'center_deployed':False}


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--package',required=True,type=Path);parser.add_argument('--target',required=True,type=Path)
    args=parser.parse_args();print(json.dumps(smoke(args.package,args.target)))
