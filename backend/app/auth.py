import hmac
from typing import Any


def is_valid_api_key(token: str | None, expected: str | None) -> bool:
    """Validate the private operator key without exposing it or comparing in plain time."""
    supplied = (token or "").strip()
    configured = (expected or "").strip()
    return bool(supplied and configured and hmac.compare_digest(supplied, configured))


class AuthProvider:
    """Small API-key auth boundary for the private Hermes operator interface."""

    def __init__(self, expected_token: str | None = None) -> None:
        self.expected_token = expected_token or ""

    async def authenticate(self, token: str) -> dict[str, Any] | None:
        if not is_valid_api_key(token, self.expected_token):
            return None
        return {"authenticated": True}
