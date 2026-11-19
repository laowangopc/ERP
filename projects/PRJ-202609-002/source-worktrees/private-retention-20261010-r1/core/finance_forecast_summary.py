"""Bounded read-only finance snapshot; no identifiers, originals, notes or model-facing money context."""
from decimal import InvalidOperation
from pathlib import Path
import sqlite3
from core.store import open_readonly
from core.finance_forecast import periods

MAX_CASH_RECORDS=5000
MAX_BASIS_BYTES=64*1024*1024
BASE={'tool':'finance.funds_forecast','domain':'finance','mode':'deterministic-read-only','mutated':False,
      'requires_human_confirmation':True,
      'coverage':'只核对月初资金是否仍有有效依据、已批准计划、实际净收支与预测缺口；不登记资金、不确认余额、不修改计划、不执行付款。',
      'data_boundary':'余额由本人登记并核对，不是实时银行余额或会计报表。预计收支不是到账保证；缺失资料不按零计算。摘要及原件没有交给模型改写。'}

def unavailable(start,months):
    return {**BASE,'available':False,'start_period':start,'months':months,'complete':False,'items':[],
            'initial_balance':None,'opening_state':'unavailable','first_gap':None,'first_unknown':None,
            'message':'资金计划暂不可完整核对，不代表资金为零或没有缺口。请打开资金计划页核对原件和月份。'}

def funds_forecast_summary(service,start_period=None,months=6):
    if service is None or getattr(getattr(service,'store',None),'domain',None)!='finance':
        return unavailable(start_period,months)
    start=start_period or service.finance.today().strftime('%Y-%m')
    sequence=periods(start,months)
    try:
        with service.lock:
            db=open_readonly(Path(service.store.path).absolute(),timeout=10)
            try:
                db.row_factory=sqlite3.Row;db.execute('PRAGMA query_only=ON');db.execute('BEGIN')
                identity='finance'+(':production' if service.store.mode=='production' else '')+':cashbook'
                if [row[0] for row in db.execute('SELECT domain FROM identity')]!=[identity]:raise ValueError('identity')
                # Budget only this window's confirmed cash and this opening's
                # originals; unrelated old originals must not block new months.
                predicate="kind='cash_entry' AND json_extract(data,'$.status')='confirmed' AND "\
                    "substr(json_extract(data,'$.facts.occurred_on'),1,7) BETWEEN ? AND ?"
                records=db.execute('SELECT COUNT(*) FROM records WHERE '+predicate,(start,sequence[-1])).fetchone()[0]
                size=db.execute("SELECT COALESCE(SUM(length(json_extract(r.data,'$.content_base64'))),0) "
                    "FROM records r JOIN records owner ON owner.id=json_extract(r.data,'$.owner_id') "
                    "WHERE (r.kind='cash_entry_original' AND owner.kind='cash_entry' AND "
                    "json_extract(owner.data,'$.status')='confirmed' AND "
                    "substr(json_extract(owner.data,'$.facts.occurred_on'),1,7) BETWEEN ? AND ?) "
                    "OR (r.kind='cash_opening_original' AND owner.kind='cash_opening' AND "
                    "json_extract(owner.data,'$.facts.period')=?)",(start,sequence[-1],start)).fetchone()[0]
                if records>MAX_CASH_RECORDS or size>4*((MAX_BASIS_BYTES+2)//3):raise ValueError('budget')
                native=service.project(start,months,db)
            finally:db.close()
    except (sqlite3.Error,ValueError,OSError,KeyError,TypeError,IndexError,InvalidOperation):
        return unavailable(start,months)
    items=[]
    for row,period in zip(native['rows'],sequence):
        if row['period']!=period:raise ValueError('资金计划月份需要重新核对。')
        issues=row['issues']
        items.append({'period':period,'status':row['status'],
            'has_approved_plan':bool(row['plan'] and row['plan']['status']=='approved'),
            'opening_balance':row['opening_balance'],'ending_balance':row['ending_balance'],
            'funding_gap':row['funding_gap'],
            'actual':{key:row['actual'][key] for key in ('net_inflow','net_outflow','net_cashflow')},
            'remaining':{key:row['remaining'][key] for key in ('net_inflow','net_outflow')},
            'projected':{key:row['projected'][key] for key in ('net_inflow','net_outflow')},
            'unapproved_plan':any(issue['kind']=='approved_plan_missing' for issue in issues),
            'cash_evidence_needs_review':sum(issue['kind']=='cash_source_changed' for issue in issues)})
    opening=native['opening'];row=opening['opening']
    state='current' if opening['current'] else 'missing' if row is None else 'needs_review' if row['data']['status']=='confirmed' else 'draft'
    gaps=[{'period':item['period'],'amount':item['funding_gap']} for item in items
          if item['funding_gap'] is not None and item['funding_gap']!='0.00']
    unknown=[item['period'] for item in items if item['ending_balance'] is None]
    return {**BASE,'available':True,'currency':'CNY','as_of':native['as_of'],'start_period':start,
        'end_period':sequence[-1],'months':months,'complete':native['complete'],
        'initial_balance':native['initial_balance'],'opening_state':state,'items':items,
        'first_gap':gaps[0] if gaps else None,'first_unknown':unknown[0] if unknown else None,
        'data_boundary':BASE['data_boundary']+' 已结束月份仅看已登记实际；本月以后按当前批准计划剩余目标推算，待付款不重复额外加算。'}
