"""Bounded non-following inbox traversal; durable idempotency belongs to intake."""
import os
from pathlib import Path
import stat

from finance_receipts.runtime.roots import validate_root


class InboxScanner:
    def __init__(self, intake, *, batch_size=64):
        if type(batch_size) is not int or not 1 <= batch_size <= 1024:
            raise ValueError("invalid scanner batch size")
        self.intake, self.batch_size = intake, batch_size
        self._observed = {}
        self.last_error = None

    def scan_once(self):
        processed = 0
        present = set()
        self.last_error = None
        directories = [(self.intake.inbox, 0)]
        examined = 0
        complete = True
        while directories:
            directory, depth = directories.pop()
            validate_root(directory)
            with os.scandir(directory) as entries:
                for entry in entries:
                    examined += 1
                    if examined > 10000:
                        complete = False
                        break
                    try:
                        # Windows DirEntry.stat can omit link-count metadata.
                        metadata = os.lstat(entry.path)
                        if getattr(metadata, "st_file_attributes", 0) & 0x400 or stat.S_ISLNK(metadata.st_mode):
                            continue
                        if stat.S_ISDIR(metadata.st_mode):
                            if depth < 8:
                                directories.append((Path(entry.path), depth + 1))
                            continue
                        if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
                            continue
                        source = Path(entry.path)
                        relative = source.relative_to(self.intake.inbox).as_posix()
                        present.add(relative)
                        signature = (metadata.st_dev, metadata.st_ino, metadata.st_size, metadata.st_mtime_ns)
                        if self._observed.get(relative) == signature or processed >= self.batch_size:
                            continue
                        self.intake.accept(source)
                        self._observed[relative] = signature
                        processed += 1
                    except (OSError, RuntimeError, ValueError):
                        self.last_error = "intake_unavailable"
            if not complete:
                self.last_error = "inbox_entry_limit"
                break
        if complete:
            self._observed = {name: value for name, value in self._observed.items() if name in present}
        return processed
