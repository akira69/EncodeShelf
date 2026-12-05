"""Linux file identities and descriptor-relative access for media operations."""

import os
import stat
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def directory(path):
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("Expected an absolute mounted path")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for part in path.parts[1:]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def identity(info):
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Expected a regular file")
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]


@contextmanager
def opened(path):
    path = Path(path)
    with directory(path.parent) as parent:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, "rb") as stream:
            identity(os.fstat(fd))
            yield stream


def fingerprint(path):
    with opened(path) as stream:
        return identity(os.fstat(stream.fileno()))


def copy_verified(stream, target, expected):
    """Both handles are already open. Caller owns exclusive target creation."""
    if identity(os.fstat(stream.fileno())) != expected:
        raise ValueError("The reviewed file changed")
    copied = 0
    while block := stream.read(1024 * 1024):
        copied += len(block)
        if copied > expected[2]:
            raise ValueError("The reviewed file grew during copy")
        target.write(block)
    target.flush()
    os.fsync(target.fileno())
    if copied != expected[2] or identity(os.fstat(stream.fileno())) != expected:
        raise ValueError("The reviewed file changed during copy")


def checksum(path, expected):
    """Hash the reviewed inode and reject writes or path substitution during the read."""
    import hashlib

    with opened(path) as f:
        before = os.fstat(f.fileno())
        if identity(before) != expected:
            raise ValueError("Reviewed file identity changed")
        result = hashlib.file_digest(f, "sha256").hexdigest()
        after = os.fstat(f.fileno())
        if (
            identity(after) != expected
            or after.st_ctime_ns != before.st_ctime_ns
            or fingerprint(path) != expected
        ):
            raise ValueError("Reviewed file changed while verifying its checksum")
        return result
