"""Bounded cycle evidence, not a full subscription account or company backup."""
from copy import deepcopy
from datetime import datetime
from pathlib import Path

from core.archive_bundle import ArchiveBundle, safe_id, suffix
from core.renewal_workflow_actions import ACTIONS, CODE
from core.store import Conflict, Missing
from core.workflows import timestamp


def capture_source(actions, binding, db):
    row, period = actions.source(binding, db)
    data, cycle = row['data'], period['renewal']
    prior = [{'number': item['number'], 'cycle_id': item['renewal']['id'],
              'result': deepcopy(item['renewal']['result'])}
             for item in data['periods'] if item['number'] < period['number']]
    refs = list(dict.fromkeys([*cycle['materials'], *(cycle.get('result') or {}).get('evidence_ids', []),
                              *[ref for item in prior for ref in item['result']['evidence_ids']]]))
    if not set(refs) <= set(data['originals']):
        raise Conflict('该轮或旧结果原件引用已与台账不一致，请检查原件后重新下载。')
    originals = [actions.renewals.files.read(row['id'], ref, db)[0] for ref in refs]
    order = actions.renewals.cycle_order(row['id'], cycle, db, through='result', refs=refs)
    history = deepcopy(order['history'])
    next_period = next((item for item in data['periods'] if item['number'] == period['number'] + 1), None)
    if next_period is None and data['period_no'] == period['number'] + 1:
        next_period = {'number': data['period_no'], **{key: data[key] for key in ('valid_from', 'valid_until', 'fee')}}
    elif next_period is not None:
        next_period = {key: next_period[key] for key in ('number', 'valid_from', 'valid_until', 'fee')}
    if next_period is not None and data['category'] == 'subscription' and data.get('subscription_changes'):
        next_period = actions.renewals.subscription_changes.period_before_changes(row, next_period, db)
    source = {'schema': 2, 'id': row['id'], 'kind': 'renewal', 'version': row['version'],
              'cycle_id': cycle['id'], 'period_no': period['number'],
              'record': {key: data[key] for key in ('code', 'category', 'title', 'provider', 'owner')},
              'period': period, 'history': history, 'chronology': order, 'prior_results': prior,
              'closure_source': {'next_period': next_period,
                  'record_stopped': data['status'] == 'stopped',
                  'same_cycle_pending': bool(data['pending'] and data['pending']['id'] == cycle['id']),
                  'open_accounts': sum(item['status'] in {'requested', 'active'} for item in data.get('accounts', []))
                      if (cycle.get('decision') or {}).get('value') == 'stop' else None}}
    return row, source, originals


def collect_cycle(actions, bundle, binding, relationship):
    store = actions.service.admin
    with store.connect() as db:
        row, source, originals = capture_source(actions, binding, db)
        prefix = 'renewal-cycles/' + safe_id(row['id']) + '/' + safe_id(binding['cycle_id']) + '/'
        bundle.json(prefix + 'record.json', source, 'selected-renewal-cycle', relationship=relationship)
        metadata, objects = [], [row['id']]
        for meta in originals:
            original = store.get(meta['id'], db)
            current_meta, raw = actions.renewals.files.read(row['id'], meta['id'], db)
            metadata.append({'id': original['id'], 'kind': original['kind'],
                             'version': original['version'], 'metadata': current_meta})
            bundle.add(prefix + 'originals/' + safe_id(meta['id']) + suffix(meta['filename']), raw,
                       'direct-renewal-cycle-original', id=meta['id'], owner_id=row['id'], filename=meta['filename'])
            bundle.guard(lambda ref=meta['id']: store.get(ref), original)
            objects.append(meta['id'])
        bundle.json(prefix + 'originals.json', {'owner_id': row['id'], 'originals': metadata},
                    'direct-renewal-cycle-original-metadata')
        placeholders = ','.join('?' for _ in objects)
        query = 'SELECT * FROM events WHERE object_id IN (' + placeholders + ') ORDER BY seq'
        events = [dict(event) for event in db.execute(query, objects)]
        bundle.json(prefix + 'audit.json', {'scope': 'selected-object-events-not-complete-global-chain',
                    'objects': objects, 'events': events}, 'selected-renewal-audit')
    bundle.sources.append({'domain': 'admin', 'kind': 'renewal', 'id': row['id'],
        'cycle_id': binding['cycle_id'], 'period_no': source['period_no'], 'version': row['version'],
        'relationship': relationship})
    bundle.guard(lambda: store.get(row['id']), row)
    # Never call another immediate transaction while the first connection is open.
    def selected_events():
        with store.connect() as connection:
            return [dict(event) for event in connection.execute(query, objects)]
    bundle.guard(selected_events, events)
    return source


README = '''# 续期指定周期流程材料包

保存本流程的六阶段核对、改选/退回/重办历史，以及指定办理周期和曾关联周期目前仍留存的直接准备材料、实际结果、旧结果比对依据及所选对象审计。新周期不会代替本流程指定的旧周期。
仅包含直接引用资料，不是公司全部台账、员工账号档案或全局审计备份；曾关联周期不代表现在已有效结案。相同内容的准备材料可以重新核对，但不能冒充本轮独立结果。上传、费用登记和本人决定不证明原件真伪、已付款或已通知服务商。
只读校验请使用可信工作台源码交付的 Verify-Renewal.py：python -I Verify-Renewal.py 材料包.zip。程序只读，不解压、不执行包内代码、不联网。PASS核对清单、字节、周期、先后顺序、独立内容及记录关系，不证明专业适用、授权或实际线下结果。未知包内程序不能自证可信。
此限定包不支持独立导入；恢复仍使用完整本地备份。资料变化后旧下载仍会保留，交接前须返回工作台重新核对并下载。请只交给有权接收的人。
'''


def archive_renewal_case(workflows, identifier):
    from core.workflow_archive import stable_export
    actions = workflows.business.renewal_workflows
    with workflows._lock():
        try:
            envelope = workflows.export_case(identifier)
            row, data = envelope['payload']['case'], envelope['payload']['case']['data']
            if (data['definition']['code'] != CODE or data['status'] != 'completed'
                    or not row.get('business_check', {}).get('closed_current')):
                raise Conflict('续期核对流程尚未有效结案，请核对指定周期各阶段后再下载。')
            bundle = ArchiveBundle()
            bundle.json('workflow/record.json', envelope, 'workflow-record')
            current = collect_cycle(actions, bundle, data['binding'], 'current-binding')
            previous = {}
            for event in data['history']:
                old = event.get('previous')
                if event['action'] == 'binding.updated' and isinstance(old, dict) and old.get('kind') == 'renewal':
                    if (old['id'], old['cycle_id']) != (data['binding']['id'], data['binding']['cycle_id']):
                        previous[(old['id'], old['cycle_id'])] = old
            for old in previous.values():
                collect_cycle(actions, bundle, old, 'previous-binding-currently-retained-not-approval')
            bundle.add('README.md', README.encode('utf-8'), 'instructions')
            bundle.add('Verify-Renewal.py', Path(__file__).with_name('renewal_archive_verify.py').read_bytes(),
                       'trusted-source-readonly-verification-tool')
            bundle.guard(lambda: stable_export(workflows.export_case(identifier)), stable_export(envelope))
            return bundle.finish(format='function-admin-renewal-workflow-archive/1', domain='admin', mode=workflows.mode,
                workflow={'id': identifier, 'version': row['version'], 'status': data['status']},
                business={'id': current['id'], 'kind': 'renewal', 'cycle_id': current['cycle_id'],
                    'period_no': current['period_no'], 'version': current['version'],
                    'workflow_binding': data['binding'], 'fingerprint': row['business_check']['fingerprint']},
                scope='linked-renewal-cycle-and-previous-direct-evidence', closed_at_export=True,
                professional_approval_verified=False, source_authenticity_verified=False)
        except (Missing, KeyError, TypeError, ValueError, ArithmeticError, OSError) as exc:
            if isinstance(exc, Conflict):
                raise
            raise Conflict('指定周期或曾关联周期资料暂不能核对，请保留历史并检查原件后重试。') from None
