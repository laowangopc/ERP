"""Offline existing-install model configuration transactions.

No model request, credential decryption, service control, database write or
automatic retry. Only install.json and state/harness-runtime.json are replaced.
Snapshots remain in the installation's administrator-only backup directory.
"""
import argparse
from contextlib import contextmanager, ExitStack
from dataclasses import asdict
from hashlib import sha256
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import stat
import sys
from uuid import uuid4

BASE=Path(__file__).absolute().parents[1]
if str(BASE) not in sys.path:sys.path.insert(0,str(BASE))
from deploy import harness_bundle as bundle, model_settings, host
from production.usage_ledger import UsageLedger
from run import instance_lock

OWN='projects/PRJ-202609-002/integration'
PENDING='model-settings-pending.json'
TARGETS=('install.json','state/harness-runtime.json')
SCHEMA='function-model-settings-operation/1'


def plain(path, *, directory=False):
    path=Path(os.path.abspath(path))
    for part in (path,*path.parents):
        try:info=part.lstat()
        except FileNotFoundError:continue
        if stat.S_ISLNK(info.st_mode) or getattr(info,'st_file_attributes',0)&0x400:
            raise ValueError('Linked configuration path refused.')
    if directory and not path.is_dir():raise ValueError('Configuration directory missing.')
    if path.exists() and path.is_file() and path.stat().st_nlink!=1:
        raise ValueError('Independent configuration file required.')
    return path


def root_path(value):
    root=plain(value,directory=True)
    if root==bundle.ALLOWED or not root.is_relative_to(bundle.ALLOWED) or not re.fullmatch('lan-[a-z0-9-]{1,32}',root.name):
        raise ValueError('Dedicated named LAN installation required.')
    for name in ('release','state','data','secrets','backups'):plain(root/name,directory=True)
    for name in ('state/instance.lock','data/instance.lock'):plain(root/name)
    return root


def read(path, *, optional=False, limit=1048576):
    path=plain(path)
    if optional and not path.exists():return None
    if not path.is_file() or path.stat().st_size>limit:raise ValueError('Bounded ordinary configuration file required.')
    return path.read_bytes()


def decode(raw):
    def invalid(_):raise ValueError('Nonfinite configuration value refused.')
    value=json.loads(raw.decode('utf-8-sig'),object_pairs_hook=bundle.unique_object,parse_constant=invalid)
    if type(value) is not dict:raise ValueError('Configuration object required.')
    return value


def encode(value):return (json.dumps(value,ensure_ascii=False,sort_keys=True,allow_nan=False)+'\n').encode('utf-8')
def digest(raw):return None if raw is None else sha256(raw).hexdigest()
def identity(root):return digest(os.path.normcase(str(root)).encode('utf-8'))


def no_secrets(value):
    if isinstance(value,dict):
        for key,item in value.items():
            compact=re.sub('[^a-z]','',key.lower())
            if any(word in compact for word in ('password','apikey','credential','secret','accesstoken','authtoken')):
                raise ValueError('Private credential fields must not be stored in installation configuration.')
            no_secrets(item)
    elif isinstance(value,list):
        for item in value:no_secrets(item)


def validate_install(root,cfg):
    no_secrets(cfg)
    if (cfg.get('schema'),cfg.get('mode'))!=('function-agents-lan-real/1','production'):
        raise ValueError('Only an existing explicit production installation can be migrated.')
    if cfg.get('task_name')!='Mingshu-FunctionAgents-LAN-'+root.name[4:]:
        raise ValueError('Installation task identity differs from its directory.')
    address=ipaddress.IPv4Address(cfg.get('address'))
    if not any(address in ipaddress.ip_network(net) for net in ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16')):
        raise ValueError('Private IPv4 installation required.')
    ports=[cfg.get(k) for k in ('portal_port','finance_port','portal_backend','finance_backend')]
    if any(type(p) is not int or not 1024<=p<=65535 for p in ports) or len(set(ports))!=4:
        raise ValueError('Four distinct unprivileged ports required.')
    if not isinstance(cfg.get('manifest_sha256'),str) or not re.fullmatch('[a-f0-9]{64}',cfg['manifest_sha256']):
        raise ValueError('Installed package integrity pin missing.')
    model_settings.validate_model_settings(cfg)
    bundle.validate_harness_settings(root,cfg)


def verify_release(root,cfg):
    package=root/'release'
    raw=read(package/'integration-manifest.json',limit=4*1048576)
    if digest(raw)!=cfg['manifest_sha256']:raise ValueError('Installed package pin changed.')
    manifest=decode(raw)
    if (manifest.get('schema'),manifest.get('mode'))!=('function-lab-package/1','EXPLICIT_REAL_OR_SYNTHETIC'):
        raise ValueError('Unsupported installed package.')
    files=manifest.get('files')
    if type(files) is not dict or not 1<=len(files)<=20000:raise ValueError('Invalid package inventory.')
    for name,entry in files.items():
        bundle.relative_name(name)
        if (type(entry) is not dict or set(entry)!={'size','sha256'} or type(entry['size']) is not int
                or not 0<=entry['size']<=512*1048576 or not re.fullmatch('[a-f0-9]{64}',str(entry['sha256']))):
            raise ValueError('Invalid package file integrity entry.')
        path=plain(package/name)
        if not path.is_file() or path.stat().st_size!=entry['size']:
            raise ValueError('Installed package file changed.')
        from hashlib import file_digest
        with path.open('rb') as stream:actual=file_digest(stream,'sha256').hexdigest()
        if actual!=entry['sha256']:raise ValueError('Installed package file changed.')
    actual=set()
    def inaccessible(_):raise ValueError('Package inventory could not be inspected.')
    for parent,dirs,names in os.walk(package,followlinks=False,onerror=inaccessible):
        for name in dirs:plain(Path(parent)/name,directory=True)
        for name in names:
            path=plain(Path(parent)/name)
            relative=path.relative_to(package).as_posix()
            if relative!='integration-manifest.json':actual.add(relative)
    if actual!=set(files):raise ValueError('Installed package has undeclared or missing files.')
    for name in ('host.py','model_settings.py','harness_bundle.py','model_migration.py'):
        relative=OWN+'/deploy/'+name
        if relative not in files or digest(read(package/relative))!=digest(read(BASE/'deploy'/name)):
            raise ValueError('Upgrade the installed package before migrating model settings.')


def data_and_credentials(root):
    # Presence and shape only: encrypted credential contents are never read.
    for name in ('password.dpapi','siliconflow.dpapi'):
        path=plain(root/'secrets'/name)
        if not path.is_file() or not 1<=path.stat().st_size<=1048576:
            raise ValueError('Existing protected credentials are missing.')
    data=root/'data'
    if os.path.lexists(data/'SYNTHETIC_ONLY'):raise ValueError('Synthetic data cannot be promoted.')
    marker=read(data/'REAL_DATA',optional=True)
    if marker is None:
        if any(data.iterdir()):raise ValueError('Unmarked nonempty data directory refused.')
    elif marker!=b'function-agents-real-data/1\n':raise ValueError('Production data identity differs.')
    agent=plain(data/'agent')
    if agent.exists() and not agent.is_dir():raise ValueError('Invalid usage ledger parent.')
    ledger=read(agent/'model-usage.jsonl',optional=True,limit=16*1048576)
    summary=UsageLedger(agent/'model-usage.jsonl').usage_summary() if ledger is not None else dict(entries=0,budget_tokens=0)
    return digest(ledger),summary


def runtime_bytes(root,cfg):
    runtime=bundle.validate_harness_settings(root,cfg)
    if runtime is None:return None
    value=asdict(runtime)
    if runtime.model_provider=='local':value.pop('model_provider')
    return encode(value)


def inspect(root,settings,*,knowledge=None):
    root=root_path(root)
    if os.path.lexists(root/'state'/PENDING):raise ValueError('Unfinished model settings operation; recovery required.')
    original=read(root/'install.json');cfg=decode(original);validate_install(root,cfg);verify_release(root,cfg)
    ledger,usage=data_and_credentials(root)
    if type(settings) is not dict or not set(settings)<=model_settings.SETTINGS:
        raise ValueError('Only nonsecret model settings are accepted.')
    selected=model_settings.validate_model_settings(dict(settings,mode='production'))
    if selected['model_provider']!='siliconflow':raise ValueError('This migration requires explicit SiliconFlow selection.')
    if (('model_budget_max_calls' in selected and selected['model_budget_max_calls']<usage['entries'])
            or ('model_budget_total_tokens' in selected and selected['model_budget_total_tokens']<usage['budget_tokens'])):
        raise ValueError('New budget is below already accounted or unsettled usage.')
    candidate={key:item for key,item in cfg.items()
               if key not in model_settings.SETTINGS|bundle.SETTINGS|bundle.CLOUD_SETTINGS|{'local_model_origin','local_model_id'}}
    harness_digest=digest(read(root/'release/harness'/bundle.MANIFEST))
    bundle.verify_runtime_bundle(root/'release/harness',harness_digest)
    candidate.update(selected,enable_harness=True,harness_model_provider='siliconflow',harness_cloud_confirmed=True,
        harness_local_only_confirmed=False,harness_model_origin=f"http://127.0.0.1:{cfg['portal_backend']}",
        harness_model_id=selected['model_reasoning_model'],harness_manifest_sha256=harness_digest)
    if knowledge is not None:
        from deploy import knowledge_settings
        if type(knowledge) is not dict or not set(knowledge)<=knowledge_settings.SETTINGS:
            raise ValueError('Only explicit nonsecret knowledge settings are accepted.')
        candidate={key:value for key,value in candidate.items() if key not in knowledge_settings.SETTINGS}
        candidate.update(knowledge)
        candidate.update(knowledge_settings.validate(root,candidate))
    validate_install(root,candidate)
    old_runtime=read(root/'state/harness-runtime.json',optional=True)
    if old_runtime is not None and old_runtime!=runtime_bytes(root,cfg):raise ValueError('Existing Harness configuration differs.')
    before=(original,old_runtime)
    after=(original if cfg==candidate else encode(candidate),runtime_bytes(root,candidate))
    token=digest(encode(dict(root=identity(root),before=[digest(x) for x in before],
                            after=[digest(x) for x in after],ledger=ledger)))
    public=dict(status='unchanged' if before==after else 'ready',revision=token,harness_provider='siliconflow',
                cloud_domains=selected['model_cloud_domains'],cloud_requests=0,
                accounted_calls=usage['entries'],accounted_budget_tokens=usage['budget_tokens'])
    return root,candidate,before,after,public


def preview(root,settings,*,knowledge=None):return inspect(root,settings,knowledge=knowledge)[4]


@contextmanager
def ports_idle(cfg):
    with ExitStack() as stack:
        for address,port in ((cfg['address'],cfg['portal_port']),(cfg['address'],cfg['finance_port']),
                ('127.0.0.1',cfg['portal_backend']),('127.0.0.1',cfg['finance_backend'])):
            sock=stack.enter_context(socket.socket())
            sock.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
            try:sock.bind((address,port))
            except OSError:raise ValueError('Installation address unavailable or ports occupied; no settings changed.') from None
        yield


@contextmanager
def stopped(root,cfg):
    if read(root/'state/PAUSED',optional=True)!=b'true':raise ValueError('Stop and pause the installation before model settings maintenance.')
    status=read(root/'state/host-status.json',optional=True)
    if status is not None:
        value=decode(status)
        if value.get('schema')!=cfg['schema'] or value.get('state') not in ('stopped','failed'):
            raise ValueError('Installation process state is not confirmed stopped.')
    with ExitStack() as stack:
        lock=plain(root/'data/instance.lock')
        if lock.exists():
            import msvcrt
            stream=stack.enter_context(lock.open('r+b'))
            if lock.stat().st_size<1:raise ValueError('Invalid data process lock.')
            try:msvcrt.locking(stream.fileno(),msvcrt.LK_NBLCK,1)
            except OSError:raise ValueError('Application data directory remains in use.') from None
            stack.callback(lambda: (stream.seek(0),msvcrt.locking(stream.fileno(),msvcrt.LK_UNLCK,1)))
        stack.enter_context(ports_idle(cfg));yield


def put(path,raw):
    path=plain(path)
    with path.open('xb') as stream:stream.write(raw);stream.flush();os.fsync(stream.fileno())
    if read(path,limit=max(len(raw),1048576))!=raw:raise ValueError('Configuration snapshot readback failed.')


def replace_checked(path,before,after):
    """CAS under the shared host lock; preserve the original on any disagreement."""
    path=plain(path)
    if read(path,optional=True)!=before:raise ValueError('Configuration changed concurrently; overwrite refused.')
    if after is None:raise ValueError('Removal requires a bound archival destination.')
    temporary=path.with_name(path.name+'.'+uuid4().hex+'.tmp')
    put(temporary,after)
    if read(path,optional=True)!=before:raise ValueError('Configuration changed concurrently; temporary evidence retained.')
    plain(path);os.replace(temporary,path)
    if read(path)!=after:raise ValueError('Configuration replacement readback failed.')


def load_record(root):
    pending_raw=read(root/'state'/PENDING);pending=decode(pending_raw)
    if set(pending)!={'schema','operation','record_sha256'} or pending['schema']!=SCHEMA or not re.fullmatch('[a-f0-9]{32}',str(pending['operation'])):
        raise ValueError('Unrecognized pending model settings operation.')
    folder=plain(root/'backups/model-settings'/pending['operation'],directory=True)
    raw=read(folder/'record.json')
    if digest(raw)!=pending['record_sha256']:raise ValueError('Model settings backup record changed.')
    record=decode(raw)
    if (set(record)!={'schema','root','before','after'} or record['schema']!=SCHEMA or record['root']!=identity(root)
            or any(type(record[key]) is not list or len(record[key])!=2 for key in ('before','after'))):
        raise ValueError('Model settings backup identity differs.')
    snapshots=[]
    for kind in ('before','after'):
        rows=[]
        for index,name in enumerate(('install','harness')):
            expected=record[kind][index]
            data=read(folder/(name+'.'+kind+'.json'),optional=expected is None)
            if digest(data)!=expected:raise ValueError('Model settings snapshot changed.')
            rows.append(data)
        snapshots.append(tuple(rows))
    return folder,pending_raw,*snapshots


def finish(root,folder,pending_raw,status):
    put(folder/(status+'.json'),encode(dict(schema=SCHEMA,status=status,cloud_requests=0)))
    path=plain(root/'state'/PENDING)
    if read(path)!=pending_raw:raise ValueError('Pending operation changed; preserve recovery evidence.')
    destination=plain(folder/'pending.completed.json')
    if destination.exists():raise ValueError('Completed operation record already exists.')
    os.rename(path,destination)


def restore(root,folder,before,after):
    # Validate BOTH targets before touching either one. Never clobber an outside edit.
    current=tuple(read(root/name,optional=True) for name in TARGETS)
    if any(value not in (old,new) for value,old,new in zip(current,before,after)):
        raise ValueError('Foreign configuration edit prevents automatic rollback.')
    for index in (1,0):
        path=root/TARGETS[index];value=read(path,optional=True)
        if value==before[index]:continue
        if before[index] is None:
            destination=plain(folder/'harness.removed-after.json')
            if destination.exists():raise ValueError('Rollback archival destination already exists.')
            plain(path);os.rename(path,destination)
        else:replace_checked(path,after[index],before[index])
    if tuple(read(root/name,optional=True) for name in TARGETS)!=before:raise ValueError('Rollback readback failed.')


def apply(root,settings,*,expected_revision,confirm_cloud=False,knowledge=None):
    if confirm_cloud is not True:raise ValueError('Explicit cloud data scope confirmation is required.')
    root,cfg,before,after,public=inspect(root,settings,knowledge=knowledge)
    if expected_revision!=public['revision']:raise ValueError('Stale configuration preview; inspect again.')
    if public['status']=='unchanged':return public
    with instance_lock(root/'state'):
        root,cfg,before,after,current=inspect(root,settings,knowledge=knowledge)
        if current['revision']!=expected_revision:raise ValueError('Configuration changed before maintenance lock.')
        with stopped(root,cfg):
            parent=plain(root/'backups/model-settings')
            if parent.exists() and not parent.is_dir():raise ValueError('Invalid model settings backup directory.')
            parent.mkdir(exist_ok=True);operation=uuid4().hex;folder=parent/operation;folder.mkdir()
            for kind,values in (('before',before),('after',after)):
                for name,raw in zip(('install','harness'),values):
                    if raw is not None:put(folder/(name+'.'+kind+'.json'),raw)
            record=encode(dict(schema=SCHEMA,root=identity(root),before=[digest(x) for x in before],after=[digest(x) for x in after]))
            put(folder/'record.json',record)
            pending=encode(dict(schema=SCHEMA,operation=operation,record_sha256=digest(record)))
            put(root/'state'/PENDING,pending)
            try:
                for index in (1,0):
                    if before[index]!=after[index]:replace_checked(root/TARGETS[index],before[index],after[index])
                if tuple(read(root/name,optional=True) for name in TARGETS)!=after:raise ValueError('Migration readback failed.')
                bundle.prepare_harness_arguments(root,cfg)
                finish(root,folder,pending,'applied')
            except Exception as error:
                put(folder/'failure.json',encode(dict(schema=SCHEMA,error_type=type(error).__name__,cloud_requests=0)))
                try:
                    restore(root,folder,before,after);finish(root,folder,pending,'failed-rolled-back')
                    return dict(status='failed-rolled-back',operation=operation,cloud_requests=0)
                except Exception:
                    return dict(status='recovery-required',operation=operation,cloud_requests=0)
            return dict(status='applied',operation=operation,cloud_domains=public['cloud_domains'],cloud_requests=0)


def recover(root,*,apply=False):
    root=root_path(root);folder,pending,before,after=load_record(root)
    original=(folder,pending,before,after)
    cfg=decode(before[0]);validate_install(root,cfg);verify_release(root,cfg);data_and_credentials(root)
    current=tuple(read(root/name,optional=True) for name in TARGETS)
    if any(value not in (old,new) for value,old,new in zip(current,before,after)):
        raise ValueError('Foreign configuration edit prevents recovery.')
    result=dict(status='recoverable',operation=folder.name,cloud_requests=0)
    if not apply:return result
    with instance_lock(root/'state'):
        folder,pending,before,after=load_record(root)
        if (folder,pending,before,after)!=original:raise ValueError('Recovery preview changed before maintenance lock.')
        with stopped(root,cfg):restore(root,folder,before,after);finish(root,folder,pending,'recovered')
    result['status']='recovered';return result


def main():
    parser=argparse.ArgumentParser(description='Offline model settings maintenance; no credential reads or cloud requests.')
    parser.add_argument('--root',required=True)
    parser.add_argument('--domains',default='finance,legal,people,admin')
    parser.add_argument('--max-calls',type=int)
    parser.add_argument('--total-tokens',type=int)
    parser.add_argument('--reserve-tokens',type=int,default=4096)
    parser.add_argument('--vision-model')
    parser.add_argument('--reasoning-model')
    parser.add_argument('--fallback-model')
    parser.add_argument('--apply',action='store_true')
    parser.add_argument('--recover',action='store_true')
    parser.add_argument('--confirm-cloud',action='store_true')
    parser.add_argument('--expected-revision')
    parser.add_argument('--knowledge-origin')
    parser.add_argument('--knowledge-source-root')
    parser.add_argument('--disable-knowledge',action='store_true')
    args=parser.parse_args()
    try:
        options=None
        if args.disable_knowledge:
            if args.knowledge_origin is not None or args.knowledge_source_root is not None:
                raise ValueError('Do not combine disabling knowledge with source options.')
            options=dict(knowledge_enabled=False)
        elif args.knowledge_origin is not None or args.knowledge_source_root is not None:
            options=dict(knowledge_enabled=True,knowledge_origin=args.knowledge_origin,knowledge_source_root=args.knowledge_source_root)
        if args.recover and options is not None:raise ValueError('Configuration recovery cannot also change knowledge settings.')
        if args.recover:result=recover(args.root,apply=args.apply)
        else:
            value=dict(model_provider='siliconflow',model_cloud_domains=args.domains.split(','),model_budget_reserve_tokens=args.reserve_tokens)
            for name in ('max_calls','total_tokens','vision_model','reasoning_model','fallback_model'):
                item=getattr(args,name)
                if item is not None:value[('model_budget_' if name in ('max_calls','total_tokens') else 'model_')+name]=item
            result=apply(args.root,value,expected_revision=args.expected_revision,confirm_cloud=args.confirm_cloud,knowledge=options) if args.apply else preview(args.root,value,knowledge=options)
        print(json.dumps(result,ensure_ascii=False,sort_keys=True))
        return 0 if result['status'] not in ('failed-rolled-back','recovery-required') else 2
    except (ValueError,OSError,UnicodeError):
        print(json.dumps(dict(status='refused',message='Model settings check refused. Preserve configuration and maintenance evidence; no model request was sent.',cloud_requests=0)))
        return 2


if __name__=='__main__':raise SystemExit(main())
