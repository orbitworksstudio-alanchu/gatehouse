"""Random public identifiers."""

import re
import secrets

ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{32}")


def new_id() -> str:
    return secrets.token_urlsafe(24)
