"""Adapt the verified finance source to a least-privilege Windows service.

No changes to the finance payload. Provider key is supplied only to this child
by the DPAPI-backed supervisor, never embedded in the package or business DB.
"""
import argparse
import json
import os
from pathlib import Path
import secrets
import sys

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
from run import regular_file, verify_finance
from core.store import safe_root
from deploy.finance_source import activate_finance_source, require_offline_root, select_finance_source, verify_offline_replay


class ServiceCredentials:
    def __init__(self, identity_root, password, api_key):
        from argon2 import PasswordHasher
        from finance_receipts.providers.base import validate_provider_api_key
        self.api_key = validate_provider_api_key(api_key)
        root = safe_root(identity_root)
        path = root / "finance-account.json"
        created = root / "FINANCE_ACCOUNT_CREATED"
        if created.exists() and not path.exists():
            raise ValueError("finance identity is missing; restore backup")
        if not path.exists():
            if not 12 <= len(password) <= 256:
                raise ValueError("invalid initial finance password")
            value = {"admin-password-hash": PasswordHasher().hash(password),
                     "session-signing-key": secrets.token_urlsafe(48),
                     "harness-api-token": secrets.token_urlsafe(48)}
            with path.open("x", encoding="utf-8") as stream:
                json.dump(value, stream)
        regular_file(path)
        self.values = json.loads(path.read_text(encoding="utf-8"))
        if not created.exists():
            with created.open("x", encoding="utf-8") as stream:
                stream.write("function-finance-owner/1\n")

    def get_secret(self, account):
        from finance_receipts.security.credentials import CredentialUnavailable
        if account == "siliconflow-api-key":
            return self.api_key
        if account not in {"admin-password-hash", "session-signing-key", "harness-api-token"}:
            raise CredentialUnavailable("service credential is not configured")
        return self.values[account]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--package", type=Path, required=True)
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--identity-root", type=Path, required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--instance-id", required=True)
    parser.add_argument("--release-manifest-sha256")
    parser.add_argument("--offline-preview", action="store_true")
    args = parser.parse_args()
    package = verify_finance(args.package)
    source = select_finance_source(package, args.release_manifest_sha256)
    activate_finance_source(source if source is not None else package / "app/src")
    if args.offline_preview:
        require_offline_root(args.data_root)
        if "FUNCTION_SILICONFLOW_API_KEY" in os.environ:
            raise ValueError("offline finance refuses a cloud credential")
        if source is not None:
            verify_offline_replay(package, args.release_manifest_sha256)
        from finance_receipts.runtime.service import serve_runtime
        return serve_runtime(args.data_root, port=args.port, instance_id=args.instance_id,
                             offline_preview=True, provider_profile="offline", allow_receipt_cloud=False)
    credentials = ServiceCredentials(args.identity_root, os.environ.pop("FUNCTION_LAB_PASSWORD", ""),
                                     os.environ.pop("FUNCTION_SILICONFLOW_API_KEY", ""))
    from finance_receipts.runtime.service import serve_runtime
    return serve_runtime(args.data_root, port=args.port, credentials=credentials, instance_id=args.instance_id,
                         provider_profile="siliconflow-receipts", allow_receipt_cloud=True)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        print("Finance startup failed. Check local credentials and data integrity.", file=sys.stderr)
        raise SystemExit(1)
