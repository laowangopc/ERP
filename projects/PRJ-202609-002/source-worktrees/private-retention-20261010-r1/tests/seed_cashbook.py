"""A received fictional purchase with native invoice/contract refs, no money yet."""
from datetime import date
from pathlib import Path
import argparse
import json
from fastapi.testclient import TestClient
from app import create_app
from core.mode import data_root
from tests.conftest import PASSWORD
from tests.test_cashbook import received
from tests.test_purchase_references import contract,receipt_fixture,options,link


def seed(path):
    root=Path(path).absolute();allowed=Path('D:/CodexRuntime/function-agents-integration')
    if root==allowed or not root.is_relative_to(allowed) or root.exists():
        raise ValueError('new child of the dedicated test runtime required')
    data_root(root,'synthetic-only',initialize=True)
    with TestClient(create_app(root,password=PASSWORD,today=lambda:date(2026,9,14)),base_url='http://127.0.0.1') as c:
        login=c.post('/api/login',json={'username':'admin','password':PASSWORD});login.raise_for_status()
        c.headers['x-csrf-token']=login.json()['csrf']
        p=received(c);contract(c);engine,invoice,fields,original=receipt_fixture(root);engine.dispose()
        p=link(c,p,options(c,p,'contract')['items'][0]);p=link(c,p,options(c,p,'receipt')['items'][0])
    return {'purchase_id':p['id'],'title':p['data']['title'],'invoice_id':invoice,'expected':'200.00'}


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--root',required=True)
    print(json.dumps(seed(parser.parse_args().root),ensure_ascii=True))
