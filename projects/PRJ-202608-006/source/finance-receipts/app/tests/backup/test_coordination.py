"""TC-BC-003/004: coordinate full ticks without cancelling active work."""
from importlib import import_module
from threading import Event, Thread
import time

import pytest


def _module():
    return import_module("finance_receipts.backup.coordination")


def _wait(predicate):
    deadline = time.monotonic()+3
    while not predicate():
        assert time.monotonic() < deadline
        time.sleep(.005)


def test_tc_bc_003_pending_backup_waits_for_current_tick_and_refuses_new_activity():
    coordinator = _module().BackupCoordinator()
    active, release, backed = Event(), Event(), Event()
    outcomes = []
    class Service:
        def backup_all(self):
            assert release.is_set()
            backed.set()
            return {"A": "verified", "B": "verified"}
    def tick():
        with coordinator.activity() as allowed:
            assert allowed
            active.set()
            assert release.wait(3)
    def backup():
        outcomes.append(coordinator.backup_all(Service(), timeout_seconds=3))
    first, second = Thread(target=tick), Thread(target=backup)
    first.start()
    assert active.wait(3)
    second.start()
    try:
        _wait(lambda: coordinator.backup_pending)
        assert not backed.is_set()
        with coordinator.activity() as allowed:
            assert not allowed
        release.set()
        first.join(3); second.join(3)
        assert not first.is_alive() and not second.is_alive()
        assert outcomes == [{"A": "verified", "B": "verified"}]
        with coordinator.activity() as allowed:
            assert allowed
    finally:
        release.set()
        first.join(3); second.join(3)


def test_tc_bc_004_timeout_does_not_call_service_and_releases_pause():
    module = _module()
    coordinator = module.BackupCoordinator()
    active, release = Event(), Event()
    calls=[]
    class Service:
        def backup_all(self): calls.append(True)
    def tick():
        with coordinator.activity() as allowed:
            assert allowed
            active.set()
            assert release.wait(3)
    thread=Thread(target=tick); thread.start()
    try:
        assert active.wait(3)
        with pytest.raises(module.BackupCoordinationError, match="timed out"):
            coordinator.backup_all(Service(), timeout_seconds=.03)
        assert not coordinator.backup_pending and not calls
    finally:
        release.set(); thread.join(3)
    with coordinator.activity() as allowed:
        assert allowed


def test_tc_bc_004_exception_duplicate_and_same_thread_reentry_release_pause():
    module=_module(); coordinator=module.BackupCoordinator()
    class Service:
        def backup_all(self):
            with pytest.raises(module.BackupCoordinationError):
                coordinator.backup_all(self)
            with coordinator.activity() as allowed:
                assert not allowed
            raise ValueError("synthetic failure")
    with pytest.raises(ValueError, match="synthetic failure"):
        coordinator.backup_all(Service())
    assert not coordinator.backup_pending
    with coordinator.activity() as allowed:
        assert allowed
        with pytest.raises(module.BackupCoordinationError, match="active"):
            coordinator.backup_all(Service())


@pytest.mark.parametrize("timeout", [0, -1, True, float("inf"), float("nan")])
def test_tc_bc_004_invalid_timeout_rejected_without_entering_backup(timeout):
    module=_module(); coordinator=module.BackupCoordinator()
    with pytest.raises(ValueError):
        coordinator.backup_all(object(), timeout_seconds=timeout)
    assert not coordinator.backup_pending

