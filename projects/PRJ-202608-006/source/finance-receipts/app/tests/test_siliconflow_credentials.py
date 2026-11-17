"""TC-SF-KEY-001..020: synthetic values and mocked vault; no real secrets."""
import getpass
import sys
import warnings
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from finance_receipts.security import credentials
from finance_receipts.security import glm_credentials
from finance_receipts.security import siliconflow_credentials as setup


KEY = "synthetic-siliconflow-key-unit-tests-only"
PRIOR = "prior-synthetic-key"


class Vault:
    def __init__(self, value=None):
        self.value = value
        self.reads = []
        self.writes = []
        self.deletes = []

    def get_password(self, service, account):
        self.reads.append((service, account))
        return self.value

    def set_password(self, service, account, value):
        self.writes.append((service, account, value))
        self.value = value

    def delete_password(self, service, account):
        self.deletes.append((service, account))
        pytest.fail("credential setup must never delete an entry")


@pytest.fixture
def interactive(monkeypatch):
    vault = Vault()
    monkeypatch.setattr(setup, "_native_vault", lambda: vault)
    monkeypatch.setattr(setup.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(setup.getpass, "getpass", lambda prompt: KEY)
    return vault


def test_001_new_account_and_existing_allowlist_preserved():
    assert credentials.SILICONFLOW_API_KEY_ACCOUNT == "siliconflow-api-key"
    assert credentials.ALLOWED_ACCOUNTS == frozenset({
        "session-signing-key", "admin-password-hash", "harness-api-token",
        "dashscope-api-key", "deepseek-api-key", "zhipu-api-key",
        "restic-repo-a-password", "restic-repo-b-password", "siliconflow-api-key",
    })


def test_002_hidden_double_confirmation_roundtrip(interactive, monkeypatch, capsys):
    prompts = []
    monkeypatch.setattr(setup.getpass, "getpass", lambda prompt: prompts.append(prompt) or KEY)
    assert setup.configure_siliconflow_key() is None
    assert len(prompts) == 2 and all("hidden" in prompt for prompt in prompts)
    assert interactive.writes == [(credentials.SERVICE_NAME, "siliconflow-api-key", KEY)]
    assert interactive.reads == [(credentials.SERVICE_NAME, "siliconflow-api-key")] * 3
    output = capsys.readouterr()
    assert KEY not in output.out + output.err
    assert not interactive.deletes


def test_003_existing_key_never_prompts_or_overwrites(interactive, monkeypatch):
    interactive.value = PRIOR
    monkeypatch.setattr(setup.getpass, "getpass", lambda _: pytest.fail("must not prompt"))
    with pytest.raises(credentials.CredentialUnavailable, match="already exists"):
        setup.configure_siliconflow_key()
    assert interactive.value == PRIOR and not interactive.writes


def test_004_explicit_replace_only(interactive):
    interactive.value = PRIOR
    setup.configure_siliconflow_key(replace=True)
    assert interactive.value == KEY and len(interactive.writes) == 1
    assert not interactive.deletes


@pytest.mark.parametrize("value", [None, 0, 1, "true", [], object()])
def test_005_replace_requires_exact_boolean(monkeypatch, value):
    monkeypatch.setattr(setup, "_native_vault", lambda: pytest.fail("must not read vault"))
    with pytest.raises(TypeError, match="boolean"):
        setup.configure_siliconflow_key(replace=value)


def test_006_noninteractive_refused_before_vault_and_prompt(monkeypatch):
    monkeypatch.setattr(setup.sys, "stdin", SimpleNamespace(isatty=lambda: False))
    monkeypatch.setattr(setup, "_native_vault", lambda: pytest.fail("must not read vault"))
    monkeypatch.setattr(setup.getpass, "getpass", lambda _: pytest.fail("must not prompt"))
    with pytest.raises(credentials.CredentialUnavailable, match="interactive"):
        setup.configure_siliconflow_key()


def test_007_echo_fallback_is_fatal(interactive, monkeypatch):
    def fallback(_):
        warnings.warn("input may echo", getpass.GetPassWarning)
        return KEY
    monkeypatch.setattr(setup.getpass, "getpass", fallback)
    with pytest.raises(credentials.CredentialUnavailable):
        setup.configure_siliconflow_key()
    assert not interactive.writes


@pytest.mark.parametrize("secret", [None, "", "white space", "newline\nvalue", "键", "x" * 513])
def test_008_invalid_secret_never_written(interactive, monkeypatch, secret):
    monkeypatch.setattr(setup.getpass, "getpass", lambda _: secret)
    with pytest.raises(credentials.CredentialUnavailable):
        setup.configure_siliconflow_key()
    assert not interactive.writes


def test_009_confirmation_mismatch_never_written(interactive, monkeypatch):
    answers = iter((KEY, "other-synthetic-value"))
    monkeypatch.setattr(setup.getpass, "getpass", lambda _: next(answers))
    with pytest.raises(credentials.CredentialUnavailable):
        setup.configure_siliconflow_key()
    assert not interactive.writes


@pytest.mark.parametrize("stage", ["initial-read", "prompt", "reread", "write", "readback-error", "readback-mismatch"])
def test_010_backend_failures_are_sanitized_without_delete(interactive, monkeypatch, stage):
    def failure(*_):
        raise RuntimeError(KEY)
    if stage == "initial-read":
        monkeypatch.setattr(interactive, "get_password", failure)
    elif stage == "prompt":
        monkeypatch.setattr(setup.getpass, "getpass", failure)
    elif stage == "write":
        monkeypatch.setattr(interactive, "set_password", failure)
    else:
        reads = iter((None, None, "wrong-readback"))
        count = 0
        def selected_read(*_):
            nonlocal count
            count += 1
            if (stage == "reread" and count == 2) or (stage == "readback-error" and count == 3):
                raise RuntimeError(KEY)
            return next(reads)
        monkeypatch.setattr(interactive, "get_password", selected_read)
    with pytest.raises(credentials.CredentialUnavailable) as error:
        setup.configure_siliconflow_key()
    assert KEY not in str(error.value) and error.value.__suppress_context__
    assert not interactive.deletes
    if stage.startswith("readback"):
        assert interactive.value == KEY and len(interactive.writes) == 1


def test_011_prompt_keyboard_interrupt_is_sanitized(interactive, monkeypatch):
    def interrupted(_):
        raise KeyboardInterrupt(KEY)
    monkeypatch.setattr(setup.getpass, "getpass", interrupted)
    with pytest.raises(credentials.CredentialUnavailable) as error:
        setup.configure_siliconflow_key()
    assert KEY not in str(error.value) and error.value.__suppress_context__
    assert not interactive.writes


def test_012_entry_created_during_prompt_not_overwritten(interactive, monkeypatch):
    def prompt(_):
        interactive.value = PRIOR
        return KEY
    monkeypatch.setattr(setup.getpass, "getpass", prompt)
    with pytest.raises(credentials.CredentialUnavailable):
        setup.configure_siliconflow_key()
    assert interactive.value == PRIOR and not interactive.writes


@pytest.mark.parametrize("value,configured", [(None, False), (KEY, True), ("", False), ("bad\n", False)])
def test_013_status_returns_only_boolean(interactive, value, configured):
    interactive.value = value
    assert setup.siliconflow_key_configured() is configured
    assert not interactive.writes and not interactive.deletes
    assert interactive.reads == [(credentials.SERVICE_NAME, "siliconflow-api-key")]


def test_014_status_failure_is_false_no_secret_output(monkeypatch, capsys):
    def unavailable():
        raise RuntimeError(KEY)
    monkeypatch.setattr(setup, "_native_vault", unavailable)
    assert setup.siliconflow_key_configured() is False
    output = capsys.readouterr()
    assert KEY not in output.out + output.err


def test_015_setup_uses_same_global_mutex_implementation():
    assert setup._vault_setup_lock is glm_credentials._vault_setup_lock


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows mutex")
def test_016_shared_mutex_blocks_other_thread_before_vault(interactive):
    with glm_credentials._vault_setup_lock():
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(setup.configure_siliconflow_key)
            with pytest.raises(credentials.CredentialUnavailable):
                future.result(timeout=5)
    assert not interactive.reads and not interactive.writes


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows mutex")
def test_017_shared_mutex_released_after_error(interactive):
    with pytest.raises(RuntimeError):
        with setup._vault_setup_lock():
            raise RuntimeError("synthetic-error")
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(setup.configure_siliconflow_key).result(timeout=5)
    assert interactive.value == KEY


def test_018_nonwindows_setup_fail_closed(interactive, monkeypatch):
    monkeypatch.setattr(setup.sys, "platform", "linux")
    with pytest.raises(credentials.CredentialUnavailable):
        setup.configure_siliconflow_key()
    assert not interactive.reads and not interactive.writes


def test_019_native_vault_nonwindows_rejected_before_backend(monkeypatch):
    monkeypatch.setattr(setup.sys, "platform", "linux")
    with pytest.raises(credentials.CredentialUnavailable, match="native Windows"):
        setup._native_vault()


def test_020_mutex_covers_all_vault_and_prompt_operations(interactive, monkeypatch):
    locked = False
    @contextmanager
    def lock():
        nonlocal locked
        locked = True
        try:
            yield
        finally:
            locked = False
    read = interactive.get_password
    write = interactive.set_password
    def guarded_read(*args):
        assert locked
        return read(*args)
    def guarded_write(*args):
        assert locked
        return write(*args)
    def guarded_prompt(_):
        assert locked
        return KEY
    monkeypatch.setattr(setup, "_vault_setup_lock", lock)
    monkeypatch.setattr(interactive, "get_password", guarded_read)
    monkeypatch.setattr(interactive, "set_password", guarded_write)
    monkeypatch.setattr(setup.getpass, "getpass", guarded_prompt)
    setup.configure_siliconflow_key()
    assert not locked and interactive.value == KEY
