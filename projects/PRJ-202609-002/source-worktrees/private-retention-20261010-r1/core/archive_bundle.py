"""Bounded in-memory evidence packages; never extract or trust caller paths."""
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
from pathlib import PurePosixPath
from uuid import UUID, uuid4
from zipfile import ZipFile, ZIP_DEFLATED
from core.store import Conflict, Missing, encoded

MAX_ARCHIVE_BYTES = 256 * 1024 * 1024
MAX_ARCHIVE_FILES = 5000
MAX_ARCHIVE_RECORDS = 500


def safe_id(value):
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        raise Conflict('关联资料编号无法核对，请检查原记录后重新下载。') from None


def suffix(filename):
    value = PurePosixPath(filename).suffix.lower()
    return value if value in {'.txt', '.csv', '.pdf', '.docx', '.png', '.jpg', '.jpeg', '.webp'} else '.bin'


def without_bytes(value):
    if isinstance(value, dict):
        return {k: without_bytes(v) for k, v in value.items() if k != 'content_base64'}
    if isinstance(value, list):
        return [without_bytes(v) for v in value]
    return value


class ArchiveBundle:
    def __init__(self):
        self.files, self.index, self.sources, self.checks = {}, {}, [], []
        self.total = 0
        self.created_at = datetime.now(timezone.utc).isoformat()
        self.identifier = str(uuid4())

    def add(self, name, raw, role, **metadata):
        if (not name or name == 'manifest.json' or PurePosixPath(name).is_absolute()
                or any(p in {'', '.', '..'} for p in name.split('/')) or '\\' in name or ':' in name):
            raise Conflict('归档文件名称无法核对，请联系维护人员检查。')
        if name in self.files:
            if raw != self.files[name]:
                raise Conflict('同一原件出现不同内容，请重新核对后下载。')
            return
        if len(self.files) >= MAX_ARCHIVE_FILES or self.total + len(raw) > MAX_ARCHIVE_BYTES:
            raise Conflict('关联材料超过单包容量，请保留原件并联系维护人员分包归档。')
        self.total += len(raw)
        self.files[name] = raw
        self.index[name] = {**metadata, 'role': role, 'size': len(raw), 'sha256': sha256(raw).hexdigest()}

    def json(self, name, value, role, **metadata):
        self.add(name, encoded(value).encode('utf-8'), role, **metadata)

    def guard(self, read, value):
        self.checks.append((read, sha256(encoded(value).encode('utf-8')).hexdigest()))

    def verify(self):
        for read, expected in self.checks:
            try:
                current = sha256(encoded(read()).encode('utf-8')).hexdigest()
            except (Missing, Conflict, OSError, ValueError):
                raise Conflict('关联资料在归档时无法核对，请检查原记录后重新下载。') from None
            if current != expected:
                raise Conflict('关联资料在归档时发生变化，请刷新核对后重新下载。')

    def finish(self, **metadata):
        self.verify()
        manifest = {**metadata, 'archive_id': self.identifier, 'created_at': self.created_at,
                    'files': self.index, 'sources': self.sources}
        output = BytesIO()
        with ZipFile(output, 'w', compression=ZIP_DEFLATED) as package:
            for name, raw in self.files.items():
                package.writestr(name, raw)
            package.writestr('manifest.json', encoded(manifest).encode('utf-8'))
        return output.getvalue()
