"""Read-only, case-scoped SOP guidance. No model call or business mutation."""

from __future__ import annotations


FOCUS_MARKERS = (
    ('history', ('历史记录', '历史依据', '之前', '此前', '当时', '原来那次', '上次', '旧确认', '原办理历史')),
    ('blockers', ('为什么', '原因', '不能', '无法', '卡住', '阻断')),
    ('missing', ('缺', '补件', '补什么', '补充', '材料', '附件', '原件')),
    ('progress', ('进度', '状态', '办到哪', '到哪', '完成了吗', '结案了吗', '办结')),
    ('next', ('下一步', '接下来', '待办', '先做', '该做', '怎么继续', '怎么办')),
)


def choose_focus(question: str, requested: str | None) -> str:
    if requested:
        return requested
    for focus, markers in FOCUS_MARKERS:
        if any(marker in question for marker in markers):
            return focus
    return 'clarify'


def guide_case(row: dict, question: str, requested: str | None) -> dict:
    """Use only the selected workflow's current projection and source references."""
    data = row['data']
    definition = data['definition']
    steps = {step['key']: step for step in definition['steps']}
    focus = choose_focus(question, requested)
    case_ref = {'id': row['id'], 'title': data['title'], 'status': data['status'],
                'version': row['version']}
    pending = [step for step in definition['steps']
               if data['steps'][step['key']]['status'] == 'pending'
               and row['applicability'][step['key']] != 'inactive']
    ready = [steps[key] for key in row['ready_steps']]
    missing = list(row['missing_materials'])
    blocked = [(step, problem) for step in pending
               for problem in row['step_checks'][step['key']] if problem]
    fields_by_key = {field['key']: field for field in definition['materials']}
    missing_keys = {field['key'] for field in missing}
    for step in pending:
        if step.get('optional') or row['applicability'][step['key']] != 'active':
            continue
        for key in step['materials']:
            if key not in missing_keys and not data['materials'].get(key):
                missing.append(fields_by_key[key])
                missing_keys.add(key)
    business = row.get('business_check') or {}
    policy = row.get('policy_check') or {}
    stale = list(dict.fromkeys((business.get('stale_steps') or []) + (policy.get('stale_steps') or [])))
    for item in policy.get('requirements', []):
        if item['status'] == 'missing' and item['key'] not in missing_keys:
            missing.append(fields_by_key[item['key']])
            missing_keys.add(item['key'])
    evidence = []
    next_steps = []

    def step_ref(step):
        return {'kind': 'workflow_step', 'case_id': row['id'], 'key': step['key'],
                'label': step['title'], 'version': row['version']}

    if policy.get('problems'):
        answer = '关联制度依据暂不能沿用：' + policy['problems'][0]
        evidence = [{'kind': 'hr_policy_review', 'label': source['citation']['title'] + ' · 待重新核对',
                     'policy_id': source['citation']['policy_id']} for source in policy['sources']
                    if source['applicable'] and source['problems']][:5]
        next_steps = ['打开办理记录核对制度版本与原件', '重新确认制度关联后再核对材料和步骤']
    elif focus == 'clarify':
        answer = '我还不能可靠判断这个问题。请选择“下一步、缺少材料、受阻原因、办理进度或历史依据”之一，再按这条流程核对。'
        next_steps = ['选择要核对的问题', '打开办理记录查看原始资料']
    elif focus == 'progress':
        progress = row['progress']
        if stale:
            answer = '此前核对的业务记录已变化，这条流程需要重新核对；不能按旧结案结果继续使用。'
            evidence = [step_ref(steps[key]) for key in stale if key in steps][:5]
            next_steps = ['打开办理记录，查看待重核步骤', '核对原业务台账后重新确认']
        elif data['status'] == 'completed':
            answer = '系统记录显示这条流程已结案；线下事实和原件仍需按归档记录核对。'
            next_steps = ['打开办理记录查看结案依据']
        else:
            answer = f"这条流程已记录处理 {progress['handled']} / {progress['total']} 步，当前状态为" + {
                'active': '办理中。', 'paused': '已暂停。', 'cancelled': '已取消。',
            }.get(data['status'], '待核对。')
            next_steps = ['打开办理记录，查看每一步的实际结果']
        evidence = evidence or [{'kind': 'workflow_case', 'case_id': row['id'],
                                 'label': data['title'], 'version': row['version']}]
    elif focus == 'missing':
        if missing:
            names = '、'.join(field['label'] for field in missing[:5])
            answer = '这条流程还缺少必填或当前步骤所需材料：' + names + ('等。' if len(missing) > 5 else '。')
            evidence = [{'kind': 'workflow_material', 'case_id': row['id'],
                         'key': field['key'], 'label': field['label'], 'version': row['version']}
                        for field in missing[:5]]
            next_steps = ['打开办理记录补齐对应材料', '核对原件和内容后再确认步骤']
        elif ready:
            answer = '目前没有发现未填写的必填或当前步骤所需材料；下一步可核对“' + ready[0]['title'] + '”。这不代表线下依据已经核实。'
            evidence = [step_ref(ready[0])]
            next_steps = ['打开办理记录查看本步要求', '核对实际依据后由你确认办理结果']
        elif blocked:
            answer = '目前没有发现未填写的必填或当前步骤所需材料；另有步骤待核对事项：' + blocked[0][1] + '。'
            evidence = [step_ref(blocked[0][0])]
            next_steps = ['打开办理记录查看该步骤要求']
        else:
            answer = '目前没有发现未填写的必填材料；这不代表线下依据已经核实。'
            next_steps = ['打开办理记录核对原件和待办步骤']
    elif focus == 'blockers':
        if stale:
            answer = '原业务记录已变化，旧的步骤确认需要重新核对。'
            evidence = [step_ref(steps[key]) for key in stale if key in steps][:5]
            next_steps = ['打开办理记录查看待重核步骤']
        elif data['status'] == 'paused':
            answer = '这条流程已暂停，不能继续确认步骤；请先核对暂停原因，再由你决定是否恢复。'
            next_steps = ['打开办理记录核对暂停原因', '如仍需办理，由你确认恢复流程']
        elif data['status'] == 'cancelled':
            answer = '这条流程已取消，不能继续办理；原办理历史仍可查看。'
            next_steps = ['打开办理记录核对取消原因']
        elif data['status'] == 'completed':
            answer = '系统记录显示这条流程已结案，不能直接继续原步骤；如有变化，先核对是否需要重新打开。'
            next_steps = ['打开办理记录核对结案依据']
        elif ready:
            answer = '这条流程当前可以继续核对“' + ready[0]['title'] + '”；后续步骤可能仍需等待前置事项。'
            evidence = [step_ref(ready[0])]
            next_steps = ['打开办理记录核对这一步']
        elif blocked:
            answer = '当前首先受阻的是“' + blocked[0][0]['title'] + '”：' + blocked[0][1]
            evidence = [step_ref(blocked[0][0])]
            next_steps = ['打开办理记录，按提示核对材料或前置步骤']
        else:
            answer = '当前没有找到待办步骤的阻断原因，请打开办理记录核对状态。'
            next_steps = ['打开办理记录查看历史和当前状态']
    else:
        if stale:
            answer = '先重新核对已变化的业务记录，旧的步骤确认不能直接沿用。'
            evidence = [step_ref(steps[key]) for key in stale if key in steps][:5]
            next_steps = ['打开办理记录查看待重核步骤']
        elif data['status'] == 'paused':
            answer = '这条流程已暂停。若还要办理，请先核对原因并恢复流程。'
            next_steps = ['打开办理记录，确认是否恢复']
        elif data['status'] == 'cancelled':
            answer = '这条流程已取消，不能继续办理；原办理历史仍可查看。'
            next_steps = ['打开办理记录查看取消原因']
        elif data['status'] == 'completed':
            answer = '系统记录显示已结案；如需继续处理，请先核对是否需要重新打开。'
            next_steps = ['打开办理记录核对结案依据']
        elif ready:
            answer = '下一步可核对“' + ready[0]['title'] + '”。' + (
                f' 另有 {len(ready)-1} 步也可并行办理。' if len(ready) > 1 else '')
            evidence = [step_ref(step) for step in ready[:5]]
            next_steps = ['打开办理记录查看本步要求', '核对实际依据后由你确认办理结果']
        elif blocked:
            answer = '目前还不能进入下一步，先处理“' + blocked[0][0]['title'] + '”：' + blocked[0][1]
            evidence = [step_ref(blocked[0][0])]
            next_steps = ['打开办理记录，按提示补齐或核对']
        elif pending:
            answer = '还有待办步骤，但当前无法确定适用路径；请先核对办理情况。'
            evidence = [step_ref(pending[0])]
            next_steps = ['打开办理记录选择办理情况']
        else:
            answer = '当前步骤已记录处理完毕，请核对原件与结果后由你确认是否结案。'
            next_steps = ['打开办理记录核对并结案']

    incident_check = row.get('incident_check') or {}
    unresolved_count = incident_check.get('unresolved_count', 0)
    if unresolved_count:
        warning = f'这条流程还有 {unresolved_count} 条异常未核实解决，不能结案或按有效结案资料交接。'
        if data['status'] == 'completed':
            answer = warning + '系统虽保留已结案状态，仍须核对异常和原办理依据，不能直接沿用旧结论。'
        elif not pending and focus != 'clarify':
            answer = warning + '步骤已记录处理不等于异常已经解决。'
        else:
            answer = warning + answer
        next_steps = ['打开办理记录的异常处理区，核对当前材料与原失败',
                      '由你核实实际处理结果并登记依据；登记重试不代表已执行业务'] + [
                          item for item in next_steps if '结案' not in item]
        evidence = [{'kind': 'workflow_incident', 'case_id': row['id'], 'id': item['id'],
                     'version': item['version'], 'label': '待核对异常'}
                    for item in incident_check.get('items', []) if item['needs_resolution_review']][:5] + evidence

    if policy and not policy.get('problems') and focus != 'clarify':
        for source in policy['sources'][:5]:
            if not source['applicable'] or source['problems']:continue
            cite = source['citation']
            evidence.append({'kind': 'hr_policy_clause', 'policy_id': cite['policy_id'],
                             'label': f"{cite['title']} · 第 {cite['revision']} 版 · 第 {cite['clause']} 条",
                             'citation': cite})
    return {'focus': focus, 'case': case_ref, 'answer': answer, 'evidence': evidence,
            'next_steps': next_steps, 'requires_human_confirmation': True, 'mutated': False}
