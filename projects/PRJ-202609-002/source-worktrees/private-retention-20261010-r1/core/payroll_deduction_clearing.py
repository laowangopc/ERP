"""Explicit payroll deduction classification, not automatic loan clearance.

Reuses existing Decimal/CNY amount checks. Original approved release dictionaries
keep their canonical structure; new releases classify other retained deductions
and separately identify their private evidence.
"""
from core.erp_business.upstream_rules import decimal,money
from core.erp_business.repository import identifier
from core.store import Conflict,encoded
from hashlib import sha256

PRIVATE=('batch_id','batch_version','withheld','expense_reduction','employer_contribution','employer_original_id')
EXTRA=('other_deductions','other_original_id')
PURPOSE='payroll_other_deductions'


def fields_from(data):
    return {k:data[k] for k in PRIVATE+(EXTRA if 'other_deductions' in data else ())}


def public_extra(data):
    if 'other_deductions' not in data:return {}
    amount=decimal(data['other_deductions']);basis=data.get('other_basis_sha256')
    if 'other_basis_sha256' not in data or amount>0 and (not isinstance(basis,str) or len(basis)!=64 or any(c not in '0123456789abcdef' for c in basis)) or amount==0 and basis is not None:
        raise Conflict('其他扣款分类的原核准依据待核对，请保留原汇总并联系薪资经办。')
    return {'other_deductions':data['other_deductions'],'other_basis_sha256':basis}


def classify(body,deductions,originals,*,new_use):
    if new_use and not all(k in body for k in EXTRA):raise Conflict('请明确其他扣款待结算金额；没有时填写零，有金额时选择本批分类依据。')
    if ('other_deductions' in body)!=('other_original_id' in body):raise Conflict('请同时核对其他扣款金额和对应依据。')
    withheld,reduction=(decimal(body[k]) for k in ('withheld','expense_reduction'))
    other=decimal(body['other_deductions']) if 'other_deductions' in body else decimal('0')
    if withheld+reduction+other!=decimal(deductions):raise Conflict('待缴款、减少费用和其他待结算三项合计须等于原工资扣款，请按原依据分类。')
    if 'other_deductions' not in body:return {}
    original=identifier(body['other_original_id']) if body['other_original_id'] is not None else None
    records={x['id']:x for x in originals};original_ids=set(records)
    if other>0 and original not in original_ids:raise Conflict('请为其他扣款选择本批已有的分类依据；本次只确认待结算，不自动核销员工借款。')
    if other==0 and original:raise Conflict('其他扣款为零时无需选择分类依据。')
    return {'other_deductions':money(other),'other_original_id':original,'other_basis_sha256':sha256(encoded(records[original]).encode()).hexdigest() if original else None}


def liability_limit(data,liability):
    if liability not in {'salary','withheld','other_deductions'}:raise Conflict('请重新核对工资资金的款项类别。')
    return data['net'] if liability=='salary' else data['withheld_due'] if liability=='withheld' else data.get('other_deductions','0.00')


def liability_purpose(liability):
    return {'salary':'payroll_payable','withheld':'payroll_deductions','other_deductions':PURPOSE}[liability]
