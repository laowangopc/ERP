"""Versioned work-item to native business references. No native business writes."""
from copy import deepcopy
from decimal import Decimal, InvalidOperation
import sqlite3
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from core.erp_attribution import DIMENSIONS, token
from core.erp_foundation import BusinessSourceRef
from core.erp_business.repository import PREFIX
from core.store import Conflict, Missing

SourceKind = Literal[
    'reimbursement', 'purchase',
    'expense_accrual', 'sale_order', 'sale_delivery',
    'asset_acquisition', 'asset_repair_accrual',
    'payroll_accrual', 'service_accrual',
]
SOURCE_DOMAINS = {
    'reimbursement': 'finance', 'purchase': 'admin',
    'expense_accrual': 'finance', 'sale_order': 'finance',
    'sale_delivery': 'finance', 'asset_acquisition': 'admin',
    'asset_repair_accrual': 'admin', 'payroll_accrual': 'people',
    'service_accrual': 'admin',
}
SOURCE_LABELS = {
    'reimbursement': '报销', 'purchase': '采购',
    'expense_accrual': '费用入账', 'sale_order': '销售订单',
    'sale_delivery': '销售交付', 'asset_acquisition': '资产入账',
    'asset_repair_accrual': '资产维修应付', 'payroll_accrual': '工资入账',
    'service_accrual': '服务履约应付',
}
GENERIC_SOURCE_KINDS = frozenset(SOURCE_DOMAINS) - {'reimbursement', 'purchase'}


class ErpBusinessLinks:
    def __init__(self, erp, attribution, auth):
        self.erp, self.attribution = erp, attribution
        self.router = APIRouter(prefix='/api/erp/business', dependencies=[Depends(auth.read)])

        @self.router.get('/source-options')
        def options(kind: SourceKind, request: Request, q: str = Query(default='', max_length=160),
                    before: UUID | None = None, limit: int = Query(default=50, ge=1, le=100), identity=Depends(auth.read)):
            check = erp.authority.reader(request, identity)
            try:
                result = self.source_options(kind, q=q, before=before, limit=limit, tenant_id=identity['tenant_id'],
                                             actor=identity['username'], roles=identity.get('roles', ()))
                check()
                return result
            except HTTPException:
                raise
            except (Missing, Conflict):
                raise
            except Exception:
                raise HTTPException(503, '原单列表暂不可读取，请在原业务页面核对后重试。') from None

    def source_options(self, kind: SourceKind, *, q='', before=None, limit=50, tenant_id=None, actor=None, roles=()):
        """Read a bounded source list from the native attribution store or ERP store.

        Generic ERP sources are deliberately read-only and tenant-bound.  The
        returned projection contains only stable identifiers, status, version
        and a conservative amount when one explicitly named monetary field is
        available; it never reconstructs a business amount from arbitrary data.
        """
        q = q.strip()
        if kind in GENERIC_SOURCE_KINDS:
            if not tenant_id:
                raise Conflict('ERP 原单需要当前公司范围，请从职能工作台重新打开。')
            store = self.erp.store
            record_kind = PREFIX + kind
            where = "kind=? AND json_extract(data,'$.tenant_id')=?"
            values = [record_kind, str(tenant_id)]
            if actor and not set(roles) & {'ADMIN', 'OPERATOR', 'REVIEWER'}:
                where += " AND json_extract(data,'$.business_owner')=?"
                values.append(actor)
            where += " AND instr(lower(COALESCE(json_extract(data,'$.code'),'') || ' ' || COALESCE(json_extract(data,'$.title'),'') || ' ' || COALESCE(json_extract(data,'$.name'),'')),lower(?))>0"
            values.append(q)
        else:
            store = self.attribution.sources[kind]
            paths = ('$.facts.code', '$.facts.title') if kind == 'reimbursement' else ('$.code', '$.title')
            where = "kind=? AND instr(lower(COALESCE(json_extract(data,?),'') || ' ' || COALESCE(json_extract(data,?),'')),lower(?))>0"
            values = [kind, *paths, q]
        lock = self.attribution.lock
        with lock, store.connect() as db:
            cursor = None
            if before:
                raw = db.execute('SELECT rowid FROM records WHERE id=? AND ' + where,
                                 [str(before), *values]).fetchone()
                if not raw:
                    raise Missing('原单列表位置已变化，请重新查询。')
                cursor = raw[0]
            rows = db.execute('SELECT * FROM records WHERE ' + where +
                              ' AND (? IS NULL OR rowid<?) ORDER BY rowid DESC LIMIT ?',
                              [*values, cursor, cursor, limit + 1]).fetchall()
            items = [self.option(store.row(raw)) for raw in rows[:limit]]
        return {'items': items, 'next': items[-1]['id'] if len(rows) > limit else None}

    @staticmethod
    def _generic_summary(row):
        data = row.get('data') or {}
        kind = row['kind'].removeprefix(PREFIX)
        title = data.get('title') or data.get('name') or data.get('description') or data.get('code') or 'ERP 业务原单'
        when = (data.get('posting_date') or data.get('occurred_on') or data.get('performance_on')
                or data.get('effective_on') or data.get('period'))
        amount = None
        amount_basis = '原单金额需按当前职能明细核对'
        # Only use an explicitly named, single amount field.  No amount is
        # inferred from lines, balances, tax or unrelated source records.
        for field, label in (('total', '原单总额'), ('gross', '原单含税额'), ('amount', '原单金额'), ('cost', '资产原值')):
            if field not in data:
                continue
            try:
                value = Decimal(str(data[field]))
                if value.is_finite() and value >= 0 and value == value.quantize(Decimal('0.01')):
                    currency = data.get('currency', 'CNY')
                    if currency == 'CNY':
                        amount, amount_basis = format(value, '.2f'), label
                        break
            except (InvalidOperation, TypeError, ValueError):
                continue
        return {'id': row['id'], 'kind': kind, 'label': SOURCE_LABELS.get(kind, kind),
                'version': row['version'], 'code': data.get('code') or row['id'][:8],
                'title': title, 'status': data.get('status', 'unknown'),
                'currency': data.get('currency', 'CNY'), 'amount': amount or '未单列',
                'amount_basis': amount_basis, 'business_date': when,
                'source_tenant_id': data.get('tenant_id'), 'source_fingerprint': token(row)}

    def option(self, row):
        if row['kind'].removeprefix(PREFIX) in GENERIC_SOURCE_KINDS:
            return self._generic_summary(row)
        return {**self.attribution._source_summary(row), 'label': SOURCE_LABELS.get(row['kind'], row['kind']),
                'source_fingerprint': token(row)}

    def pin(self, reference, work_domain, *, source_check=None):
        values = reference.model_dump(mode='json')
        domain = SOURCE_DOMAINS[values['kind']]
        if work_domain not in {'shared', domain}:
            raise Conflict('原单与工作项所属职能不同，请重新选择。')
        source = self._source(values['kind'], values['id'])
        if values['kind'] in GENERIC_SOURCE_KINDS and source_check is None:
            raise Conflict('ERP 原单需要从职能工作台核对当前账号范围，请重新打开工作项。')
        if source_check is not None:
            source_check(source)
        if source['version'] != values['version'] or token(source) != values['source_fingerprint']:
            raise Conflict('原单已有修改，请重新选择当前原单并填写核对原因。')
        snapshot = self.option(source)
        return {**values, 'domain': domain, 'source_snapshot': snapshot}

    def _source(self, kind, identifier):
        if kind in GENERIC_SOURCE_KINDS:
            with self.attribution.lock, self.erp.store.connect() as db:
                row = self.erp.store.get(identifier, db)
            if row['kind'] != PREFIX + kind:
                raise Missing('没有找到对应的 ERP 业务原单。')
            return row
        return self.attribution._source(kind, identifier)

    @staticmethod
    def _selection(saved):
        return BusinessSourceRef.model_validate({key: saved.get(key) for key in ('kind', 'id', 'version', 'source_fingerprint')})

    @staticmethod
    def matches(saved, case):
        binding = case['data'].get('binding') or {}
        return bool(saved and binding.get('domain') == SOURCE_DOMAINS.get(saved.get('kind'))
            and binding.get('kind') == saved.get('kind') and binding.get('id') == saved.get('id')
            and binding.get('version') == saved.get('version'))

    def validate_pair(self, saved, case):
        selection = self._selection(saved)
        source = self._source(selection.kind, str(selection.id))
        if source['version'] != selection.version or token(source) != selection.source_fingerprint:
            raise Conflict('关联原单已有修改，请先重新核对工作项原单关联。')
        if not self.matches(saved, case):
            raise Conflict('所选流程与原单或版本未能对应，请先在原流程核对或解除不一致的关联。')

    def present(self, saved):
        if not saved:
            return {'available': False, 'saved': False, 'message': '尚未关联报销或采购原单。'}
        if not isinstance(saved, dict):
            return {'available': False, 'saved': True, 'needs_recheck': True,
                'message': '原单关联格式需重新核对，请重新选择或解除关联。'}
        snapshot = deepcopy(saved.get('source_snapshot'))
        try:
            selected = self._selection(saved)
            source = self._source(selected.kind, str(selected.id))
            current = self.option(source)
            attribution = None
            if selected.kind not in GENERIC_SOURCE_KINDS:
                with self.erp.store.connect() as db:
                    attribution = self.attribution._present(source,
                        self.attribution._find(db, selected.kind, str(selected.id)), self.attribution._masters(db))
            stale = current['version'] != selected.version or current['source_fingerprint'] != selected.source_fingerprint
            prefix = ('/api/finance-operations/reimbursements/' if selected.kind == 'reimbursement'
                      else '/api/admin/purchases/' if selected.kind == 'purchase'
                      else '/api/erp/office/business-core/record/')
            return {'available': True, 'saved': True, 'current': current, 'saved_snapshot': snapshot,
                'needs_recheck': stale, 'attribution': attribution,
                'detail_url': prefix + current['id'],
                'native_archive_url': prefix + current['id'] + '/archive' if selected.kind == 'reimbursement' and current['status'] == 'closed' else None,
                'summary_query': ({'kind': selected.kind, 'view_mode': 'attribution', 'q': '',
                    'date_from': None, 'date_to': None, 'month_from': None, 'month_to': None, 'include_cancelled': False,
                    **{dimension: (attribution['references'].get(dimension) or {}).get('id') for dimension in DIMENSIONS}} if attribution else None),
                'message': ('原单已有修改，请重新核对工作项关联。' if stale else
                            'ERP 原单已关联当前版本；归属汇总请在对应职能页面核对。' if selected.kind in GENERIC_SOURCE_KINDS
                            else '已关联当前版本原单.')}
        except (Missing, Conflict, ValueError, HTTPException, OSError, sqlite3.Error, KeyError, TypeError):
            return {'available': False, 'saved': True, 'saved_snapshot': snapshot,
                'needs_recheck': True, 'message': '原单暂不可读取，原关联和修改记录仍保留，请重新选择或解除关联。'}
