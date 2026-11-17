"""Versioned ERP attribution sidecars. Original business records are read-only.

Amounts are observed from native records, never accepted from a browser. Each
source has one sidecar; business-version drift requires an explicit recheck.
"""
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import Field, ValidationError

from core.contracts import Input
from core.erp_attribution_dates import DATE_SCOPE_NOTE, DateFilters, business_date
from core.erp_attribution_monthly import ViewMode, MonthlyComparisonError, monthly_comparison
from core.store import Conflict, Missing, encoded

Kind = Literal['reimbursement', 'purchase']
Dimension = Literal['organization', 'supplier', 'project', 'cost_center']
DIMENSIONS = ('organization', 'supplier', 'project', 'cost_center')


class References(Input):
    organization: UUID | None = None
    supplier: UUID | None = None
    project: UUID | None = None
    cost_center: UUID | None = None


class SaveAttribution(Input):
    version: int = Field(ge=0, strict=True)
    source_version: int = Field(ge=1, strict=True)
    references: References
    reason: str = Field(min_length=2, max_length=500)
    synthetic: bool = Field(strict=True)
    key: str = Field(min_length=8, max_length=128)


def stamp():
    return datetime.now(timezone.utc).isoformat()


def token(row):
    return sha256(encoded([row['id'], row['kind'], row['version'], row['data']]).encode()).hexdigest()


class ErpAttribution:
    def __init__(self, erp, auth, *, finance, people):
        self.erp, self.store = erp, erp.store
        self.authority = erp.authority
        self.lock = people.lock
        self.sources = {'reimbursement': finance.store, 'purchase': people.admin}
        self.router = APIRouter(prefix='/api/erp/business', dependencies=[Depends(auth.read)])

        @self.router.get('/summary')
        def summary(request: Request, kind: Literal['all', 'reimbursement', 'purchase'] = 'all',
                    group_by: Dimension = 'organization', organization: UUID | None = None,
                    supplier: UUID | None = None, project: UUID | None = None,
                    cost_center: UUID | None = None, q: str = Query(default='', max_length=160),
                    include_cancelled: bool = False,
                    date_from: str | None = Query(default=None, max_length=10),
                    date_to: str | None = Query(default=None, max_length=10),
                    month_from: str | None = Query(default=None, max_length=7),
                    month_to: str | None = Query(default=None, max_length=7),
                    view_mode: ViewMode = 'attribution', identity=Depends(auth.read)):
            check = self.authority.reader(request, identity)
            filters = {k: str(v) for k, v in {'organization': organization, 'supplier': supplier,
                        'project': project, 'cost_center': cost_center}.items() if v is not None}
            try:
                dates = DateFilters(date_from=date_from, date_to=date_to, month_from=month_from, month_to=month_to)
            except ValidationError:
                raise HTTPException(422, '日期或月份条件不正确，请核对日期格式、起止顺序和范围交集后重新查询。') from None
            result = self.summary(kind, group_by, filters, q, include_cancelled, date_filters=dates, view_mode=view_mode)
            check()
            return result

        @self.router.get('/{kind}/{record_id}/attribution')
        def detail(kind: Kind, record_id: UUID, request: Request, identity=Depends(auth.read)):
            check = self.authority.reader(request, identity)
            source = self._source(kind, str(record_id))
            with self.store.connect() as db:
                result = self._present(source, self._find(db, kind, str(record_id)), self._masters(db))
            check()
            return result

        @self.router.post('/{kind}/{record_id}/attribution')
        def save(kind: Kind, record_id: UUID, body: SaveAttribution, request: Request, identity=Depends(auth.write)):
            self.erp._check_mode(body.synthetic)
            source_id = str(record_id)
            # No native record is written. A subsequent native edit is detected
            # by the pinned source token on the next read, rather than hidden.
            saved = self.authority.write(self.lock, request, identity, lambda guard:
                self.save_record(kind, source_id, body, identity, guard=guard))
            check = self.authority.reader(request, identity)
            source = self._source(kind, source_id)
            with self.store.connect() as db:
                current = self._find(db, kind, source_id)
                # A replay returns the original save result; do not impersonate a
                # later operator's update as the result of this command.
                result = self._present(source, saved, self._masters(db)) | {
                    'superseded': current['version'] != saved['version']}
            check()
            return result

    def save_record(self, kind, source_id, body, identity, *, guard, source_check=None):
        """One existing sidecar transaction; scoped callers supply native policy."""
        self.erp._check_mode(body.synthetic)
        def operation(db):
            previous = self._find(db, kind, source_id)
            if (previous['version'] if previous else 0) != body.version:
                raise Conflict('归属已经调整，请重新打开记录核对。')
            source = self._source(kind, source_id)
            if source_check is not None:
                source_check(source)
            if source['version'] != body.source_version:
                raise Conflict('原业务记录已修改，请重新打开后再保存归属。')
            masters = self._masters(db)
            old_refs = (previous or {}).get('data', {}).get('references', {})
            refs = self._select(body.references.model_dump(mode='json'), old_refs, masters)
            if getattr(self,'budget_guard',None):self.budget_guard(db,kind,source_id,refs)
            data = deepcopy(previous['data']) if previous else {'history': []}
            if previous:
                data['history'].append({'version': previous['version'],
                    'before': {k: deepcopy(v) for k, v in previous['data'].items() if k != 'history'}})
            data.update(source_kind=kind, source_id=source_id, source_version=source['version'],
                        source_token=token(source), source_snapshot=self._source_summary(source),
                        references=refs, actor=identity['username'], reason=body.reason, changed_at=stamp())
            if previous:
                version = previous['version'] + 1
                db.execute('UPDATE records SET version=?,data=? WHERE id=?',
                           (version, encoded(data), previous['id']))
                identifier = previous['id']
            else:
                version, identifier = 1, str(uuid4())
                db.execute('INSERT INTO records VALUES(?,?,?,?,?)',
                    (identifier, 'erp_business_attribution', version, encoded(data), f'attribution:{kind}:{source_id}'))
            self.store.event(db, identifier, 'attribution.changed' if previous else 'created', version)
            return self.store.get(identifier, db)
        return self.store.command(body.key, ['erp.attribution', kind, source_id,
            body.model_dump(mode='json'), identity['username']], operation, guard=guard)

    def _source(self, kind, identifier):
        with self.lock, self.sources[kind].connect() as db:
            row = self.sources[kind].get(identifier, db)
            if row['kind'] != kind:
                raise Missing('没有找到对应的报销或采购记录。')
            return row

    def _find(self, db, kind, identifier):
        raw = db.execute('SELECT * FROM records WHERE dedupe=? AND kind=?',
                         (f'attribution:{kind}:{identifier}', 'erp_business_attribution')).fetchone()
        return self.store.row(raw) if raw else None

    def _masters(self, db):
        return {r['id']: r for r in (self.store.row(raw) for raw in
            db.execute("SELECT * FROM records WHERE kind='erp_object'"))}

    @staticmethod
    def _select(selections, previous, masters):
        refs = {}
        for dimension in DIMENSIONS:
            identifier = selections[dimension]
            if not identifier:
                refs[dimension] = None
                continue
            master = masters.get(identifier)
            old = previous.get(dimension) or {}
            if not master or master['data']['object_type'] != dimension or master['data'].get('deleted'):
                raise Conflict('所选归属资料已移除或类型不符，请重新选择。')
            if master['data']['status'] != 'active':
                if old.get('id') != identifier:
                    raise Conflict('新关联请选择启用中的资料；已停用资料仅可保留原关联。')
                refs[dimension] = deepcopy(old)
                continue
            data = master['data']
            refs[dimension] = {'id': identifier, 'version': master['version'],
                               'code': data['code'], 'name': data['name'], 'parent_id': data.get('parent_id')}
        project = refs['project']
        cost = refs['cost_center']
        if project and project.get('parent_id') and cost and project['parent_id'] != cost['id']:
            raise Conflict('所选项目的归属成本中心与本次选择不同，请核对后重新选择。')
        return refs

    @staticmethod
    def _source_summary(row):
        d = row['data']
        try:
            if row['kind'] == 'reimbursement':
                facts = d['facts']
                amount = sum((Decimal(str(line['amount'])) for line in facts['lines']), Decimal(0))
                title, code, currency = facts['title'], facts['code'], facts['currency']
                basis = '报销申请金额'
            else:
                amount = Decimal(str(d['amount']))
                title, code, currency = d['title'], d['code'], 'CNY'
                basis = '采购台账登记金额'
            if not amount.is_finite() or amount < 0 or currency != 'CNY' or amount != amount.quantize(Decimal('0.01')):
                raise ValueError('invalid amount')
        except (KeyError, TypeError, ValueError, InvalidOperation):
            raise Conflict('原单金额暂不能核对，请先检查原业务记录。') from None
        return {'id': row['id'], 'kind': row['kind'], 'version': row['version'],
                'title': title, 'code': code, 'status': d['status'], 'currency': currency,
                'amount': format(amount, '.2f'), 'amount_basis': basis, **business_date(row)}

    def _present(self, source, attribution, masters):
        current = self._source_summary(source)
        data = attribution['data'] if attribution else {}
        refs = deepcopy(data.get('references') or {dimension: None for dimension in DIMENSIONS})
        warnings = []
        for dimension, ref in refs.items():
            if not ref:
                continue
            master = masters.get(ref['id'])
            if not master or master['data'].get('deleted'):
                warnings.append('此前关联资料已移除，历史名称仍保留。')
            elif master['version'] != ref['version']:
                warnings.append('此前关联资料已修改或停用，当前仍保留关联时的名称。')
        changed = bool(attribution and data.get('source_token') != token(source))
        return {'source': current, 'version': attribution['version'] if attribution else 0,
                'source_fingerprint': token(source),
                'history_digest': sha256(encoded(data.get('history', [])).encode()).hexdigest(),
                'references': refs, 'needs_recheck': changed, 'unassigned': not any(refs.values()),
                'source_snapshot': deepcopy(data.get('source_snapshot')),
                'warnings': sorted(set(warnings)), 'reason': data.get('reason', ''),
                'actor': data.get('actor'), 'changed_at': data.get('changed_at'),
                'history': deepcopy(data.get('history', []))}

    def summary(self, kind, group_by, filters, query, include_cancelled, *, include_history=False, date_filters=None,
                view_mode: ViewMode = 'attribution', source_filter=None, access_scope=None, source_loader=None):
        if (source_filter is None) != (access_scope is None):
            raise Conflict('查询范围不完整，请重新打开业务汇总。')
        if source_loader is not None and access_scope is None:
            raise Conflict('读取范围不完整，请重新打开业务汇总。')
        query = query.strip()
        dates = date_filters if date_filters is not None else DateFilters()
        bounds = dates.bounds()
        restricted = bool(bounds['from'] or bounds['to'])
        observed_at = stamp()
        try:
            with self.lock:
                selected = {name: store for name, store in self.sources.items() if kind in {'all', name}}
                sources = source_loader(selected) if source_loader is not None else {
                    name: store.list(name) for name, store in selected.items()}
            with self.store.connect() as db:
                masters = self._masters(db)
                for dimension, identifier in filters.items():
                    if identifier not in masters or masters[identifier]['data']['object_type'] != dimension:
                        raise Missing('筛选资料不存在，请重新选择。')
                where, parameters = "kind='erp_business_attribution'", []
                if access_scope is not None:
                    keys = [name + ':' + source['id'] for name, rows in sources.items()
                            for source in rows if source_filter(source)]
                    where += " AND json_extract(data,'$.source_kind')||':'||json_extract(data,'$.source_id') IN (SELECT value FROM json_each(?))"
                    parameters = [encoded(keys)]
                    size = db.execute('SELECT coalesce(sum(length(cast(data as blob))),0) FROM records WHERE ' + where,
                                      parameters).fetchone()[0]
                    if size > 64*1024*1024:
                        raise Conflict('当前可查看归属历史超过单次容量，请联系管理员分包。')
                attributions = {(r['data']['source_kind'], r['data']['source_id']): r
                    for r in (self.store.row(raw) for raw in db.execute('SELECT * FROM records WHERE ' + where, parameters))}
            groups, items, hidden_exclusions, date_exclusions = {}, [], [], []
            totals = {name: {'count': 0, 'amount': Decimal(0)} for name in ('reimbursement', 'purchase')}
            for name, source_rows in sources.items():
                for source in source_rows:
                    if source_filter is not None and not source_filter(source):
                        continue
                    item = self._present(source, attributions.get((name, source['id'])), masters)
                    view = item['source']
                    if access_scope is not None:
                        view['office_access'] = True
                    if query.casefold() not in (view['title'] + ' ' + view['code']).casefold():
                        continue
                    if any((item['references'].get(dim) or {}).get('id') != identifier for dim, identifier in filters.items()):
                        continue
                    day = view['business_date']
                    if day and ((bounds['from'] and day < bounds['from']) or (bounds['to'] and day > bounds['to'])):
                        continue
                    reasons = []
                    if restricted and not day:
                        reasons.append('业务日期待核对，无法判断是否属于所选期间')
                    if item['needs_recheck']:
                        reasons.append('原单已修改，归属需重新核对')
                    if view['status'] in {'cancelled', 'rejected'}:
                        reasons.append('原单已取消或驳回')
                    item['excluded_reason'] = '；'.join(reasons)
                    item['included'] = not reasons
                    item['inclusion_basis'] = (
                        f"按原单 ID 唯一计入{view['amount_basis']}；"
                        + ('归属已按当前原单核对' if item['version'] else '尚未分配归属，单列未分配')
                        + (f"；按{view['date_basis']} {day} 筛选" if restricted else
                           '；未限定日期' + ('，原单日期待补齐' if not day else ''))
                    ) if not reasons else ''
                    item['visible_in_query'] = (not restricted or bool(day)) and (include_cancelled or view['status'] not in {'cancelled', 'rejected'})
                    if not include_history:
                        item.pop('history', None)
                    if restricted and not day:
                        date_exclusions.append(item)
                        continue
                    if not item['visible_in_query']:
                        # Preserve explanations in exports without changing the
                        # current visible grouping/totals or silently dropping them.
                        hidden_exclusions.append(item)
                        continue
                    ref = item['references'].get(group_by)
                    group_id = ref['id'] if ref else 'unassigned'
                    current_master = masters.get(group_id, {}).get('data', {})
                    group = groups.setdefault(group_id, {'id': group_id,
                        'name': current_master.get('name', ref['name']) if ref else '未分配',
                        'code': current_master.get('code', ref['code']) if ref else '',
                        'reimbursement': {'count': 0, 'amount': Decimal(0)},
                        'purchase': {'count': 0, 'amount': Decimal(0)}, 'excluded_count': 0})
                    if reasons:
                        group['excluded_count'] += 1
                    else:
                        for bucket in (group[name], totals[name]):
                            bucket['count'] += 1
                            bucket['amount'] += Decimal(view['amount'])
                    items.append(item)
            for bucket in [*totals.values(), *(g[n] for g in groups.values() for n in totals)]:
                bucket['amount'] = format(bucket['amount'], '.2f')
            monthly = monthly_comparison(items, hidden_exclusions, date_exclusions, group_by=group_by,
                masters=masters, bounds=bounds, totals=totals, selected_group=filters.get(group_by)
                ) if view_mode == 'month_attribution' else None
            result = {'observed_at': observed_at, 'group_by': group_by, 'totals': totals,
                'query': {'kind': kind, 'group_by': group_by, 'q': query, 'view_mode': view_mode,
                    'include_cancelled': include_cancelled,
                    **dates.model_dump(mode='json'),
                    **{dimension: filters.get(dimension) for dimension in DIMENSIONS}},
                'filter_labels': {dimension: deepcopy({
                    'id': identifier, 'version': masters[identifier]['version'],
                    'code': masters[identifier]['data']['code'], 'name': masters[identifier]['data']['name']})
                    for dimension, identifier in filters.items()},
                'groups': list(groups.values()), 'items': items,
                'hidden_exclusions': hidden_exclusions,
                'date_exclusions': date_exclusions, 'date_scope': bounds, 'date_scope_note': DATE_SCOPE_NOTE,
                'monthly_comparison': monthly,
                'scope_note': '按原单 ID 逐笔统计：报销申请金额与采购台账登记金额分别列示，不相加为总费用。此处不作发票级重复报销判断。未分配归属单列；原单修改后须重新核对归属才计入。'}
            if access_scope is not None:
                result['access_scope'] = deepcopy(access_scope)
                result['scope_note'] = '仅统计当前账号可查看的申请，不能据此推断全公司金额。' + result['scope_note']
            # Ignore observation time and history bodies, but pin their digests.
            # Export recomputes this on the server; browsers never supply totals.
            basis = {k: v for k, v in result.items() if k != 'observed_at'}
            basis['items'] = [{k: v for k, v in item.items() if k != 'history'} for item in items]
            basis['hidden_exclusions'] = [{k: v for k, v in item.items() if k != 'history'} for item in hidden_exclusions]
            basis['date_exclusions'] = [{k: v for k, v in item.items() if k != 'history'} for item in date_exclusions]
            result['fingerprint'] = sha256(encoded(basis).encode()).hexdigest()
            return result
        except (Missing, Conflict, MonthlyComparisonError, HTTPException):
            raise
        except Exception:
            raise HTTPException(503, '归属汇总暂不可读取，请保留原记录并稍后重试。') from None
