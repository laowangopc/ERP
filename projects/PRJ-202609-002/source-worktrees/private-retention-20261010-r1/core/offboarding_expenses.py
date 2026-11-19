"""Employee-ID linked expense checks in the existing employee/SOP transaction.

Only the recorded reimbursement ledger is covered. No salary or legal clearance.
Finance is observed via a fixed attached schema; no financial writes are exposed.
"""
from hashlib import sha256
from pathlib import Path
import re
import sqlite3

from core.store import Conflict, Store, encoded, is_postgres_store
from core.attached_store import AttachedStore

SCHEMA = 'employee_expenses'
SCOPE = 'employee-linked-reimbursements-only'
MAX_CLAIMS = 500
NOTICE = '只核对已关联这位员工的报销；工资、补偿、借款及未登记费用仍需另行核对。'
STATES = {'draft': '草稿待核对', 'submitted': '待批准', 'returned': '退回待补充',
          'approved': '待付款或办结', 'closed': '已办结', 'cancelled': '已取消'}


class FinanceReads:
    """Internal trusted finance SELECTs only, qualify bare ledger table names."""
    def __init__(self, db, schema=SCHEMA, *, allow_qualified_main=False):
        if schema not in {SCHEMA, 'business_admin'}:
            raise ValueError('unsupported expense read participant')
        self.db, self.schema, self.allow_qualified_main = db, schema, allow_qualified_main

    def execute(self, sql, parameters=()):
        if not isinstance(sql, str) or not re.match(r'^\s*SELECT\b', sql, re.I):
            raise ValueError('expense checks allow SELECT only')
        schemas = {schema.lower() for schema in re.findall(r'\b(?:FROM|JOIN)\s+(\w+)\.', sql, flags=re.I)}
        allowed = {self.schema} | ({'main'} if self.allow_qualified_main else set())
        invalid = schemas - allowed
        if invalid:
            raise ValueError('expense checks cannot read another schema')
        # Native finance helpers qualify their fixed participant as main. In the
        # trusted internal attached handle, remap that participant to the
        # configured finance schema instead of reading the employee database.
        if self.allow_qualified_main:
            sql = re.sub(r'\b(FROM|JOIN)\s+main\.(records|events|commands)\b',
                         lambda m: m[1] + ' ' + self.schema + '.' + m[2], sql, flags=re.I)
        sql = re.sub(r'\b(FROM|JOIN)\s+(records|events|commands)\b',
                     lambda m: m[1] + ' ' + self.schema + '.' + m[2], sql, flags=re.I)
        return self.db.execute(sql, parameters)


class OffboardingExpenses:
    def __init__(self, people, finance, auth):
        self.people, self.finance = people, finance
        from fastapi import APIRouter, Depends
        self.router = APIRouter(dependencies=[Depends(auth.read)])

        @self.router.get('/api/people/employment/{employee_id}/expense-check')
        def check(employee_id: str):
            with people.lock, people.people.connect() as db:
                employee = people.employment.employee(employee_id, db)
                return self.assessment(employee, db)

    def _attach(self, db):
        databases = {r[1]: r[2] for r in db.execute('PRAGMA database_list')}
        path = self.finance.store.path.absolute()
        main = Path(databases['main'])
        if not is_postgres_store(path) and (not path.is_file() or path.stat().st_nlink != 1 or
                str(path).startswith('\\\\') or path.drive.lower() != main.drive.lower()):
            raise Conflict('员工报销资料位置暂不可核对，请检查本机工作区后重试。')
        for part in (path, *path.parents):
            if part.is_symlink() or (hasattr(part, 'is_junction') and part.is_junction()):
                raise Conflict('员工报销资料位置已改变，请检查工作区后重试。')
        if SCHEMA not in databases:
            db.execute(f'ATTACH DATABASE ? AS {SCHEMA}', (str(path),))
        elif Path(databases[SCHEMA]).resolve() != path.resolve():
            raise Conflict('关联报销资料不是当前工作区，请刷新并检查部署。')
        for schema in ('main', SCHEMA):
            if (db.execute(f'PRAGMA {schema}.journal_mode').fetchone()[0] not in {'delete', 'truncate', 'persist'}
                    or db.execute(f'PRAGMA {schema}.synchronous').fetchone()[0] < 2):
                raise Conflict('员工报销暂不能与离职结果一同核对，请检查工作区保存设置。')
        identity = ('finance:production:cashbook' if self.finance.store.mode == 'production' else 'finance:cashbook')
        rows = db.execute(f'SELECT domain FROM {SCHEMA}.identity').fetchall()
        if (self.people.people.mode != self.finance.store.mode or len(rows) != 1 or rows[0][0] != identity):
            raise Conflict('员工报销资料与当前工作区不一致，请切换正确工作区后重试。')
        return FinanceReads(db, allow_qualified_main=True)

    def assessment(self, employee, db):
        try:
            read = self._attach(db)
            # The same rollback-journal coordinator observes purchasing occupancy.
            # AttachedStore validates the fixed configured participant and identity.
            AttachedStore(db, self.people.admin)
            if self.people.admin.mode != self.people.people.mode:
                raise Conflict('员工报销与行政资料不在同一工作区，请检查部署后重试。')
            admin_read = FinanceReads(db, 'business_admin', allow_qualified_main=True)
            rows = read.execute("SELECT * FROM records WHERE kind='reimbursement' "
                                "AND json_extract(data,'$.facts.employee_id')=? ORDER BY id LIMIT ?",
                                (employee['id'], MAX_CLAIMS + 1)).fetchall()
            if len(rows) > MAX_CLAIMS:
                raise Conflict('这位员工的报销记录较多，请先核对归档范围，不会按空清单办结离职。')
            items = []
            for value in rows:
                row = Store.row(value)
                # The caller already holds this employee's same transaction.
                # Re-opening the people DB with BEGIN IMMEDIATE would deadlock.
                detail = self.finance.reimbursements.detail(row, read, employee=employee, admin_db=admin_read)
                status = row['data']['status']
                if status not in STATES:
                    raise ValueError('unknown expense state')
                cancelled = status == 'cancelled'
                active = [a for a in detail['settlements'] if a['data']['status'] == 'active']
                ready = (not active and detail['net'] == '0.00') if cancelled else detail['closed_current']
                problems = ([] if ready else detail['problems'] or
                            ['请先在费用报销核对并办结这笔费用；实际付款不等于报销已办结。'])
                if not cancelled and any(o.get('error') for o in detail['originals']):
                    ready = False
                    problems = [*problems, '报销原件暂不可核对，请打开原报销单检查依据。']
                items.append({'id': row['id'], 'version': row['version'],
                              'code': row['data']['facts']['code'], 'title': row['data']['facts']['title'],
                              'status': status, 'status_label': STATES[status], 'cancelled': cancelled,
                              'requested': detail['requested'], 'approved': detail['approved'],
                              'net': detail['net'], 'remaining': detail['remaining'],
                              'ready': bool(ready), 'problems': list(dict.fromkeys(problems)),
                              'source_fingerprint': detail['fingerprint']})
        except (sqlite3.DatabaseError, KeyError, TypeError) as exc:
            raise Conflict('员工报销资料暂不可核对，请打开财务台账检查后重试。') from None
        result = {'format': 'offboarding-expense-assessment/1', 'scope': SCOPE,
                  'employee_id': employee['id'], 'items': items,
                  'ready': all(item['ready'] for item in items),
                  'professional_approval_verified': False, 'notice': NOTICE}
        result['fingerprint'] = sha256(encoded(result).encode('utf-8')).hexdigest()
        return result

    def guard(self, employee, db):
        result = self.assessment(employee, db)
        if not result['ready']:
            raise Conflict('还有员工报销未有效办结，请打开“核对员工报销”处理后再确认离职完成。')
        return result
