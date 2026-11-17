"""Typed employee-loan cash returns; legacy refund polarity is unchanged."""
from core.store import Conflict,Store

MARKER='employee_advance_return'


def marker(data):
    value=data.get(MARKER)
    if value is None:return None
    if not isinstance(value,dict) or value.get('schema')!=1 or data.get('direction') not in {'receipt','refund_in'} or any(not value.get(k) for k in ('tenant_id','document_id','funding_id','obligation_id','journal_id')) or value['obligation_id']!=data.get('obligation_id'):
        raise Conflict('借款归还的原资金、原往来或凭证归属待核对，请保留原记录。')
    return value


def refund(data,loan):
    value=marker(data)
    if value:
        f=loan['data']['facts'];source=loan['data'].get('office_employee_advance') or {}
        if f.get('employee_category')!='loan' or f['direction']!='receivable' or source.get('tenant_id')!=value['tenant_id'] or source.get('document_id')!=value['funding_id'] or loan['id']!=value['obligation_id']:
            raise Conflict('归还不属于这笔原员工借款，请先核对原发放。')
        return False
    return data['direction'].startswith('refund_')


def covered(allocation,db):
    """Posted attribution owns this cash usage once; native loan owns settlement."""
    d=allocation['data'];value=marker(d)
    if value is None:return False
    raw=db.execute('SELECT * FROM records WHERE kind=? AND dedupe=?',('erp_cash_attribution','erp-cash-attribution:'+value['document_id'])).fetchone()
    row=Store.row(raw) if raw else None;a=row['data'] if row else {}
    if not a.get('active') or a.get('state')!='posted' or a.get('coverage')!='free' or a.get('tenant_id')!=value['tenant_id'] or a.get('entry_id')!=d['entry_id'] or a.get('amount')!=d['amount'] or a.get('native_obligation_allocation_id')!=allocation['id'] or a.get('journal_id')!=value['journal_id'] or a.get('employee_advance_return_of')!=value['funding_id']:
        raise Conflict('借款归还的资金占用与原凭证不一致，请保留原记录并核对。')
    return True
