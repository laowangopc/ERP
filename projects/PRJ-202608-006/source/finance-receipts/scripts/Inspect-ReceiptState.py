"""Read-only row/evidence fingerprints for controlled runtime upgrades."""
import argparse
from contextlib import ExitStack
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from finance_receipts.persistence.database import DATABASE_FILENAME
from finance_receipts.persistence.models import Base
from finance_receipts.runtime.roots import validate_root
from finance_receipts.runtime.service import validate_business_truth
from finance_receipts.backup.sqlite_snapshot import lock_path, read_bounded_stable_file


def inspect(root):
    root=validate_root(root)
    validate_business_truth(root)
    with sqlite3.connect((root/DATABASE_FILENAME).as_uri()+'?mode=ro',uri=True) as connection:
        connection.execute('PRAGMA query_only=ON')
        connection.execute('BEGIN')
        tables={}
        for table in sorted((*Base.metadata.tables.keys(),'alembic_version')):
            rows=connection.execute(f'SELECT * FROM "{table}"').fetchall()
            canonical=sorted(json.dumps(row,ensure_ascii=False,separators=(',',':')) for row in rows)
            tables[table]={'rows':len(rows),'sha256':sha256('\n'.join(canonical).encode('utf-8')).hexdigest()}
        receipts=connection.execute('SELECT id,state,row_version,evidence_path,sha256,byte_size FROM receipts ORDER BY id').fetchall()
        attempts=connection.execute('SELECT receipt_id,count(*) FROM ocr_attempts GROUP BY receipt_id ORDER BY receipt_id').fetchall()
        active=connection.execute("SELECT count(*) FROM jobs WHERE status IN ('RUNNING','PENDING','RETRY')").fetchone()[0]
        evidence={}
        for rid,state,version,relative,expected,size in receipts:
            body=read_bounded_stable_file(root,root/relative,label='upgrade original evidence',max_bytes=25*1024*1024)
            digest=sha256(body).hexdigest()
            if digest!=expected or len(body)!=size:
                raise ValueError('original evidence mismatch')
            evidence[rid]={'state':state,'row_version':version,'sha256':digest,'bytes':len(body)}
        return {'tables':tables,'receipts':evidence,'attempt_counts':attempts,'active_jobs':active}


def write_report(report, output, project):
    output = Path(output)
    runtime = validate_root(Path(project) / '.runtime')
    if not output.is_absolute() or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.json', output.name):
        raise ValueError('output must be a canonical runtime JSON filename')
    parent = validate_root(output.parent)
    if not parent.is_relative_to(runtime):
        raise ValueError('output must be in project runtime')
    with ExitStack() as guards:
        locks = [guards.enter_context(lock_path(path, label='upgrade report directory',
                 directory=True, allow_write_share=True, read_content=True))
                 for path in (*reversed(parent.parents), parent)]
        validate_root(parent)
        for held in locks:
            held.recheck()
        with (parent / output.name).open('x', encoding='utf-8') as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-root',required=True)
    parser.add_argument('--output',required=True)
    args=parser.parse_args()
    report=inspect(Path(args.data_root))
    output=Path(args.output)
    project=Path(__file__).absolute().parents[1]
    write_report(report, output, project)
    print(json.dumps({'receipt_count':len(report['receipts']),'active_jobs':report['active_jobs'],'attempt_counts':report['attempt_counts'],'output':str(output)},ensure_ascii=False))
