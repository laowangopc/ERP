"""Bounded payroll archive with historical inputs and direct time/policy evidence."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from core.archive_bundle import ArchiveBundle, safe_id, suffix
from core.record_evidence import unpack_original
from core.store import Conflict, Missing, encoded
from .payroll_archive_verify import FORMAT, PayrollIntegrity, walk


README = '''# 工资资料完整归档包

这是本人填写的工资输入与独立结算表的核对记录，不是工资计算规则、银行支付或专业审批。包含批次、操作摘录、准备/结算/重开旧周期、工资原件及相关人事事项的来源快照、事项材料和已引用的制度原件。不包含全员工人事档案或无关公司台账。

manifest.json 列出文件大小、SHA-256、用途和归属。可以用可信交付来源取得的 Python 标准库校验程序检查：python Verify-Archive.py "工资资料包.zip"。校验不解压、不改文件、不联网。来源不明包内自带的程序和哈希不构成信任；请另行核对可信渠道的整包摘要。

PASS 只代表包内限定完整性及收入/扣款/独立结算表的算术和关联一致，不证明制度适用、工资资格、资料真伪、签收权限或工资已实际发放。历史错误结算记录仍保留，不拿历史记录作为当前结果。导出后来源变化不会撤回旧包，使用前应回工作台核对当前版本并重新下载。

包含人事与薪酬资料，仅交给有权接收的人，在安全位置保存。
'''


def sources_in(data):
    sources = {}
    for item in walk(data):
        if isinstance(item, dict) and {'period', 'cutoff_on', 'employees', 'time_items', 'fingerprint'} <= set(item):
            prior = sources.get(item['fingerprint'])
            if prior is not None and prior != item:
                raise Conflict('历史来源摘要与记录不相符，请保留记录并重新核对。')
            sources[item['fingerprint']] = item
    return sources


def pack_payload(envelope, extra_originals=(), *, mode='synthetic-only'):
    payload = envelope['payload']
    if payload['format'] != 'people-payroll-preparation/1' or payload['domain'] != 'people':
        raise Conflict('导出记录不属于工资资料域。')
    if sha256(encoded(payload).encode('utf-8')).hexdigest() != envelope['sha256']:
        raise Conflict('工资资料导出摘要与记录不相符。')
    row, check = payload['record'], payload['current_check']
    if (row['data']['status'] != 'archived' or check['needs_recheck'] or check['source_stale']
            or check['problems'] or check['differences']
            or payload['payment_verified'] is not False or payload['professional_approval_verified'] is not False):
        raise Conflict('本批尚未有效留档，请先核对来源、独立结算表和留档结果。')
    bundle = ArchiveBundle()
    batch_id = safe_id(row['id'])
    prefix = 'payroll/' + batch_id + '/'
    bundle.json(prefix + 'record.json', row, 'payroll-record')
    bundle.json(prefix + 'events.json', payload['events'], 'payroll-audit')
    bundle.json(prefix + 'current-check.json', check, 'current-payroll-check')
    bundle.sources.append({'domain': 'people', 'kind': row['kind'], 'id': batch_id,
                           'version': row['version'], 'relationship': 'archived-payroll-batch'})
    for fingerprint, source in sources_in(row['data']).items():
        bundle.json('sources/' + fingerprint + '.json', source, 'retained-payroll-source')
        for item in source['time_items']:
            time = item['record']
            bundle.json('sources/time/' + safe_id(time['id']) + '/' + str(time['version']) + '.json',
                        time, 'retained-time-version')
            bundle.sources.append({'domain': 'people', 'kind': time['kind'], 'id': time['id'],
                                   'version': time['version'], 'relationship': 'historical-time-reference',
                                   'source_fingerprint': fingerprint})
    original_ids = set()
    for original in [*payload['originals'], *extra_originals]:
        owner, kind = original['data']['owner_id'], original['kind']
        allowed = {'payroll_preparation_original', 'time_request_original', 'hr_policy_original'}
        if kind not in allowed:
            raise Conflict('包内原件不属于工资或关联人事材料。')
        meta, raw = unpack_original(original, owner, kind)
        if original['id'] in original_ids:
            prior = next(item for item in bundle.index.values() if item.get('id') == original['id'])
            if any(prior.get(key) != meta.get(key) for key in ('owner_id', 'size', 'sha256', 'filename', 'mime')) or prior['kind'] != kind:
                raise Conflict('同一原件的历史引用不相符，请重新核对。')
            continue
        original_ids.add(original['id'])
        if kind == 'payroll_preparation_original':
            original_prefix = 'payroll/' + safe_id(owner) + '/originals/'
        elif kind == 'time_request_original':
            original_prefix = 'sources/time/' + safe_id(owner) + '/originals/'
        else:
            original_prefix = 'sources/policy/' + safe_id(owner) + '/originals/'
        bundle.add(original_prefix + safe_id(original['id']) + suffix(meta['filename']), raw, 'source-original',
                   **{key: meta[key] for key in ('id', 'owner_id', 'filename', 'mime')}, kind=kind)
    bundle.add('README.md', README.encode('utf-8'), 'instructions')
    bundle.add('Verify-Archive.py', Path(__file__).with_name('payroll_archive_verify.py').read_bytes(), 'offline-verifier')
    raw = bundle.finish(format=FORMAT, domain='people', mode=mode, batch_id=batch_id, version=row['version'],
                        period=row['data']['period'], closed_at_export=True,
                        payment_verified=False, professional_approval_verified=False,
                        scope='payroll-cycles-and-direct-time-policy-evidence')
    try:
        with ZipFile(BytesIO(raw)) as package:
            import json
            PayrollIntegrity(package, json.loads(package.read('manifest.json'))).check()
    except (ValueError, KeyError, TypeError, ArithmeticError) as error:
        raise Conflict('本批或历史关联资料完整性待核对，请保留记录并联系维护人员。') from error
    return raw


def archive_payroll(payroll, batch_id):
    with payroll.lock, payroll.store.connect() as db:
        row = payroll.get(batch_id, db)
        originals = []
        for ref in row['data']['originals']:
            payroll.files.read(batch_id, ref, db)
            originals.append(payroll.store.get(ref, db))
        extra = {}
        try:
            for source in sources_in(row['data']).values():
                for item in source['time_items']:
                    time = item['record']
                    for ref in time['data'].get('originals', []):
                        payroll.service.time_requests.files.read(time['id'], ref, db)
                        extra[ref] = payroll.store.get(ref, db)
                    policies = payroll.service.time_requests.policy_evidence.snapshot(time, db)
                    for original in policies['originals']:
                        extra[original['id']] = original
        except (Missing, KeyError, TypeError) as error:
            raise Conflict('历史人事事项或制度依据无法完整读取，请保留记录并核对原件。') from error
        payload = {'format': 'people-payroll-preparation/1', 'domain': 'people', 'record': row,
                   'current_check': payroll.inspect(row, db), 'originals': originals,
                   'events': [dict(item) for item in db.execute(
                       'SELECT * FROM events WHERE object_id=? ORDER BY seq', (batch_id,))],
                   'payment_verified': False, 'professional_approval_verified': False}
        return pack_payload({'payload': payload, 'sha256': sha256(encoded(payload).encode('utf-8')).hexdigest()},
                            list(extra.values()), mode=payroll.store.mode)
