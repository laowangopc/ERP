"""In-process backup barrier; the caller retains the runtime single-writer lock.

An activity is one complete scanner/worker tick, never an individual SQL statement.
A pending backup refuses new activities and lets the current activity finish before
calling the existing backup service. No database lock is acquired while waiting.
"""
from contextlib import contextmanager
import math
from threading import Condition, get_ident
import time


class BackupCoordinationError(RuntimeError):
    pass


class BackupCoordinator:
    def __init__(self):
        self._condition = Condition()
        self._active_owner = None
        self._backup_pending = False

    @property
    def backup_pending(self) -> bool:
        with self._condition:
            return self._backup_pending

    @contextmanager
    def activity(self):
        owner = get_ident()
        entered = False
        with self._condition:
            if self._active_owner == owner:
                raise BackupCoordinationError("runtime activity cannot be nested")
            while self._active_owner is not None and not self._backup_pending:
                self._condition.wait()
            if not self._backup_pending:
                self._active_owner = owner
                entered = True
        try:
            yield entered
        finally:
            if entered:
                with self._condition:
                    self._active_owner = None
                    self._condition.notify_all()

    def backup_all(self, service, *, timeout_seconds: float = 30):
        if (type(timeout_seconds) not in {int, float} or not math.isfinite(timeout_seconds)
                or not 0 < timeout_seconds <= 3600):
            raise ValueError("backup wait timeout is invalid")
        deadline = time.monotonic() + timeout_seconds
        with self._condition:
            if self._active_owner == get_ident():
                raise BackupCoordinationError("cannot request backup inside active runtime work")
            if self._backup_pending:
                raise BackupCoordinationError("another backup is already pending")
            self._backup_pending = True
            self._condition.notify_all()
        try:
            with self._condition:
                while self._active_owner is not None:
                    remaining = deadline-time.monotonic()
                    if remaining <= 0:
                        raise BackupCoordinationError("backup wait timed out; active work was not interrupted")
                    self._condition.wait(remaining)
            return service.backup_all()
        finally:
            with self._condition:
                self._backup_pending = False
                self._condition.notify_all()
