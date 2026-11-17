"""Two archived fictional purchases for visible correction and return journeys."""
import argparse
import json
from datetime import date
from pathlib import Path
from fastapi.testclient import TestClient
from app import create_app
from core.mode import data_root
from tests.conftest import PASSWORD
from tests.test_purchase_amendments import archived


def seed(path):
    root=Path(path).absolute();allowed=Path('D:/CodexRuntime/function-agents-integration')
    if root==allowed or not root.is_relative_to(allowed) or root.exists():
        raise ValueError('new child of dedicated runtime required')
    data_root(root,'synthetic-only',initialize=True)
    with TestClient(create_app(root,password=PASSWORD,today=lambda:date(2026,9,14)),base_url='http://127.0.0.1') as c:
        c.headers['x-csrf-token']=c.post('/api/login',json={'username':'admin','password':PASSWORD}).json()['csrf']
        rows=[]
        for purpose in ['correction','supplier-return']:
            p,cash=archived(c)
            rows.append({'purpose':purpose,'purchase_id':p['id'],'code':p['data']['code'],'cash_id':cash['id'],
                'asset_ids':p['data']['procurement']['receipts'][0]['lines'][0]['asset_ids'],'original_id':p['data']['originals'][0]})
    return rows


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--root',required=True)
    print(json.dumps(seed(parser.parse_args().root),ensure_ascii=True))
