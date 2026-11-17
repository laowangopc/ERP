"""Explicit, non-echoing native-Windows SiliconFlow key setup; no file fallback."""
import getpass
import hmac
import sys
import warnings

from finance_receipts.providers.base import validate_provider_api_key
from finance_receipts.security.credentials import (
    CredentialUnavailable, SERVICE_NAME, SILICONFLOW_API_KEY_ACCOUNT,
)
from finance_receipts.security.glm_credentials import _vault_setup_lock


def _native_vault():
    if sys.platform != "win32":
        raise CredentialUnavailable("SiliconFlow credentials require the native Windows vault")
    from keyring.backends.Windows import WinVaultKeyring
    return WinVaultKeyring()


def configure_siliconflow_key(*, replace: bool = False) -> None:
    """Prompt locally; only an explicit replace permits changing an existing key."""
    if type(replace) is not bool:
        raise TypeError("replace must be boolean")
    if not sys.stdin.isatty():
        raise CredentialUnavailable("SiliconFlow credential setup requires an interactive terminal")
    # Share the GLM setup mutex, including its Global Windows session scope.
    # No separate lock file or second credential-writer lock is introduced.
    with _vault_setup_lock():
        _configure_locked(replace=replace)


def _configure_locked(*, replace: bool) -> None:
    try:
        vault = _native_vault()
        exists = vault.get_password(SERVICE_NAME, SILICONFLOW_API_KEY_ACCOUNT) is not None
    except Exception:
        raise CredentialUnavailable("SiliconFlow credential setup unavailable") from None
    if exists and not replace:
        raise CredentialUnavailable("SiliconFlow credential already exists; use explicit --replace")
    secret = confirmation = None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            secret = validate_provider_api_key(getpass.getpass("SiliconFlow API key (hidden): "))
            confirmation = validate_provider_api_key(getpass.getpass("Repeat API key (hidden): "))
        if not hmac.compare_digest(secret, confirmation):
            raise ValueError("credential confirmation mismatch")
        # Recheck after prompting: unrelated vault editors do not hold our mutex.
        if not replace and vault.get_password(SERVICE_NAME, SILICONFLOW_API_KEY_ACCOUNT) is not None:
            raise ValueError("credential appeared during setup")
        vault.set_password(SERVICE_NAME, SILICONFLOW_API_KEY_ACCOUNT, secret)
        stored = validate_provider_api_key(vault.get_password(SERVICE_NAME, SILICONFLOW_API_KEY_ACCOUNT))
        if not hmac.compare_digest(secret, stored):
            raise ValueError("credential readback mismatch")
    except (Exception, KeyboardInterrupt):
        # Backend exceptions may contain the input. A readback failure may follow
        # a successful write, so neither echo the error nor delete/roll back.
        raise CredentialUnavailable("SiliconFlow credential setup failed; check local vault status") from None
    finally:
        secret = confirmation = None


def siliconflow_key_configured() -> bool:
    """Expose only validity/presence, never return the API key."""
    try:
        value = _native_vault().get_password(SERVICE_NAME, SILICONFLOW_API_KEY_ACCOUNT)
        validate_provider_api_key(value)
        return True
    except Exception:
        return False
