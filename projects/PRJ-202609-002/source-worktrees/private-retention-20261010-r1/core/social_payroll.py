"""Versioned PRC social-insurance and housing-fund source records.

The module deliberately has no statutory defaults.  A payroll operator must
enter the applicable local rule, effective dates, base limits and rates, then
approve the rule before an employee base or contribution can use it.  The
records are supplemental payroll source facts; they never rewrite an
approved payroll batch or execute an external filing/bank payment.
"""
from copy import deepcopy
from datetime import date
from calendar import monthrange
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256

from core.store import Conflict, Missing, encoded
from core.erp_business.repository import PREFIX, fields, day, money
from core.erp_business.upstream_rules import decimal

SOCIAL_RULE = 'social_rule'
SOCIAL_ENROLLMENT = 'social_enrollment'
SOCIAL_CONTRIBUTION = 'social_contribution'
SOCIAL_SETTLEMENT = 'social_settlement'
SOCIAL_DOCUMENTS = {SOCIAL_RULE, SOCIAL_ENROLLMENT, SOCIAL_CONTRIBUTION, SOCIAL_SETTLEMENT}


def _money(value):
    return Decimal(str(value)).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)


class SocialPayroll:
    def _social_row(self, row, kind):
        data = row.get('data') if isinstance(row, dict) else None
        if not isinstance(data, dict) or row.get('kind') != PREFIX + kind:
            raise Conflict('社保公积金记录类型不正确，请保留原记录并核对。')
        if data.get('status') not in {'draft', 'pending', 'approved', 'posted', 'returned', 'cancelled'}:
            raise Conflict('社保公积金记录状态不可确认，请保留原记录并核对。')
        return data

    @staticmethod
    def _required(data, keys, message):
        if not isinstance(data, dict) or any(data.get(k) in (None, '') for k in keys):
            raise Conflict(message)

    def _social_items(self, items):
        if not isinstance(items, list) or not items:
            raise Conflict('请至少配置一项社保或公积金项目，不填默认费率。')
        seen = set(); result = []
        for raw in items:
            if not isinstance(raw, dict):
                raise Conflict('社保公积金项目结构不可读。')
            code = str(raw.get('code', '')).strip()
            if not code or code in seen:
                raise Conflict('社保公积金项目编码不能为空且不能重复。')
            seen.add(code)
            category = raw.get('category')
            if category not in {'social', 'provident_fund'}:
                raise Conflict('社保公积金项目类别必须是 social 或 provident_fund。')
            try:
                minimum = _money(raw.get('base_min'))
                maximum = _money(raw.get('base_max'))
                employee_rate = Decimal(str(raw.get('employee_rate')))
                employer_rate = Decimal(str(raw.get('employer_rate')))
                employee_fixed = _money(raw.get('employee_fixed', '0.00'))
                employer_fixed = _money(raw.get('employer_fixed', '0.00'))
            except (ArithmeticError, TypeError, ValueError):
                raise Conflict('社保公积金基数、比例或固定额不可读。') from None
            if minimum < 0 or maximum < minimum or employee_rate < 0 or employer_rate < 0 or employee_fixed < 0 or employer_fixed < 0:
                raise Conflict('社保公积金基数上下限、比例和固定额不能为负，且上限不能低于下限。')
            if employee_rate > 100 or employer_rate > 100:
                raise Conflict('社保公积金比例必须在 0 到 100 之间。')
            result.append({'code': code, 'name': str(raw.get('name', code))[:100], 'category': category,
                           'base_min': str(minimum), 'base_max': str(maximum),
                           'employee_rate': str(employee_rate), 'employer_rate': str(employer_rate),
                           'employee_fixed': str(employee_fixed), 'employer_fixed': str(employer_fixed)})
        return result

    def social_rule_values(self, body, *, exclude=None):
        self._required(body, ('code', 'name', 'starts_on', 'ends_on', 'legal_basis', 'items'),
                       '请填写社保公积金规则编码、名称、有效期、依据和项目。')
        starts, ends = day(body['starts_on']), day(body['ends_on'])
        if ends < starts:
            raise Conflict('社保公积金规则结束日期不能早于开始日期。')
        if body.get('jurisdiction', 'CN') != 'CN' or body.get('currency', 'CNY') != 'CNY':
            raise Conflict('当前社保公积金规则仅支持中国人民币口径。')
        items = self._social_items(body['items'])
        for row in self.rows(SOCIAL_RULE):
            if row['id'] == exclude or row['data'].get('status') in {'cancelled', 'returned'}:
                continue
            if row['data'].get('code') == body['code'] and row['data'].get('status') in {'draft', 'pending', 'approved', 'posted'}:
                raise Conflict('社保公积金规则编码已有有效记录，请新建更正版本。')
            if row['data'].get('status') in {'pending', 'approved', 'posted'} and row['data'].get('starts_on') <= ends and starts <= row['data'].get('ends_on'):
                raise Conflict('社保公积金规则有效期重叠，请保留原规则并新建不重叠版本。')
        return {'code': str(body['code']).strip(), 'name': str(body['name']).strip(), 'jurisdiction': 'CN', 'currency': 'CNY',
                'starts_on': starts, 'ends_on': ends, 'legal_basis': str(body['legal_basis']).strip(), 'items': items}

    def create_social_rule(self, body, reason):
        self.require('ADMIN', 'OPERATOR')
        values = self.social_rule_values(body)
        return self.new(SOCIAL_RULE, {**values, 'status': 'draft', 'reason': reason}, code=values['code'])

    def validate_social_rule(self, row):
        data = self._social_row(row, SOCIAL_RULE)
        actual = self.social_rule_values(data, exclude=row['id'])
        if any(data.get(k) != actual.get(k) for k in actual):
            raise Conflict('社保公积金规则依据已有变化，请重新保存草稿。')

    def approve_social_rule(self, row, reason):
        data = self._social_row(row, SOCIAL_RULE)
        self.approve_actor(row)
        if data.get('status') != 'pending':
            raise Conflict('请先提交社保公积金规则审批。')
        self.validate_social_rule(row)
        return self.save(row, {**data, 'status': 'approved', 'approval': self.identity(), 'approval_reason': reason}, 'approve', reason)

    def _current_rule(self, rule_id, version):
        row = self.current(rule_id, SOCIAL_RULE, version)
        data = self._social_row(row, SOCIAL_RULE)
        if data.get('status') not in {'approved', 'posted'}:
            raise Conflict('请先使用已审批的社保公积金规则。')
        return row

    def social_enrollment_values(self, body, *, exclude=None):
        self._required(body, ('employee_id', 'employee_code', 'rule_id', 'rule_version', 'effective_from', 'base', 'location'),
                       '请填写员工、规则版本、生效日期、缴费基数和缴费地。')
        rule = self._current_rule(body['rule_id'], body['rule_version']); rd = rule['data']
        starts = day(body['effective_from']); ends = day(body.get('effective_to') or '2199-12-31')
        if ends < starts or starts < rd['starts_on'] or starts > rd['ends_on']:
            raise Conflict('员工参保生效日期必须落在规则有效期内。')
        try: base = _money(body['base'])
        except (ArithmeticError, TypeError, ValueError): raise Conflict('员工缴费基数不可读。') from None
        if base <= 0: raise Conflict('员工缴费基数必须为正数。')
        if any(base < _money(x['base_min']) or base > _money(x['base_max']) for x in rd['items']):
            raise Conflict('员工缴费基数不在规则项目上下限内，请逐项核对当地规则。')
        employee = str(body['employee_id']); location = str(body['location']).strip()
        for row in self.rows(SOCIAL_ENROLLMENT):
            d = row['data']
            if row['id'] == exclude or d.get('employee_id') != employee or d.get('status') in {'cancelled', 'returned'}: continue
            if d.get('effective_from') <= ends and starts <= d.get('effective_to', '2199-12-31') and d.get('status') in {'pending', 'approved', 'posted'}:
                raise Conflict('同一员工的社保公积金有效基数期间重叠，请先更正原版本。')
        return {'employee_id': employee, 'employee_code': str(body['employee_code']).strip(), 'rule_id': rule['id'],
                'rule_version': rule['version'], 'rule_code': rd['code'], 'effective_from': starts, 'effective_to': ends,
                'location': location, 'base': str(base), 'rule_snapshot': deepcopy(rd)}

    def create_social_enrollment(self, body, reason):
        self.require('ADMIN', 'OPERATOR')
        return self.new(SOCIAL_ENROLLMENT, {**self.social_enrollment_values(body), 'status': 'draft', 'reason': reason})

    def validate_social_enrollment(self, row):
        data = self._social_row(row, SOCIAL_ENROLLMENT)
        actual = self.social_enrollment_values(data, exclude=row['id'])
        if any(data.get(k) != actual.get(k) for k in actual): raise Conflict('员工参保、规则或基数依据已有变化，请重新保存草稿。')

    def approve_social_enrollment(self, row, reason):
        data = self._social_row(row, SOCIAL_ENROLLMENT); self.approve_actor(row)
        if data.get('status') != 'pending': raise Conflict('请先提交员工参保基数审批。')
        self.validate_social_enrollment(row)
        return self.save(row, {**data, 'status': 'approved', 'approval': self.identity(), 'approval_reason': reason}, 'approve', reason)

    def _contribution_values(self, body, *, exclude=None):
        self._required(body, ('payroll_accrual_id', 'payroll_accrual_version', 'enrollment_id', 'enrollment_version', 'posting_date'),
                       '请绑定已记账工资费用、员工缴费基数和办理日期。')
        accrual = self.current(body['payroll_accrual_id'], 'payroll_accrual', body['payroll_accrual_version']); ad = accrual['data']
        if ad.get('status') != 'posted': raise Conflict('社保公积金只能来源于已记账工资费用。')
        enrollment = self.current(body['enrollment_id'], SOCIAL_ENROLLMENT, body['enrollment_version']); ed = enrollment['data']
        if ed.get('status') not in {'approved', 'posted'}: raise Conflict('请先使用已审批的员工参保基数。')
        when = day(body['posting_date']); period = ad.get('payroll_period')
        if not period or when < ad.get('posting_date'): raise Conflict('社保公积金办理日期不能早于工资入账日期。')
        year, month = map(int, period.split('-')); month_start = period + '-01'; month_end = period + '-' + str(monthrange(year, month)[1]).zfill(2)
        if not (ed['effective_from'] <= month_end and month_start <= ed['effective_to']): raise Conflict('员工基数在工资月份未生效。')
        base = _money(ed['base']); rows=[]; employee_total=Decimal('0.00'); employer_total=Decimal('0.00')
        for item in ed['rule_snapshot']['items']:
            emp = _money(base * Decimal(item['employee_rate']) / Decimal('100') + Decimal(item['employee_fixed']))
            org = _money(base * Decimal(item['employer_rate']) / Decimal('100') + Decimal(item['employer_fixed']))
            employee_total += emp; employer_total += org
            rows.append({**deepcopy(item), 'base': str(base), 'employee_amount': str(emp), 'employer_amount': str(org)})
        source = {'id': accrual['id'], 'version': accrual['version'], 'code': ad['code'], 'kind': accrual['kind']}
        fingerprint = sha256(encoded({'source': source, 'enrollment': enrollment['id'], 'enrollment_version': enrollment['version'], 'rows': rows}).encode()).hexdigest()
        return {'payroll_accrual_id': accrual['id'], 'payroll_accrual_version': accrual['version'], 'payroll_accrual_code': ad['code'],
                'payroll_period': period, 'enrollment_id': enrollment['id'], 'enrollment_version': enrollment['version'],
                'employee_id': ed['employee_id'], 'employee_code': ed['employee_code'], 'rule_id': ed['rule_id'], 'rule_version': ed['rule_version'],
                'location': ed['location'], 'base': str(base), 'items': rows, 'employee_total': str(employee_total),
                'employer_total': str(employer_total), 'total': str(employee_total + employer_total), 'posting_date': when,
                'source_fingerprint': fingerprint, 'references': deepcopy(body.get('references') or {})}

    def create_social_contribution(self, body, reason):
        self.require('ADMIN', 'OPERATOR')
        return self.new(SOCIAL_CONTRIBUTION, {**self._contribution_values(body), 'status': 'draft', 'reason': reason})

    def validate_social_contribution(self, row):
        data = self._social_row(row, SOCIAL_CONTRIBUTION)
        actual = self._contribution_values(data, exclude=row['id'])
        if any(data.get(k) != actual.get(k) for k in actual): raise Conflict('工资、规则或员工基数已有变化，请重新生成社保公积金批次。')

    def approve_social_contribution(self, row, reason):
        data = self._social_row(row, SOCIAL_CONTRIBUTION); self.approve_actor(row)
        if data.get('status') != 'pending': raise Conflict('请先提交社保公积金批次审批。')
        self.validate_social_contribution(row)
        return self.save(row, {**data, 'status': 'posted', 'approval': self.identity(), 'approval_reason': reason}, 'post', reason)

    def social_settlement_values(self, body, *, exclude=None):
        self._required(body, ('contribution_id', 'contribution_version', 'posting_date', 'amount', 'reference'),
                       '请绑定已审批社保公积金批次并填写实际缴费结果。')
        contribution = self.current(body['contribution_id'], SOCIAL_CONTRIBUTION, body['contribution_version']); cd = contribution['data']
        if cd.get('status') != 'posted': raise Conflict('请先审批社保公积金批次。')
        amount = _money(body['amount'])
        if amount <= 0 or amount > _money(cd['total']): raise Conflict('实际缴费金额必须为正且不能超过批次合计。')
        paid = sum((_money(r['data']['amount']) for r in self.rows(SOCIAL_SETTLEMENT) if r['id'] != exclude and r['data'].get('contribution_id') == contribution['id'] and r['data'].get('status') in {'pending', 'approved', 'posted'}), Decimal('0.00'))
        if paid + amount > _money(cd['total']): raise Conflict('累计实际缴费超过社保公积金批次合计。')
        return {'contribution_id': contribution['id'], 'contribution_version': contribution['version'], 'contribution_code': cd['code'],
                'payroll_period': cd['payroll_period'], 'employee_id': cd['employee_id'], 'location': cd['location'],
                'amount': str(amount), 'posting_date': day(body['posting_date']), 'reference': str(body['reference']).strip(),
                'evidence_note': str(body.get('evidence_note', '')).strip(), 'source_fingerprint': cd['source_fingerprint']}

    def create_social_settlement(self, body, reason):
        self.require('ADMIN', 'OPERATOR')
        return self.new(SOCIAL_SETTLEMENT, {**self.social_settlement_values(body), 'status': 'draft', 'reason': reason})

    def validate_social_settlement(self, row):
        data = self._social_row(row, SOCIAL_SETTLEMENT)
        actual = self.social_settlement_values(data, exclude=row['id'])
        if any(data.get(k) != actual.get(k) for k in actual): raise Conflict('社保公积金缴费来源已有变化，请重新保存草稿。')

    def approve_social_settlement(self, row, reason):
        data = self._social_row(row, SOCIAL_SETTLEMENT); self.approve_actor(row)
        if data.get('status') != 'pending': raise Conflict('请先提交社保公积金缴费结果审批。')
        self.validate_social_settlement(row)
        return self.save(row, {**data, 'status': 'posted', 'approval': self.identity(), 'approval_reason': reason}, 'post', reason)

