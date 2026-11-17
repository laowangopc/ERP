"""Retained contractual cancellation/final conclusion, without new GL or cash.

The ERP approves and writes these sidecars atomically with its own document.
Native reads validate identity, unchanged facts and independent authority. A
final receipt freezes subsequent financial changes until explicit reversal.
"""
from collections import defaultdict
from copy import deepcopy
from decimal import Decimal
from hashlib import sha256

from core import obligation_authority as access
from core.obligation_noncash import amount,money,ZERO
from core.store import Conflict,Store,encoded

KIND='erp_obligation_conclusion'
SCHEMA='office-obligation-conclusion/1'


def _require_native_source_shape(row):
    data=row.get('data') if isinstance(row,dict) else None
    facts=data.get('facts') if isinstance(data,dict) else None
    if not isinstance(data,dict) or row.get('kind')!='obligation' or not isinstance(facts,dict):
        raise Conflict('原生往来来源或终结记录无法确认，请保留原记录并核对。')
    if not isinstance(facts.get('terms'),list) or not facts.get('booked_on') or not facts.get('basis_kind'):
        raise Conflict('原生往来缺少分期、登记日期或依据类型，不能读取终结结果。')
    # Draft and legacy native obligations may be readable before their
    # independent confirmation seal exists. Any new confirmation, financial
    # settlement or final-conclusion write still validates that seal in its
    # own command path, while the read projection preserves the draft history.
    return data,facts


def _require_native_conclusion_shape(record):
    data=record.get('data') if isinstance(record,dict) else None
    if not isinstance(data,dict) or record.get('kind')!=KIND:
        raise Conflict('原生往来终结记录类型或内容无法确认，请保留记录并核对。')
    required=('schema','tenant_id','obligation_id','document_id','document_code','active','decision','native_basis',
              'posting_date','reference','lines','total','financial_ready','financial_digest','document_ids',
              'approval','prepared_by','reversal_id','reversed_on','history')
    missing=[key for key in required if key not in data]
    if missing:
        raise Conflict('原生往来终结记录缺少'+ '、'.join(missing) +'，不能继续结清或冲销。')
    if data['schema']!=SCHEMA or not isinstance(data['tenant_id'],str) or not data['tenant_id'] or not isinstance(data['obligation_id'],str) or not data['document_id']:
        raise Conflict('原生往来终结记录的账套或原单关系无法确认，请保留记录并核对。')
    if type(data['active']) is not bool or data['decision'] not in {'cancel_unperformed','final_settlement'}:
        raise Conflict('原生往来终结状态或类型无法确认，请保留记录并核对。')
    if not isinstance(data['financial_ready'],bool) or not isinstance(data['financial_digest'],str) or not isinstance(data['document_ids'],list):
        raise Conflict('原生往来终结财务核对摘要或原业务范围缺失，不能继续结清或冲销。')
    if not isinstance(data['approval'],dict) or not data['approval'].get('username') or data['approval'].get('tenant_id')!=data['tenant_id']:
        raise Conflict('原生往来终结缺少可验证的独立审批，不能继续结清或冲销。')
    if not isinstance(data['lines'],list) or not data['lines']:
        raise Conflict('原生往来终结缺少分期明细，不能继续结清或冲销。')
    keys=set();total=ZERO
    for line in data['lines']:
        if not isinstance(line,dict) or not isinstance(line.get('term_key'),str) or line['term_key'] in keys:
            raise Conflict('原生往来终结分期缺失或重复，不能继续结清或冲销。')
        keys.add(line['term_key']);total+=amount(line.get('amount'))
    if total!=amount(data['total']):
        raise Conflict('原生往来终结合计与分期明细不一致，不能继续结清或冲销。')
    if not isinstance(data['history'],list):
        raise Conflict('原生往来终结历史无法确认，请保留记录并核对。')
    return data


def rows(db,object_id,*,schema='main'):
    if schema not in {'main','business_finance'}:raise ValueError('unsupported conclusion participant')
    records=db.execute('SELECT * FROM '+schema+'.records WHERE kind=? AND json_extract(data,\'$.obligation_id\')=? ORDER BY rowid LIMIT 2001',(KIND,object_id)).fetchall()
    if len(records)>2000:raise Conflict('本往来终结记录较多，请先核对归档安排，不能仅使用部分历史。')
    return [Store.row(x) for x in records]


def summary(row,db,*,schema='main'):
    d,f=_require_native_source_shape(row);records=rows(db,row['id'],schema=schema);terms=defaultdict(lambda:ZERO);seen=set();final=[];dates=[]
    # owner() uses native main; the attached variant resolves only its scope row.
    who=d.get('office_owner') if d.get('office_schema')==1 else None
    if not who:
        raw=db.execute('SELECT * FROM '+schema+'.records WHERE kind=? AND dedupe=?',(access.SCOPE_KIND,'office-obligation:'+row['id'])).fetchone()
        who=Store.row(raw)['data'].get('owner') if raw else None
    basis=sha256(encoded({k:d.get(k) for k in ('facts','basis','confirmation')}).encode()).hexdigest()
    for record in records:
        _require_native_conclusion_shape(record)
        v=record['data'];dates.extend(x for x in (v.get('posting_date'),v.get('reversed_on')) if x)
        if (row['kind']!='obligation' or f.get('employee_id') or f.get('employee_category') or not who or v.get('tenant_id')!=who.get('tenant_id') or
            not isinstance(who.get('actor'),str) or not who['actor'].startswith('platform:') or v.get('schema')!=SCHEMA or type(v.get('active')) is not bool or
            v.get('decision') not in {'cancel_unperformed','final_settlement'} or not v.get('document_id') or v['document_id'] in seen):
            raise Conflict('往来终结的公司、原单或状态无法确认，请保留记录并核对。')
        seen.add(v['document_id'])
        if not v['active']:continue
        if v.get('native_basis')!=basis:raise Conflict('往来终结的原约定依据已有变化，请先核对原审批。')
        approval=v.get('approval') or {};excluded={who['actor'],v.get('prepared_by'),v.get('submitted_by'),*v.get('business_participants',[]),*v.get('fact_editors',[])}
        if approval.get('tenant_id')!=who['tenant_id'] or 'REVIEWER' not in approval.get('roles',[]) or not approval.get('username') or approval['username'] in excluded:
            raise Conflict('往来终结缺少独立审批依据，请核对原单。')
        keys={x['key'] for x in f['terms']};used=set();total=ZERO
        for line in v.get('lines',[]):
            key=line.get('term_key')
            if key not in keys or key in used:raise Conflict('往来终结分期缺失或重复，请保留原单并核对。')
            used.add(key);value=amount(line.get('amount'));terms[key]+=value;total+=value
        if not used or total!=amount(v.get('total')):raise Conflict('往来终结合计与原分期不一致，请核对。')
        if v['decision']=='final_settlement':
            if not v.get('financial_ready') or not v.get('financial_digest'):raise Conflict('最终结清缺少完整财务核对，请先核对原终结审批。')
            final.append(record)
    if len(final)>1:raise Conflict('本往来存在多份有效最终结清，请保留原记录并处理重复审批。')
    return {'records':records,'terms':dict(terms),'cancelled':money(sum(terms.values(),ZERO)),
        'final':final[0] if final else None,'last_date':max(dates,default=f['booked_on']),
        'fingerprint_parts':[(x['id'],x['version'],deepcopy(x['data'])) for x in records]}


def apply(row,check,values):
    base=check.get('conclusion_base_fingerprint',check['fingerprint'])
    check['conclusion_base_fingerprint']=base
    check['remaining_before_conclusions']=check.get('remaining_before_conclusions',check['remaining'])
    for term in check['terms']:
        term['remaining_before_conclusions']=term.get('remaining_before_conclusions',term['remaining'])
        value=values['terms'].get(term['key'],ZERO);term['unperformed_cancelled']=money(value)
        term['remaining']=money(Decimal(term['remaining_before_conclusions'])-value)
        if value>Decimal(term['remaining_before_conclusions']):check['problems'].append('已取消余量超过分期未结金额，请先核对退款、减免和原终结。')
    check['unperformed_cancelled']=values['cancelled'];check['remaining']=money(Decimal(check['remaining_before_conclusions'])-amount(values['cancelled']))
    if amount(values['cancelled'])>Decimal(check['remaining_before_conclusions']):check['problems'].append('终结取消金额超过原往来未结金额，请先核对。')
    check['conclusion_documents']=deepcopy(values['records']);check['conclusion_last_date']=values['last_date']
    check['final_conclusion_id']=values['final']['data']['document_id'] if values['final'] else None
    if values['records']:check['fingerprint']=sha256(encoded([base,{'conclusions':values['fingerprint_parts']}]).encode()).hexdigest()
    return check


def assert_mutable(row,action,db):
    active=[x for x in rows(db,row['id']) if x['data']['active']]
    if action in {'amend','cancel'} and active:raise Conflict('本往来仍有已批准终结，请先重开并撤销终结，再更正原约定。')
    if action in {'settle','release'} and any(x['data']['decision']=='final_settlement' for x in active):
        raise Conflict('本往来已完成最终结清核对，请先重开并撤销终结，再调整资金归属。')


def require_final(row,check,db):
    if row['data']['facts'].get('employee_id') or row['data']['facts'].get('employee_category') or row['data']['facts']['basis_kind']=='purchase' or not access.owner(row,db):return
    if not check.get('final_conclusion_id'):raise Conflict('请先提交“最终结清”审批，核对实际履约、预付款和全部资金入账后再结清。')
