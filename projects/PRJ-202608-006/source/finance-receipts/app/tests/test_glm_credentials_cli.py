"""TC-GLM-005: mocked native vault only; never store real credentials."""
import getpass
import warnings
import sys
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from finance_receipts import cli
from finance_receipts.security import credentials
from finance_receipts.security import glm_credentials as setup


KEY = "synthetic-key-for-unit-tests-only"


class Vault:
    def __init__(self, value=None):
        self.value = value
        self.reads = []
        self.writes = []

    def get_password(self, service, account):
        self.reads.append((service, account))
        return self.value

    def set_password(self, service, account, value):
        self.writes.append((service, account, value))
        self.value = value


@pytest.fixture
def interactive(monkeypatch):
    vault = Vault()
    monkeypatch.setattr(setup, "_native_vault", lambda: vault)
    monkeypatch.setattr(setup.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(setup.getpass, "getpass", lambda prompt: KEY)
    return vault


def test_account_is_allowlisted():
    assert credentials.ZHIPU_API_KEY_ACCOUNT == "zhipu-api-key"
    assert credentials.ZHIPU_API_KEY_ACCOUNT in credentials.ALLOWED_ACCOUNTS


def test_hidden_entry_native_vault_roundtrip(interactive, capsys):
    setup.configure_zhipu_key()
    assert interactive.writes == [(credentials.SERVICE_NAME, "zhipu-api-key", KEY)]
    assert KEY not in capsys.readouterr().out


def test_existing_key_not_overwritten_or_prompted(interactive, monkeypatch):
    interactive.value = "prior-synthetic-key"
    monkeypatch.setattr(setup.getpass, "getpass", lambda _: pytest.fail("must not prompt"))
    with pytest.raises(credentials.CredentialUnavailable, match="already exists"):
        setup.configure_zhipu_key()
    assert not interactive.writes and interactive.value == "prior-synthetic-key"


def test_explicit_replacement(interactive):
    interactive.value = "prior-synthetic-key"
    setup.configure_zhipu_key(replace=True)
    assert interactive.value == KEY and len(interactive.writes) == 1


def test_non_tty_refused_before_vault_or_prompt(monkeypatch):
    monkeypatch.setattr(setup.sys, "stdin", SimpleNamespace(isatty=lambda: False))
    monkeypatch.setattr(setup, "_native_vault", lambda: pytest.fail("no vault"))
    with pytest.raises(credentials.CredentialUnavailable, match="interactive"):
        setup.configure_zhipu_key()


def test_echo_fallback_warning_refused(interactive, monkeypatch):
    def fallback(_):
        warnings.warn("input may echo", getpass.GetPassWarning)
        return KEY
    monkeypatch.setattr(setup.getpass, "getpass", fallback)
    with pytest.raises(credentials.CredentialUnavailable):
        setup.configure_zhipu_key()
    assert not interactive.writes


@pytest.mark.parametrize("secret", ["", "white space", "newline\nvalue", "键", "x" * 513])
def test_invalid_secret_never_written(interactive, monkeypatch, secret):
    monkeypatch.setattr(setup.getpass, "getpass", lambda _: secret)
    with pytest.raises(credentials.CredentialUnavailable):
        setup.configure_zhipu_key()
    assert not interactive.writes


def test_confirmation_mismatch_never_written(interactive, monkeypatch):
    answers = iter((KEY, "other-test-key"))
    monkeypatch.setattr(setup.getpass, "getpass", lambda _: next(answers))
    with pytest.raises(credentials.CredentialUnavailable):
        setup.configure_zhipu_key()
    assert not interactive.writes


@pytest.mark.parametrize("stage", ["read", "write", "verify"])
def test_backend_failures_do_not_echo_secret(interactive, monkeypatch, stage):
    def failure(*_):
        raise RuntimeError(KEY)
    if stage == "read":
        monkeypatch.setattr(interactive, "get_password", failure)
    elif stage == "write":
        monkeypatch.setattr(interactive, "set_password", failure)
    else:
        answers = iter((None, None, "wrong-readback"))
        monkeypatch.setattr(interactive, "get_password", lambda *_: next(answers))
    with pytest.raises(credentials.CredentialUnavailable) as error:
        setup.configure_zhipu_key()
    assert KEY not in str(error.value) and error.value.__suppress_context__


@pytest.mark.parametrize("value,configured", [(None, False), (KEY, True), ("", False), ("bad\n", False)])
def test_status_only_returns_boolean(interactive, value, configured):
    interactive.value = value
    assert setup.zhipu_key_configured() is configured
    assert not interactive.writes


def test_cli_setup_does_not_print_key(monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(setup, "configure_zhipu_key", lambda *, replace: seen.append(replace))
    assert cli.main(["secrets", "set-zhipu-key"]) == 0
    assert seen == [False]
    assert KEY not in capsys.readouterr().out


def test_cli_explicit_replace(monkeypatch):
    seen = []
    monkeypatch.setattr(setup, "configure_zhipu_key", lambda *, replace: seen.append(replace))
    assert cli.main(["secrets", "set-zhipu-key", "--replace"]) == 0
    assert seen == [True]


def test_cli_setup_failure_is_sanitized(monkeypatch, capsys):
    def fail(**_):
        raise credentials.CredentialUnavailable(KEY)
    monkeypatch.setattr(setup, "configure_zhipu_key", fail)
    assert cli.main(["secrets", "set-zhipu-key"]) == 1
    assert KEY not in capsys.readouterr().err


@pytest.mark.parametrize("present", [True, False])
def test_cli_status_no_key(monkeypatch, capsys, present):
    monkeypatch.setattr(setup, "zhipu_key_configured", lambda: present)
    assert cli.main(["secrets", "glm-status"]) == (0 if present else 1)
    assert KEY not in capsys.readouterr().out


def test_cli_no_api_key_argument_or_echo(capsys):
    with pytest.raises(SystemExit) as error:
        cli.main(["secrets", "set-zhipu-key", "--api-key", KEY])
    assert error.value.code == 2
    assert KEY not in capsys.readouterr().err


def test_serve_passes_explicit_offline_profile(monkeypatch, tmp_path):
    from finance_receipts.runtime import service
    calls = []
    monkeypatch.setattr(service, "serve_runtime", lambda root, **kwargs: calls.append(kwargs) or 0)
    assert cli.main(["serve", "--data-root", str(tmp_path), "--provider-profile", "offline"]) == 0
    assert calls[0].get("provider_profile", "offline") == "offline"


def test_retired_glm_profile_rejected_before_runtime(monkeypatch, tmp_path):
    from finance_receipts.runtime import service
    monkeypatch.setattr(service, "serve_runtime", lambda *a, **kw: pytest.fail("conflict started"))
    with pytest.raises(SystemExit) as error:
        cli.main(["serve", "--data-root", str(tmp_path), "--provider-profile", "glm-flash-synthetic"])
    assert error.value.code == 2


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows mutex")
def test_setup_mutex_blocks_other_thread_without_vault_access(interactive):
    with setup._vault_setup_lock():
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(setup.configure_zhipu_key)
            with pytest.raises(credentials.CredentialUnavailable, match="setup"):
                future.result(timeout=5)
    assert not interactive.reads and not interactive.writes


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows mutex")
def test_setup_mutex_released_after_error(interactive, monkeypatch):
    with pytest.raises(RuntimeError):
        with setup._vault_setup_lock():
            raise RuntimeError("synthetic failure")
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(setup.configure_zhipu_key).result(timeout=5)
    assert interactive.value == KEY


def test_setup_mutex_non_windows_fail_closed(interactive, monkeypatch):
    monkeypatch.setattr(setup.sys, "platform", "linux")
    with pytest.raises(credentials.CredentialUnavailable):
        setup.configure_zhipu_key()
    assert not interactive.reads and not interactive.writes


def test_entry_created_during_prompt_not_overwritten(interactive, monkeypatch):
    def prompt(_):
        interactive.value = "another-window-synthetic-key"
        return KEY
    monkeypatch.setattr(setup.getpass, "getpass", prompt)
    with pytest.raises(credentials.CredentialUnavailable):
        setup.configure_zhipu_key()
    assert not interactive.writes
    assert interactive.value == "another-window-synthetic-key"
