"""Optional shared cache of successful local validator runs.

The cache never authorizes remote writes. Its identity depends on the actual
validator inputs, not the planner, publication plan or kit release label.
Unreadable or unavailable cache entries are misses, not workflow blockers.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import tempfile
from typing import Any

from wikidebia_release_info import require_validator_report

DEFAULT_CACHE_DIR = ".state/validation-cache/remote-update"
IGNORED_DIRS = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
IGNORED_SUFFIXES = {".pyc", ".pyo"}


class ValidationCacheError(RuntimeError):
    pass


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def _file_sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def source_tree_sha(path: Path) -> str:
    """Same deterministic content hash for both validation consumers."""
    path = Path(path)
    if path.is_symlink():
        raise ValidationCacheError(f"Lien symbolique interdit dans l’entrée à empreinter : {path}")
    path = path.resolve()
    if path.is_file():
        return _file_sha(path)
    if not path.is_dir():
        raise ValidationCacheError(f"Chemin à empreinter introuvable : {path}")
    digest = hashlib.sha256()
    for item in sorted(path.rglob("*")):
        relative = item.relative_to(path)
        if any(part in IGNORED_DIRS for part in relative.parts) or item.suffix in IGNORED_SUFFIXES:
            continue
        if item.is_symlink():
            raise ValidationCacheError(f"Lien symbolique interdit dans l’entrée à empreinter : {relative}")
        if item.is_file():
            name = relative.as_posix().encode("utf-8")
            digest.update(len(name).to_bytes(8, "big"))
            digest.update(name)
            digest.update(bytes.fromhex(_file_sha(item)))
    return digest.hexdigest()


def _today():
    return dt.datetime.now(dt.timezone.utc).date()


def _documentary_validity(corpus: Path) -> list:
    """Invalidate on real documentary validity boundaries, not at midnight.

    The current validator checks portable evidence against the UTC day. Its
    positive result remains reusable while the same as_of and valid_until
    comparisons hold. Invalid input is left to the actual validator.
    """
    path = corpus / "data/en_content_lock.json"
    if not path.exists():
        return []
    lock = json.loads(path.read_text(encoding="utf-8"))
    today = _today()
    result = []
    for argument in lock.get("arguments") or []:
        for quote in argument.get("citations") or []:
            evidence = quote.get("published_quote_evidence")
            if not isinstance(evidence, dict) or "documentary_proof" not in evidence:
                continue
            proof = evidence["documentary_proof"]
            as_of = dt.date.fromisoformat(proof["applicability"]["as_of"])
            validity = []
            for key, entry in sorted(proof["attestations"].items()):
                end = entry["review"]["valid_until"]
                validity.append([key, end is None or today <= dt.date.fromisoformat(end)])
            result.append([quote.get("id"), as_of <= today, validity])
    return result


def _cache_directory(project: Path, value) -> Path:
    raw = Path(value).expanduser()
    directory = Path(os.path.abspath(project / raw))
    state = project / ".state"
    try:
        parts = directory.relative_to(state).parts
    except ValueError as exc:
        raise ValidationCacheError("Le cache de validation doit rester sous .state/") from exc
    if not parts:
        raise ValidationCacheError("Répertoire de cache de validation dédié requis")
    current = state
    for part in (None, *parts):
        if part is not None:
            current = current / part
        if current.is_symlink():
            raise ValidationCacheError("Lien symbolique interdit dans le cache de validation")
        current.mkdir(mode=0o700, exist_ok=True)
        if not current.is_dir():
            raise ValidationCacheError("Répertoire de cache de validation invalide")
    return directory


def _positive_report(report):
    if not isinstance(report, dict):
        raise ValidationCacheError("Rapport du cache invalide")
    require_validator_report(report, ValidationCacheError)
    summary = report.get("summary")
    if (not isinstance(summary, dict) or type(summary.get("errors")) is not int
            or summary["errors"] != 0
            or report.get("result") not in {"passed", "passed_with_warnings"}):
        raise ValidationCacheError("Le cache ne contient pas une validation positive")


class ValidationCache:
    def __init__(self, project: Path, corpus: Path, validator: dict, command: list[str]):
        self.project = project.resolve()
        self.corpus = corpus.resolve()
        self.validator = validator
        self.command = list(command)
        self.status = "disabled"
        self.key = None
        self.path = None
        self.inputs = None

    def _context(self):
        cache_value = self.validator.get("cache_dir", DEFAULT_CACHE_DIR)
        fingerprint = self.validator.get("fingerprint_path")
        if not cache_value or not fingerprint:
            return None
        directory = _cache_directory(self.project, cache_value)
        validator_path = Path(fingerprint).expanduser()
        if not validator_path.is_absolute():
            validator_path = self.project / validator_path
        inputs = {
            "schema": "wikidebia-validation-cache-input-2.0",
            "project_root": str(self.project),
            "corpus_root": str(self.corpus),
            "corpus_tree_sha256": source_tree_sha(self.corpus),
            "validator_fingerprint": source_tree_sha(validator_path),
            "validator_command": self.command,
            "documentary_validity": _documentary_validity(self.corpus),
        }
        key = _digest(inputs)
        return directory / (key + ".json"), key, inputs

    def read(self):
        try:
            context = self._context()
        except (OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError):
            self.status = "unavailable"
            return None
        if context is None:
            return None
        self.path, self.key, self.inputs = context
        self.status = "miss"
        try:
            if self.path.is_symlink() or (self.path.exists() and not self.path.is_file()):
                raise ValidationCacheError("Cache de validation non régulier")
            if not self.path.is_file():
                return None
            value = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(value, dict):
                raise ValidationCacheError("Cache de validation non conforme")
            claimed = value.pop("cache_receipt_sha256", None)
            report = value.get("report")
            if (claimed != _digest(value)
                    or value.get("schema") != "wikidebia-validation-cache-receipt-1.0"
                    or value.get("cache_key") != self.key
                    or value.get("inputs") != self.inputs
                    or value.get("report_sha256") != _digest(report)):
                raise ValidationCacheError("Cache de validation divergent")
            _positive_report(report)
            self.status = "hit"
            return report
        except (OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError):
            self.status = "invalid_recomputed"
            return None

    def subprocess_environment(self):
        """Share optional local checks across changed corpora, never inside them."""
        env = os.environ.copy()
        env.pop("WIKIDEBIA_LOCAL_PAGE_CHECK_CACHE", None)
        if self.path is not None:
            env["WIKIDEBIA_LOCAL_PAGE_CHECK_CACHE"] = str(self.path.parent / "local-page-checks.json")
        return env

    def write(self, report):
        if self.path is None or self.status == "hit":
            return
        try:
            _positive_report(report)
            # Do not store a report against inputs that changed during the run.
            if self._context() != (self.path, self.key, self.inputs):
                self.status = "unavailable"
                return
            if self.path.is_symlink() or (self.path.exists() and not self.path.is_file()):
                # Never remove a link or directory to repair an optional cache.
                return
            value = {
                "schema": "wikidebia-validation-cache-receipt-1.0",
                "cache_key": self.key,
                "created_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                "inputs": self.inputs,
                "report": report,
                "report_sha256": _digest(report),
            }
            value["cache_receipt_sha256"] = _digest(value)
            fd, name = tempfile.mkstemp(prefix=".validation-", dir=self.path.parent)
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
                    json.dump(value, stream, ensure_ascii=False, indent=2)
                    stream.write("\n")
                os.replace(name, self.path)
            finally:
                Path(name).unlink(missing_ok=True)
        except (OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError):
            # A successful validation does not depend on saving an optimization.
            self.status = "unavailable"
