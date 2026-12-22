import hashlib
import hmac
import json
from typing import Any


def canonical_hash(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def sign_webhook(payload: dict[str, Any], secret: str) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    digest = hmac.new(secret.encode("utf-8"), encoded, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def verify_webhook(payload: dict[str, Any], secret: str, signature: str) -> bool:
    return hmac.compare_digest(sign_webhook(payload, secret), signature)
