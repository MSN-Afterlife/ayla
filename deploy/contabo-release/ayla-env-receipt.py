#!/usr/bin/python3
"""Best-effort evidence that a healthy release consumed the current production env."""
import grp
import hashlib
import os
from pathlib import Path
import re
import secrets
import stat
import sys

ENV = Path("/opt/ayla/config/prod.env")
STATE = Path("/var/lib/contabo-ayla-env-watcher")


def _file_info(info, uid, *, mode=None):
    valid = stat.S_ISREG(info.st_mode) and info.st_uid == uid and info.st_nlink == 1
    return valid and (mode is None or stat.S_IMODE(info.st_mode) == mode)


def _secure_directory(info, uid, *, mode=None):
    valid = stat.S_ISDIR(info.st_mode) and info.st_uid == uid and not info.st_mode & 0o022
    return valid and (mode is None or stat.S_IMODE(info.st_mode) == mode)


def _metadata(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def capture(env=ENV, uid=0, config_gid=None):
    """Return a digest plus identity/metadata, never the env file's contents."""
    if config_gid is None and env == ENV and uid == 0:
        try:
            config_gid = grp.getgrnam("ayla").gr_gid
        except KeyError:
            pass
    with _open_dir(env.parent, uid, config_gid=config_gid) as directory:
        descriptor = os.open(env.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(descriptor, "rb") as source:
            before = os.fstat(source.fileno())
            if (
                not _file_info(before, uid) or before.st_mode & 0o037
                or (config_gid is not None and before.st_gid != config_gid)
            ):
                raise ValueError("unsafe production environment")
            digest = hashlib.file_digest(source, "sha256").hexdigest()
            after = os.fstat(source.fileno())
            visible = os.stat(env.name, dir_fd=directory, follow_symlinks=False)
            if _metadata(before) != _metadata(after) or _metadata(before) != _metadata(visible):
                raise ValueError("production environment changed while being sampled")
    return ":".join([digest, *map(str, _metadata(before))])


class _open_dir:
    def __init__(self, path, uid, mode=None, *, config_gid=None):
        self.path, self.uid, self.mode, self.config_gid = path, uid, mode, config_gid

    def __enter__(self):
        self.fd = os.open(self.path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        info = os.fstat(self.fd)
        approved_config = (
            self.config_gid is not None and stat.S_ISDIR(info.st_mode)
            and info.st_uid == self.uid and info.st_gid == self.config_gid
            and stat.S_IMODE(info.st_mode) == 0o2770
        )
        if not approved_config and not _secure_directory(info, self.uid, mode=self.mode):
            os.close(self.fd)
            raise ValueError("unsafe directory")
        return self.fd

    def __exit__(self, *unused):
        os.close(self.fd)


def record(expected, env=ENV, state=STATE, uid=0, config_gid=None):
    """Update only the observed prod.env baseline; caller must verify the exact live release."""
    if not re.fullmatch(r"[a-f0-9]{64}(?::[0-9]+){5}", expected):
        return False
    digest = expected.split(":", 1)[0]
    with _open_dir(state, uid, 0o700) as directory:
        old = os.stat("prod.env", dir_fd=directory, follow_symlinks=False)
        if not _file_info(old, uid, mode=0o600):
            return False
        if capture(env, uid, config_gid) != expected:
            return False
        name = ".prod.env-release." + secrets.token_hex(10)
        descriptor = os.open(
            name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory
        )
        try:
            with os.fdopen(descriptor, "w", encoding="ascii") as output:
                output.write(digest + "\n")
                output.flush()
                os.fsync(output.fileno())
            if capture(env, uid, config_gid) != expected:
                return False
            new_old = os.stat("prod.env", dir_fd=directory, follow_symlinks=False)
            if not _file_info(new_old, uid, mode=0o600) or _metadata(new_old) != _metadata(old):
                return False
            os.replace(name, "prod.env", src_dir_fd=directory, dst_dir_fd=directory)
            name = None
            os.fsync(directory)
            return True
        finally:
            if name is not None:
                os.unlink(name, dir_fd=directory)


def main(args):
    if os.geteuid() != 0:
        return 77
    try:
        if args == ["capture"]:
            print(capture())
            return 0
        if len(args) == 2 and args[0] == "record":
            return 0 if record(args[1]) else 1
    except (ValueError, OSError):
        return 1
    return 64


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
