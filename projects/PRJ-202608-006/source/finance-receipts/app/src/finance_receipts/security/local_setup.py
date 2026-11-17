"""Initialize absent personal-workbench credentials in the native vault only."""
import getpass
import hmac
import secrets
import sys
import warnings
from argon2 import PasswordHasher

from finance_receipts.security.credentials import CredentialUnavailable, SERVICE_NAME
from finance_receipts.security.glm_credentials import _native_vault, _vault_setup_lock

ACCOUNTS = ('admin-password-hash', 'session-signing-key', 'harness-api-token')


def initialize_local_credentials(password: str) -> tuple[str, ...]:
    """Resume missing entries only after proving the existing login password."""
    try:
        if type(password) is not str or not 12 <= len(password) <= 256 or any(ord(c) < 32 for c in password):
            raise ValueError('invalid password')
        with _vault_setup_lock():
            vault = _native_vault()
            prior = {name: vault.get_password(SERVICE_NAME, name) for name in ACCOUNTS}
            hasher = PasswordHasher()
            if prior['admin-password-hash'] is not None:
                if not prior['admin-password-hash'].startswith('$argon2id$'):
                    raise ValueError('invalid existing password hash')
                hasher.verify(prior['admin-password-hash'], password)
            for name in ACCOUNTS[1:]:
                if prior[name] is not None and (not isinstance(prior[name],str) or len(prior[name]) < 32):
                    raise ValueError('invalid existing local credential')
            created = []
            for name in ACCOUNTS:
                if prior[name] is not None:
                    continue
                value = hasher.hash(password) if name == 'admin-password-hash' else secrets.token_urlsafe(48)
                if vault.get_password(SERVICE_NAME, name) is not None:
                    raise ValueError('credential appeared during setup')
                vault.set_password(SERVICE_NAME, name, value)
                stored = vault.get_password(SERVICE_NAME, name)
                if not isinstance(stored,str) or not hmac.compare_digest(value,stored):
                    raise ValueError('credential readback failed')
                created.append(name)
            return tuple(created)
    except (Exception, KeyboardInterrupt):
        # A failed readback may follow a successful write. Never delete or rotate.
        raise CredentialUnavailable('local setup failed; existing credentials were not replaced') from None


def configure_local_credentials() -> tuple[str, ...]:
    if not sys.stdin.isatty():
        raise CredentialUnavailable('local setup requires an interactive terminal')
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', getpass.GetPassWarning)
            password = getpass.getpass('Administrator password (hidden, 12+ characters): ')
            confirmation = getpass.getpass('Repeat administrator password (hidden): ')
        if not hmac.compare_digest(password.encode('utf-8'), confirmation.encode('utf-8')):
            raise ValueError('passwords do not match')
        return initialize_local_credentials(password)
    except (Exception, KeyboardInterrupt):
        raise CredentialUnavailable('local setup failed; check the local vault and retry') from None
    finally:
        password = confirmation = None
