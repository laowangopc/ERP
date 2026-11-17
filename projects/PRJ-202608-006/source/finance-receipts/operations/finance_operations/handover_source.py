"""Read-only native handover adapter; no migrations, provider calls or commands.

One read transaction binds native rows and BLOBs. Filesystem evidence is verified
by the original PackageService. This is observation, not a cross-service commit.
"""
from contextlib import contextmanager
from pathlib import Path
import sqlite3
from uuid import UUID, uuid4
from fastapi import APIRouter
from core.purchase_sources import PurchaseSources
from core.store import Conflict, Missing, encoded
from .service import digest


class HandoverSource:
    def __init__(self, root):
        self.root = Path(root).absolute()
        self.path = self.root / 'finance_receipts.sqlite3'

    @staticmethod
    def native_id(identifier):
        if not isinstance(identifier, str) or not identifier.startswith('handover:'):
            raise Missing('请选择月度财务交接记录。')
        value = identifier.removeprefix('handover:')
        try:
            if str(UUID(value)) == value: return value
        except ValueError:
            pass
        raise Missing('没有找到月度交接，请返回财务页重新选择。')

    @contextmanager
    def open(self):
        from sqlalchemy import create_engine
        from sqlalchemy.exc import SQLAlchemyError
        from sqlalchemy.pool import NullPool
        from finance_receipts.archive.package import PackageService
        from finance_receipts.archive.handover import HandoverService
        engine = None
        try:
            PurchaseSources.ordinary(self.path)
            engine = create_engine('sqlite://', poolclass=NullPool,
                creator=lambda: sqlite3.connect(self.path.as_uri() + '?mode=ro', uri=True, timeout=3))
            with engine.connect() as connection:
                connection.exec_driver_sql('PRAGMA query_only=ON')
                connection.exec_driver_sql('BEGIN')
                # Native preview rolls back its Session. An outer SAVEPOINT makes
                # each nested Session own only its own savepoint, not our snapshot.
                connection.begin_nested()
                try:
                    yield HandoverService(PackageService(connection, self.root))
                finally:
                    connection.rollback()
        except (OSError, sqlite3.Error, SQLAlchemyError) as exc:
            raise Conflict('月度交接暂不可读取，请检查财务工作台和资料恢复情况后重试。') from exc
        finally:
            if engine is not None: engine.dispose()

    def subjects(self):
        if not self.path.exists(): return []
        with self.open() as service:
            if not service.engine.exec_driver_sql("SELECT 1 FROM sqlite_master WHERE type='table' AND name='monthly_handovers'").first():
                # Existing older finance installations have no handovers yet.
                # Listing must not migrate them or break unrelated cashbook work.
                return []
            return [{'id': 'handover:' + r['id'], 'kind': 'handover', 'label': r['period'] + ' · ' + r['recipient'],
                     'code': r['period'], 'status_label': r['state_label']} for r in service.listing()]

    def source(self, identifier):
        native_id = self.native_id(identifier)
        try:
            with self.open() as service:
                record = service.detail(native_id)
                problems = []
                # All historical support and issued packages remain part of the
                # evidence chain, including receive/accept files not in sent.files.
                for meta in record['files'] + [r['package_file'] for r in record['rounds']]:
                    try:
                        raw, name, checksum = service.file(native_id, meta['id'])
                        if (checksum, len(raw), name) != (meta['sha256'], meta['byte_size'], meta['filename']):
                            raise ValueError('metadata mismatch')
                    except (ValueError, LookupError):
                        problems.append('交接原件或历史月包无法核对，请检查财务原记录后重新办理。')
                        break
                if record['rounds'] and not record['current']:
                    problems.append('本月票据或已交付月包已变化，请回财务页核对并重新交付。')
                row = {'id': identifier, 'kind': 'handover', 'version': record['version'], 'data': {
                    'facts': {'title': record['period'] + ' · ' + record['recipient'], 'code': record['period']},
                    'status': record['state'], 'native': record}}
                check = {'handover': row, 'problems': problems, 'fingerprint': digest([record, problems]),
                         'closed_current': record['state'] == 'accepted' and record['current'] and not problems}
                return row, check
        except LookupError as exc:
            raise Missing('没有找到月度交接，请核对原记录或重新关联。') from exc
        except (KeyError, TypeError) as exc:
            raise Conflict('月度交接内容无法核对，请联系维护人员检查原记录。') from exc

    @staticmethod
    def stage(action, row, check):
        record = row['data']['native']
        if check['problems']: raise Conflict(check['problems'][0])
        if not record['rounds'] or not record['current']:
            raise Conflict('请先在财务页生成本月交付包，并登记实际交付结果。')
        last = record['rounds'][-1]
        if record['state'] == 'returned': raise Conflict('交接已退回，请答复补件并再次交付后重新核对。')
        identity = {'period': record['period'], 'round': last['number'], 'recipient': record['recipient']}
        if action == 'finance.handover_review':
            return {**identity, 'package': last['package_file'], 'manifest_sha256': last['manifest_sha256']}
        if action == 'finance.handover_delivery': return {**identity, 'sent': last['sent']}
        if not last.get('receive') or not last['receive'].get('file_ids'):
            raise Conflict('请先在财务交接页登记本次实际签收，并附回执依据。')
        if action == 'finance.handover_receive': return {**identity, 'receive': last['receive']}
        unanswered = [i for i in record['issues'] if not i.get('closed_at') and
                      (not i['answers'] or last['answers'].get(i['id']) != i['answers'][-1])]
        if unanswered: raise Conflict('仍有退回问题未随本次交付答复，请补齐后重新交付。')
        if action == 'finance.handover_supplements':
            # Final acceptance only adds closed_at; it must not stale a correct
            # supplement checkpoint recorded before that final acceptance.
            return {**identity, 'answers': last['answers'], 'issues': [
                {k: v for k, v in issue.items() if k != 'closed_at'} for issue in record['issues']]}
        if action != 'finance.handover_accept': raise Conflict('此步骤不属于月度交接。')
        if not check['closed_current'] or not last.get('accept', {}).get('file_ids'):
            raise Conflict('请先在财务交接页登记最终接收，并保留接收依据。')
        return {**identity, 'accept': last['accept'], 'closed_issues': record['issues']}

    def collect(self, bundle, binding, relationship='current-binding'):
        identifier = binding['id']; native_id = self.native_id(identifier)
        row, before = self.source(identifier)
        with self.open() as service:
            record = service.detail(native_id)
            if record != row['data']['native']: raise Conflict('交接记录已变化，请刷新后重新下载。')
            folder = 'handovers/' + native_id
            bundle.json(folder + '/record.json', record, 'handover-record', relationship=relationship)
            for meta in record['files'] + [r['package_file'] for r in record['rounds']]:
                raw, filename, checksum = service.file(native_id, meta['id'])
                if checksum != meta['sha256'] or len(raw) != meta['byte_size']:
                    raise Conflict('历史交接原件不一致，请检查原记录。')
                bundle.add(folder + '/files/' + meta['id'] + ('.zip' if meta['purpose'] == 'package' else '.bin'),
                           raw, 'handover-' + meta['purpose'], filename=filename, source_id=native_id)
        bundle.guard(lambda: self.source(identifier)[1], before)


class HandoverFollowup:
    domain = 'finance'
    reminder_kind = 'handover_reminder'
    reminder_source_type = 'handover'

    def __init__(self, finance):
        self.finance, self.store, self.lock, self.today = finance, finance.store, finance.lock, finance.today
        self.source = HandoverSource(self.store.root.parent)
        self.router = APIRouter(prefix='/handovers')
        self.router.add_api_route('', self.source.subjects, methods=['GET'])

        @self.router.get('/{identifier}')
        def detail(identifier: str): return self.source.source(identifier)[1]

    def _insert(self, db, kind, data, dedupe=None):
        identifier = str(uuid4())
        db.execute('INSERT INTO records VALUES(?,?,?,?,?)', (identifier, kind, 1, encoded(data), dedupe))
        self.store.event(db, identifier, 'created', 1)
        return self.store.get(identifier, db)

    def _replace(self, db, row, data, action): self.finance.replace(db, row, data, action)

    def reminder_sources(self, db):
        result = []
        for subject in self.source.subjects():
            row, check = self.source.source(subject['id']); n = row['data']['native']
            day = (n['rounds'][-1]['sent']['occurred_on'] if n['rounds'] else n['history'][0]['at'][:10])
            result.append({'id': row['id'], 'data': {'title': row['data']['facts']['title'], 'status': 'active', 'history': [],
                'definition': {'steps': [{'key': 'handover', 'title': '复核月度交接依据' if check['problems'] else n['state_label']}]},
                'steps': {'handover': {'due': day, 'notify_on': self.today().isoformat(), 'history': [],
                    'status': 'done' if check['closed_current'] else 'pending', 'cycle': check['fingerprint']}}}})
        return result
