"""Owned local synthetic supervisor. Stops only children it actually started.

No production mode, service installation, global environment modification or
data cleanup. A private named event requests stop; no process is killed by a
guessed PID read from disk. Candidate source and extra dependencies are hashed.
"""
import argparse
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import secrets
import re
import socket
import subprocess
import sys
import time
from urllib.request import build_opener, ProxyHandler
from uuid import uuid4

BASE = Path(__file__).resolve().parents[1]
MARKER = 'prj002-office-synthetic-demo/1\n'


def runtime_root():
    for parent in BASE.parents:
        if parent.name=='runtime-office' and parent.parent.name=='PRJ-202609-002':return parent
        if parent.name=='PRJ-202609-002' and (parent/'source-worktrees').is_dir():return parent/'runtime-office'
    raise ValueError('Project-owned runtime root was not found')


def local(path):
    path = Path(os.path.abspath(path)); allowed = runtime_root()
    if path==allowed or not path.is_relative_to(allowed) or str(path).startswith('\\\\'):
        raise ValueError('Dedicated project-owned runtime directory required')
    for part in (path, *path.parents):
        if part.exists() and (part.is_symlink() or part.is_junction()):raise ValueError('Linked runtime paths refused')
    return path


def ordinary(path, limit=16*1024*1024):
    info = path.lstat()
    if not path.is_file() or info.st_nlink!=1 or getattr(info,'st_file_attributes',0)&0x400 or info.st_size>limit:
        raise ValueError('Invalid local runtime file')


def read_json(path):
    ordinary(path)
    return json.loads(path.read_text(encoding='utf-8'))


def atomic_json(path, value):
    temporary = path.with_name(path.name+'.'+uuid4().hex+'.tmp')
    with temporary.open('x',encoding='utf-8') as file:json.dump(value,file,ensure_ascii=False,indent=2)
    temporary.replace(path)


def verify(candidate):
    candidate = local(candidate)
    if (candidate/'BUILD_INCOMPLETE').exists():raise ValueError('Candidate assembly is incomplete')
    for name in ('source-runtime-manifest.json', 'runtime-extra-manifest.json'):
        value = read_json(candidate/name)
        for relative, saved in value['files'].items():
            part = PurePosixPath(relative)
            if part.is_absolute() or '..' in part.parts or '\\' in relative or ':' in relative:
                raise ValueError('Invalid candidate manifest path')
            path = candidate.joinpath(*part.parts); ordinary(path,128*1024*1024)
            if path.stat().st_size!=saved['size'] or sha256(path.read_bytes()).hexdigest()!=saved['sha256']:
                raise ValueError('Candidate payload changed: '+relative)
    return candidate


def manifest_pins(candidate):
    return {name:sha256((candidate/name).read_bytes()).hexdigest() for name in
            ('source-runtime-manifest.json','runtime-extra-manifest.json')}


def configuration(root, *, check_binding=True):
    root = local(root); ordinary(root/'OFFICE_SYNTHETIC_DEMO',128)
    if (root/'OFFICE_SYNTHETIC_DEMO').read_text(encoding='utf-8')!=MARKER or (root/'REAL_DATA').exists() or (root/'data/REAL_DATA').exists():
        raise ValueError('Only marked synthetic data is accepted')
    cfg = read_json(root/'demo.json')
    if cfg['schema']!='prj002-office-demo/1' or cfg['mode']!='synthetic-only':raise ValueError('Wrong demo schema/mode')
    if (type(cfg['portal_port']) is not int or type(cfg['identity_port']) is not int or
            cfg['portal_port']==cfg['identity_port'] or any(not 1024<=cfg[key]<=65535 for key in ('portal_port','identity_port'))):
        raise ValueError('Two distinct loopback ports required')
    candidate = local(cfg['candidate'])
    if check_binding and manifest_pins(candidate)!=cfg['manifest_pins']:raise ValueError('Candidate manifest binding changed')
    return root,cfg,candidate


def initialize(root, candidate, portal_port, identity_port):
    root = local(root); candidate = verify(candidate)
    if root==candidate or root.is_relative_to(candidate) or candidate.is_relative_to(root):
        raise ValueError('Candidate payload and mutable instance must be separate directories')
    if root.exists() and any(root.iterdir()):raise ValueError('Refusing to adopt/reinitialize a nonempty directory')
    if portal_port==identity_port or any(not 1024<=port<=65535 for port in (portal_port,identity_port)):
        raise ValueError('Two distinct unprivileged ports required')
    root.mkdir(parents=True,exist_ok=True)
    if os.name=='nt':
        import csv
        row = next(csv.reader(subprocess.check_output(['whoami','/user','/fo','csv','/nh'],text=True).splitlines()))
        subprocess.run(['icacls',str(root),'/inheritance:r','/grant:r','*'+row[1]+':(OI)(CI)F','*S-1-5-18:(OI)(CI)F'],capture_output=True,check=True)
    for directory in ('state','secrets','logs'): (root/directory).mkdir()
    (root/'OFFICE_SYNTHETIC_DEMO').write_text(MARKER,encoding='utf-8')
    cfg = {'schema':'prj002-office-demo/1','mode':'synthetic-only','candidate':str(candidate),
           'manifest_pins':manifest_pins(candidate),'portal_port':portal_port,'identity_port':identity_port}
    atomic_json(root/'demo.json',cfg)
    return {'instance':str(root),'url':'http://127.0.0.1:'+str(portal_port),'mode':'synthetic-only','started':False}


def seal_extra(candidate):
    candidate = local(candidate); base = candidate/'runtime-extra/python'
    required = ['authlib-1.9.1.dist-info','cryptography-50.0.2.dist-info','openpyxl-3.1.5.dist-info']
    if any(not (base/name/'METADATA').is_file() for name in required):raise ValueError('Pinned identity/spreadsheet dependencies missing')
    files = {}
    for parent, dirs, names in os.walk(base,followlinks=False):
        dirs[:] = [name for name in dirs if name!='__pycache__']
        for directory in dirs:
            if (Path(parent)/directory).is_symlink() or (Path(parent)/directory).is_junction():raise ValueError('Linked dependency directory')
        for name in names:
            file = Path(parent)/name; ordinary(file,128*1024*1024)
            data = file.read_bytes();files[file.relative_to(candidate).as_posix()]={'size':len(data),'sha256':sha256(data).hexdigest()}
    atomic_json(candidate/'runtime-extra-manifest.json',{'schema':'prj002-office-extra/1','files':files})
    return {'extra_files':len(files),'runtime':'NOT_RUN'}


def kernel():
    if os.name!='nt':raise ValueError('This local supervisor targets Windows')
    library=ctypes.WinDLL('kernel32',use_last_error=True)
    library.CreateEventW.argtypes=[ctypes.c_void_p,wintypes.BOOL,wintypes.BOOL,wintypes.LPCWSTR];library.CreateEventW.restype=wintypes.HANDLE
    library.OpenEventW.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.LPCWSTR];library.OpenEventW.restype=wintypes.HANDLE
    library.SetEvent.argtypes=[wintypes.HANDLE];library.SetEvent.restype=wintypes.BOOL
    library.WaitForSingleObject.argtypes=[wintypes.HANDLE,wintypes.DWORD];library.WaitForSingleObject.restype=wintypes.DWORD
    library.CloseHandle.argtypes=[wintypes.HANDLE];library.CloseHandle.restype=wintypes.BOOL
    return library


def status(root, *, stop=False):
    # Stop must still work when a developer changes/removes a candidate file.
    # The owned instance marker and random kernel event, rather than candidate
    # validity or a persisted PID, authorize only this supervisor's stop.
    root,cfg,candidate=configuration(root,check_binding=False)
    path=root/'state/supervisor.json'
    if not path.exists():return {'state':'stopped','data_preserved':True}
    value=read_json(path)
    if value.get('state') not in {'starting','running'}:return {'state':value.get('state','stopped'),'data_preserved':True}
    name=value.get('event_name','')
    if not re.fullmatch(r'Local\\PRJ002OfficeDemo-[0-9a-f]{48}',name):raise ValueError('Invalid owned control event')
    api=kernel();handle=api.OpenEventW(0x0002 if stop else 0x00100000,False,name)
    if not handle:return {'state':'stopped','data_preserved':True}
    try:
        if stop and not api.SetEvent(handle):raise OSError('Stop request failed')
        return {'state':'stop-requested' if stop else value['state'],'url':'http://127.0.0.1:'+str(cfg['portal_port']),'data_preserved':True}
    finally:api.CloseHandle(handle)


@contextmanager
def instance_lock(root):
    import msvcrt
    path=root/'state/supervisor.lock'
    if path.exists():ordinary(path,128)
    with path.open('a+b') as file:
        file.seek(0);file.write(b'1');file.flush();file.seek(0)
        msvcrt.locking(file.fileno(),msvcrt.LK_NBLCK,1)
        try:yield
        finally:file.seek(0);msvcrt.locking(file.fileno(),msvcrt.LK_UNLCK,1)


def child_environment():
    allowed={'PATH','SYSTEMROOT','WINDIR','TEMP','TMP','APPDATA','LOCALAPPDATA','USERPROFILE','COMSPEC','PATHEXT'}
    env={key:value for key,value in os.environ.items() if key.upper() in allowed}
    env.update(PYTHONNOUSERSITE='1',PYTHONDONTWRITEBYTECODE='1',FUNCTION_MODEL_PROVIDER='disabled')
    return env


def rebind(root,candidate,reason):
    root,cfg,previous=configuration(root,check_binding=False)
    if not isinstance(reason,str) or not 2<=len(reason.strip())<=500:raise ValueError('Candidate change requires a reason')
    candidate=verify(candidate)
    if root==candidate or root.is_relative_to(candidate) or candidate.is_relative_to(root):raise ValueError('Separate instance required')
    with instance_lock(root):
        if status(root)['state'] in {'running','starting'}:raise ValueError('Stop this instance before changing its candidate')
        history_path=root/'state/candidate-history.json'
        history=read_json(history_path) if history_path.exists() else []
        if len(history)>=1000:raise ValueError('Candidate history capacity reached; original history preserved')
        updated={**cfg,'candidate':str(candidate),'manifest_pins':manifest_pins(candidate)}
        history.append({'at':time.time(),'reason':reason.strip(),'previous':cfg,'next':updated})
        # Save the original binding first. A crash cannot silently erase it.
        atomic_json(history_path,history);atomic_json(root/'demo.json',updated)
    return {'state':'stopped','candidate':str(candidate),'data_preserved':True}


@contextmanager
def free_ports(ports):
    sockets=[]
    try:
        for port in ports:
            probe=socket.socket(socket.AF_INET,socket.SOCK_STREAM);sockets.append(probe)
            if hasattr(socket,'SO_EXCLUSIVEADDRUSE'):probe.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
            probe.bind(('127.0.0.1',port))
        yield
    finally:
        for probe in sockets:probe.close()


def serve(root):
    root,cfg,candidate=configuration(root);verify(candidate)
    script=candidate/'projects/PRJ-202609-002/integration/deploy/office_demo.py';python=candidate/'python/python.exe'
    with instance_lock(root):
        # Fail before starting anything when another local service owns a port.
        # The probes close just before spawn; health also checks the random run
        # identity to reject a service racing to acquire a released port.
        with free_ports((cfg['portal_port'],cfg['identity_port'])):pass
        api=kernel();event_name='Local\\PRJ002OfficeDemo-'+secrets.token_hex(24)
        handle=api.CreateEventW(None,True,False,event_name)
        if not handle:raise OSError('Cannot create owned stop event')
        children=[];logs=[];state=root/'state/supervisor.json'
        run_id=secrets.token_hex(16)
        try:
            atomic_json(state,{'state':'starting','event_name':event_name,'run_id':run_id})
            for kind in ('identity','portal'):
                log=(root/'logs'/('current-'+kind+'.log')).open('ab');logs.append(log)
                environment=child_environment();environment['PRJ002_DEMO_RUN_ID']=run_id
                children.append(subprocess.Popen([str(python),'-I','-B',str(script),'worker','--root',str(root),'--kind',kind],
                    cwd=script.parent,env=environment,stdin=subprocess.DEVNULL,stdout=log,stderr=log,
                    creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0)))
            opener=build_opener(ProxyHandler({}));ready=False
            for _ in range(60):
                if api.WaitForSingleObject(handle,0)==0:return
                if any(process.poll() is not None for process in children):raise RuntimeError('A child did not start; inspect local logs')
                try:
                    for kind,port in (('portal',cfg['portal_port']),('identity',cfg['identity_port'])):
                        with opener.open('http://127.0.0.1:'+str(port)+'/api/erp/demo-health',timeout=1) as response:
                            value=json.loads(response.read(4096))
                            if response.status!=200 or value!={'schema':'prj002-office-demo-health/1','mode':'synthetic-only','run_id':run_id,'kind':kind}:
                                raise OSError('Wrong local instance')
                    ready=True;break
                except Exception:time.sleep(0.25)
            if not ready:raise RuntimeError('Local children were not ready')
            atomic_json(state,{'state':'running','event_name':event_name,'run_id':run_id,'children':[p.pid for p in children]})
            while api.WaitForSingleObject(handle,1000)==0x102:
                if any(process.poll() is not None for process in children):raise RuntimeError('Owned child exited')
        finally:
            for process in reversed(children):
                if process.poll() is None:
                    process.terminate()
                    try:process.wait(10)
                    except subprocess.TimeoutExpired:process.kill();process.wait(5)
            for log in logs:log.close()
            atomic_json(state,{'state':'stopped','data_preserved':True})
            api.CloseHandle(handle)


def worker(root,kind):
    root,cfg,candidate=configuration(root)
    sys.path.insert(0,str(candidate/'runtime-extra/python'))
    sys.path.insert(0,str(candidate/'projects/PRJ-202609-002/integration'))
    sys.path.insert(0,str(candidate/'projects/PRJ-202609-002/integration/deploy'))
    import uvicorn
    from fastapi.responses import JSONResponse
    run_id=os.environ.get('PRJ002_DEMO_RUN_ID','')
    if kind not in {'identity','portal'} or not re.fullmatch('[0-9a-f]{32}',run_id):raise ValueError('Start workers through the owned supervisor')
    issuer='http://127.0.0.1:'+str(cfg['identity_port']);origin='http://127.0.0.1:'+str(cfg['portal_port'])
    if kind=='identity':
        from office_demo_identity import create_fixture
        app=create_fixture(root,issuer,origin);port=cfg['identity_port']
    else:
        from app import create_app
        from core.mode import data_root
        from core.platform_identity import PlatformIdentityConfig
        from production.model_gateway import ModelGateway
        data=data_root(root/'data','synthetic-only',initialize=True)
        provider=PlatformIdentityConfig(core_origin=issuer,issuer=issuer,client_id='prj002-local-synthetic-demo',
            tenant_id='prj002-synthetic-demo',workbench_origin=origin)
        app=create_app(data,password=secrets.token_urlsafe(32),identity_config=provider,
            model_gateway=ModelGateway.from_env(environ={}))
        app.state.office_demo=True;port=cfg['portal_port']
    @app.middleware('http')
    async def owned_liveness(request,call_next):
        if request.url.path=='/api/erp/demo-health' and request.method=='GET':
            return JSONResponse({'schema':'prj002-office-demo-health/1','mode':'synthetic-only','run_id':run_id,'kind':kind},headers={'Cache-Control':'no-store'})
        return await call_next(request)
    uvicorn.run(app,host='127.0.0.1',port=port,access_log=False,log_level='warning',proxy_headers=False)


def main():
    parser=argparse.ArgumentParser();parser.add_argument('action',choices=['init','seal-extra','serve','worker','status','stop','rebind'])
    parser.add_argument('--root',type=Path);parser.add_argument('--candidate',type=Path)
    parser.add_argument('--portal-port',type=int,default=19221);parser.add_argument('--identity-port',type=int,default=19222)
    parser.add_argument('--kind',choices=['identity','portal']);parser.add_argument('--reason');args=parser.parse_args()
    if args.action=='seal-extra':result=seal_extra(args.candidate)
    elif args.action=='init':result=initialize(args.root,args.candidate,args.portal_port,args.identity_port)
    elif args.action=='rebind':result=rebind(args.root,args.candidate,args.reason)
    elif args.action=='serve':serve(args.root);return
    elif args.action=='worker':worker(args.root,args.kind);return
    else:result=status(args.root,stop=args.action=='stop')
    print(json.dumps(result,ensure_ascii=True))


if __name__=='__main__':main()
