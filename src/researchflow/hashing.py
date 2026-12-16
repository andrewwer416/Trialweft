"""Canonical local JSON and a bounded, write-once content store."""

import hashlib
import json
import os
import re
import stat
import tempfile
from pathlib import Path

MAX_BLOB = 1_048_576
DIGEST = re.compile(r"[0-9a-f]{64}")
SEGMENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}")


def canonical(value) -> bytes:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    ).encode("utf-8")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_json(data: bytes):
    def distinct(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("Duplicate JSON key")
        return result

    value = json.loads(data.decode("utf-8"), object_pairs_hook=distinct)
    canonical(value)
    return value


def safe_relative(path: str) -> str:
    if not isinstance(path, str) or not path or len(path) > 400 or not all(SEGMENT.fullmatch(p) for p in path.split("/")):
        raise ValueError("Unsafe relative artifact path")
    return path


def read_file(path: Path, limit: int = MAX_BLOB) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise ValueError("Expected a regular file")
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise ValueError("File exceeds byte limit")
    return data


class Store:
    """The root is a private, operator-owned directory."""

    def __init__(self, root: Path):
        if root.is_symlink():
            raise ValueError("Store root cannot be a symlink")
        self.root = root.resolve()

    def path(self, digest: str) -> Path:
        if not DIGEST.fullmatch(digest):
            raise ValueError("Invalid SHA-256 identity")
        return self.root / digest

    def get(self, digest: str) -> bytes:
        data = read_file(self.path(digest))
        if sha(data) != digest:
            raise ValueError("Stored bytes failed SHA-256 verification")
        return data

    def put(self, data: bytes) -> str:
        if len(data) > MAX_BLOB:
            raise ValueError("Stored object exceeds byte limit")
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        digest = sha(data)
        with tempfile.NamedTemporaryFile(dir=self.root) as temporary:
            temporary.write(data)
            temporary.flush()
            os.fsync(temporary.fileno())
            try:
                os.link(temporary.name, self.path(digest))
            except FileExistsError:
                if self.get(digest) != data:
                    raise ValueError("Stored bytes differ")
            directory = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        return digest
