import hashlib
import hmac
import secrets

_USER_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def generate_user_code() -> str:
    chars = [secrets.choice(_USER_CODE_ALPHABET) for _ in range(8)]
    return "".join(chars[:4]) + "-" + "".join(chars[4:])


def normalize_user_code(raw: str) -> str:
    cleaned = "".join(ch for ch in raw.upper() if ch.isalnum())
    if len(cleaned) == 8:
        return f"{cleaned[:4]}-{cleaned[4:]}"
    return cleaned


def generate_device_code() -> str:
    return secrets.token_urlsafe(32)


def hash_device_code(device_code: str) -> str:
    return hashlib.sha256(device_code.encode("utf-8")).hexdigest()


def generate_device_token() -> str:
    return "tk_" + secrets.token_urlsafe(32)


def hash_device_token(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8")).digest()


def compute_fingerprint(account_salt: bytes, serial: str | None, model: str | None) -> bytes:
    payload = f"{serial or ''}||{model or ''}".encode("utf-8")
    return hmac.new(account_salt, payload, hashlib.sha256).digest()


def generate_scan_token() -> str:
    return "st_" + secrets.token_urlsafe(32)


def hash_scan_token(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8")).digest()
