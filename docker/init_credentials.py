"""Initialize files once in the Compose-managed credentials volume."""

import os
import secrets
from pathlib import Path
from tempfile import NamedTemporaryFile

DIRECTORY = Path("/run/gatehouse")
APP_UID = 10001
POSTGRES_GID = 70  # postgres in the pinned Alpine image


def install_secret(name: str, content: bytes, uid: int, gid: int, mode: int) -> None:
    destination = DIRECTORY / name
    if destination.exists():
        return
    with NamedTemporaryFile(dir=DIRECTORY) as temporary:
        temporary.write(content)
        temporary.flush()
        os.fchown(temporary.fileno(), uid, gid)
        os.fchmod(temporary.fileno(), mode)
        os.fsync(temporary.fileno())
        try:
            os.link(temporary.name, destination)
        except FileExistsError:
            # Another initializer published its secret first.
            pass


if __name__ == "__main__":
    os.chmod(DIRECTORY, 0o755)
    install_secret("postgres-password", secrets.token_hex(32).encode(), 0, 0, 0o400)
    install_secret("app-password", secrets.token_hex(32).encode(), APP_UID, POSTGRES_GID, 0o440)
    install_secret("cursor-key", secrets.token_bytes(32), APP_UID, APP_UID, 0o400)
    directory = os.open(DIRECTORY, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
