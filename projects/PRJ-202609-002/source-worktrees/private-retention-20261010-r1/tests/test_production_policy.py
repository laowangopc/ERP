import json

from production.policy import ProductionReadiness, PRODUCTION_MARKER, CONFIG_SCHEMA


def test_synthetic_readiness_is_explicit_and_not_production(client):
    response = client.get('/api/production/readiness')
    assert response.status_code == 200
    body = response.json()
    assert body['mode'] == 'synthetic'
    assert body['ready'] is False
    assert body['cloud_model_enabled'] is False
    assert all('api' not in key.lower() and 'key' not in key.lower() for key in body)


def test_production_readiness_requires_marker_config_and_safe_directories(tmp_path):
    data_root = tmp_path / 'data'
    backup_root = tmp_path / 'backup'
    data_root.mkdir()
    backup_root.mkdir()
    (data_root / 'PRODUCTION_READY').write_text(PRODUCTION_MARKER, encoding='utf-8')
    (data_root / 'production-config.json').write_text(json.dumps({
        'schema': CONFIG_SCHEMA,
        'data_root': str(data_root),
        'backup_root': str(backup_root),
        'model_provider': 'disabled',
    }), encoding='utf-8')
    report = ProductionReadiness(data_root, {'FUNCTION_AGENTS_MODE': 'production'}).snapshot()
    assert report['configuration_ready'] is True
    assert report['ready'] is False
    assert next(gate for gate in report['gates'] if gate['id'] == 'production_runtime')['status'] == 'blocked'
    assert {gate['id'] for gate in report['gates']} >= {'production_marker', 'production_config', 'data_root', 'backup_root'}


def test_production_mode_without_config_fails_closed(tmp_path):
    report = ProductionReadiness(tmp_path, {'FUNCTION_AGENTS_MODE': 'production'}).snapshot()
    assert report['ready'] is False
    assert any(gate['status'] == 'blocked' for gate in report['gates'])


def test_production_readiness_validates_runtime_gateway_without_network(tmp_path):
    data_root = tmp_path / 'data'
    backup_root = tmp_path / 'backup'
    data_root.mkdir()
    backup_root.mkdir()
    (data_root / 'PRODUCTION_READY').write_text(PRODUCTION_MARKER, encoding='utf-8')
    (data_root / 'production-config.json').write_text(json.dumps({
        'schema': CONFIG_SCHEMA,
        'data_root': str(data_root),
        'backup_root': str(backup_root),
        'model_provider': 'siliconflow',
    }), encoding='utf-8')
    env = {
        'FUNCTION_AGENTS_MODE': 'production',
        'FUNCTION_MODEL_PROVIDER': 'siliconflow',
        'FUNCTION_SILICONFLOW_API_KEY': 'test-key',
        'FUNCTION_MODEL_USAGE_LEDGER_PATH': str(data_root / 'usage.jsonl'),
        'FUNCTION_MODEL_BUDGET_TOTAL_TOKENS': '5000',
        'FUNCTION_MODEL_BUDGET_RESERVE_TOKENS': '100',
    }
    report = ProductionReadiness(data_root, env).snapshot()
    assert report['configuration_ready'] is True
    assert report['cloud_model_configured'] is True
    assert next(gate for gate in report['gates'] if gate['id'] == 'model_gateway_config')['ok'] is True
    assert next(gate for gate in report['gates'] if gate['id'] == 'model_usage_controls')['ok'] is True
    assert report['ready'] is False


def test_production_readiness_blocks_enabled_model_without_usage_controls(tmp_path):
    data_root = tmp_path / 'data'
    backup_root = tmp_path / 'backup'
    data_root.mkdir()
    backup_root.mkdir()
    (data_root / 'PRODUCTION_READY').write_text(PRODUCTION_MARKER, encoding='utf-8')
    (data_root / 'production-config.json').write_text(json.dumps({
        'schema': CONFIG_SCHEMA,
        'data_root': str(data_root),
        'backup_root': str(backup_root),
        'model_provider': 'siliconflow',
    }), encoding='utf-8')
    report = ProductionReadiness(data_root, {
        'FUNCTION_AGENTS_MODE': 'production',
        'FUNCTION_MODEL_PROVIDER': 'siliconflow',
        'FUNCTION_SILICONFLOW_API_KEY': 'test-key',
    }).snapshot()
    gate = next(gate for gate in report['gates'] if gate['id'] == 'model_usage_controls')
    assert gate['status'] == 'blocked'
    assert report['configuration_ready'] is False
    assert report['cloud_model_configured'] is False


def test_production_readiness_rejects_runtime_gateway_mismatch(tmp_path):
    data_root = tmp_path / 'data'
    backup_root = tmp_path / 'backup'
    data_root.mkdir()
    backup_root.mkdir()
    (data_root / 'PRODUCTION_READY').write_text(PRODUCTION_MARKER, encoding='utf-8')
    (data_root / 'production-config.json').write_text(json.dumps({
        'schema': CONFIG_SCHEMA,
        'data_root': str(data_root),
        'backup_root': str(backup_root),
        'model_provider': 'siliconflow',
    }), encoding='utf-8')
    report = ProductionReadiness(data_root, {
        'FUNCTION_AGENTS_MODE': 'production',
        'FUNCTION_MODEL_PROVIDER': 'disabled',
    }).snapshot()
    assert report['configuration_ready'] is False
    gate = next(gate for gate in report['gates'] if gate['id'] == 'model_gateway_config')
    assert gate['status'] == 'blocked'
    assert report['cloud_model_configured'] is False
