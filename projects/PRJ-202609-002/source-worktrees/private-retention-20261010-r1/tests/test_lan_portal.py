from pathlib import Path
import pytest
from app import create_app, public_finance_origin
from fastapi.testclient import TestClient

PASSWORD = 'Synthetic-Test-2026!'

def test_public_finance_origin_allows_exact_private_https():
    assert public_finance_origin('https://192.168.1.10:8444') == 'https://192.168.1.10:8444'
    for value in ('http://192.168.1.10:8444', 'https://192.168.1.10', 'https://192.168.1.10:8444/x',
                  'https://192.168.1.10:8444@evil.example:443', 'https://8.8.8.8:8444', 'https://[::1]:8444'):
        with pytest.raises(ValueError):
            public_finance_origin(value)

def test_finance_api_returns_public_url_only_after_verified_backend(tmp_path):
    root = tmp_path / 'run'; root.mkdir(); (root / 'SYNTHETIC_ONLY').write_text('function-agents-integration/1\n', encoding='utf8')
    app = create_app(root, password=PASSWORD, finance_url='http://127.0.0.1:8873', finance_instance='expected', finance_public_url='https://192.168.1.10:8444')
    client = TestClient(app, base_url='http://127.0.0.1:8872')
    login = client.post('/api/login', json={'username':'admin','password':PASSWORD}); client.headers['x-csrf-token'] = login.json()['csrf']
    response = client.get('/api/finance'); assert response.status_code == 200 and response.json()['url'] is None
