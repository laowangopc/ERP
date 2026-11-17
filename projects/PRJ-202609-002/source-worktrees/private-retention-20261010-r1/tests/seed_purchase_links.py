"""Seed a new, dedicated browser-test root with fictional native-domain facts."""
from datetime import date
from pathlib import Path
import argparse
import json
from fastapi.testclient import TestClient
from app import create_app
from core.mode import data_root
from tests.conftest import PASSWORD
from tests.test_purchases import ordered
from tests.test_purchase_references import contract,receipt_fixture


def seed(path):
    root=Path(path).absolute();allowed=Path('D:/CodexRuntime/function-agents-integration')
    if root==allowed or not root.is_relative_to(allowed) or root.exists():
        raise ValueError('Use a new child of the dedicated test runtime; existing roots are never adopted.')
    data_root(root,'synthetic-only',initialize=True)
    with TestClient(create_app(root,password=PASSWORD,today=lambda:date(2026,9,14)),base_url='http://127.0.0.1') as client:
        login=client.post('/api/login',json={'username':'admin','password':PASSWORD});login.raise_for_status()
        client.headers['x-csrf-token']=login.json()['csrf']
        purchase=ordered(client);agreement=contract(client)
        engine,invoice,fields,original=receipt_fixture(root);engine.dispose()
    return {'purchase_id':purchase['id'],'purchase_title':purchase['data']['title'],'contract_id':agreement['id'],'receipt_id':invoice}


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--root',required=True)
    print(json.dumps(seed(parser.parse_args().root),ensure_ascii=True))
