"""Synthetic configuration transactions, not product restarts or database recovery.

The small SDK/EXE stubs are never executed. No real credentials, models, services,
task scheduler, center host or ACL changes are accessed by this module.
"""
from contextlib import contextmanager
from hashlib import sha256
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from deploy import harness_bundle as bundle
from production.usage_ledger import UsageLedger
from tests import test_harness_deployment as assets


def migration():
    return importlib.import_module('deploy.model_migration')


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True)+'\n').encode()


def settings(**changes):
    return dict(model_provider='siliconflow', model_cloud_domains=['finance','legal','people','admin'],
                model_budget_max_calls=40, model_budget_total_tokens=20000,
                model_budget_reserve_tokens=256, **changes)


def snapshot(root):
    return {p.relative_to(root).as_posix():sha256(p.read_bytes()).hexdigest()
            for p in root.rglob('*') if p.is_file()}


@pytest.fixture
def installation(tmp_path, monkeypatch):
    # Reuse the original distribution fixture, without changing its test file.
    monkeypatch.setattr(assets,'ROOT',tmp_path)
    monkeypatch.setattr(assets,'UNITS',tmp_path)
    factory=assets.TestHarnessDeployment('test_complete_synthetic_inventory_is_accepted_without_executing_it')
    root,payload,manifest,digest=factory.fixture(label='lan-test-migration')
    for name in ('data','secrets','backups'):(root/name).mkdir()
    (root/'data/REAL_DATA').write_bytes(b'function-agents-real-data/1\n')
    (root/'data/contracts').mkdir()
    for name in ('identity.db','people.db','legal.db','admin.db','finance.db','knowledge.db','workflow.db','operations.db'):
        (root/'data'/name).write_bytes(b'SYNTHETIC DATA SENTINEL, NOT A DATABASE')
    (root/'data/contracts/original.txt').write_bytes(b'SYNTHETIC ORIGINAL DO NOT MODIFY')
    for name in ('password.dpapi','siliconflow.dpapi'):
        (root/'secrets'/name).write_bytes(b'FAKE DPAPI NEVER DECRYPT OR READ')
    (root/'state/PAUSED').write_text('true',encoding='utf-8')
    (root/'state/host-status.json').write_bytes(encoded(dict(schema='function-agents-lan-real/1',state='stopped')))
    cfg=dict(schema='function-agents-lan-real/1',mode='production',address='192.168.1.10',
             portal_port=50443,finance_port=50444,portal_backend=50124,finance_backend=50125,
             task_name='Mingshu-FunctionAgents-LAN-test-migration',manifest_sha256='0'*64,
             installed_utc='SYNTHETIC-ONLY')
    def repin():
        files={p.relative_to(root/'release').as_posix():dict(size=p.stat().st_size,sha256=sha256(p.read_bytes()).hexdigest())
               for p in (root/'release').rglob('*') if p.is_file() and p.name!='integration-manifest.json'}
        raw=encoded(dict(schema='function-lab-package/1',version='0.1.0-rc.1-lan',mode='EXPLICIT_REAL_OR_SYNTHETIC',files=files))
        (root/'release/integration-manifest.json').write_bytes(raw)
        cfg['manifest_sha256']=sha256(raw).hexdigest()
        (root/'install.json').write_bytes(encoded(cfg))
    # Only a few first-party source files are copied; no runtime duplication.
    for name in ('host.py','model_settings.py','harness_bundle.py','model_migration.py'):
        src=assets.DEPLOY/name
        if src.is_file():
            target=root/'release/projects/PRJ-202609-002/integration/deploy'/name
            target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(src.read_bytes())
    repin()
    return root,cfg,digest,repin


@pytest.fixture
def stopped(monkeypatch):
    module=migration()
    @contextmanager
    def ports(cfg):yield
    monkeypatch.setattr(module,'ports_idle',ports)
    return module


def test_legacy_preview_is_read_only_redacted_and_does_not_read_secrets(installation,monkeypatch):
    module=migration();root,cfg,_,_=installation;before=snapshot(root)
    original=Path.read_bytes
    def guarded(path):
        assert 'secrets' not in path.parts,'Migration must never read encrypted credential bytes'
        return original(path)
    monkeypatch.setattr(Path,'read_bytes',guarded)
    result=module.preview(root,settings())
    assert result['status']=='ready' and result['harness_provider']=='siliconflow'
    assert result['cloud_domains']==['finance','legal','people','admin']
    assert len(result['revision'])==64 and result['cloud_requests']==0
    assert str(root) not in json.dumps(result) and 'FAKE DPAPI' not in json.dumps(result)
    monkeypatch.setattr(Path,'read_bytes',original)
    assert snapshot(root)==before


@pytest.mark.parametrize('old_local',[False,True],ids=['legacy-disabled','existing-local-harness'])
def test_apply_keeps_originals_identities_keys_and_budget_ledger(installation,stopped,old_local):
    root,cfg,digest,_=installation
    if old_local:
        cfg.update(enable_harness=True,harness_model_origin='http://127.0.0.1:50123',harness_model_id='synthetic-model',
                   harness_local_only_confirmed=True,harness_manifest_sha256=digest,
                   local_model_origin='http://127.0.0.1:50123',local_model_id='synthetic-model')
        (root/'install.json').write_bytes(encoded(cfg));bundle.prepare_harness_arguments(root,cfg)
    ledger=root/'data/agent/model-usage.jsonl';ledger.parent.mkdir()
    UsageLedger(ledger).reserve_attempt(request_hash='a'*64,domain='admin',provider='siliconflow',
                                       model='synthetic-model',reserved_tokens=100)
    protected={name:snapshot(root/name) for name in ('data','secrets')}
    old_install=(root/'install.json').read_bytes()
    preview=stopped.preview(root,settings())
    result=stopped.apply(root,settings(),expected_revision=preview['revision'],confirm_cloud=True)
    assert result['status']=='applied' and result['cloud_requests']==0
    new=json.loads((root/'install.json').read_bytes())
    assert new['model_cloud_domains']==['finance','legal','people','admin']
    assert new['harness_model_provider']=='siliconflow' and new['harness_local_only_confirmed'] is False
    assert 'local_model_origin' not in new and 'local_model_id' not in new
    assert json.loads((root/'state/harness-runtime.json').read_bytes())['model_provider']=='siliconflow'
    assert bundle.prepare_harness_arguments(root,new)==['--harness-config',str(root/'state/harness-runtime.json')]
    assert all(snapshot(root/name)==value for name,value in protected.items())
    operation=root/'backups/model-settings'/result['operation']
    assert (operation/'install.before.json').read_bytes()==old_install
    assert not (root/'state/model-settings-pending.json').exists()
    before=snapshot(root)
    same=stopped.preview(root,settings());assert same['status']=='unchanged'
    assert stopped.apply(root,settings(),expected_revision=same['revision'],confirm_cloud=True)['status']=='unchanged'
    assert snapshot(root)==before


@pytest.mark.parametrize('case',['wrong-root','wrong-task','synthetic','secret-field','duplicate','nonfinite',
    'missing-key','bad-marker','unmarked-data','package-drift','runtime-drift','linked-install','linked-parent'])
def test_preview_refuses_unsafe_installations_without_writes(installation,monkeypatch,case):
    module=migration();root,cfg,digest,_=installation
    if case=='wrong-root':root=root.parent
    elif case=='wrong-task':cfg['task_name']='Mingshu-FunctionAgents-LAN-other';(root/'install.json').write_bytes(encoded(cfg))
    elif case=='synthetic':cfg.update(schema='function-agents-lan-staging/1',mode='synthetic-only');(root/'install.json').write_bytes(encoded(cfg))
    elif case=='secret-field':cfg['api_key']='synthetic-forbidden';(root/'install.json').write_bytes(encoded(cfg))
    elif case=='duplicate':(root/'install.json').write_bytes(b'{"mode":"production",'+encoded(cfg)[1:])
    elif case=='nonfinite':cfg['unknown']=float('nan');(root/'install.json').write_bytes(encoded(cfg))
    elif case=='missing-key':(root/'secrets/siliconflow.dpapi').rename(root/'secrets/siliconflow.saved')
    elif case=='bad-marker':(root/'data/REAL_DATA').write_bytes(b'not-real-data')
    elif case=='unmarked-data':(root/'data/REAL_DATA').rename(root/'data/marker.saved')
    elif case=='package-drift':(root/'release/harness/node/node.exe').write_bytes(b'TAMPERED SYNTHETIC')
    elif case=='runtime-drift':(root/'state/harness-runtime.json').write_bytes(b'{}')
    elif case=='linked-install':os.link(root/'install.json',root/'install.other')
    elif case=='linked-parent':
        # Windows denies creating symlinks to this non-admin test process.
        # Inject the actual FILE_ATTRIBUTE_REPARSE_POINT metadata instead;
        # do not skip the rejection assertion or create links in cleanup roots.
        from types import SimpleNamespace
        original=Path.lstat
        def reparse(path,*args,**kwargs):
            info=original(path,*args,**kwargs)
            return SimpleNamespace(st_mode=info.st_mode,st_file_attributes=0x400) if path==root.parent else info
        monkeypatch.setattr(Path,'lstat',reparse)
    before=snapshot(root)
    with pytest.raises((ValueError,OSError)):module.preview(root,settings())
    assert snapshot(root)==before


@pytest.mark.parametrize('change',[dict(model_cloud_domains=[]),dict(model_budget_max_calls=True),
    dict(model_budget_total_tokens=0),dict(model_provider='other'),dict(model_api_key='forbidden')])
def test_invalid_new_settings_refused_before_backups(installation,change):
    module=migration();root,_,_,_=installation;before=snapshot(root);value=settings();value.update(change)
    with pytest.raises(ValueError):module.preview(root,value)
    assert snapshot(root)==before


@pytest.mark.parametrize('case',['no-confirm','stale-preview','not-paused','active-status','held-lock','ports-busy','pending'])
def test_apply_admission_refuses_without_config_changes(installation,stopped,monkeypatch,case):
    root,cfg,_,_=installation;value=settings();revision=stopped.preview(root,value)['revision'];confirm=True
    if case=='no-confirm':confirm=False
    elif case=='stale-preview':cfg['installed_utc']='CHANGED';(root/'install.json').write_bytes(encoded(cfg))
    elif case=='not-paused':(root/'state/PAUSED').write_text('false',encoding='utf-8')
    elif case=='active-status':(root/'state/host-status.json').write_bytes(encoded(dict(schema=cfg['schema'],state='running',pid=os.getpid())))
    elif case=='ports-busy':
        @contextmanager
        def busy(cfg):raise ValueError('occupied ports');yield
        monkeypatch.setattr(stopped,'ports_idle',busy)
    elif case=='pending':(root/'state/model-settings-pending.json').write_bytes(b'{}')
    protected={name:(root/name).read_bytes() if (root/name).exists() else None
               for name in ('install.json','state/harness-runtime.json')}
    if case=='held-lock':
        with stopped.instance_lock(root/'state'):
            with pytest.raises(ValueError):stopped.apply(root,value,expected_revision=revision,confirm_cloud=confirm)
    else:
        with pytest.raises(ValueError):stopped.apply(root,value,expected_revision=revision,confirm_cloud=confirm)
    assert all(((root/name).read_bytes() if (root/name).exists() else None)==raw for name,raw in protected.items())
    assert list((root/'backups').iterdir())==[]


def test_budget_change_preserves_accounted_and_unsettled_usage(installation):
    module=migration();root,_,_,_=installation
    ledger=root/'data/agent/model-usage.jsonl';ledger.parent.mkdir()
    UsageLedger(ledger).reserve_attempt(request_hash='b'*64,domain='people',provider='siliconflow',
                                       model='synthetic-model',reserved_tokens=200)
    before=snapshot(root);value=settings();value['model_budget_total_tokens']=199
    with pytest.raises(ValueError,match='budget'):module.preview(root,value)
    assert snapshot(root)==before


def test_second_write_failure_restores_exact_old_bytes_and_absence(installation,stopped,monkeypatch):
    root,_,_,_=installation;old=(root/'install.json').read_bytes();revision=stopped.preview(root,settings())['revision']
    replace=stopped.replace_checked;fired=[]
    def fault(path,before,after):
        if path.name=='install.json' and not fired:fired.append(True);raise OSError('synthetic write fault')
        return replace(path,before,after)
    monkeypatch.setattr(stopped,'replace_checked',fault)
    result=stopped.apply(root,settings(),expected_revision=revision,confirm_cloud=True)
    assert result['status']=='failed-rolled-back'
    assert (root/'install.json').read_bytes()==old and not (root/'state/harness-runtime.json').exists()
    assert not (root/'state/model-settings-pending.json').exists()
    assert list((root/'backups/model-settings'/result['operation']).glob('*'))


def test_foreign_concurrent_edit_is_not_overwritten_on_failure(installation,stopped,monkeypatch):
    root,_,_,_=installation;revision=stopped.preview(root,settings())['revision'];replace=stopped.replace_checked
    foreign=b'{"synthetic_foreign_change":true}\n'
    def fault(path,before,after):
        if path.name=='install.json':path.write_bytes(foreign);raise OSError('foreign edit')
        return replace(path,before,after)
    monkeypatch.setattr(stopped,'replace_checked',fault)
    result=stopped.apply(root,settings(),expected_revision=revision,confirm_cloud=True)
    assert result['status']=='recovery-required' and (root/'install.json').read_bytes()==foreign
    assert (root/'state/model-settings-pending.json').is_file()
    with pytest.raises(ValueError):stopped.recover(root,apply=True)
    assert (root/'install.json').read_bytes()==foreign


def test_helper_process_crash_blocks_host_and_can_restore_config_only(installation,stopped,monkeypatch):
    # This launches a configuration helper only. No host/app/service or DB restore.
    root,_,_,_=installation;old=(root/'install.json').read_bytes();revision=stopped.preview(root,settings())['revision']
    script='''import sys,json,os
from contextlib import contextmanager
sys.path.insert(0,sys.argv[1])
from deploy import model_migration as m
@contextmanager
def ports(cfg):yield
m.ports_idle=ports
original=m.replace_checked
def crash(path,before,after):
    if path.name=='install.json':os._exit(79)
    return original(path,before,after)
m.replace_checked=crash
m.apply(sys.argv[2],json.loads(sys.argv[3]),expected_revision=sys.argv[4],confirm_cloud=True)
'''
    child=subprocess.run([sys.executable,'-I','-B','-c',script,str(assets.BASE),str(root),json.dumps(settings()),revision],
                         capture_output=True,timeout=20,env={k:v for k,v in os.environ.items() if k.upper() in
                         {'SYSTEMROOT','WINDIR','PATH','COMSPEC','TEMP','TMP'}})
    assert child.returncode==79,child.stderr.decode(errors='replace')
    assert (root/'state/model-settings-pending.json').is_file()
    host=importlib.import_module('deploy.host');(root/'state/PAUSED').write_text('false',encoding='utf-8')
    monkeypatch.setattr(host,'unprotect',lambda path:pytest.fail('Must stop before credentials'))
    with pytest.raises(ValueError,match='model settings'):host.serve(root)
    (root/'state/PAUSED').write_text('true',encoding='utf-8')
    before=snapshot(root);assert stopped.recover(root)['status']=='recoverable';assert snapshot(root)==before
    assert stopped.recover(root,apply=True)['status']=='recovered'
    assert (root/'install.json').read_bytes()==old and not (root/'state/harness-runtime.json').exists()
    assert not (root/'state/model-settings-pending.json').exists()


def test_host_refuses_configuration_changed_while_waiting_for_lock(installation,monkeypatch):
    host=importlib.import_module('deploy.host');root,cfg,_,_=installation
    (root/'state/PAUSED').write_text('false',encoding='utf-8')
    @contextmanager
    def changed(state):
        cfg['installed_utc']='CONCURRENT CONFIG EDIT';(root/'install.json').write_bytes(encoded(cfg));yield
    monkeypatch.setattr(host,'instance_lock',changed)
    monkeypatch.setattr(host,'unprotect',lambda path:pytest.fail('Must stop before credentials'))
    with pytest.raises(ValueError,match='configuration changed'):host.serve(root)


@pytest.mark.parametrize('case',['foreign-root','corrupt-before','changed-record'])
def test_recovery_refuses_changed_backup_without_config_writes(installation,stopped,monkeypatch,case):
    root,_,_,_=installation;revision=stopped.preview(root,settings())['revision'];replace=stopped.replace_checked
    def fault(path,before,after):
        if path.name=='install.json':path.write_bytes(b'FOREIGN');raise OSError('synthetic interruption')
        return replace(path,before,after)
    monkeypatch.setattr(stopped,'replace_checked',fault)
    result=stopped.apply(root,settings(),expected_revision=revision,confirm_cloud=True)
    operation=root/'backups/model-settings'/result['operation']
    (root/'install.json').write_bytes((operation/'install.before.json').read_bytes())
    if case=='corrupt-before':(operation/'install.before.json').write_bytes(b'TAMPERED')
    elif case=='changed-record':(operation/'record.json').write_bytes(b'{}')
    else:
        record=json.loads((operation/'record.json').read_bytes());record['root']='0'*64
        raw=encoded(record);(operation/'record.json').write_bytes(raw)
        pending=json.loads((root/'state/model-settings-pending.json').read_bytes())
        pending['record_sha256']=sha256(raw).hexdigest();(root/'state/model-settings-pending.json').write_bytes(encoded(pending))
    before=snapshot(root)
    with pytest.raises(ValueError):stopped.recover(root,apply=True)
    assert snapshot(root)==before


def test_held_application_data_lock_refuses_migration_without_changing_data(installation,stopped):
    root,_,_,_=installation;revision=stopped.preview(root,settings())['revision']
    with stopped.instance_lock(root/'data'):pass
    before=snapshot(root/'data')
    with stopped.instance_lock(root/'data'):
        with pytest.raises(ValueError):stopped.apply(root,settings(),expected_revision=revision,confirm_cloud=True)
    assert snapshot(root/'data')==before
    assert list((root/'backups').iterdir())==[]


def test_cli_invalid_root_is_redacted_and_does_not_inherit_key_or_call_provider(tmp_path):
    child=subprocess.run([sys.executable,'-I','-B',str(assets.DEPLOY/'model_migration.py'),
        '--root',str(tmp_path/'not-an-installation'),'--max-calls','2'],capture_output=True,timeout=20,
        env={k:v for k,v in os.environ.items() if k.upper() in {'SYSTEMROOT','WINDIR','PATH','COMSPEC','TEMP','TMP'}})
    assert child.returncode==2
    result=json.loads(child.stdout);assert result['status']=='refused' and result['cloud_requests']==0
    assert str(tmp_path) not in child.stdout.decode() and not child.stderr


def test_builders_explicitly_include_migration_runtime_and_root_entry():
    import ast
    module=ast.parse((assets.BASE/'scripts/Build-Integration.py').read_text(encoding='utf-8'))
    item=next(node for node in module.body if isinstance(node,ast.Assign)
              and any(isinstance(t,ast.Name) and t.id=='CURRENT_TREE_RUNTIME_SOURCES' for t in node.targets))
    names={node.args[0].value for node in item.value.elts}
    assert {'deploy/model_migration.py','deploy/model_settings.py','deploy/harness_bundle.py',
            'deploy/Configure-Models.ps1','scripts/Configure-Models.ps1','scripts/Configure-Models.cmd'}<=names
    lan=(assets.BASE/'scripts/Build-Lan.py').read_text(encoding='utf-8')
    assert "'Configure-Models.cmd', 'Configure-Models.ps1'" in lan


@pytest.mark.parametrize('case',['preview','no-confirm','noop','running','stopped','rolled-back','recovery-required','recover'])
def test_real_powershell_orchestration_with_fake_os_boundaries(installation,tmp_path,case):
    # Real Windows PowerShell 5.1 executes the unchanged orchestration script. Only Common and
    # service/OS edges are test stubs; no real scheduled task or ACL is touched.
    pwsh=Path('C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe')
    assert pwsh.is_file(),'Use the already installed PowerShell test runtime; do not download.'
    root,_,_,_=installation;deploy=tmp_path/'fake-deploy';deploy.mkdir()
    (deploy/'Configure-Models.ps1').write_bytes((assets.DEPLOY/'Configure-Models.ps1').read_bytes())
    common='''Set-StrictMode -Version Latest
$global:Events=[Collections.Generic.List[string]]::new()
$global:Calls=0
$global:TaskState=if($env:TEST_CASE -eq 'stopped'){'Ready'}else{'Running'}
function Assert-OrdinaryPath([string]$Path,[switch]$Local) {
    if($Path.EndsWith('python.exe')){return 'Invoke-SyntheticPython'}
    if($Path.EndsWith('model_migration.py')){return $env:TEST_HELPER}
    return $Path
}
function Read-Install([string]$Root){return Get-Content -LiteralPath (Join-Path $Root 'install.json') -Raw | ConvertFrom-Json}
function Assert-Admin{$global:Events.Add('admin')}
function Get-NetIPAddress([string]$AddressFamily){return [pscustomobject]@{IPAddress='192.168.1.10'}}
function Assert-TaskBinding([string]$Root,$Config){return [pscustomobject]@{State=$global:TaskState}}
function Invoke-SyntheticPython {
    $global:Calls++
    $global:Events.Add('helper-'+$global:Calls)
    $global:LASTEXITCODE=0
    if($global:Calls -lt 3){
        $status=if($env:TEST_CASE -eq 'noop'){'unchanged'}elseif($env:TEST_CASE -eq 'recover'){'recoverable'}else{'ready'}
        return @{status=$status;revision=('a'*64);cloud_requests=0}|ConvertTo-Json -Compress
    }
    if('--apply' -notin $args){throw 'Expected explicit apply'}
    if($env:TEST_CASE -eq 'recover'){
        if('--recover' -notin $args -or '--confirm-cloud' -in $args){throw 'Recovery must not grant cloud scope'}
    }elseif('--confirm-cloud' -notin $args -or '--expected-revision' -notin $args){throw 'Missing explicit preview/confirmation'}
    $status=switch($env:TEST_CASE){'rolled-back'{'failed-rolled-back'}'recovery-required'{'recovery-required'}'recover'{'recovered'}default{'applied'}}
    if($status -in @('failed-rolled-back','recovery-required')){$global:LASTEXITCODE=2}
    return @{status=$status;operation=('b'*32);cloud_requests=0}|ConvertTo-Json -Compress
}
'''
    (deploy/'Common.ps1').write_text(common,encoding='utf-8')
    (deploy/'Stop-Lan.ps1').write_text("param($Root)\n$global:Events.Add('stop');$global:TaskState='Ready'\n",encoding='utf-8')
    (deploy/'Start-Lan.ps1').write_text("param($Root)\n$global:Events.Add('start');$global:TaskState='Running'\n",encoding='utf-8')
    script='''$ErrorActionPreference='Stop'
$p=@{Root=$env:TEST_ROOT;MaxCalls=40;TotalTokens=20000;ReserveTokens=256}
if($env:TEST_CASE -ne 'preview'){$p.Apply=$true}
if($env:TEST_CASE -notin @('preview','no-confirm','recover')){$p.ConfirmCloud=$true}
if($env:TEST_CASE -eq 'recover'){$p.Recover=$true}
$failure=$false
try{& (Join-Path $env:TEST_DEPLOY 'Configure-Models.ps1') @p}catch{$failure=$true}
@{failed=$failure;events=@($global:Events);calls=$global:Calls}|ConvertTo-Json -Compress
'''
    environment={k:v for k,v in os.environ.items() if k.upper() in {'SYSTEMROOT','WINDIR','PATH','COMSPEC','TEMP','TMP'}}
    environment.update(TEST_CASE=case,TEST_ROOT=str(root),TEST_DEPLOY=str(deploy),TEST_HELPER=str(assets.DEPLOY/'model_migration.py'))
    child=subprocess.run([str(pwsh),'-NoLogo','-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-Command',script],
                         env=environment,capture_output=True,timeout=25)
    assert child.returncode==0,child.stderr.decode(errors='replace')
    result=json.loads(child.stdout.decode('utf-8-sig').strip().splitlines()[-1])
    assert result['failed']==(case in {'no-confirm','rolled-back','recovery-required'}),child.stdout.decode(errors='replace')
    if case=='no-confirm':assert result['calls']==0 and not result['events']
    elif case in {'preview','noop'}:assert result['events']==['helper-1']
    else:
        assert result['calls']==3 and result['events'].count('stop')==1
        assert result['events'].count('start')==(0 if case in {'stopped','recovery-required'} else 1)


def test_powershell_five_compatible_entries_parse_without_execution():
    pwsh=Path('C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe')
    script='''$ErrorActionPreference='Stop'
foreach($path in @($env:TEST_IMPL,$env:TEST_ENTRY)){
    $tokens=$null;$errors=$null
    $null=[Management.Automation.Language.Parser]::ParseFile($path,[ref]$tokens,[ref]$errors)
    if($errors.Count){throw 'PowerShell parse failure'}
}
'PARSE_OK'
'''
    environment={k:v for k,v in os.environ.items() if k.upper() in {'SYSTEMROOT','WINDIR','PATH','COMSPEC','TEMP','TMP'}}
    environment.update(TEST_IMPL=str(assets.DEPLOY/'Configure-Models.ps1'),TEST_ENTRY=str(assets.BASE/'scripts/Configure-Models.ps1'))
    child=subprocess.run([str(pwsh),'-NoLogo','-NoProfile','-NonInteractive','-Command',script],
                         env=environment,capture_output=True,timeout=20)
    assert child.returncode==0 and child.stdout.strip()==b'PARSE_OK',child.stderr.decode(errors='replace')
