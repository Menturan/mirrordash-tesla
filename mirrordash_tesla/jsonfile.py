"""The module's small JSON files (state, insurance, partner registration, token): read leniently, written
whole or not at all."""

import json
import os


def load(path: str | None) -> dict:
    """The file's object; {} when there is no path, the file is missing or broken, or it holds no object."""
    if not path:
        return {}
    try:
        with open(path, encoding="utf-8") as file:
            data = json.load(file)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save(path: str | None, data: dict) -> bool:
    """Write `data` atomically (a temp file next to `path`, then a rename). The file is readable by its
    owner only: all of them hold something personal (VIN, odometer, client ID, tokens). False when nothing was written (no path, or the disk said no); never raises."""
    if not path:
        return False
    tmp = path + ".tmp"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            os.fchmod(file.fileno(), 0o600)  # a leftover temp file keeps its old mode otherwise
            json.dump(data, file)
            file.flush()
            os.fsync(file.fileno())  # a power cut must not leave an empty file behind the rename
        os.replace(tmp, path)
    except OSError:
        return False
    return True
