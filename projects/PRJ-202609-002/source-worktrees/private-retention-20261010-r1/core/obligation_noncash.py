"""Native company-obligation settlement facts written by the ERP transaction.

Cash and original contractual amounts are retained. Only an approved reduction
of an unsettled claim offsets contractual cash remaining; waiver of a refund
settles that financial claim without inventing a new contractual instalment.
"""
from collections import defaultdict
from copy import deepcopy
from decimal import Decimal,InvalidOperation
from hashlib import sha256

from core.store import Conflict,Store,encoded

KIND='erp_obligation_noncash'
SCHEMA='office-obligation-noncash/1'
ZERO=Decimal('0.00')


def _require_noncash_shape(record):
    data=record.get('data') if isinstance(record,dict) else None
    if not isinstance(data,dict) or record.get('kind')!=KIND:
        raise Conflict('原生非现金结算记录类型或内容无法确认，请保留记录并核对。')
    required=('schema','tenant_id','obligation_id','document_id','active','direction','posting_date','native_basis',
              'total','approval','lines','reversal_id','reversed_on','history')
    missing=[key for key in required if key not in data]
    if missing:
        raise Conflict('原生非现金结算记录缺少'+ '、'.join(missing) +'，不能继续结算或冲销。')
    if data['schema']!=SCHEMA or not isinstance(data['tenant_id'],str) or not data['tenant_id'] or not isinstance(data['obligation_id'],str) or not data['document_id']:
        raise Conflict('原生非现金结算账套或原往来关系无法确认，请保留记录并核对。')
    if type(data['active']) is not bool or data['direction'] not in {'reduce_due','waive_refund'}:
        raise Conflict('原生非现金结算状态或方向无法确认，请保留记录并核对。')
    if not isinstance(data['approval'],dict) or not data['approval'].get('username') or data['approval'].get('tenant_id')!=data['tenant_id']:
        raise Conflict('原生非现金结算缺少可验证的独立审批，不能继续结算或冲销。')
    if not isinstance(data['lines'],list) or not data['lines']:
        raise Conflict('原生非现金结算缺少分期明细，不能继续结算或冲销。')
    seen=set();total=ZERO
    for line in data['lines']:
        if not isinstance(line,dict) or not isinstance(line.get('term_key'),str) or not isinstance(line.get('source_line_id'),str) or line['source_line_id'] in seen:
            raise Conflict('原生非现金结算分期或来源明细缺失、重复，不能继续结算或冲销。')
        seen.add(line['source_line_id']);total+=amount(line.get('amount'),positive=True)
    if total!=amount(data['total'],positive=True):
        raise Conflict('原生非现金结算合计与分期明细不一致，不能继续结算或冲销。')
    if not isinstance(data['history'],list):
        raise Conflict('原生非现金结算历史无法确认，请保留记录并核对。')
    return data


def amount(value,*,positive=False):
    try:
        if not isinstance(value,str):raise ValueError()
        result=Decimal(value)
        if not result.is_finite() or result<0 or result!=result.quantize(Decimal('0.01')) or positive and result<=0:raise ValueError()
        return result
    except (ValueError,InvalidOperation):raise Conflict('非现金结算金额无法确认，请保留原依据并核对。') from None


def money(value):return format(value,'.2f')


def summary(row,db,*,schema='main'):
    if schema not in {'main','business_finance'}:raise ValueError('unsupported native noncash schema')
    table=schema+'.records';d=row['data'];facts=d['facts']
    rows=[Store.row(x) for x in db.execute('SELECT * FROM '+table+' WHERE kind=? AND json_extract(data,\'$.obligation_id\')=? ORDER BY rowid',(KIND,row['id']))]
    if len(rows)>2000:raise Conflict('本往来非现金结算记录较多，请核对归档安排，原记录继续保留。')
    by_term=defaultdict(lambda:{'closing_offset':ZERO,'refund_waived':ZERO})
    native_basis=sha256(encoded({k:d.get(k) for k in ('facts','basis','confirmation')}).encode()).hexdigest()
    who=d.get('office_owner') if d.get('office_schema')==1 else None
    if not isinstance(who,dict):
        raw=db.execute('SELECT * FROM '+table+' WHERE kind=? AND dedupe=?',('erp_obligation_scope','office-obligation:'+row['id'])).fetchone()
        who=(Store.row(raw)['data'].get('owner') if raw else None)
    if facts.get('employee_category')=='loan' and (not isinstance(who,dict) or not isinstance(who.get('actor'),str)):
        link=d.get('office_employee_advance') or {}
        if link.get('tenant_id'):
            who={'tenant_id':link['tenant_id'],'actor':'platform:employee-advance'}
    seen=set();dates=[]
    for record in rows:
        _require_noncash_shape(record)
        v=record['data']
        employee_noncash=facts.get('employee_category')=='loan' and v.get('domain')=='employee_advance'
        if (row['kind']!='obligation' or (facts.get('employee_id') or facts.get('employee_category')) and not employee_noncash or
            not isinstance(who,dict) or not who.get('tenant_id') or not isinstance(who.get('actor'),str) or not who['actor'].startswith('platform:') or v.get('tenant_id')!=who['tenant_id'] or v.get('schema')!=SCHEMA or
            type(v.get('active')) is not bool or v.get('direction') not in {'reduce_due','waive_refund'} or
            not v.get('document_id') or v['document_id'] in seen):
            raise Conflict('非现金结算的公司、原单或办理状态无法确认，请保留记录并核对。')
        seen.add(v['document_id']);dates.extend(x for x in (v.get('posting_date'),v.get('reversed_on')) if x)
        if not v['active']:continue
        if employee_noncash:
            link=facts.get('employee_id') and d.get('office_employee_advance') or {}
            expected=sha256(encoded({k:d.get(k) for k in ('facts','basis','confirmation')}).encode()).hexdigest()
            approval=v.get('approval') or {};excluded={who.get('actor'),v.get('prepared_by'),v.get('submitted_by'),*v.get('business_participants',[]),*v.get('fact_editors',[])}
            if v.get('obligation_id')!=row['id'] or link.get('tenant_id')!=v['tenant_id'] or link.get('document_id')!=v.get('employee_advance_funding_id') or v.get('employee_id')!=facts.get('employee_id') or v.get('native_basis')!=expected:
                raise Conflict('员工借款非现金核销的原发放、员工或原往来依据已变化，请保留记录核对。')
            if approval.get('tenant_id')!=v['tenant_id'] or 'REVIEWER' not in approval.get('roles',[]) or not approval.get('username') or approval['username'] in excluded:
                raise Conflict('员工借款非现金核销缺少独立审批依据，请核对原单。')
            keys={t['key'] for t in facts['terms']};total=ZERO;seen_lines=set()
            for line in v.get('lines',[]):
                if line.get('term_key') not in keys or not line.get('source_line_id') or line['source_line_id'] in seen_lines:raise Conflict('员工借款核销分期或原明细无法确认。')
                seen_lines.add(line['source_line_id']);total+=amount(line.get('amount'),positive=True);by_term[line['term_key']]['closing_offset']+=amount(line.get('amount'),positive=True)
            if not seen_lines or total!=amount(v.get('total'),positive=True):raise Conflict('员工借款核销合计与原明细不一致。')
            continue
        if v.get('domain')!=facts['direction']:raise Conflict('非现金结算方向与原往来不一致，请先核对原依据。')
        if v.get('native_basis')!=native_basis:raise Conflict('非现金结算的原约定依据已变化，请核对原差额与往来记录。')
        binding=db.execute('SELECT * FROM '+table+' WHERE kind=? AND dedupe=?',('erp_service_accrual','erp-service-accrual:'+str(v.get('accrual_id')))).fetchone()
        bound=Store.row(binding)['data'] if binding else {}
        if not bound.get('active') or bound.get('tenant_id')!=v['tenant_id'] or bound.get('obligation_id')!=row['id'] or bound.get('document_id')!=v['accrual_id'] or bound.get('basis')!=v['native_basis']:
            raise Conflict('非现金结算对应的原履约凭证已改变，请先核对原单。')
        approval=v.get('approval') or {}
        excluded={who.get('actor'),v.get('prepared_by'),v.get('submitted_by'),*v.get('business_participants',[]),*v.get('fact_editors',[])}
        if approval.get('tenant_id')!=v['tenant_id'] or 'REVIEWER' not in approval.get('roles',[]) or not approval.get('username') or approval['username'] in excluded:
            raise Conflict('非现金结算缺少独立审批依据，请核对原单。')
        keys={t['key'] for t in facts['terms']};total=ZERO;seen_lines=set()
        for line in v.get('lines',[]):
            if line.get('term_key') not in keys or not line.get('source_line_id') or line['source_line_id'] in seen_lines:
                raise Conflict('非现金结算分期或原明细无法确认，请先核对。')
            seen_lines.add(line['source_line_id']);value=amount(line.get('amount'),positive=True);total+=value
            by_term[line['term_key']]['closing_offset' if v['direction']=='reduce_due' else 'refund_waived']+=value
        if not seen_lines or total!=amount(v.get('total'),positive=True):raise Conflict('非现金结算合计与原明细不一致，请先核对。')
    return {'records':rows,'terms':dict(by_term),'last_date':max(dates,default=facts['booked_on']),
        'closing_offset':money(sum((x['closing_offset'] for x in by_term.values()),ZERO)),
        'refund_waived':money(sum((x['refund_waived'] for x in by_term.values()),ZERO)),
        'fingerprint_parts':[(x['id'],x['version'],deepcopy(x['data'])) for x in rows]}


def ensure_open(row,when,*,last_date=None):
    if row['data']['status']!='active':raise Conflict('请先在原公司往来审批重开，再办理非现金差额或更正。')
    last=max((x['occurred_on'] for x in row['data'].get('history',[])),default=row['data']['facts']['booked_on'])
    if when<max(last,last_date or last):raise Conflict('本次日期不能早于原公司往来及非现金结算已登记的办理结果，请核对重开、结清和更正日期。')


def apply(row,check,values):
    """Add explicit non-cash columns; keep cash net and original terms intact."""
    check['cash_remaining']=check.get('cash_remaining',check['remaining'])
    for term in check['terms']:
        detail=values['terms'].get(term['key'],{});offset=detail.get('closing_offset',ZERO);refund=detail.get('refund_waived',ZERO)
        term['cash_remaining']=term.get('cash_remaining',term['remaining']);term['non_cash']=money(offset);term['refund_waived']=money(refund)
        term['remaining']=money(Decimal(term['cash_remaining'])-offset)
        if Decimal(term['remaining'])<0:check['problems'].append('原分期资金与减免未结款合计超过约定金额，请核对非现金差额与实际资金。')
    check['non_cash']=values['closing_offset'];check['refund_waived']=values['refund_waived']
    check['remaining']=money(Decimal(check['cash_remaining'])-Decimal(check['non_cash']))
    check['noncash_documents']=deepcopy(values['records']);check['noncash_last_date']=values['last_date']
    # Preserve the ERP service settlement as a separately auditable sidecar.
    # Native cash/contract fields above remain the source of payment facts;
    # these fields only describe which approved source-bound differences were
    # included for the current native projection.
    sidecars=[];active_total=ZERO;reversed_total=ZERO
    source_period=(row['data']['facts'].get('booked_on') or '')[:7]
    for record in values['records']:
        v=record['data']
        if not v.get('accrual_id'):continue
        active=bool(v.get('active'));total=amount(v.get('total'))
        if active:active_total+=total
        else:reversed_total+=total
        posting=v.get('posting_date') or ''
        sidecars.append({'id':record['id'],'version':record['version'],'document_id':v.get('document_id'),
            'document_code':v.get('document_code'),'accrual_id':v.get('accrual_id'),'accrual_code':v.get('accrual_code'),
            'target_version':v.get('target_version'),'target_basis':v.get('target_basis'),
            'native_obligation_id':v.get('obligation_id'),'native_basis':v.get('native_basis'),
            'direction':v.get('direction'),'reason_kind':v.get('reason_kind'),'reference':v.get('reference'),
            'posting_date':posting,'posting_period':posting[:7],'source_period':source_period,
            'same_as_source_period':posting[:7]==source_period,'status':'active' if active else 'reversed',
            'active_as_of':active,'total':v.get('total'),'journal_id':v.get('journal_id'),
            'approval':deepcopy(v.get('approval')),'reversal_id':v.get('reversal_id'),'reversed_on':v.get('reversed_on'),
            'lines':deepcopy(v.get('lines') or []),
            '计入依据':'独立非现金结算差额；不改原履约、原合同或银行收付款' if active else '',
            '排除原因':'' if active else '已冲销，原审批与处理轨迹保留'})
    check['noncash_sidecars']=sidecars
    check['noncash_sidecar_active_total']=money(active_total)
    check['noncash_sidecar_reversed_total']=money(reversed_total)
    check['noncash_sidecar_source_period']=source_period
    return check
