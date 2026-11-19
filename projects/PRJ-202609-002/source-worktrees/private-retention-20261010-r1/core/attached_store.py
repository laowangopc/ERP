"""Same-host SQLite transaction participant; never accepts caller-controlled paths.

Workflow and domain commits share a super-journal (rollback-journal mode only).
All attached files must already exist on the same local volume as the coordinator.
Domain identity and mode are verified before any reads or writes.
"""
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from core.store import Store, Conflict, encoded, is_postgres_store


class AttachedStore:
    def __init__(self, db, store):
        if store.domain not in {'erp', 'people', 'admin', 'finance', 'legal'}:
            raise ValueError('unsupported participant')
        namespace=getattr(store,'namespace','records')
        if namespace!=('cashbook' if store.domain=='finance' else 'records'):
            raise ValueError('unsupported participant namespace')
        alias = 'business_' + store.domain
        self.db, self.store, self.alias = db, store, alias
        databases = {r[1]: r[2] for r in db.execute('PRAGMA database_list')}
        main = Path(databases['main'])
        path = store.path.absolute()
        if not is_postgres_store(path) and (not path.is_file() or path.stat().st_nlink != 1 or path.drive.lower() != main.drive.lower()):
            raise Conflict('业务资料保存位置不符合要求，请检查本机部署。')
        for part in (path, *path.parents):
            if part.is_symlink() or (hasattr(part, 'is_junction') and part.is_junction()):
                raise Conflict('业务资料位置已改变，请检查部署后再办理。')
        if alias not in databases:
            db.execute(f'ATTACH DATABASE ? AS {alias}', (str(path),))
        elif Path(databases[alias]).resolve() != path.resolve():
            raise Conflict('业务资料关联不一致，请检查部署。')
        for schema in ('main', alias):
            if db.execute(f'PRAGMA {schema}.journal_mode').fetchone()[0] not in {'delete', 'truncate', 'persist'} or db.execute(f'PRAGMA {schema}.synchronous').fetchone()[0] < 2:
                raise Conflict('业务保存设置不支持完整提交，请先检查部署。')
        identity = store.domain + (':production' if store.mode == 'production' else '')+(':cashbook' if namespace=='cashbook' else '')
        rows = db.execute(f'SELECT domain FROM {alias}.identity').fetchall()
        if len(rows) != 1 or rows[0][0] != identity:
            raise Conflict('业务资料类型不匹配，请切换到正确工作区。')

    def get(self, object_id):
        return Store.row(self.db.execute(f'SELECT * FROM {self.alias}.records WHERE id=?', (object_id,)).fetchone())

    def change(self, row, data, action):
        version = row['version'] + 1
        changed = self.db.execute(f'UPDATE {self.alias}.records SET version=?,data=? WHERE id=? AND version=?',
            (version, encoded(data), row['id'], row['version'])).rowcount
        if changed != 1:
            raise Conflict('业务记录已改变，请重新核对后办理。')
        self.event(row['id'], action, version)
        return self.get(row['id'])

    def insert(self, object_id, kind, data, *, dedupe=None):
        """Insert a native participant record in the coordinator's transaction."""
        self.db.execute(f'INSERT INTO {self.alias}.records VALUES(?,?,?,?,?)',
                        (object_id, kind, 1, encoded(data), dedupe))
        self.event(object_id, 'created', 1)
        return self.get(object_id)

    def event(self, object_id, action, version):
        last = self.db.execute(f'SELECT digest FROM {self.alias}.events ORDER BY seq DESC LIMIT 1').fetchone()
        previous = last[0] if last else '0' * 64
        at = datetime.now(timezone.utc).isoformat()
        digest = sha256(encoded([self.store.domain, object_id, action, version, at, previous]).encode()).hexdigest()
        self.db.execute(f'INSERT INTO {self.alias}.events(object_id,action,version,at,previous,digest) VALUES(?,?,?,?,?,?)',
            (object_id, action, version, at, previous, digest))
