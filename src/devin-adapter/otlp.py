"""Standard-library OTLP v4 encoding, macOS Keychain credentials, and HTTP transport."""

from __future__ import annotations

import base64
import hashlib
import json
import subprocess
import urllib.error
import urllib.request
from datetime import UTC, datetime
from typing import Any

KEYCHAIN_SERVICE = "amp-langfuse"
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def attr(key: str, value: str) -> dict[str, Any]:
    return {"key": key, "value": {"stringValue": value}}


def json_attr(key: str, value: Any) -> dict[str, Any]:
    return attr(key, json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def array_attr(key: str, values: list[str]) -> dict[str, Any]:
    return {
        "key": key,
        "value": {"arrayValue": {"values": [{"stringValue": value} for value in values]}},
    }


def stable_hex(seed: str, length: int) -> str:
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:length]


def ns(value: datetime | None = None) -> str:
    moment = value or datetime.now(UTC)
    moment = moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)
    delta = moment - EPOCH
    return str(((delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds) * 1_000)


def parse_time(value: Any) -> datetime | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.fromtimestamp(float(value), UTC)
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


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


def post_spans(harness: str, spans: list[dict[str, Any]], auth: tuple[str, str, str]) -> None:
    body = {
        "resourceSpans": [
            {
                "resource": {"attributes": [attr("service.name", f"{harness}-langfuse-hook")]},
                "scopeSpans": [
                    {"scope": {"name": "agent-langfuse-hooks", "version": "1.0.0"}, "spans": spans}
                ],
            }
        ]
    }
    public_key, secret_key, base_url = auth
    authorization = base64.b64encode(f"{public_key}:{secret_key}".encode()).decode("ascii")
    request = urllib.request.Request(
        f"{base_url}/api/public/otel/v1/traces",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Basic {authorization}",
            "Content-Type": "application/json",
            "x-langfuse-ingestion-version": "4",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            if response.status < 200 or response.status >= 300:
                raise RuntimeError(f"Langfuse returned HTTP {response.status}")
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"Langfuse returned HTTP {error.code}") from error
