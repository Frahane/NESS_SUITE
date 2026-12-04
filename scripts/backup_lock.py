"""Cross-process serialization for NESS SUITE backup marker transitions."""
from __future__ import annotations

import fcntl
import os
import stat
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def exclusive_backup_lock(directory: Path):
    """Serialize local marker publication and offsite attestation across workers."""
    lock_path = directory / ".ness-backup.lock"
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(lock_path, flags, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1:
            raise RuntimeError("backup lock must be a single-link regular file with mode 0600")
        if info.st_uid != os.geteuid():
            raise RuntimeError("backup lock ownership does not match the service account")
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)
