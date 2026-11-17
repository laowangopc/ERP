"""Owner-only, read-only recruitment queue; no originals, private files or decisions."""
from collections import Counter
from datetime import date
from typing import Literal
import unicodedata

from fastapi import APIRouter, Depends, Query, Request
from core.store import Conflict

Stage = Literal['all', 'applied', 'interviewing', 'offer_pending', 'accepted', 'handed_off', 'closed']
Due = Literal['all', 'overdue', 'today', 'upcoming', 'none']
STAGES = ('applied', 'interviewing', 'offer_pending', 'accepted', 'handed_off', 'closed')
DUE_STATES = ('overdue', 'today', 'upcoming', 'none')
NEXT = {'applied': ('review_due', '核对申请并安排面试'),
        'interviewing': ('interview_on', '登记面试结果'),
        'offer_pending': ('offer_due', '登记录用结果'),
        'accepted': ('handoff_due', '核对依据并建立入职清单')}


def normalized(value):
    return unicodedata.normalize('NFKC', value).casefold()


def recruitment_worklist(rows, today, *, q='', stage='all', due='all', page=1, page_size=15):
    if stage not in ('all', *STAGES) or due not in ('all', *DUE_STATES):
        raise ValueError('请重新选择办理阶段和跟进日期。')
    if not isinstance(q, str) or len(q) > 80 or not 1 <= page <= 100000 or not 1 <= page_size <= 50:
        raise ValueError('请缩短查找内容，并重新打开候选人列表。')
    words = normalized(q).split()
    found, total = [], 0
    for row in rows:
        if row['kind'] != 'recruitment_candidate':
            continue
        total += 1
        data = row['data']
        status = data.get('status')
        if status not in STAGES:
            raise Conflict('候选人的办理阶段无法核对，请保留记录并联系维护人员。')
        fields = {name: data.get(name, '') for name in ('code', 'name', 'role', 'source_reference')}
        if not all(isinstance(value, str) for value in fields.values()):
            raise Conflict('候选人登记信息无法核对，请保留记录并联系维护人员。')
        text = normalized(' '.join(fields.values()))
        if any(word not in text for word in words):
            continue
        due_on, due_state, action = None, 'none', None
        if status in NEXT:
            field, action = NEXT[status]
            # Matches the native reminder fallback; closed/handed-off records have no pending date.
            value = data.get(field) or data.get('review_due')
            try:
                stamp = date.fromisoformat(value)
                if stamp.isoformat() != value:
                    raise ValueError()
            except (ValueError, TypeError):
                raise Conflict('候选人的跟进日期无法核对，请保留记录并联系维护人员。') from None
            due_on = stamp.isoformat()
            due_state = 'overdue' if stamp < today else 'today' if stamp == today else 'upcoming'
        found.append({'id': row['id'], 'version': row['version'], **fields,
            'status': status, 'applied_on': data['applied_on'], 'due_on': due_on,
            'due_state': due_state, 'next_action': action})
    stage_counts = Counter(item['status'] for item in found)
    selected = [item for item in found if stage == 'all' or item['status'] == stage]
    due_counts = Counter(item['due_state'] for item in selected)
    selected = [item for item in selected if due == 'all' or item['due_state'] == due]
    selected.sort(key=lambda item: (item['due_on'] is None, item['due_on'] or '', normalized(item['code']), item['id']))
    pages = max(1, (len(selected) + page_size - 1) // page_size)
    current = min(page, pages)
    start = (current - 1) * page_size
    return {'schema': 'recruitment-worklist/1', 'as_of': today.isoformat(),
        'query': q, 'stage': stage, 'due': due, 'total_candidates': total,
        'matching_total': len(selected), 'page': current, 'page_size': page_size, 'page_count': pages,
        'stage_counts': {key: stage_counts[key] for key in STAGES},
        'due_counts': {key: due_counts[key] for key in DUE_STATES}, 'items': selected[start:start + page_size]}


class RecruitmentWorklist:
    def __init__(self, service, auth):
        self.router = APIRouter()

        @self.router.get('/api/people/recruitment-worklist', dependencies=[Depends(auth.read)])
        def queue(request: Request, q: str = Query(default='', max_length=80),
                  stage: Stage = 'all', due: Due = 'all',
                  page: int = Query(default=1, ge=1, le=100000),
                  page_size: int = Query(default=15, ge=1, le=50)):
            with auth.lock:
                auth.read(request)
                with service.lock, service.people.connect() as db:
                    auth.read(request)
                    rows = [service.people.row(row) for row in db.execute(
                        'SELECT * FROM records WHERE kind=?', ('recruitment_candidate',))]
                    result = recruitment_worklist(rows, service.today(), q=q, stage=stage,
                        due=due, page=page, page_size=page_size)
                    auth.read(request)
                auth.read(request)
                return result
