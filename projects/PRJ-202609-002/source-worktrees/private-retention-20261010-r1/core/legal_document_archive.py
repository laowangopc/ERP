"""A selected document chain and direct signed originals, not fulfillment closeout."""
import base64
from copy import deepcopy
import json
from pathlib import Path
import sqlite3

from core.archive_bundle import ArchiveBundle, MAX_ARCHIVE_RECORDS, safe_id, suffix, without_bytes
from core.legal_contract_links import base_identifier, source_valid
from core.store import Conflict, Missing


README = '''# 合同文稿与签署文件材料

本包保存指定合同及其登记的前版、原合同正文与源文件、定稿/撤回/签署文件核对历史、直接引用的签署原件及所选对象的审计和操作缓存。未用于该链的履约原件不打包，不扩展下载其他公司的台账。
本人定稿、线下签署登记、已签文件对应核对是不同事实。材料可在履约尚未办结时下载，下载不代表履约办结、付款、专业核准、签名真伪、授权或法律效力。关联用印仅保留签署记录引用，本包不独立鉴定其真实性与授权。
当前定稿同时保留当时条款审阅的完整核对依据。审阅意见改变后请重新核对定稿与已签文件；旧核对历史仍保留，不表示当前有效。没有记录风险依据的旧定稿须由本人重新核对。
请使用可信工作台源码交付的 Verify-Contract-Documents.py：python -I -S Verify-Contract-Documents.py 材料.zip。校验程序只使用标准库，只读 ZIP，不解压、不联网、不执行包内程序。未知来源的包内程序不能自证可信。
PASS 表示封闭成员、文件字节、所选记录、版本/原件关系与留存操作证据相符，不证明材料来源真实或全部全局审计完整。所有哈希都不是电子签名。交接前应回到工作台重新核对当前资料并下载；旧包不自动更新。
这不是完整备份或导入文件。冷恢复使用工作台完整备份，不把本材料包当数据库恢复源。只交给有权接收合同材料的人。
'''


def selected_references(row):
    data = row['data']
    refs = list((data.get('execution') or {}).get('evidence', []))
    for entry in data.get('execution_history', []):
        refs.extend(entry.get('evidence', []))
        refs.extend((entry.get('previous') or {}).get('evidence', []))
    for entry in (data.get('document_versions') or {}).get('history', []):
        refs.extend(entry.get('signed_originals', []))
    refs = list(dict.fromkeys(refs))
    if not set(refs) <= set(data.get('originals', [])):
        raise Conflict('签署文件引用与合同原件清单不一致，请保留历史并核对原件。')
    return refs


def archive_documents(documents, identifier, *, historical=False):
    store, milestones = documents.store, documents.milestones
    with milestones.lock:
        try:
            bundle = ArchiveBundle()
            rows, selected_events = [], []
            with store.connect() as db:
                primary = milestones.contract(identifier, db)
                state = documents.state(primary, db)
                if not historical and not state['package_available']:
                    raise Conflict('请先确认当前定稿并逐页核对已签文件，再下载文稿版本材料。')
                pending, retained, edges = [identifier], {}, {}
                while pending:
                    selected = safe_id(pending.pop())
                    if selected in retained:
                        continue
                    if len(retained) >= MAX_ARCHIVE_RECORDS:
                        raise Conflict('合同关联较多，请保留原件并联系维护人员分包核对。')
                    row = milestones.contract(selected, db)
                    source_valid(row)
                    milestones.source(row)
                    documents.ledger(row)
                    retained[selected] = row
                    links = [value for value in (row['data'].get('previous_id'), base_identifier(row['data'])) if value]
                    edges[selected] = links
                    pending.extend(links)
                # Repeated references are allowed; cycles are not a version chain.
                def visit(node, active, done):
                    if node in active:
                        raise Conflict('合同版本或原合同关联形成循环，请保留原件并核对记录。')
                    if node in done:
                        return
                    for target in edges[node]:
                        visit(target, active | {node}, done)
                    done.add(node)
                visit(identifier, set(), set())
                for selected, row in sorted(retained.items()):
                    prefix = 'contracts/' + selected + '/'
                    bundle.json(prefix + 'record.json', without_bytes(row), 'contract-document-record')
                    bundle.add(prefix + 'source.txt', row['data']['source'].encode('utf-8'), 'complete-contract-text', owner_id=selected)
                    doc = row['data'].get('source_document')
                    if doc:
                        bundle.add(prefix + 'source-original' + suffix(doc['filename']),
                            base64.b64decode(doc['content_base64'], validate=True), 'source-contract-original',
                            owner_id=selected, filename=doc['filename'])
                    refs, originals = selected_references(row), []
                    for ref in refs:
                        meta, raw = documents.evidence.read(selected, ref, db)
                        original = store.get(ref, db)
                        originals.append({'id': ref, 'kind': original['kind'], 'version': original['version'], 'metadata': meta})
                        bundle.add(prefix + 'originals/' + safe_id(ref) + suffix(meta['filename']), raw,
                            'direct-signature-original', id=ref, owner_id=selected, filename=meta['filename'])
                        bundle.guard(lambda ref=ref: store.get(ref), original)
                    bundle.json(prefix + 'originals.json', {'owner_id': selected, 'originals': originals}, 'direct-original-metadata')
                    objects = [selected, *refs]
                    query = 'SELECT * FROM events WHERE object_id IN (' + ','.join('?' for _ in objects) + ') ORDER BY seq'
                    events = [dict(event) for event in db.execute(query, objects)]
                    commands = []
                    for raw_command in db.execute("SELECT * FROM commands WHERE json_extract(result,'$.id')=? ORDER BY key", (selected,)):
                        command = dict(raw_command)
                        command['result'] = without_bytes(json.loads(command['result']))
                        commands.append(command)
                    bundle.json(prefix + 'proof.json', {'scope': 'selected-object-events-not-complete-global-chain',
                        'objects': objects, 'events': events, 'commands': commands}, 'retained-document-commit-proof')
                    rows.append(row)
                    selected_events.append((query, objects, events, selected, commands))
                    bundle.sources.append({'domain': 'legal', 'kind': 'contract', 'id': selected,
                        'version': row['version'], 'relationship': ('selected-historical-contract' if historical else 'selected-current-contract') if selected == identifier else 'direct-retained-previous-or-base'})
                    bundle.guard(lambda selected=selected: store.get(selected), row)
            # Guards open separate transactions only after the capture transaction ends.
            for query, objects, events, selected, commands in selected_events:
                def read_events(query=query, objects=objects):
                    with store.connect() as db:
                        return [dict(event) for event in db.execute(query, objects)]
                def read_commands(selected=selected):
                    with store.connect() as db:
                        return [{'key': item['key'], 'fingerprint': item['fingerprint'],
                            'result': without_bytes(json.loads(item['result']))}
                            for item in db.execute("SELECT * FROM commands WHERE json_extract(result,'$.id')=? ORDER BY key", (selected,))]
                bundle.guard(read_events, events)
                bundle.guard(read_commands, commands)
            instructions = ('# 曾关联文稿的历史资料\n\n仅用于核对流程改绑历史，不表示当前有效、已经定稿或签署。不能作为当前文稿材料使用。\n\n' if historical else '') + README
            bundle.add('README.md', instructions.encode('utf-8'), 'instructions')
            bundle.add('Verify-Contract-Documents.py', Path(__file__).with_name('legal_document_archive_verify.py').read_bytes(),
                       'trusted-source-readonly-verification-tool')
            raw = bundle.finish(format='function-legal-document-history/1' if historical else 'function-legal-document-archive/1', domain='legal', mode=store.mode,
                contract={'id': identifier, 'version': primary['version'], 'status': primary['data']['status']},
                scope='selected-contract-document-chain-and-direct-signature-originals',
                document_current_at_export=not historical, fulfillment_closed_verified=False,
                professional_approval_verified=False, source_authenticity_verified=False)
            from core.legal_document_archive_verify import verify_bytes
            verify_bytes(raw, historical=historical)
            return raw
        except (Missing, ValueError, TypeError, KeyError, AttributeError, OSError, sqlite3.Error) as error:
            if isinstance(error, Conflict):
                raise
            raise Conflict('文稿、签署原件或操作记录暂不能完整核对，请保留资料并检查记录后重新下载。') from None
