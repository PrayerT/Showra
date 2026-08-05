SENSITIVE_CONFIG_KEYS = {
    "access_token",
    "api_key",
    "api_secret",
    "auth_token",
    "bearer_token",
    "callback_secret",
    "client_secret",
    "consumer_secret",
    "credential",
    "credentials",
    "password",
    "private_key",
    "refresh_token",
    "secret",
    "signing_key",
    "signing_secret",
    "token",
    "webhook_secret",
}
NON_SENSITIVE_CONFIG_KEYS = {"require_token"}


def _normalized(key):
    return str(key).strip().lower().replace("-", "_")


def is_sensitive_config_key(key):
    normalized = _normalized(key)
    if normalized in NON_SENSITIVE_CONFIG_KEYS:
        return False
    if normalized in SENSITIVE_CONFIG_KEYS:
        return True
    return normalized.endswith(("_password", "_secret", "_token", "_private_key"))


def find_sensitive_config_keys(payload, prefix=""):
    found = []
    if isinstance(payload, dict):
        for key, value in payload.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            if is_sensitive_config_key(key):
                found.append(path)
            found.extend(find_sensitive_config_keys(value, path))
    elif isinstance(payload, list):
        for index, value in enumerate(payload):
            found.extend(find_sensitive_config_keys(value, f"{prefix}[{index}]"))
    return found


def redact_sensitive_config(payload):
    if isinstance(payload, dict):
        return {
            key: redact_sensitive_config(value)
            for key, value in payload.items()
            if not is_sensitive_config_key(key)
        }
    if isinstance(payload, list):
        return [redact_sensitive_config(value) for value in payload]
    return payload
