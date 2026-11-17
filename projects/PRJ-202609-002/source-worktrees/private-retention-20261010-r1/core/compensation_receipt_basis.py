"""Confirmed prior-income ledger pins for dated salary calculation.

Retained approvals verify their frozen facts; explicitly new adoption verifies
the current ledger. No prior amount is inferred from absent history or from a
published payslip. This module never writes a salary, bank or tax record.
"""
from copy import deepcopy
from datetime import date
from decimal import Decimal
from core.compensation_sources import PREFIX,digest
from core.store import Conflict,Missing,Store

SCHEMA='confirmed-payroll-prior-income/1'


def canonical(snapshot):
    result={k:deepcopy(v) for k,v in snapshot.items() if k not in {'excluded','view_sha256'}}
    if result.get('sha256')!=digest({k:v for k,v in result.items() if k!='sha256'}):raise Conflict('累计来源摘要与原核对结果不一致，请重新读取。')
    return result


def service(compensation):
    # The account-bound payroll adapter is created after compensation during
    # application startup.  It publishes the same retained receipt service on
    # both the shared ERP office and the native people service.  Resolve both
    # paths so a calculation never silently falls back to manual figures when
    # one adapter is assembled in isolation (for example, in a source review
    # or a cold restore).
    candidates=(getattr(compensation.office,'payroll_receipts',None),
                getattr(getattr(getattr(compensation,'p',None),'people',None),
                        'office_payroll_receipts',None))
    ledger=next((item for item in candidates if item is not None),None)
    if ledger is None:
        raise Conflict('累计来源入口尚未接入当前工作台，请保留原测算并联系薪资经办。')
    required=('snapshot','get','approved','proofs')
    if any(not callable(getattr(ledger,name,None)) for name in required):
        raise Conflict('累计来源入口结构不完整，请保留原测算并联系薪资经办。')
    return ledger


def referenced_calculations(compensation,row,snapshot,identity,db):
    ledger=service(compensation);result=[];blocked={row['id']}|compensation.ancestors(row,identity,db)
    for pin in snapshot['included']:
        income=ledger.get(pin['id'],'income',identity,db);f=income['data']['fields']
        if f['employee_id']!=row['data']['fields']['employee_id']:raise Missing('前期发生不属于本工资员工。')
        batch=compensation.store.get(f['batch_id'],db)
        if batch['kind']!='payroll_preparation':raise Conflict('原发生对应工资批次待核对。')
        from core import payroll_scope
        if payroll_scope.company(batch,db)!=identity['tenant_id']:raise Missing('原发生工资批次不属于当前公司。')
        item=batch['data']['employees'].get(f['employee_id']) or {};origin=item.get('compensation') or {};calculation_id=origin.get('calculation_id')
        if calculation_id in blocked or batch['data']['period']==row['data']['fields']['period']:
            raise Conflict('本服务月份或本测算原版本的实际发生不能同时作为前期和本次全额收入，请先办理原工资及个人发生更正。')
        if calculation_id:result.append(calculation_id)
    return sorted(set(result))


def live_pin(compensation,row,inputs,identity,db):
    requested=inputs.get('receipt_basis');event=inputs.get('income_event')
    if inputs.get('prior_basis','manual_certificate')!='confirmed_receipts':return None
    if not requested or not event:raise Conflict('请先明确预计实际日期、同日顺序并读取本单位前期累计。')
    ledger=service(compensation);snapshot=canonical(ledger.snapshot(requested['opening_id'],event['on'],event['sequence'],identity,db))
    if snapshot['employee_id']!=row['data']['fields']['employee_id'] or snapshot['tax_year']!=date.fromisoformat(event['on']).year:
        raise Missing('所选累计期初不属于本员工或本次实际年度。')
    if snapshot['opening_approved_version']!=requested['opening_approved_version'] or snapshot['sha256']!=requested['source_sha256']:
        raise Conflict('本单位期初、完整区间或前期发生已有更正，请重新读取并保存本次测算。')
    result={'schema':SCHEMA,'snapshot':snapshot,'source_calculation_ids':referenced_calculations(compensation,row,snapshot,identity,db)}
    return result


def preview(compensation,row,opening_id,income_on,sequence,identity,db):
    snapshot=canonical(service(compensation).snapshot(opening_id,income_on,sequence,identity,db))
    if snapshot['employee_id']!=row['data']['fields']['employee_id'] or snapshot['tax_year']!=date.fromisoformat(income_on).year:
        raise Missing('所选累计期初不属于本员工或本次实际年度。')
    sources=referenced_calculations(compensation,row,snapshot,identity,db)
    return {'receipt_basis':{'opening_id':snapshot['opening_id'],'opening_approved_version':snapshot['opening_approved_version'],'source_sha256':snapshot['sha256']},
        'income_event':{'on':income_on,'sequence':sequence},'snapshot':snapshot,'source_calculation_ids':sources,
        'certificate':{key:snapshot['totals']['this_employer'][name] for key,name in (('prior_income','income'),('prior_exempt','exempt'),('prior_withheld','withheld'))}}


def frozen_record(ledger,pin,kind,employee_id,year,identity,db,*,version_key='approved_version'):
    row=ledger.get(pin['id'],kind,identity,db);approved=ledger.approved(row);f=approved['fields']
    if f['employee_id']!=employee_id or f['tax_year']!=year or approved['version']!=pin[version_key] or approved['sha256']!=pin['sha256']:
        raise Conflict('原累计核准版本与封存依据不一致，请保留原测算并核对。')
    if ledger.proofs(row,db)!=approved['proofs']:raise Conflict('原累计材料内容或归属已变化，请保留原测算和原件。')
    return row,approved


def frozen_pin(compensation,row,inputs,identity,db):
    old=(row['data'].get('approved') or {}).get('calculated') or {}
    result=deepcopy((old.get('basis') or {}).get('prior_receipts'))
    if not result or result.get('schema')!=SCHEMA:raise Conflict('原核准测算缺少完整累计采用依据，请保留原版本并创建更正。')
    snapshot=canonical(result['snapshot']);event=inputs.get('income_event') or {};requested=inputs.get('receipt_basis') or {}
    if snapshot['employee_id']!=row['data']['fields']['employee_id'] or (snapshot['income_on'],snapshot['sequence'])!=(event.get('on'),event.get('sequence')) or snapshot['sha256']!=requested.get('source_sha256') or snapshot['opening_id']!=requested.get('opening_id') or snapshot['opening_approved_version']!=requested.get('opening_approved_version'):
        raise Conflict('本次累计采用内容与原核准测算不一致，请保留原版本。')
    ledger=service(compensation);employee_id=snapshot['employee_id'];year=snapshot['tax_year']
    opening,opening_approved=frozen_record(ledger,{'id':snapshot['opening_id'],'approved_version':snapshot['opening_approved_version'],'sha256':snapshot['opening_sha256']},'opening',employee_id,year,identity,db)
    if opening['data']['root_id']!=snapshot['opening_root']:raise Conflict('原期初家族归属不一致，请先核对。')
    for pin in snapshot['coverage']:frozen_record(ledger,pin,'coverage',employee_id,year,identity,db)
    for pin in snapshot['included']:
        income,approved=frozen_record(ledger,pin,'income',employee_id,year,identity,db)
        if approved['fields']['amounts']!=pin['amounts'] or (approved['fields']['paid_on'],approved['fields']['sequence'])!=(pin['paid_on'],pin['sequence']):raise Conflict('原个人发生的核准日期或金额不一致。')
        if approved['fields'].get('settlement_mode','bank')!=pin.get('settlement_mode','bank'):raise Conflict('原个人发生方式与累计采用记录不一致。')
    # The canonical aggregate is part of the original approved source, while
    # its components are checked against immutable approval and proof hashes.
    from core.payroll_receipt_rules import totals
    expected=totals(opening_approved['fields']['opening'],[x['amounts'] for x in snapshot['included']])
    if expected!=snapshot['totals']:raise Conflict('原累计期初和发生合计与原核准测算不一致。')
    if referenced_calculations(compensation,row,snapshot,identity,db)!=result['source_calculation_ids']:raise Conflict('原累计发生的工资来源归属已变化，请保留原测算并核对。')
    return result


def pin(compensation,row,inputs,identity,db):
    if inputs.get('prior_basis','manual_certificate')!='confirmed_receipts':return None
    value=frozen_pin(compensation,row,inputs,identity,db) if row['data'].get('approved') else live_pin(compensation,row,inputs,identity,db)
    certificate=inputs.get('certificate')
    if certificate is None:raise Conflict('请核对本次累计扣除内容。')
    total=value['snapshot']['totals']['this_employer']
    if any(Decimal(certificate[key])!=Decimal(total[name]) for key,name in (('prior_income','income'),('prior_exempt','exempt'),('prior_withheld','withheld'))):
        raise Conflict('前期收入、免税和已预扣须与本次读取的核准台账一致，请重新读取，不手工覆盖这三项。')
    return value


def require_current(compensation,row,identity,db):
    inputs=row['data'].get('inputs') or {}
    if inputs.get('prior_basis','manual_certificate')=='confirmed_receipts':
        current=live_pin(compensation,row,inputs,identity,db)
        frozen=((row['data'].get('approved') or {}).get('calculated') or row['data'].get('calculated') or {}).get('basis',{}).get('prior_receipts')
        if current!=frozen:raise Conflict('原核准测算的前期累计来源已有更正；原金额保留，新采用前请创建更正并重新测算。')


def reserve_event(compensation,row,identity,db):
    inputs=row['data'].get('inputs') or {};event=inputs.get('income_event')
    if not event:return
    f=row['data']['fields'];allowed=compensation.ancestors(row,identity,db)
    peers=[Store.row(x) for x in db.execute("SELECT * FROM records WHERE kind=? AND id<>? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.fields.employee_id')=? AND (json_type(data,'$.approved')='object' OR json_extract(data,'$.status')='pending') LIMIT 2001",(PREFIX+'calculation',row['id'],identity['tenant_id'],f['employee_id']))]
    if len(peers)>2000:raise Conflict('本员工测算版本较多，请先安排完整归档。')
    shadowed=set()
    for peer in peers:
        if peer['data'].get('approved'):shadowed|=compensation.ancestors(peer,identity,db)
    if any(x['id'] not in allowed|shadowed and x['data']['status'] in {'pending','approved','deactivation_pending'} and (x['data'].get('inputs') or {}).get('income_event')==event for x in peers):
        raise Conflict('同一员工的预计实际日期和同日顺序已有待核准或有效测算，请核对原测算，避免重复采用。')


def fresh_batch(native,row,identity,db):
    compensation=getattr(native.service,'office_compensation',None)
    if compensation is None:
        if any(x['included'] and x.get('compensation') for x in row['data']['employees'].values()):raise Conflict('薪资测算入口暂不可用，请先核对来源后再采用财务汇总。')
        return
    for item in row['data']['employees'].values():
        origin=item.get('compensation')
        if item['included'] and origin:
            calculation=compensation.get(origin['calculation_id'],'calculation',identity,db)
            require_current(compensation,calculation,identity,db)
