"""TC-SF-CLI-001..010: mocked setup/runtime only, no Vault or cloud access."""
import pytest

from finance_receipts import cli
from finance_receipts.security import siliconflow_credentials as setup
from finance_receipts.security.credentials import CredentialUnavailable


KEY = "synthetic-siliconflow-cli-secret-do-not-echo"


@pytest.fixture(autouse=True)
def no_actual_vault(monkeypatch):
    monkeypatch.setattr(setup, "_native_vault", lambda: pytest.fail("must not access actual Vault"))
    monkeypatch.setattr(cli, "WindowsCredentialManager", lambda: pytest.fail("must not access other credentials"))


@pytest.mark.parametrize("replace", [False, True])
def test_001_set_command_forwards_explicit_replace(monkeypatch, capsys, replace):
    calls = []
    monkeypatch.setattr(setup, "configure_siliconflow_key", lambda *, replace: calls.append(replace))
    args = ["secrets", "set-siliconflow-key"] + (["--replace"] if replace else [])
    assert cli.main(args) == 0
    assert calls == [replace]
    output = capsys.readouterr()
    assert "SiliconFlow" in output.out
    assert KEY not in output.out + output.err


def test_002_setup_failure_is_sanitized(monkeypatch, capsys):
    def unavailable(**_):
        raise CredentialUnavailable(KEY)
    monkeypatch.setattr(setup, "configure_siliconflow_key", unavailable)
    assert cli.main(["secrets", "set-siliconflow-key"]) == 1
    output = capsys.readouterr()
    assert KEY not in output.out + output.err
    assert "setup failed" in output.err


@pytest.mark.parametrize("present", [False, True])
def test_003_status_returns_presence_without_key(monkeypatch, capsys, present):
    calls = []
    monkeypatch.setattr(setup, "siliconflow_key_configured", lambda: calls.append(True) or present)
    assert cli.main(["secrets", "siliconflow-status"]) == (0 if present else 1)
    assert calls == [True]
    output = capsys.readouterr()
    assert "SiliconFlow" in output.out
    assert KEY not in output.out + output.err


def test_004_serve_explicit_siliconflow_profile_forwarded(monkeypatch, tmp_path):
    from finance_receipts.runtime import service
    calls = []
    monkeypatch.setattr(service, "serve_runtime", lambda root, **kwargs: calls.append((root, kwargs)) or 0)
    assert cli.main(["serve", "--data-root", str(tmp_path), "--provider-profile", "siliconflow-synthetic"]) == 0
    assert len(calls) == 1
    assert calls[0][0] == tmp_path
    assert calls[0][1]["provider_profile"] == "siliconflow-synthetic"
    assert calls[0][1]["offline_preview"] is False


def test_005_offline_preview_cloud_conflict_precedes_runtime(monkeypatch, tmp_path, capsys):
    from finance_receipts.runtime import service
    monkeypatch.setattr(service, "serve_runtime", lambda *a, **kw: pytest.fail("must not start runtime"))
    assert cli.main(["serve", "--data-root", str(tmp_path), "--provider-profile",
                     "siliconflow-synthetic", "--offline-preview"]) == 1
    assert "preflight failed" in capsys.readouterr().err


@pytest.mark.parametrize("tail", [["--api-key", KEY], [KEY], ["--token", KEY], ["--replace", KEY]])
def test_006_no_key_argument_or_mistaken_positional_echo(monkeypatch, capsys, tail):
    monkeypatch.setattr(setup, "configure_siliconflow_key", lambda **_: pytest.fail("must not configure"))
    with pytest.raises(SystemExit) as error:
        cli.main(["secrets", "set-siliconflow-key", *tail])
    assert error.value.code == 2
    output = capsys.readouterr()
    assert KEY not in output.out + output.err


@pytest.mark.parametrize("args", [
    ["secrets", KEY],
    ["secrets", "siliconflow-status", KEY],
    ["serve", "--data-root", "C:/Temp", "--provider-profile", KEY],
    ["serve", "--data-root", "C:/Temp", "--port", KEY],
])
def test_007_invalid_arguments_never_echo_pasted_secret(capsys, args):
    with pytest.raises(SystemExit) as error:
        cli.main(args)
    assert error.value.code == 2
    output = capsys.readouterr()
    assert KEY not in output.out + output.err


def test_008_set_help_documents_replace_not_key_argument(capsys):
    with pytest.raises(SystemExit) as error:
        cli.main(["secrets", "set-siliconflow-key", "--help"])
    assert error.value.code == 0
    output = capsys.readouterr()
    assert "--replace" in output.out
    assert "--api-key" not in output.out
    assert KEY not in output.out + output.err


def test_009_serve_defaults_to_offline(monkeypatch, tmp_path):
    from finance_receipts.runtime import service
    calls = []
    monkeypatch.setattr(service, "serve_runtime", lambda root, **kwargs: calls.append(kwargs) or 0)
    assert cli.main(["serve", "--data-root", str(tmp_path)]) == 0
    assert calls[0].get("provider_profile", "offline") == "offline"


def test_010_runtime_failure_does_not_echo_secret(monkeypatch, tmp_path, capsys):
    from finance_receipts.runtime import service
    def fail(*_, **__):
        raise RuntimeError(KEY)
    monkeypatch.setattr(service, "serve_runtime", fail)
    assert cli.main(["serve", "--data-root", str(tmp_path), "--provider-profile", "siliconflow-synthetic"]) == 1
    output = capsys.readouterr()
    assert KEY not in output.out + output.err
    assert "preflight failed" in output.err
