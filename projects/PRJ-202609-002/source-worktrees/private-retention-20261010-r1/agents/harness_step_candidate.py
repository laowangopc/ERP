"""A bounded saved model suggestion is data, never owner approval."""
import json
import re

from agents.harness_case_tools import bound_source
from core.store import Conflict

FORMAT = 'function-harness-step-proposal/1'
FIELDS = {'format', 'domain', 'case_id', 'case_version', 'source_token', 'step', 'reason'}


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('建议格式不完整，请重新向助手核对。')
        result[key] = value
    return result


def _nonfinite(value):
    raise ValueError('建议格式不完整，请重新向助手核对。')


def parse_candidate(turn, domain, case_id):
    raw = turn.get('answer')
    if (turn.get('status') != 'completed' or not isinstance(raw, str)
            or len(raw.encode('utf-8')) > 8192):
        raise ValueError('这轮答复不是可办理建议，请重新提问。')
    try:
        data = json.loads(raw, object_pairs_hook=_unique, parse_constant=_nonfinite)
    except (ValueError, RecursionError):
        raise ValueError('这轮答复不是明确步骤建议，请重新提问。') from None
    if (not isinstance(data, dict) or set(data) != FIELDS or data['format'] != FORMAT
            or data['domain'] != domain or data['case_id'] != case_id
            or type(data['case_version']) is not int or data['case_version'] < 1
            or data['case_version'] != turn.get('case_version')
            or not isinstance(data['source_token'], str) or not re.fullmatch('[a-f0-9]{64}', data['source_token'])
            or data['source_token'] != turn.get('source_token')
            or not isinstance(data['step'], str) or not re.fullmatch('[a-z][a-z0-9_]{0,39}', data['step'])
            or not isinstance(data['reason'], str) or not 2 <= len(data['reason'].strip()) <= 1000):
        raise ValueError('建议不属于本次事项或超出核对范围，请重新提问。')
    return data


def current_candidate(data, case, domain):
    if (data['case_id'] != case['id'] or data['case_version'] != case['version']
            or data['source_token'] != bound_source(domain, case)):
        raise Conflict('事项或关联依据已变化，请重新向助手核对并提出建议。')
    if case['data']['status'] != 'active' or data['step'] not in case['ready_steps']:
        raise Conflict('这一步当前不能办理，请到事项页核对材料和前置步骤。')


def preview_candidate(turn, domain, case, *, latest, active):
    try:
        data = parse_candidate(turn, domain, case['id'])
    except ValueError:
        return None
    step = next((s for s in case['data']['definition']['steps'] if s['key'] == data['step']), None)
    if step is None:
        return None
    current = True
    try:
        current_candidate(data, case, domain)
    except Conflict:
        current = False
    return {'step': data['step'], 'title': step['title'], 'reason': data['reason'],
            'can_propose': bool(latest and active and current), 'needs_recheck': not current}
