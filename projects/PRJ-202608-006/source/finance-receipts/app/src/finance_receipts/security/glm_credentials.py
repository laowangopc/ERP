"""Explicit, non-echoing native-Windows GLM credential setup; no file fallback."""
import getpass
import hmac
import sys
import warnings
from contextlib import contextmanager

from finance_receipts.providers.base import validate_provider_api_key
from finance_receipts.security.credentials import (
    CredentialUnavailable, SERVICE_NAME, ZHIPU_API_KEY_ACCOUNT,
)


def _native_vault():
    if sys.platform != "win32":
        raise CredentialUnavailable("GLM credentials require the native Windows vault")
    from keyring.backends.Windows import WinVaultKeyring
    return WinVaultKeyring()


@contextmanager
def _vault_setup_lock():
    """Serialize this setup command across Windows sessions, without lock files."""
    if sys.platform != "win32":
        raise CredentialUnavailable("GLM credential setup requires Windows")
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.ReleaseMutex.argtypes = (wintypes.HANDLE,)
    kernel.ReleaseMutex.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.restype = wintypes.BOOL
    handle = kernel.CreateMutexW(None, False, "Global\\WeizhiFinanceReceipts.CredentialSetup.v1")
    if not handle:
        raise CredentialUnavailable("GLM credential setup lock unavailable")
    acquired = False
    try:
        # Do not wait through another interactive prompt. Abandoned mutexes are
        # owned after the wait; all existence checks still run again below.
        acquired = kernel.WaitForSingleObject(handle, 0) in (0, 0x80)
        if not acquired:
            raise CredentialUnavailable("GLM credential setup is busy or unavailable")
        yield
    finally:
        if acquired:
            kernel.ReleaseMutex(handle)
        kernel.CloseHandle(handle)


def configure_zhipu_key(*, replace: bool = False) -> None:
    """Prompt locally; only an explicit replace permits changing an existing key."""
    if type(replace) is not bool:
        raise TypeError("replace must be boolean")
    if not sys.stdin.isatty():
        raise CredentialUnavailable("GLM credential setup requires an interactive terminal")
    with _vault_setup_lock():
        _configure_locked(replace=replace)


def _configure_locked(*, replace: bool) -> None:
    try:
        vault = _native_vault()
        exists = vault.get_password(SERVICE_NAME, ZHIPU_API_KEY_ACCOUNT) is not None
    except Exception:
        raise CredentialUnavailable("GLM credential setup unavailable") from None
    if exists and not replace:
        raise CredentialUnavailable("GLM credential already exists; use explicit --replace")
    secret = confirmation = None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            secret = validate_provider_api_key(getpass.getpass("Zhipu API key (hidden): "))
            confirmation = validate_provider_api_key(getpass.getpass("Repeat API key (hidden): "))
        if not hmac.compare_digest(secret, confirmation):
            raise ValueError("credential confirmation mismatch")
        # Also detect an entry created by an external vault editor during the
        # prompt; editors outside this command do not participate in our mutex.
        if not replace and vault.get_password(SERVICE_NAME, ZHIPU_API_KEY_ACCOUNT) is not None:
            raise ValueError("credential appeared during setup")
        vault.set_password(SERVICE_NAME, ZHIPU_API_KEY_ACCOUNT, secret)
        stored = validate_provider_api_key(vault.get_password(SERVICE_NAME, ZHIPU_API_KEY_ACCOUNT))
        if not hmac.compare_digest(secret, stored):
            raise ValueError("credential readback mismatch")
    except (Exception, KeyboardInterrupt):
        # Never include backend exceptions: some credential backends echo input.
        # A failed readback can follow a successful write; do not delete/rollback.
        raise CredentialUnavailable("GLM credential setup failed; check local vault status") from None
    finally:
        secret = confirmation = None


def zhipu_key_configured() -> bool:
    """Expose only validity/presence, never return the API key."""
    try:
        value = _native_vault().get_password(SERVICE_NAME, ZHIPU_API_KEY_ACCOUNT)
        validate_provider_api_key(value)
        return True
    except Exception:
        return False
