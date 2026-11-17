"""Verify HTTPS using this installation's CA, never by disabling TLS checks."""
import argparse
import json
from pathlib import Path
import ssl
import sys
from urllib.request import build_opener, HTTPSHandler, ProxyHandler

sys.path.insert(0, str(Path(__file__).resolve().parent))
from host import config, regular_file


def check(root):
    root, cfg = config(root)
    ca = root / "state/tls/pki/authorities/local/root.crt"
    regular_file(ca)
    opener = build_opener(ProxyHandler({}), HTTPSHandler(context=ssl.create_default_context(cafile=str(ca))))
    with opener.open(f'https://{cfg["address"]}:{cfg["portal_port"]}/health', timeout=5) as response:
        portal = json.load(response)
    if portal.get("application") != "function-agents-integration" or portal.get("mode") != cfg["mode"]:
        raise ValueError("portal identity/mode mismatch")
    with opener.open(f'https://{cfg["address"]}:{cfg["finance_port"]}/runtime/health', timeout=5) as response:
        finance = json.load(response)
    if finance.get("status") != "ready":
        raise ValueError("finance is not ready")
    if cfg["mode"] == "production" and "siliconflow" not in finance.get("processing", "").lower():
        raise ValueError("finance is not using the expected provider")
    return {"portal": "ready", "finance": "ready", "tls": "verified", "mode": cfg["mode"],
            "cloud_request_tested": False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(check(args.root)))
    except Exception as error:
        print("Service check failed: " + type(error).__name__, file=sys.stderr)
        raise SystemExit(1)
