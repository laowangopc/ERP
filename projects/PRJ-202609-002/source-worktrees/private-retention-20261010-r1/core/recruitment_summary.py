"""Identifier-free recruitment counts in one read-only, bounded native snapshot."""
from collections import Counter
from datetime import date
from pathlib import Path
import sqlite3
from core.store import open_readonly

from core.recruitment_worklist import STAGES, NEXT

MAX_CANDIDATES=2000
BASE={
    'tool':'people.recruitment_summary', 'domain':'people',
    'mode':'deterministic-read-only', 'mutated':False, 'requires_human_confirmation':True,
    'coverage':'只核对已登记候选人的办理阶段、跟进日期和数量；不评价候选人、不批准录用、不创建员工。',
    'data_boundary':'只反映本系统已登记的招聘记录，不代表公司全部招聘或已完成入职。没有读取简历、联系方式或其他私密原件；阶段来自本人登记，不是模型评估或批准。',
}

def unavailable():
    return {**BASE, 'available':False, 'as_of':None, 'summary':None, 'items':[],
        'message':'招聘摘要暂不可读取；不代表没有招聘事项或已全部办完。请打开招聘工作台核对。'}

def _stage_due(row, today):
    data=row['data']
    if not isinstance(data, dict) or data.get('status') not in STAGES:
        raise ValueError('unreadable recruitment stage')
    status=data['status']
    if status not in NEXT: return status, None
    # Same field and fallback as the owner worklist; closed/handed-off dates
    # never become pending dates. Do not evaluate any private material.
    field,_=NEXT[status]; value=data.get(field) or data.get('review_due')
    if not isinstance(value, str): raise ValueError('unreadable recruitment date')
    stamp=date.fromisoformat(value)
    if stamp.isoformat()!=value: raise ValueError('noncanonical recruitment date')
    return status, 'overdue' if stamp<today else 'today' if stamp==today else 'upcoming'

def _counts(service, db, today):
    expected='people'+(':production' if service.people.mode=='production' else '')
    if [row[0] for row in db.execute('SELECT domain FROM identity')]!=[expected]:
        raise ValueError('people identity mismatch')
    total=db.execute("SELECT COUNT(*) FROM records WHERE kind='recruitment_candidate'").fetchone()[0]
    selected=db.execute("SELECT id FROM records WHERE kind='recruitment_candidate' ORDER BY rowid DESC LIMIT ?",
        (MAX_CANDIDATES,)).fetchall()
    stages, due=Counter(), Counter(); unreadable=0
    for identifier in selected:
        try: status, pending=_stage_due(service.recruitment.get(identifier['id'], db), today)
        except (ValueError, KeyError, TypeError, IndexError): unreadable+=1
        else:
            stages[status]+=1
            if pending: due[pending]+=1
    checked=sum(stages.values()); omitted=total-len(selected)
    return {'registered_candidates':total, 'checked_candidates':checked,
        'unreadable_candidates':unreadable, 'omitted_candidates':omitted,
        'stages':{key:stages[key] for key in STAGES},
        'due':{key:due[key] for key in ('overdue','today','upcoming')},
        'pending_candidates':sum(stages[key] for key in NEXT),
        'no_pending_candidates':stages['closed']+stages['handed_off'],
        'coverage_complete':unreadable==0 and omitted==0}

def recruitment_summary(service):
    if (service is None or getattr(getattr(service,'people',None),'domain',None)!='people'
            or not callable(getattr(getattr(service,'recruitment',None),'get',None))):
        return unavailable()
    try:
        with service.lock:
            today=service.today()
            if type(today) is not date: raise ValueError('invalid summary date')
            # A missing database must not be created. query_only also catches
            # an accidentally writing native getter; no store.connect() here.
            db=open_readonly(Path(service.people.path).absolute(),timeout=10)
            try:
                db.row_factory=sqlite3.Row; db.execute('PRAGMA query_only=ON'); db.execute('BEGIN')
                summary=_counts(service, db, today)
            finally: db.close()
    except (sqlite3.Error, ValueError, OSError): return unavailable()
    labels=[('registered_candidates','已登记候选人'), ('pending_candidates','待继续办理候选人'),
            ('unreadable_candidates','暂不可核对记录'), ('omitted_candidates','本次未核对记录')]
    items=[{'label':f'{label}：{summary[key]}', 'count':summary[key]} for key,label in labels]
    return {**BASE,'available':True,'as_of':today.isoformat(),'summary':summary,'items':items}
