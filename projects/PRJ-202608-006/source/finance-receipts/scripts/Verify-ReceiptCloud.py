"""One ordinary-profile live probe, using only a fixed synthetic source."""
import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import runpy
from sqlalchemy import select
from sqlalchemy.orm import Session

from finance_receipts.backup.sqlite_snapshot import lock_path
from finance_receipts.persistence.database import create_engine_for_root
from finance_receipts.persistence.models import FieldCandidate
from finance_receipts.runtime.receipt_registry import SiliconFlowReceiptRegistry
from finance_receipts.runtime.roots import validate_root

PROJECT=Path(__file__).absolute().parents[1]
HELPERS=runpy.run_path(str(PROJECT/'scripts/Verify-SiliconFlow.py'))
REQUIRED_FIELDS=('issuer_name','invoice_number','issue_date','currency','total_fen','tax_fen')


def _apply_field_gate(result,fields,expected):
    """Require exact equality for every acceptance field, failing closed."""
    if type(result) is not dict or type(fields) is not dict or type(expected) is not dict:
        raise ValueError('receipt field evidence must be objects')
    result['field_matches']={
        name:name in fields and name in expected and fields[name]==expected[name]
        for name in REQUIRED_FIELDS
    }
    result['fields_match']=all(result['field_matches'].values())
    result['probe_passed']=result.get('probe_passed') is True and result['fields_match']
    if not result['fields_match'] and not result.get('error'):
        result['error']='receipt_fields_mismatch'
    return result


def run(root):
    root=validate_root(root)
    if not root.is_relative_to(PROJECT/'.runtime'):
        raise ValueError('probe root must be inside project runtime')
    with ExitStack() as guards:
        for path in (*reversed(root.parents),root):
            guards.enter_context(lock_path(path,label='ordinary synthetic probe',directory=True,allow_write_share=True,read_content=True))
        if any(root.iterdir()):
            raise ValueError('probe root must be empty')
        creds=HELPERS['ProbeCredentials']()
        registered=HELPERS['SiliconFlowSyntheticRegistry'](creds)
        original,_=HELPERS['_sources'](registered,('V201',))['V201']
        body=original+b'\n% FC-REC ordinary-profile synthetic probe 20260901\n'
        digest=sha256(body).hexdigest()
        not_registered=registered.lookup(digest) is None
        if not not_registered:
            raise ValueError('ordinary synthetic probe hash must not be registered')
        runtime_cap=HELPERS['CAPS']['runtime']
        HELPERS['write_new'](root/'probe-started.json',{'synthetic_only':True,'budget_cap_fen':runtime_cap,'source_sha256':digest,'utc':datetime.now(timezone.utc).isoformat()})
        result=HELPERS['_runtime'](root,creds,SiliconFlowReceiptRegistry(creds,allow_receipt_cloud=True),{'V201':(body,digest)})
        try:
            engine=create_engine_for_root(root)
            try:
                with Session(engine) as session:
                    stored=session.scalar(select(FieldCandidate.fields_json))
                    fields=json.loads(stored) if stored else {}
                # Expectations are opened only after provider requests have finished.
                expected=json.loads((PROJECT/'fixtures/representative-v2/expectations.json').read_text(encoding='utf-8'))
                expected=next(row['source_fields'] for row in expected['samples'] if row['id']=='V201')
                _apply_field_gate(result,fields,expected)
            finally:
                engine.dispose()
        except Exception:
            result['field_matches']={name:False for name in REQUIRED_FIELDS}
            result['fields_match']=False
            result['probe_passed']=False
            result['error']=result.get('error') or 'receipt_field_verification_failed'
        result.update(ordinary_profile=True,not_registered_hash=not_registered,synthetic_only=True,budget_cap_fen=runtime_cap)
        HELPERS['write_new'](root/'receipt-cloud-summary.json',result)
        return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-root',required=True)
    parser.add_argument('--execute',required=True,action='store_true')
    args=parser.parse_args()
    try:
        report=run(Path(args.data_root))
        print(json.dumps(report,ensure_ascii=False))
        raise SystemExit(0 if report['probe_passed'] else 1)
    except Exception:
        print('{"probe_passed":false,"error":"probe_failed_or_unknown"}')
        raise SystemExit(2)
