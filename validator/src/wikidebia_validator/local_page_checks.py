"""Optional, content-addressed reuse of clean, context-independent checks.

No authorization or validation receipt is produced. All contextual and
cross-page checks still run. Only zero-finding local checks are reusable.
The cache stores hashes, never page text, and failure is a cache miss.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import unicodedata

ENV = "WIKIDEBIA_LOCAL_PAGE_CHECK_CACHE"
SCHEMA = "wikidebia-local-page-checks-1"
MAX_ENTRIES = 100_000
MAX_BYTES = 8 * 1024 * 1024


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def _validator_identity():
    # Content identity, not a release label or documentation fingerprint.
    directory = Path(__file__).resolve().parent
    files = [(p.relative_to(directory).as_posix(), hashlib.sha256(p.read_bytes()).hexdigest())
             for p in sorted(directory.rglob("*.py"))]
    return _digest([files, sys.implementation.name, sys.version, unicodedata.unidata_version])


def _usable_path(path, root):
    return (path.is_absolute() and path.parent.is_dir()
            and path.parent.resolve() == path.parent
            and not path.is_relative_to(root.resolve())
            and not path.is_symlink()
            and not (path.parent.stat().st_mode & 0o022)
            and (not path.exists() or (path.is_file() and not (path.stat().st_mode & 0o022))))


class LocalPageChecks:
    def __init__(self, path, root, identity, keys=()):
        self.path = path
        self.root = root
        self.identity = identity
        self.keys = dict.fromkeys(keys)
        self.dirty = False

    @classmethod
    def from_environment(cls, root):
        value = os.environ.get(ENV)
        if not value:
            return None
        try:
            path = Path(value)
            if not _usable_path(path, root):
                return None
            identity = _validator_identity()
            keys = []
            if path.is_file() and path.stat().st_size <= MAX_BYTES:
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                    entries = data["keys"]
                    if (data.get("schema") == SCHEMA and data.get("identity") == identity
                            and isinstance(entries, list) and len(entries) <= MAX_ENTRIES
                            and all(isinstance(k, str) and re.fullmatch(r"[a-f0-9]{64}", k) for k in entries)
                            and data.get("keys_sha256") == _digest(entries)):
                        keys = entries
                except (OSError, ValueError, TypeError, KeyError, AttributeError):
                    pass
            return cls(path, root, identity, keys)
        except (OSError, ValueError, TypeError, RuntimeError):
            return None

    def run(self, report, name, inputs, check):
        # The caller supplies only the complete inputs of a pure local check.
        try:
            key = _digest([self.identity, name, inputs])
        except (ValueError, TypeError, UnicodeError):
            check()
            return
        if key in self.keys:
            return
        before = len(report.findings)
        check()
        if len(report.findings) == before:
            self.keys[key] = None
            self.dirty = True
            if len(self.keys) > MAX_ENTRIES:
                self.keys.pop(next(iter(self.keys)))

    def flush(self):
        if not self.dirty:
            return
        try:
            if not _usable_path(self.path, self.root):
                return
            keys = list(self.keys)
            value = {"schema": SCHEMA, "identity": self.identity, "keys": keys,
                     "keys_sha256": _digest(keys)}
            fd, name = tempfile.mkstemp(prefix=".local-checks-", dir=self.path.parent)
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
                    json.dump(value, stream, separators=(",", ":"))
                    stream.write("\n")
                if _usable_path(self.path, self.root):
                    os.replace(name, self.path)
            finally:
                Path(name).unlink(missing_ok=True)
        except (OSError, ValueError, TypeError, RuntimeError):
            pass
