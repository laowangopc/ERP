"""Nonsecret, explicit production model settings; validation never calls a model."""
import argparse
import json
from pathlib import Path
import sys

BASE=Path(__file__).absolute().parents[1]
if str(BASE) not in sys.path:sys.path.insert(0,str(BASE))
from production.model_gateway import (ProviderConfig,ProviderConfigError,DEFAULT_VISION_MODEL,
    DEFAULT_REASONING_MODEL,DEFAULT_FALLBACK_MODEL)

SETTINGS=frozenset({'model_provider','model_cloud_domains','model_budget_max_calls',
    'model_budget_total_tokens','model_budget_reserve_tokens','model_vision_model',
    'model_reasoning_model','model_fallback_model'})

def bounded(value,name,upper):
    if type(value) is not int or not 1<=value<=upper:
        raise ValueError('Invalid production model limit: '+name)
    return value

def validate_model_settings(config):
    if type(config) is not dict:
        raise ValueError('Production model settings must be an object.')
    supplied={key for key in config if isinstance(key,str) and key.startswith('model_')}
    if supplied-SETTINGS:
        raise ValueError('Unknown or private production model setting; credentials must not be stored in install.json.')
    provider=config.get('model_provider','disabled')
    if provider not in ('disabled','siliconflow'):
        raise ValueError('Unsupported production model provider.')
    if provider=='disabled':
        if supplied-{'model_provider'}:
            raise ValueError('Model settings require explicit provider enablement.')
        return dict(model_provider='disabled')
    if config.get('mode')!='production':
        raise ValueError('Cloud models require an explicitly selected production workspace.')
    domains=config.get('model_cloud_domains')
    if type(domains) is not list:
        raise ValueError('Production cloud domains must be an explicit list.')
    try:
        public=ProviderConfig(provider='disabled',cloud_domains=tuple(domains),
            vision_model=config.get('model_vision_model',DEFAULT_VISION_MODEL),
            reasoning_model=config.get('model_reasoning_model',DEFAULT_REASONING_MODEL),
            fallback_model=config.get('model_fallback_model',DEFAULT_FALLBACK_MODEL))
    except (ProviderConfigError,TypeError,ValueError):
        raise ValueError('Production model names or cloud domains are invalid.') from None
    result=dict(model_provider='siliconflow',model_cloud_domains=list(public.cloud_domains),
        model_vision_model=public.vision_model,model_reasoning_model=public.reasoning_model,
        model_fallback_model=public.fallback_model,
        model_budget_reserve_tokens=bounded(config.get('model_budget_reserve_tokens',4096),'reserve_tokens',1_000_000))
    for name,upper in (('model_budget_max_calls',1_000_000),('model_budget_total_tokens',1_000_000_000)):
        if name in config:result[name]=bounded(config[name],name,upper)
    if not {'model_budget_max_calls','model_budget_total_tokens'} & result.keys():
        raise ValueError('At least one explicit production model budget ceiling is required.')
    return result

def environment(root,config):
    """No decryption, file creation, mutable caller environment or model request."""
    from deploy.harness_bundle import local_root,ordinary
    value=validate_model_settings(config)
    if value['model_provider']=='disabled':return {'FUNCTION_MODEL_PROVIDER':'disabled'}
    root=local_root(root)
    ordinary(root/'data',directory=True)
    agent=ordinary(root/'data/agent')
    if agent.exists() and not agent.is_dir():raise ValueError('Model ledger parent is not a directory.')
    ledger=ordinary(agent/'model-usage.jsonl')
    if ledger.exists():ordinary(ledger,file=True)
    env=dict(FUNCTION_MODEL_PROVIDER='siliconflow',
        FUNCTION_MODEL_CLOUD_DOMAINS=','.join(value['model_cloud_domains']),
        FUNCTION_MODEL_USAGE_LEDGER_PATH=str(ledger),
        FUNCTION_VISION_MODEL=value['model_vision_model'],FUNCTION_REASONING_MODEL=value['model_reasoning_model'],
        FUNCTION_FALLBACK_MODEL=value['model_fallback_model'],
        FUNCTION_MODEL_BUDGET_RESERVE_TOKENS=str(value['model_budget_reserve_tokens']))
    for field,name in (('model_budget_max_calls','FUNCTION_MODEL_BUDGET_MAX_CALLS'),
        ('model_budget_total_tokens','FUNCTION_MODEL_BUDGET_TOTAL_TOKENS')):
        if field in value:env[name]=str(value[field])
    return env

if __name__=='__main__':
    parser=argparse.ArgumentParser(description='Read-only production model configuration check; no credential or model request.')
    parser.add_argument('--domains',required=True)
    parser.add_argument('--max-calls',type=int,required=True)
    parser.add_argument('--total-tokens',type=int,required=True)
    parser.add_argument('--reserve-tokens',type=int,default=4096)
    parser.add_argument('--vision-model',default=DEFAULT_VISION_MODEL)
    parser.add_argument('--reasoning-model',default=DEFAULT_REASONING_MODEL)
    parser.add_argument('--fallback-model',default=DEFAULT_FALLBACK_MODEL)
    args=parser.parse_args()
    value=validate_model_settings(dict(mode='production',model_provider='siliconflow',
        model_cloud_domains=args.domains.split(','),model_budget_max_calls=args.max_calls,
        model_budget_total_tokens=args.total_tokens,model_budget_reserve_tokens=args.reserve_tokens,
        model_vision_model=args.vision_model,model_reasoning_model=args.reasoning_model,model_fallback_model=args.fallback_model))
    print(json.dumps(value,ensure_ascii=False,sort_keys=True))
