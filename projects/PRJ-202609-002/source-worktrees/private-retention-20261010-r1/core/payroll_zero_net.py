"""Evidence-backed zero-net salary facts, without a fabricated cash payment.

First-party adapter to existing approved payroll release/accrual records.
Uses caller transactions and records no bank instruction or tax filing.
"""
from decimal import Decimal
from core.attached_store import AttachedStore
from core.erp_business.payroll_sources import approved_public,posting
from core.store import Conflict


def financial_source(ledger,fields,identity,db):
    from core.payroll_receipt_sources import digest
    erp=AttachedStore(db,ledger.o.office.erp.store)
    accrual=ledger.finance_get(erp,fields['zero_accrual_id'],'payroll_accrual',identity['tenant_id']);d=accrual['data']
    if accrual['version']!=fields['zero_accrual_version'] or d['status']!='posted':raise Conflict('请选择当前已入账的原工资费用，保留零净额结算核对依据。')
    release=ledger.o.release(d['release_id'],identity,db);rd=release['data'];approved_public(release)
    if rd['status']!='approved' or rd['batch_id']!=fields['batch_id'] or rd['batch_version']!=fields['batch_version'] or rd['summary_sha256']!=d['release_summary_sha256']:
        raise Conflict('原入账、核准工资汇总和所选批次不一致，请重新核对。')
    binding=posting(db,release['id'])
    if not binding or not binding['data']['active'] or binding['data']['document_id']!=accrual['id'] or binding['data']['tenant_id']!=identity['tenant_id']:
        raise Conflict('原工资与费用凭证的关联待核对，请保留原记录。')
    journal=ledger.finance_get(erp,d['journal_id'],'journal',identity['tenant_id'])
    if journal['data'].get('source_id')!=accrual['id'] or journal['data'].get('status')!='posted':raise Conflict('原工资费用凭证与原单不一致，请先由财务核对。')
    writers={d.get('business_owner'),(d.get('created_by') or {}).get('username'),(d.get('submitted_by') or {}).get('username'),*d.get('fact_editors',[])}
    return {'accrual_id':accrual['id'],'accrual_version':accrual['version'],'accrual_code':d['code'],
        'accrual_sha256':digest(accrual),'accounting_posted_on':d['posting_date'],'personal_income_on':fields['paid_on'],
        'journal_id':journal['id'],'release_id':release['id'],'release_summary_sha256':rd['summary_sha256'],
        'fact_contributors':sorted(x for x in writers if isinstance(x,str)),'correction_of':None,
        'cash_payment_created':False},Decimal('0')


def check_person(fields,person):
    if Decimal(person['net'])!=0 or Decimal(fields['net_paid'])!=0 or Decimal(fields['amounts']['income'])<=0:
        raise Conflict('零净额核对只用于原工资应付净额为零的员工；有待付净额或非现金抵付请按对应原业务办理。')


def source_key(fields):
    return 'zero-net:'+fields['zero_accrual_id'] if fields.get('settlement_mode','bank')=='zero_net' else fields['payment_id']


def financial_accrual_guard(unit,accrual_id):
    from core.payroll_receipt_sources import LINK
    _people,native=unit.payroll_people()
    if unit.db.execute('SELECT 1 FROM '+native.alias+'.records WHERE kind=? AND json_extract(data,\'$.tenant_id\')=? AND json_extract(data,\'$.zero_accrual_id\')=? AND json_extract(data,\'$.active\')=1 LIMIT 1',(LINK,unit.tenant,accrual_id)).fetchone():
        raise Conflict('本费用已有待核准或已确认的零净额个人发生。请先独立核准作废对应个人记录，再冲销费用；原工资、材料和历史继续保留。')
