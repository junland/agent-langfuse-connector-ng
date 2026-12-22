"""Local credentials for Devin and saved Pi sessions."""

import json
import os
import subprocess
from pathlib import Path

KEYCHAIN_SERVICE = "amp-langfuse"


def keychain_value(account: str) -> str | None:
    result = subprocess.run(
        ["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", account, "-w"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    value = result.stdout.strip()
    return value if result.returncode == 0 and value else None


def credentials() -> tuple[str, str, str]:
    public_key = keychain_value("public-key")
    secret_key = keychain_value("secret-key")
    base_url = keychain_value("base-url") or "https://cloud.langfuse.com"
    if not public_key or not secret_key:
        raise RuntimeError("Langfuse credentials are missing from the macOS Keychain")
    return public_key, secret_key, base_url.rstrip("/")


def pi_credentials() -> tuple[str, str, str]:
    path = Path.home() / ".pi/agent/pi-langfuse/config.json"
    config = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if config.get("publicKey") and config.get("secretKey"):
        public, secret, host = config["publicKey"], config["secretKey"], config.get("host")
    else:
        public, secret = os.getenv("LANGFUSE_PUBLIC_KEY"), os.getenv("LANGFUSE_SECRET_KEY")
        host = os.getenv("LANGFUSE_BASE_URL") or os.getenv("LANGFUSE_HOST")
    if not public or not secret:
        raise ValueError(
            "set LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY or configure Pi credentials"
        )
    return public, secret, (host or "https://cloud.langfuse.com").rstrip("/")
