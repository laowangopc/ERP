"""Actual Windows PowerShell 5.1, synthetic paths and fake service boundaries."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
from tests.test_model_settings_migration import installation
from tests.test_knowledge_deployment import company

BASE=Path(__file__).absolute().parents[1]
PS=Path('C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe')


def run(script,**values):
    assert PS.is_file()
    env={k:v for k,v in os.environ.items() if k.upper() in {'SYSTEMROOT','WINDIR','COMSPEC','PATH','PATHEXT','TEMP','TMP'}}
    env.update({k:str(v) for k,v in values.items()})
    return subprocess.run([str(PS),'-NoLogo','-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-Command',script],
        env=env,capture_output=True,timeout=25)


def test_native_ps51_decodes_unicode_source_root_from_helper(installation,tmp_path):
    from tests.test_agent_knowledge import register_knowledge_source,SOURCE
    root,_,_,_=installation;source=tmp_path/'合成公司';file=source/SOURCE;file.parent.mkdir(parents=True)
    file.write_text('---\n版本: v1.0\n状态: 生效\n---\n# 合成制度\n核对后更新。\n',encoding='utf-8')
    register_knowledge_source(file)
    child=run('''$ErrorActionPreference='Stop'
$raw=& $env:TEST_PYTHON -I -B $env:TEST_HELPER --root $env:TEST_ROOT --origin http://127.0.0.1:19438 --source-root $env:TEST_COMPANY --portal-port 50443 --finance-port 50444 --portal-backend 50124 --finance-backend 50125
if($LASTEXITCODE -ne 0){throw 'Helper failed'}
$cfg=$raw|ConvertFrom-Json
if($cfg.knowledge_source_root -cne $env:TEST_COMPANY){throw 'Unicode path was changed by the native pipeline'}
'UNICODE_ROOT_OK'
''',TEST_PYTHON=sys.executable,TEST_HELPER=BASE/'deploy/knowledge_settings.py',TEST_ROOT=root,TEST_COMPANY=source)
    assert child.returncode==0 and child.stdout.strip()==b'UNICODE_ROOT_OK',(child.stdout+child.stderr).decode(errors='replace')


def test_all_four_real_entry_scripts_parse_in_windows_ps51():
    paths=[str(BASE/name) for name in ('deploy/Install-Lan.ps1','scripts/Install-Center.ps1',
        'deploy/Configure-Models.ps1','scripts/Configure-Models.ps1')]
    child=run('''$ErrorActionPreference='Stop'
foreach($path in ($env:TEST_PATHS|ConvertFrom-Json)){
    $tokens=$null;$errors=$null
    $null=[Management.Automation.Language.Parser]::ParseFile($path,[ref]$tokens,[ref]$errors)
    if($errors.Count){throw 'Entry parse failed'}
}
'ALL_FOUR_PARSE_OK'
''',TEST_PATHS=json.dumps(paths))
    assert child.returncode==0 and child.stdout.strip()==b'ALL_FOUR_PARSE_OK',child.stderr.decode(errors='replace')


@pytest.mark.parametrize('case',['enable','disable','partial','recover-conflict'])
def test_maintenance_script_forwards_or_refuses_knowledge_before_any_service_call(tmp_path,installation,company,case):
    root,_,_,_=installation;deploy=tmp_path/'fake-deploy';deploy.mkdir()
    (deploy/'Configure-Models.ps1').write_bytes((BASE/'deploy/Configure-Models.ps1').read_bytes())
    common='''Set-StrictMode -Version Latest
$global:Calls=0
function Assert-OrdinaryPath([string]$Path,[switch]$Local){
    if($Path.EndsWith('python.exe')){return 'Invoke-SyntheticPython'}
    if($Path.EndsWith('model_migration.py')){return $env:TEST_HELPER}
    return $Path
}
function Read-Install([string]$Root){return Get-Content -LiteralPath (Join-Path $Root 'install.json') -Raw|ConvertFrom-Json}
function Invoke-SyntheticPython{
    $global:Calls++;$global:LASTEXITCODE=0
    if($env:TEST_CASE -eq 'enable'){
        $a=@($args);$i=[Array]::IndexOf($a,'--knowledge-source-root');$j=[Array]::IndexOf($a,'--knowledge-origin')
        if($i -lt 0 -or $a[$i+1] -cne $env:TEST_COMPANY -or $j -lt 0 -or $a[$j+1] -cne 'http://127.0.0.1:19438'){throw 'Knowledge forwarding changed'}
    }elseif('--disable-knowledge' -notin $args){throw 'Expected explicit disable'}
    return '{"status":"ready","revision":"synthetic","cloud_requests":0}'
}
'''
    (deploy/'Common.ps1').write_text(common,encoding='utf-8')
    child=run('''$ErrorActionPreference='Stop'
$p=@{Root=$env:TEST_ROOT;MaxCalls=40;TotalTokens=20000}
switch($env:TEST_CASE){
 'enable'{$p.KnowledgeOrigin='http://127.0.0.1:19438';$p.KnowledgeSourceRoot=$env:TEST_COMPANY}
 'disable'{$p.DisableKnowledge=$true}
 'partial'{$p.KnowledgeOrigin='http://127.0.0.1:19438'}
 'recover-conflict'{$p.Recover=$true;$p.KnowledgeOrigin='http://127.0.0.1:19438';$p.KnowledgeSourceRoot=$env:TEST_COMPANY}
}
$failed=$false
try{& (Join-Path $env:TEST_DEPLOY 'Configure-Models.ps1') @p}catch{$failed=$true}
@{failed=$failed;calls=$global:Calls}|ConvertTo-Json -Compress
''',TEST_ROOT=root,TEST_COMPANY=company,TEST_DEPLOY=deploy,TEST_HELPER=BASE/'deploy/model_migration.py',TEST_CASE=case)
    assert child.returncode==0,child.stderr.decode(errors='replace')
    result=json.loads(child.stdout.decode('utf-8-sig').strip().splitlines()[-1])
    assert result==dict(failed=case in {'partial','recover-conflict'},calls=0 if case in {'partial','recover-conflict'} else 1)
