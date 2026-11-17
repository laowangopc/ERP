"""Bounded native eight-stage procurement projection; no business writes.

The original observers remain authoritative. Their ordinary Store readers are
rebound on shallow, request-local copies to verified query-only participants;
the live service graph and its writer connections are never modified.
"""
from contextlib import contextmanager
from copy import copy
from datetime import date
import json
from pathlib import Path
import sqlite3
from uuid import UUID

from core.admin_stock_checks import label, reject_constant, source_day, unique_pairs
from core.purchase_followup import PurchaseFollowup, TITLES
from core.purchase_workflow_actions import ACTIONS
from core.reimbursement_summary import _snapshot, reimbursement_period
from core.store import Conflict, Missing, Store

MAX_PURCHASES=50
MAX_ITEMS=20
MAX_SOURCE_ROWS=1200
MAX_SOURCE_BYTES=16*1024*1024
MAX_PURCHASE_BYTES=1024*1024
STATUSES=frozenset({'requested','approved','ordered','receiving','received','archived','cancelled','rejected'})
CATEGORIES=('pending_purchases','completed_purchases','cancelled_purchases',
    'needs_review_purchases','legacy_purchases','outside_period_purchases')
LABELS={'pending':'待继续办理','completed':'已核对办结','cancelled':'已登记取消',
    'needs_review':'需要重新核对','legacy':'待补采购明细'}
BASE=dict(tool='admin.purchase_summary',domain='admin',mode='deterministic-read-only',
    mutated=False,requires_human_confirmation=True,
    coverage='核对已登记采购的需求、报价、批准、订单、验收、入库、财务和归档；不批准、下单、付款或归档。',
    data_boundary='摘要由原有采购规则核对，登记取消不代表退款已结清。只返回数量、采购编号、阶段与日期；原件正文和人员资料不交给模型。')


def purchase_period(question,today):
    try:return reimbursement_period(question,today)
    except ValueError:
        raise ValueError('请先选择一个首次采购需求登记月份，或单独查询全部登记采购。') from None


def unavailable():
    return {**BASE,'available':False,'period':None,'summary':None,'items':[],
        'omitted_items':0,'message':'采购进度暂不能完整核对，请打开采购原记录检查；不能据此判断没有待办或已经办完。'}


class _ReadStore:
    """Only the native reader surface; no writer delegation or ambient paths."""
    row=staticmethod(Store.row)
    def __init__(self,store,database):
        self._store,self._database=store,database
        self.path,self.root,self.domain,self.mode=store.path,store.root,store.domain,store.mode

    @contextmanager
    def connect(self):
        yield self._database

    def get(self,identifier,db=None):
        if db is not None and db is not self._database:
            raise ValueError('read participant mismatch')
        return self._store.get(identifier,self._database)


def _observer(service,cashbook,admin_db,cash_db,legal_db):
    local=copy(service)
    purchases=copy(service.purchases)
    finance=copy(cashbook)
    sources=copy(purchases.sources)
    sources.legal=_ReadStore(sources.legal,legal_db)
    finance.store=_ReadStore(cashbook.store,cash_db)
    local.purchases=purchases
    finance.people=local
    finance.purchases=purchases
    purchases.finance=finance
    purchases.sources=sources
    return PurchaseFollowup(local)


def _budget(databases):
    rows=total=0
    for db in databases:
        count,size=db.execute('SELECT COUNT(*),COALESCE(SUM(LENGTH(CAST(data AS BLOB))),0) FROM records').fetchone()
        rows+=count;total+=size
    if rows>MAX_SOURCE_ROWS or total>MAX_SOURCE_BYTES:
        raise ValueError('source read budget exceeded')
    for db in databases:
        for row in db.execute('SELECT data FROM records'):
            if (not isinstance(row[0],str) or not isinstance(json.loads(row[0],
                    parse_constant=reject_constant,object_pairs_hook=unique_pairs),dict)):
                raise ValueError('ambiguous source record')


def _first_plan_day(procurement,today):
    first=procurement['plans'][0]
    history=procurement['history']
    event=history[0]
    if (first['revision']!=1 or event['action']!='plan' or event['actor']!=first['actor']
            or event['evidence_ids']!=first['evidence_ids']):
        raise ValueError('first plan history mismatch')
    day=source_day(event['occurred_on'])
    if day is None or date.fromisoformat(day)>today:
        raise ValueError('invalid first plan day')
    return day


def _item(row,status,step=None,due=None):
    identifier=row.get('id')
    if not isinstance(identifier,str) or str(UUID(identifier))!=identifier:
        identifier=None
    version=row.get('version')
    if type(version) is not int or not 1<=version<=9007199254740991:
        identifier,version=None,None
    data=row.get('data')
    try:code=label(data.get('code'),40)
    except (ValueError,AttributeError,TypeError):code='待核对采购'
    next_action=TITLES.get(step,'打开采购原记录，核对当前需求与依据')
    return dict(id=identifier,kind='purchase',version=version,code=code,status=status,
        step=step or 'review',due=due,next_action=next_action,
        message=code+'：'+LABELS[status]+('，下一步'+next_action if status=='pending' else ''))


def _project(service,cashbook,admin_db,cash_db,legal_db,today,period):
    _budget((admin_db,cash_db,legal_db))
    total=admin_db.execute("SELECT COUNT(*) FROM records WHERE kind='purchase'").fetchone()[0]
    raw_rows=admin_db.execute("SELECT * FROM records WHERE kind='purchase' ORDER BY rowid DESC LIMIT ?",(MAX_PURCHASES,)).fetchall()
    counts={key:0 for key in CATEGORIES}
    stages={key:0 for key in ACTIONS}
    due_counts=dict(overdue=0,today=0,upcoming=0)
    observer=_observer(service,cashbook,admin_db,cash_db,legal_db)
    items=[]
    for raw in raw_rows:
        row={'id':raw['id'],'version':raw['version'],'data':{}}
        try:
            if len(raw['data'].encode('utf-8'))>MAX_PURCHASE_BYTES:
                raise ValueError('purchase too large')
            row=Store.row(raw);data=row['data']
            if (not isinstance(row['id'],str) or str(UUID(row['id']))!=row['id']
                    or type(row['version']) is not int or not 1<=row['version']<=9007199254740991
                    or not isinstance(data,dict) or data.get('status') not in STATUSES):
                raise ValueError('invalid native purchase')
            label(data.get('code'),40)
            procurement=data.get('procurement')
            if procurement is None:
                counts['legacy_purchases']+=1
                items.append(_item(row,'legacy'))
                continue
            if not isinstance(procurement,dict) or not procurement.get('plans'):
                raise ValueError('missing native purchase plan')
            registered=_first_plan_day(procurement,today)
            if period and registered[:7]!=period:
                counts['outside_period_purchases']+=1
                continue
            observed=observer.reminder_sources(admin_db,purchase_rows=[raw])
            if len(observed)!=1:raise ValueError('missing native observation')
            current=observed[0]['data']
            if current['status']=='cancelled':
                counts['cancelled_purchases']+=1;items.append(_item(row,'cancelled'))
            elif current['status']=='completed':
                if not all(current['steps'][key]['status']=='done' for key in ACTIONS):
                    raise ValueError('incomplete native result')
                counts['completed_purchases']+=1;items.append(_item(row,'completed'))
            else:
                pending=[key for key in ACTIONS if current['steps'][key]['status']=='pending']
                if len(pending)!=1:raise ValueError('ambiguous pending stage')
                step=pending[0];due=source_day(current['steps'][step]['due'])
                if due is None:raise ValueError('missing next date')
                if data['status']=='archived' or step=='record':
                    counts['needs_review_purchases']+=1;items.append(_item(row,'needs_review',step,due))
                else:
                    counts['pending_purchases']+=1;stages[step]+=1
                    day=date.fromisoformat(due)
                    due_counts['overdue' if day<today else 'today' if day==today else 'upcoming']+=1
                    items.append(_item(row,'pending',step,due))
        except (Conflict,Missing,ValueError,TypeError,KeyError,IndexError,AttributeError,ArithmeticError,RecursionError):
            counts['needs_review_purchases']+=1
            try:items.append(_item(row,'needs_review'))
            except (ValueError,TypeError,AttributeError):
                items.append(dict(id=None,kind='purchase',version=None,code='待核对采购',status='needs_review',
                    step='review',due=None,next_action='打开采购列表逐项核对',message='一条采购暂不可核对，请检查原记录。'))
    omitted=total-len(raw_rows)
    assert sum(counts.values())==len(raw_rows)
    assert sum(stages.values())==sum(due_counts.values())==counts['pending_purchases']
    items.sort(key=lambda row:{'needs_review':0,'pending':1,'legacy':2,'completed':3,'cancelled':4}[row['status']])
    summary=dict(registered_purchases=total,checked_purchases=len(raw_rows),omitted_purchases=omitted,
        **counts,stages=stages,due=due_counts,
        coverage_complete=omitted==counts['needs_review_purchases']==counts['legacy_purchases']==0)
    return summary,items[:MAX_ITEMS],max(0,len(items)-MAX_ITEMS)


def purchase_summary(service,cashbook,period=None):
    try:
        admin=service.admin;finance=cashbook.store;legal=service.purchases.sources.legal
        mode=admin.mode
        if (mode not in {'synthetic-only','production'} or finance.mode!=mode or legal.mode!=mode
                or admin.domain!='admin' or finance.domain!='finance' or legal.domain!='legal'
                or service.purchases.finance is not cashbook or cashbook.people is not service):
            raise ValueError('source ownership mismatch')
        if period is not None:
            if not isinstance(period,str) or len(period)!=7 or date.fromisoformat(period+'-01').strftime('%Y-%m')!=period:
                raise ValueError('invalid purchase month')
        with service.lock:
            today=service.today()
            if type(today) is not date:raise ValueError('invalid business date')
            suffix=':production' if mode=='production' else ''
            with _snapshot(admin,'admin'+suffix) as admin_db, \
                    _snapshot(finance,'finance'+suffix+':cashbook') as cash_db, \
                    _snapshot(legal,'legal'+suffix) as legal_db:
                summary,items,omitted=_project(service,cashbook,admin_db,cash_db,legal_db,today,period)
        return {**BASE,'available':True,'as_of':today.isoformat(),'period':period,
            'summary':summary,'items':items,'omitted_items':omitted,
            'scope_note':('按首次采购需求登记月份 '+period+' 核对；不是付款或到货月份。' if period else
                '按全部已登记采购核对；旧通用记录仍须补齐采购明细。')}
    except (sqlite3.Error,OSError,ValueError,TypeError,KeyError,AttributeError,ArithmeticError,RecursionError):
        return unavailable()
