"""Single business-rule source for direct forms and SOP execution."""
from datetime import date, datetime, timezone
from core.store import Conflict, Missing

ONBOARDING = ('核对入职资料', '记录入职安排', '确认账号办理')
OFFBOARDING = ('确认工作交接', '确认账号关闭', '确认资料归档')
TASK_ACTIONS = dict(zip(('documents', 'arrangements', 'accounts', 'handover', 'close_accounts', 'archive_files'), ONBOARDING + OFFBOARDING))


def task(data, name, done):
    if data['status'] not in {'onboarding', 'offboarding'} or name not in data['tasks']:
        raise Conflict('此事项当前不需要这项办理，请刷新列表。')
    return {**data, 'tasks': {**data['tasks'], name: done}}


def employee(data, action, note='', end=None, outstanding=0, accounts=0):
    if action in TASK_ACTIONS:
        if action == 'close_accounts' and accounts:
            raise Conflict('还有办公账号未停用或取消，请先核对账号台账。')
        return task(data, TASK_ACTIONS[action], True)
    if action == 'activate':
        if data['status'] != 'onboarding' or not all(data['tasks'].values()):
            raise Conflict('入职事项尚未核对完成，请先完成清单。')
        return {**data, 'status': 'active', 'activation_note': note}
    if action == 'depart':
        if data['status'] != 'active' or end is None or end < date.fromisoformat(data['start']):
            raise Conflict('请核对在职状态和离职日期后重试。')
        return {**data, 'status': 'offboarding', 'end': end.isoformat(), 'tasks': {t: False for t in OFFBOARDING}}
    if action == 'finish':
        if data['status'] != 'offboarding' or not all(data['tasks'].values()):
            raise Conflict('离职交接尚未完成，请先核对清单。')
        if outstanding:
            raise Conflict('还有物品未归还，请到行政台账登记归还。')
        if accounts:
            raise Conflict('还有办公账号未停用或取消，请到订阅台账核对实际结果。')
        return {**data, 'status': 'departed', 'departure_note': note}
    raise ValueError('不支持此人事办理动作。')


def admin(row, action, note='', employee_id=None, eligible=False, occurred_on=None, actor=None):
    data = row['data']
    if row['kind'] not in {'asset','purchase','certificate','meeting','seal','document','renewal'}:
        raise Missing('未找到可办理的行政事项，请重新打开台账。')
    if row['kind'] == 'renewal':
        raise Conflict('续期请在专用办理页核对材料、作出决定并登记实际结果，不能通过通用事项跳过。')
    if row['kind'] == 'seal':
        raise Conflict('用印请在专用办理页核对文件、授权和结果；旧通用记录不能作为用印依据。')
    if row['kind'] == 'meeting' and data.get('meeting_schema') == 1:
        raise Conflict('会议决议请在专用办理页确认纪要、跟进和验收，不能通过通用事项跳过。')
    if row['kind']=='purchase' and data.get('procurement'):
        raise Conflict('此采购已有明细和验收记录，请进入采购办理逐项核对，不能通过通用事项跳过。')
    if row['kind']=='asset' and action in {'loan','return','archive'}:
        if data.get('inventory_id') or data.get('inventory_issue',{}).get('status')=='open':
            raise Conflict('资产尚有盘点或差异待处理，请先完成核对。')
        if data.get('disposal',{}).get('status') in {'requested','approved'}:
            raise Conflict('资产已有报废申请，请先处理或撤销该申请。')
    def asset_result(after):
        snapshot=lambda d:{key:d.get(key,default) for key,default in [('status',None),('employee_id',None),('location',''),('condition','working')]}
        after['asset_history']=[*data.get('asset_history',[]),{'action':action,'at':datetime.now(timezone.utc).isoformat(),
            'note':note,'before':snapshot(data),'after':snapshot(after),'source':'confirmed-form-or-workflow',
            **({'occurred_on':occurred_on.isoformat()} if occurred_on else {}),**({'actor':actor} if actor else {})}]
        return after
    if action in {'approve', 'reject'}:
        if data['status'] != 'requested':
            raise Conflict('该申请已处理，请刷新查看。')
        return {**data, 'status': 'approved' if action == 'approve' else 'rejected',
                ('approval_note' if action == 'approve' else 'result'): note}
    if action == 'fulfill':
        if data['status'] != 'approved':
            raise Conflict('请先确认批准，再登记办理结果。')
        result={**data, 'status': 'available' if row['kind'] == 'asset' else 'completed', 'result': note}
        return asset_result(result) if row['kind']=='asset' else result
    if action == 'loan':
        if row['kind'] != 'asset' or data['status'] != 'available':
            raise Conflict('物品当前不可领用，请核对台账。')
        if not eligible or not employee_id:
            raise Conflict('该员工当前不可领用，请先完成入职或核对离职状态。')
        if data.get('condition','working') != 'working':
            raise Conflict('资产尚未恢复正常使用，请先核对维修结果。')
        return asset_result({**data, 'status': 'loaned', 'employee_id': employee_id})
    if action == 'return':
        if row['kind'] != 'asset' or data['status'] != 'loaned':
            raise Conflict('该物品没有待归还记录，请刷新查看。')
        return asset_result({**data, 'status': 'available', 'employee_id': None, 'return_note': note})
    if action == 'archive':
        if data['status'] not in {'completed', 'rejected'} and not (row['kind']=='asset' and data['status']=='disposed'):
            raise Conflict('请先完成或驳回申请；在用物品不能归档。')
        result={**data, 'status': 'archived', 'archive_note': note}
        return asset_result(result) if row['kind']=='asset' else result
    raise ValueError('不支持此行政办理动作。')
