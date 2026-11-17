"""Fail-closed access to the Stage 0 Windows Credential Manager entries."""

from typing import Protocol

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from argon2.low_level import Type


SERVICE_NAME = "WeizhiFinanceReceipts"
SESSION_SIGNING_KEY_ACCOUNT = "session-signing-key"
ADMIN_PASSWORD_HASH_ACCOUNT = "admin-password-hash"
HARNESS_API_TOKEN_ACCOUNT = "harness-api-token"
DASHSCOPE_API_KEY_ACCOUNT = "dashscope-api-key"
DEEPSEEK_API_KEY_ACCOUNT = "deepseek-api-key"
ZHIPU_API_KEY_ACCOUNT = "zhipu-api-key"
SILICONFLOW_API_KEY_ACCOUNT = "siliconflow-api-key"
RESTIC_REPO_A_PASSWORD_ACCOUNT = "restic-repo-a-password"
RESTIC_REPO_B_PASSWORD_ACCOUNT = "restic-repo-b-password"

ALLOWED_ACCOUNTS = frozenset(
    {
        SESSION_SIGNING_KEY_ACCOUNT,
        ADMIN_PASSWORD_HASH_ACCOUNT,
        HARNESS_API_TOKEN_ACCOUNT,
        DASHSCOPE_API_KEY_ACCOUNT,
        DEEPSEEK_API_KEY_ACCOUNT,
        ZHIPU_API_KEY_ACCOUNT,
        SILICONFLOW_API_KEY_ACCOUNT,
        RESTIC_REPO_A_PASSWORD_ACCOUNT,
        RESTIC_REPO_B_PASSWORD_ACCOUNT,
    }
)


class CredentialUnavailable(RuntimeError):
    pass


class CredentialReader(Protocol):
    def get_secret(self, account: str) -> str: ...


class WindowsCredentialManager:
    """Read only from the native Windows vault; never fall back elsewhere."""

    def get_secret(self, account: str) -> str:
        if account not in ALLOWED_ACCOUNTS:
            raise ValueError("credential account is not allowlisted")
        try:
            from keyring.backends.Windows import WinVaultKeyring

            value = WinVaultKeyring().get_password(SERVICE_NAME, account)
        except Exception as exc:
            raise CredentialUnavailable("Windows credential is unavailable") from exc
        if not value:
            raise CredentialUnavailable("Windows credential is unavailable")
        return value


def verify_admin_password(credentials: CredentialReader, password: str) -> bool:
    if not isinstance(password, str):
        return False
    encoded_hash = credentials.get_secret(ADMIN_PASSWORD_HASH_ACCOUNT)
    if not encoded_hash.startswith("$argon2id$"):
        raise CredentialUnavailable("administrator password credential is invalid")
    try:
        return PasswordHasher(type=Type.ID).verify(encoded_hash, password)
    except VerifyMismatchError:
        return False
    except (InvalidHashError, VerificationError) as exc:
        raise CredentialUnavailable(
            "administrator password credential is invalid"
        ) from exc
