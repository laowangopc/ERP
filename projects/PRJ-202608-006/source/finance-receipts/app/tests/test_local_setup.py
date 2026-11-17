"""FC-SETUP: missing local credentials only; never replace model keys or login."""
from contextlib import nullcontext
import pytest
from finance_receipts.security.credentials import CredentialUnavailable, SERVICE_NAME


class Vault:
    def __init__(self):
        self.values = {'zhipu-api-key': 'synthetic-existing-model-key'}
        self.writes = []
    def get_password(self, service, name):
        assert service == SERVICE_NAME
        return self.values.get(name)
    def set_password(self, service, name, value):
        assert service == SERVICE_NAME
        self.values[name] = value
        self.writes.append(name)


def setup_module_under_test(monkeypatch):
    from finance_receipts.security import local_setup
    vault = Vault()
    monkeypatch.setattr(local_setup, '_native_vault', lambda: vault)
    monkeypatch.setattr(local_setup, '_vault_setup_lock', nullcontext)
    return local_setup, vault


def test_setup_and_same_password_resume_never_rotate_credentials(monkeypatch):
    setup, vault = setup_module_under_test(monkeypatch)
    assert set(setup.initialize_local_credentials('synthetic-pass-2026')) == {'admin-password-hash', 'session-signing-key', 'harness-api-token'}
    before = dict(vault.values)
    assert setup.initialize_local_credentials('synthetic-pass-2026') == ()
    assert vault.values == before and len(vault.writes) == 3


def test_wrong_existing_password_cannot_initialize_or_replace(monkeypatch):
    setup, vault = setup_module_under_test(monkeypatch)
    setup.initialize_local_credentials('synthetic-pass-2026')
    before = dict(vault.values)
    with pytest.raises(CredentialUnavailable):
        setup.initialize_local_credentials('wrong-synthetic-pass')
    assert vault.values == before


@pytest.mark.parametrize('password', ['', 'short', 'x'*257, None])
def test_bad_password_cannot_write(monkeypatch, password):
    setup, vault = setup_module_under_test(monkeypatch)
    with pytest.raises(CredentialUnavailable):
        setup.initialize_local_credentials(password)
    assert not vault.writes


def test_failed_readback_is_sanitized_and_never_deletes(monkeypatch):
    setup, vault = setup_module_under_test(monkeypatch)
    def fail(*args):
        raise RuntimeError('synthetic-sensitive-detail')
    vault.set_password = fail
    with pytest.raises(CredentialUnavailable) as result:
        setup.initialize_local_credentials('synthetic-pass-2026')
    assert 'synthetic-sensitive-detail' not in str(result.value)
