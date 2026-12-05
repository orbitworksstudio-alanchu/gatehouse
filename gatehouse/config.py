"""Runtime settings, with credentials sourced only from mounted files."""

import os
from dataclasses import dataclass, field
from pathlib import Path


def _positive_int(name: str, default: int) -> int:
    value = int(os.environ.get(name, str(default)))
    if value < 1:
        raise ValueError(f"{name} must be positive.")
    return value


@dataclass(frozen=True, slots=True)
class Settings:
    db_host: str
    db_name: str
    db_user: str
    db_password: str = field(repr=False)
    cursor_key: bytes = field(repr=False)
    order_hold_seconds: int = 600
    webhook_retry_base_seconds: float = 2
    webhook_allowed_hosts: tuple[str, ...] = ()

    @classmethod
    def from_env(cls) -> "Settings":
        password_path = Path(os.environ.get("DB_PASSWORD_FILE", "/run/gatehouse/app-password"))
        cursor_key_path = Path(os.environ.get("CURSOR_KEY_FILE", "/run/gatehouse/cursor-key"))
        password = password_path.read_text(encoding="ascii").strip()
        cursor_key = cursor_key_path.read_bytes()
        if not password or len(cursor_key) != 32:
            raise ValueError("Invalid database password file or pagination key.")
        allowed_hosts = os.environ.get("WEBHOOK_ALLOWED_HOSTS", "").split(",")
        return cls(
            db_host=os.environ.get("DB_HOST", "db"),
            db_name=os.environ.get("DB_NAME", "gatehouse"),
            db_user=os.environ.get("DB_USER", "gatehouse_app"),
            db_password=password,
            cursor_key=cursor_key,
            order_hold_seconds=_positive_int("ORDER_HOLD_SECONDS", 600),
            webhook_retry_base_seconds=_positive_int("WEBHOOK_RETRY_BASE_SECONDS", 2),
            webhook_allowed_hosts=tuple(host.strip().lower() for host in allowed_hosts if host.strip()),
        )
