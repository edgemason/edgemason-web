def ip_key(rule: str, ip: str) -> str:
    return f"ip:{rule}:{ip}"


def user_key(rule: str, user_id: int | str) -> str:
    return f"user:{rule}:{user_id}"


def device_key(rule: str, device_id: int | str) -> str:
    return f"device:{rule}:{device_id}"


def global_key(rule: str) -> str:
    return f"global:{rule}"
