"""Production configuration and synthetic environment handoff; no host installation."""
import importlib
import json
from pathlib import Path
import subprocess
import sys

import httpx
import pytest

from deploy import harness_bundle as bundle
from production.model_gateway import ModelGateway,DataPolicyError,ProviderResponseError
from tests import test_harness_deployment as fixtures

BASE=Path(__file__).absolute().parents[1]
FAKE_KEY='synthetic-key-never-a-real-provider-credential'

def settings():return importlib.import_module('deploy.model_settings')

def configuration(**changes):
    value=dict(mode='production',model_provider='siliconflow',
        model_cloud_domains=['finance','legal','people','admin'],
        model_budget_max_calls=5,model_budget_total_tokens=10000,model_budget_reserve_tokens=1024,
        model_vision_model='Qwen/Qwen3.5-9B',model_reasoning_model='Qwen/Qwen3.5-9B',
        model_fallback_model='Qwen/Qwen3-VL-32B-Instruct')
    value.update(changes);return value

@pytest.fixture
def installation(tmp_path,monkeypatch):
    monkeypatch.setattr(fixtures,'ROOT',tmp_path)
    units=tmp_path/'units';units.mkdir();monkeypatch.setattr(fixtures,'UNITS',units)
    helper=fixtures.TestHarnessDeployment('test_disabled_legacy_configuration_has_no_file_or_model_side_effect')
    root,payload,manifest,digest=helper.fixture()
    (root/'data').mkdir()
    cfg=configuration(enable_harness=True,harness_model_provider='siliconflow',harness_cloud_confirmed=True,
        harness_local_only_confirmed=False,harness_model_origin='http://127.0.0.1:50124',
        harness_model_id='Qwen/Qwen3.5-9B',harness_manifest_sha256=digest,
        portal_backend=50124,finance_backend=50125)
    return root,cfg

def test_explicit_four_role_settings_are_immutable_input_not_global_default():
    cfg=configuration();before=json.dumps(cfg,sort_keys=True)
    value=settings().validate_model_settings(cfg)
    assert value['model_provider']=='siliconflow'
    assert value['model_cloud_domains']==['finance','legal','people','admin']
    assert json.dumps(cfg,sort_keys=True)==before
    value['model_cloud_domains'].append('other')
    assert cfg['model_cloud_domains']==['finance','legal','people','admin']

@pytest.mark.parametrize('cfg',[{},dict(mode='production'),dict(mode='synthetic-only'),dict(model_provider='disabled')])
def test_legacy_or_disabled_installations_do_not_infer_cloud_scope(cfg):
    assert settings().validate_model_settings(cfg)==dict(model_provider='disabled')

@pytest.mark.parametrize('changes',[
    dict(mode='synthetic-only'),dict(mode=None),dict(model_provider='other'),dict(model_provider=True),
    dict(model_cloud_domains=[]),dict(model_cloud_domains='finance,legal'),dict(model_cloud_domains=['legal','legal']),
    dict(model_cloud_domains=['hr']),dict(model_cloud_domains=['*']),dict(model_cloud_domains=['Legal']),
    dict(model_budget_max_calls=True),dict(model_budget_max_calls=0),dict(model_budget_max_calls='5'),
    dict(model_budget_total_tokens=-1),dict(model_budget_total_tokens=1000000001),
    dict(model_budget_reserve_tokens=False),dict(model_budget_reserve_tokens=1000001),
    dict(model_reasoning_model=''),dict(model_reasoning_model='model\nsecret'),
    dict(model_vision_model=4),dict(model_fallback_model='a'*201),dict(model_api_key=FAKE_KEY),
],ids=['synthetic','missing-mode','provider','boolean-provider','empty-scope','string-scope','duplicate-scope',
    'alias','wildcard','case','boolean-calls','zero-calls','string-calls','negative-tokens','huge-tokens',
    'boolean-reserve','huge-reserve','empty-model','control-model','nonstring-model','huge-model','credential-in-config'])
def test_invalid_or_ambiguous_model_settings_are_refused(changes):
    with pytest.raises(ValueError):settings().validate_model_settings(configuration(**changes))

@pytest.mark.parametrize('cfg',[
    dict(model_provider='disabled',model_cloud_domains=['finance']),
    dict(model_cloud_domains=['legal']),dict(model_provider='disabled',model_budget_max_calls=5)])
def test_disabled_provider_rejects_dormant_scope_or_budget(cfg):
    with pytest.raises(ValueError):settings().validate_model_settings(cfg)

def test_at_least_one_budget_ceiling_is_required():
    cfg=configuration();del cfg['model_budget_max_calls'];del cfg['model_budget_total_tokens']
    with pytest.raises(ValueError):settings().validate_model_settings(cfg)

def test_environment_is_public_exact_local_and_backup_covered(installation):
    root,cfg=installation;before={p.relative_to(root).as_posix() for p in root.rglob('*')}
    env=settings().environment(root,cfg)
    assert env['FUNCTION_MODEL_PROVIDER']=='siliconflow'
    assert env['FUNCTION_MODEL_CLOUD_DOMAINS']=='finance,legal,people,admin'
    assert env['FUNCTION_MODEL_USAGE_LEDGER_PATH']==str(root/'data/agent/model-usage.jsonl')
    assert env['FUNCTION_MODEL_BUDGET_MAX_CALLS']=='5'
    assert env['FUNCTION_MODEL_BUDGET_TOTAL_TOKENS']=='10000'
    assert env['FUNCTION_MODEL_BUDGET_RESERVE_TOKENS']=='1024'
    assert 'FUNCTION_SILICONFLOW_API_KEY' not in env and FAKE_KEY not in repr(env)
    assert before=={p.relative_to(root).as_posix() for p in root.rglob('*')}

@pytest.mark.parametrize('domain',['finance','legal','people','admin'])
def test_deployed_environment_builds_real_gateway_scope_budget_and_mock_transport(installation,domain,monkeypatch):
    root,cfg=installation;cfg['model_budget_max_calls']=1
    env=settings().environment(root,cfg);env['FUNCTION_SILICONFLOW_API_KEY']=FAKE_KEY
    seen=[]
    def respond(request):
        assert request.url.host=='api.siliconflow.com' and request.headers['authorization']=='Bearer '+FAKE_KEY
        seen.append(request)
        return httpx.Response(200,json=dict(choices=[dict(finish_reason='stop',message=dict(role='assistant',content='合成答复'))],
            usage=dict(prompt_tokens=10,completion_tokens=5,total_tokens=15)))
    from app import create_app
    from core.mode import data_root
    from tests.conftest import PASSWORD
    data_root(root/'data','production',initialize=True)
    assert not (root/'data/agent').exists()
    construct=ModelGateway.from_env
    monkeypatch.setattr(ModelGateway,'from_env',classmethod(lambda cls:construct(environ=env,transport=httpx.MockTransport(respond))))
    app=create_app(root/'data',mode='production',password=PASSWORD)
    gateway=app.state.model_gateway
    assert isinstance(gateway,ModelGateway) and (root/'data/agent').is_dir()
    payload=dict(messages=[dict(role='user',content='仅合成测试问题')],max_tokens=128)
    with pytest.raises(DataPolicyError):gateway.chat(domain,payload,allow_cloud=False)
    assert seen==[]
    assert gateway.chat(domain,payload,allow_cloud=True).content=='合成答复'
    with pytest.raises(ProviderResponseError):gateway.chat(domain,payload,allow_cloud=True)
    assert len(seen)==1 and gateway.usage_status()['entries']==1

def test_cloud_harness_uses_broker_not_supplier_and_emits_explicit_eighth_field(installation):
    root,cfg=installation
    runtime=bundle.validate_harness_settings(root,cfg)
    assert runtime.model_provider=='siliconflow' and runtime.local_only_confirmed is False
    assert runtime.model_origin==runtime.native_origin=='http://127.0.0.1:50124'
    assert runtime.model_id==cfg['model_reasoning_model']
    args=bundle.prepare_harness_arguments(root,cfg)
    assert args[0]=='--harness-config'
    saved=json.loads(Path(args[1]).read_text(encoding='utf-8'))
    assert len(saved)==8 and saved['model_provider']=='siliconflow'
    assert FAKE_KEY not in json.dumps(saved) and 'api.siliconflow' not in json.dumps(saved)
    assert bundle.prepare_harness_arguments(root,cfg)==args

@pytest.mark.parametrize('changes',[
    dict(harness_cloud_confirmed=False),dict(harness_cloud_confirmed=1),
    dict(harness_local_only_confirmed=True),dict(harness_model_origin='https://api.siliconflow.com'),
    dict(harness_model_origin='http://127.0.0.1:50125'),dict(harness_model_id='different-model'),
    dict(model_provider='disabled'),dict(harness_model_provider='other')])
def test_cloud_harness_rejects_conflicting_scope_route_or_identity(installation,changes):
    root,cfg=installation;cfg.update(changes)
    with pytest.raises(ValueError):bundle.validate_harness_settings(root,cfg)

def test_cloud_fields_without_enablement_are_rejected(installation):
    root,cfg=installation
    for name in ('harness_model_provider','harness_cloud_confirmed'):
        with pytest.raises(ValueError):bundle.validate_harness_settings(root,{name:'unexpected'})

def test_legacy_local_harness_still_serializes_exactly_seven_fields(installation):
    root,cfg=installation
    for name in ('harness_model_provider','harness_cloud_confirmed'):del cfg[name]
    cfg.update(harness_local_only_confirmed=True,harness_model_origin='http://127.0.0.1:50123')
    args=bundle.prepare_harness_arguments(root,cfg)
    value=json.loads(Path(args[1]).read_text(encoding='utf-8'))
    assert len(value)==7 and 'model_provider' not in value

def test_host_validates_model_settings_before_decryption_and_exports_app_environment():
    source=(BASE/'deploy/host.py').read_text(encoding='utf-8')
    assert 'validate_model_settings(value)' in source
    assert 'model_environment = model_settings.environment(root, cfg)' in source
    assert source.index('model_environment = model_settings.environment(root, cfg)')<source.index('password = unprotect(')
    assert 'env.update(model_environment)' in source
    assert source.index('env.update(model_environment)')<source.index('app_process = spawn(command, "application")')
    assert source.index('env.pop("FUNCTION_SILICONFLOW_API_KEY", None)')<source.index('gateway = spawn(')

def test_installer_records_model_settings_and_supports_explicit_cloud_harness():
    source=(BASE/'deploy/Install-Lan.ps1').read_text(encoding='utf-8')
    for value in ('ModelCloudDomains','ModelBudgetMaxCalls','ModelBudgetTotalTokens','HarnessModelProvider','ConfirmCloudModel',
        '$configuration.model_provider = ','$configuration.model_cloud_domains = ',
        '$configuration.model_budget_max_calls = ','$configuration.model_budget_total_tokens = ',
        '$configuration.harness_model_provider = ','$configuration.harness_cloud_confirmed = '):
        assert value in source
    assert 'Only receipts may use SiliconFlow; contracts and people stay local.' not in source
    assert source.index('model_settings.py')<source.index('if (-not $Install)')

def test_center_entry_forwards_confirmed_four_role_cloud_scope_and_available_harness():
    source=(BASE/'scripts/Install-Center.ps1').read_text(encoding='utf-8')
    assert "@('finance','legal','people','admin')" in source
    assert '-ModelCloudDomains $ModelCloudDomains' in source
    assert 'harness-runtime-manifest.json' in source
    assert 'HarnessModelProvider' in source and 'siliconflow' in source and 'ConfirmCloudModel' in source

def test_cloud_harness_preflight_cli_does_not_call_model(installation):
    root,cfg=installation
    result=subprocess.run([sys.executable,'-I','-B',str(BASE/'deploy/harness_bundle.py'),
        '--bundle',str(root/'release/harness'),'--expected-sha256',cfg['harness_manifest_sha256'],
        '--model-origin',cfg['harness_model_origin'],'--model-id',cfg['harness_model_id'],
        '--model-provider','siliconflow','--backend-port','50124','--confirm-cloud'],
        capture_output=True,text=True,encoding='utf-8',timeout=20)
    assert result.returncode==0,result.stderr
    assert json.loads(result.stdout)['payload_files']==19
