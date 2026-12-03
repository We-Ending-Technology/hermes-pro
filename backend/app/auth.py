import base64
import hmac
import time


SESSION_COOKIE_NAME = "hermes_session"
SESSION_TTL_SECONDS = 12 * 60 * 60


def create_admin_session(password: str | None, expected_password: str | None, secret: str | None, now: int | None = None) -> str | None:
    supplied = (password or "").strip()
    expected = (expected_password or "").strip()
    signing_secret = (secret or "").strip()
    if not supplied or not expected or not signing_secret:
        return None
    if not hmac.compare_digest(supplied, expected):
        return None
    expires_at = int(now if now is not None else time.time()) + SESSION_TTL_SECONDS
    payload = str(expires_at)
    signature = hmac.new(signing_secret.encode("utf-8"), payload.encode("ascii"), "sha256").hexdigest()
    raw = f"{payload}.{signature}".encode("ascii")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def is_valid_admin_session(token: str | None, secret: str | None, now: int | None = None) -> bool:
    value = (token or "").strip()
    signing_secret = (secret or "").strip()
    if not value or not signing_secret:
        return False
    try:
        padded = value + "=" * (-len(value) % 4)
        decoded = base64.urlsafe_b64decode(padded.encode("ascii")).decode("ascii")
        expires_text, supplied_signature = decoded.split(".", 1)
        expires_at = int(expires_text)
    except (ValueError, UnicodeError):
        return False
    current_time = int(now if now is not None else time.time())
    if expires_at <= current_time or expires_at > current_time + SESSION_TTL_SECONDS + 60:
        return False
    expected_signature = hmac.new(signing_secret.encode("utf-8"), expires_text.encode("ascii"), "sha256").hexdigest()
    return hmac.compare_digest(supplied_signature, expected_signature)
