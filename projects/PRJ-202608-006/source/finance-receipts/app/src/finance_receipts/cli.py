import argparse
from collections.abc import Sequence
import sys

from finance_receipts.security.credentials import (
    HARNESS_API_TOKEN_ACCOUNT,
    CredentialReader,
    CredentialUnavailable,
    WindowsCredentialManager,
)


class _SafeArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        # A mistaken positional/unknown argument may contain a pasted API key.
        self.print_usage(sys.stderr)
        self.exit(2, "finance-receipts: invalid command arguments; use --help\n")


def main(
    argv: Sequence[str] | None = None,
    *,
    credential_reader: CredentialReader | None = None,
) -> int:
    parser = _SafeArgumentParser(prog="finance-receipts")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("doctor")
    serve = commands.add_parser("serve")
    serve.add_argument("--data-root", required=True)
    serve.add_argument("--host", default="127.0.0.1", choices=["127.0.0.1"])
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--offline-preview", action="store_true")
    serve.add_argument("--provider-profile", choices=["offline", "siliconflow-synthetic", "siliconflow-receipts"], default="offline")
    serve.add_argument("--allow-receipt-cloud", action="store_true", help="Allow new validated receipts to be sent to the configured cloud models")
    serve.add_argument("--instance-id")
    serve.add_argument("--backup-config", help="Read an explicit local A/B backup configuration")
    secrets = commands.add_parser("secrets")
    secret_commands = secrets.add_subparsers(dest="secret_command", required=True)
    secret_commands.add_parser("get-harness-token")
    secret_commands.add_parser("initialize-local")
    set_glm = secret_commands.add_parser("set-zhipu-key")
    set_glm.add_argument("--replace", action="store_true")
    secret_commands.add_parser("glm-status")
    set_siliconflow = secret_commands.add_parser("set-siliconflow-key")
    set_siliconflow.add_argument("--replace", action="store_true")
    secret_commands.add_parser("siliconflow-status")
    args = parser.parse_args(argv)
    if args.command == "doctor":
        print("finance-receipts: ok")
        return 0

    if args.command == "serve":
        from finance_receipts.runtime.roots import validate_root
        try:
            if args.offline_preview and args.provider_profile != "offline":
                raise ValueError("offline preview cannot call cloud providers")
            if args.allow_receipt_cloud != (args.provider_profile == "siliconflow-receipts"):
                raise ValueError("ordinary receipt cloud profile requires explicit permission")
            root = validate_root(args.data_root)
            if not 1024 <= args.port <= 65535:
                raise ValueError("port must be between 1024 and 65535")
            from finance_receipts.runtime.service import serve_runtime
            options = {} if args.provider_profile == "offline" else {"provider_profile": args.provider_profile}
            if args.allow_receipt_cloud:
                options["allow_receipt_cloud"] = True
            if args.backup_config is not None:
                if args.offline_preview:
                    raise ValueError("offline preview cannot use backup credentials")
                options["backup_config"] = args.backup_config
            return serve_runtime(root, port=args.port, offline_preview=args.offline_preview,
                                 instance_id=args.instance_id, credentials=credential_reader, **options)
        except (ValueError, OSError, RuntimeError):
            print("finance-receipts: runtime preflight failed; check root, ownership, integrity and credentials", file=sys.stderr)
            return 1

    if args.secret_command == "initialize-local":
        from finance_receipts.security.local_setup import configure_local_credentials
        try:
            created = configure_local_credentials()
        except CredentialUnavailable:
            print("finance-receipts: local setup failed; use a local interactive terminal; existing credentials were not replaced", file=sys.stderr)
            return 1
        print(f"finance-receipts: local credentials ready ({len(created)} initialized); administrator is admin")
        return 0

    if args.secret_command in {"set-zhipu-key", "glm-status"}:
        from finance_receipts.security.glm_credentials import configure_zhipu_key, zhipu_key_configured
        if args.secret_command == "glm-status":
            configured = zhipu_key_configured()
            print("finance-receipts: GLM credential configured" if configured else "finance-receipts: GLM credential unavailable")
            return 0 if configured else 1
        try:
            configure_zhipu_key(replace=args.replace)
        except CredentialUnavailable:
            print("finance-receipts: GLM credential setup failed; use a local interactive terminal and check vault status", file=sys.stderr)
            return 1
        print("finance-receipts: GLM credential saved to Windows vault")
        return 0

    if args.secret_command in {"set-siliconflow-key", "siliconflow-status"}:
        from finance_receipts.security.siliconflow_credentials import configure_siliconflow_key, siliconflow_key_configured
        if args.secret_command == "siliconflow-status":
            configured = siliconflow_key_configured()
            print("finance-receipts: SiliconFlow credential configured" if configured else "finance-receipts: SiliconFlow credential unavailable")
            return 0 if configured else 1
        try:
            configure_siliconflow_key(replace=args.replace)
        except CredentialUnavailable:
            print("finance-receipts: SiliconFlow credential setup failed; use a local interactive terminal and check vault status", file=sys.stderr)
            return 1
        print("finance-receipts: SiliconFlow credential saved to Windows vault")
        return 0

    reader = credential_reader or WindowsCredentialManager()
    try:
        token = reader.get_secret(HARNESS_API_TOKEN_ACCOUNT)
    except CredentialUnavailable:
        print("finance-receipts: Harness credential unavailable", file=sys.stderr)
        return 1
    print(token)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
