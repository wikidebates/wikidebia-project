"""Local JSON adapter for a trusted, authenticated MCP collector.

Not a network service or an authorization issuer. Run as the existing project
owner, using the deployed Python environment, not as root.
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import fcntl
import hashlib
import io
import importlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile


SCOPE = "wikidebates:wikidebia:operate"
# The OAuth scope does not change when an editorial CLI is added here.
# Review new entrypoints and their argument contract with the kit release.
COMMANDS = frozenset("""
doctor graph-extract resume workflow review-import workflow-publish
workflow-status workflow-reconcile publish update tag-translated-fr
creation-prepare creation-init creation-measure creation-library-build
creation-package creation-import creation-context creation-next creation-status
corpus-init-from-snapshot corpus-review-graph corpus-promote
corpus-workspace-init corpus-workspace-review corpus-workspace-content-review
corpus-workspace-translation corpus-workspace-semantic-convergence
corpus-workspace-render corpus-workspace-release corpus-workspace-remote-compare
corpus-workspace-recover-interrupted corpus-workspace-finalize publish-preserved
corpus-workspace-reconcile-publication corpus-workspace-prove-fr-relation-pageids
corpus-workspace-reconcile-offline-bilingual corpus-workspace-status
corpus-workspace-translation-worklist corpus-workspace-translation-packet
corpus-workspace-translation-next corpus-workspace-translation-context
corpus-workspace-translation-resume corpus-workspace-translation-fragment
corpus-workspace-translation-checkpoint corpus-workspace-translation-preflight
corpus-workspace-translation-patch corpus-translation-memory
corpus-external-deletion-accept corpus-external-deletion-revoke
corpus-external-deletion-export corpus-external-deletion-import
corpus-workspace-plan-review corpus-workspace-plan-execute
corpus-workspace-approved-preflight corpus-workspace-close
continuity-sync pretranslation-benchmark state-maintenance storage-dedup
""".split())
# Additional reviewed installed scripts; their original parser is authoritative.
DIRECT_COMMANDS = {
	"public-visibility": "wikidebia_public_visibility",
	"quote-index-stage": "wikidebia_quote_index_stage",
}
WORK_ROOTS = (
	"incoming", "outgoing", "corpus", "plans", "archives",
	".state/graph-extract", ".state/corpus-builds", ".state/editorial-workspaces",
	".state/workflows", ".state/final-publication", ".state/resume",
	".state/resume-checkpoints", ".state/generated-update",
	".state/creation-init", ".state/creation-import", ".state/creation-context",
	".state/corpus-releases", ".state/corpus-promotions", ".state/fr-publication",
	".state/published", ".state/receipts",
)
PATH_ROOTS = WORK_ROOTS + ("translation-memory", "continuity")
WRITE_ROOTS = ("incoming", "corpus", ".state/editorial-workspaces", ".state/corpus-builds")
BLOCKED_NAMES = {
	"private", "configs", "config", "apicache", "logs", ".git", ".venv",
	"user-config.py", "user-password.cfg", "throttle.ctrl", ".gitconfig-wikidebia",
	"runtime-requirements.sha256", "deployed-commit",
}
IDENTIFIERS = {
	"debate_id", "debate_identifier", "work_id", "short_code", "slug",
	"comparison_id", "interrupted_comparison_id", "batch_id", "node_id",
	"page_id", "unit_id",
}
MAX_REQUEST = 12 * 1024 * 1024
MAX_UPLOAD = 8 * 1024 * 1024
MAX_READ = 64 * 1024
MAX_OUTPUT = 128 * 1024
MAX_LIST = 200


class AdapterError(ValueError):
	pass


def number(value, lower, upper):
	if type(value) is not int or not lower <= value <= upper:
		raise AdapterError("Invalid integer bound")
	return value


def within(path, roots):
	return any(path == Path(prefix) or Path(prefix) in path.parents for prefix in roots)


def data_path(root, value, roots=PATH_ROOTS, *, relative_only=False):
	if not isinstance(value, (str, Path)) or not str(value) or "\x00" in str(value):
		raise AdapterError("Invalid data path")
	path = Path(value)
	if ".." in path.parts or (relative_only and path.is_absolute()):
		raise AdapterError("Only project data paths are accepted")
	try:
		relative = path.relative_to(root) if path.is_absolute() else path
	except ValueError as exc:
		raise AdapterError("Only project data paths are accepted") from exc
	if not within(relative, roots):
		raise AdapterError("Path outside authorized project data")
	current = root
	for part in relative.parts:
		if part.casefold() in BLOCKED_NAMES or part.lower().endswith(".lwp"):
			raise AdapterError("Private configuration or runtime file")
		current /= part
		if current.is_symlink():
			raise AdapterError("Symbolic links are not accepted")
	return current


def identifier(value):
	if (not isinstance(value, str) or not value or len(value) > 255
			or value.startswith((".", "-")) or any(c in value for c in "/\\*?[]")
			or any(ord(c) < 32 or ord(c) == 127 for c in value)):
		raise AdapterError("Invalid project identifier")


def leaves(value):
	if isinstance(value, (tuple, list)):
		for item in value:
			yield from leaves(item)
	elif value is not None:
		yield value


def command_parsers(parser):
	for action in parser._actions:
		if isinstance(action, argparse._SubParsersAction):
			return action.choices
	raise AdapterError("The installed kit does not expose a command parser")


def direct_entrypoint(root, command):
	module_name = DIRECT_COMMANDS.get(command)
	if module_name is None:
		return None
	path = root / "kit/scripts" / (module_name + ".py")
	if path.is_file() and not path.is_symlink():
		return path
	return None


def exposed(parser, root=None):
	names = COMMANDS.intersection(command_parsers(parser))
	if root is not None:
		names = names.union(name for name in DIRECT_COMMANDS if direct_entrypoint(root, name))
	return sorted(names)


def selected_parser(root, parser, command):
	entrypoint = direct_entrypoint(root, command)
	if entrypoint is not None:
		module = importlib.import_module(DIRECT_COMMANDS[command])
		if Path(module.__file__).resolve() != entrypoint.resolve():
			raise AdapterError("Unexpected direct command module")
		return module.build_parser()
	return command_parsers(parser)[command]


def validate_command(root, parser, argv):
	if (not isinstance(argv, list) or not argv or len(argv) > 256
			or any(not isinstance(a, str) or len(a) > 65536 or "\x00" in a for a in argv)):
		raise AdapterError("argv must be a nonempty array of bounded strings")
	command = argv[0]
	if command not in exposed(parser, root):
		raise AdapterError("Command not exposed by this kit release")
	if any(a.split("=", 1)[0] in {"--root", "--project-root"} for a in argv[1:]):
		raise AdapterError("Project root cannot be overridden")
	if "--help" in argv[1:] or "-h" in argv[1:]:
		raise AdapterError("Use command.help to obtain usage")
	direct = direct_entrypoint(root, command) is not None
	selected = selected_parser(root, parser, command)
	selected.allow_abbrev = False
	parser.allow_abbrev = False
	# Validate with the installed command's own parser; never execute here.
	with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
		try:
			if direct:
				args = selected.parse_args(["--project-root", str(root), *argv[1:]])
			else:
				args = parser.parse_args(["--root", str(root), *argv])
		except SystemExit as exc:
			raise AdapterError("Invalid command arguments; consult command.help") from exc
	if direct:
		if args.project_root != root:
			raise AdapterError("Project root override")
	elif args.command != command or args.root != root:
		raise AdapterError("Command or root override")
	if getattr(args, "skip_validation", False):
		raise AdapterError("The kit's validation may not be disabled through MCP")
	if getattr(args, "family", "wikidebates") != "wikidebates":
		raise AdapterError("Only the Wikidebates family is accepted")
	if getattr(args, "lang", "fr") not in {"fr", "en"}:
		raise AdapterError("Only the French and English wikis are accepted")
	for key, value in vars(args).items():
		if key in {"root", "project_root", "command"}:
			continue
		for item in leaves(value):
			if isinstance(item, Path) or key in {"corpus", "pair", "plan"}:
				data_path(root, item)
			elif key == "archive" and command != "update":
				data_path(root, item)
			elif key in IDENTIFIERS or (key == "archive" and command == "update"):
				identifier(item)
	return command


@contextlib.contextmanager
def project_lock(root):
	# Reuse the lock of deploy/update.sh and the publication relay. No new
	# receipt, timer, or per-command authorization is introduced.
	lock = root / ".git" / "wikidebia-deploy.lock"
	fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
	try:
		try:
			fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
		except BlockingIOError as exc:
			raise AdapterError("Project busy; retry after the current operation") from exc
		yield fd
	finally:
		os.close(fd)


def output_tail(stream):
	size = stream.tell()
	stream.seek(max(0, size - MAX_OUTPUT))
	text = stream.read().decode("utf-8", errors="replace")
	# Do not expose known managed credentials if an upstream diagnostic
	# accidentally includes their literal value. Local credentials stay in
	# the kit's configuration and must never be printed by a kit command.
	for name in ("WIKIDEBIA_API_TOKEN", "WIKIDEBIA_FR_BOT_PASSWORD", "WIKIDEBIA_EN_BOT_PASSWORD"):
		secret = os.environ.get(name)
		if secret:
			text = text.replace(secret, "[redacted]")
	return {"text": text, "bytes": size, "truncated": size > MAX_OUTPUT}


def run_command(root, parser, argv, fd):
	command = validate_command(root, parser, argv)
	# Use the installed Python and entrypoint directly. Never evaluate shell,
	# arbitrary scripts, supplied environment variables or Python expressions.
	direct = direct_entrypoint(root, command)
	entrypoint = direct or (root / "kit/scripts/wikidebia_manage.py")
	arguments = ["--project-root", str(root), *argv[1:]] if direct else ["--root", str(root), *argv]
	python = root / ".venv/bin/python"
	if not entrypoint.is_file() or not python.is_file():
		raise AdapterError("Installed kit or runtime missing")
	with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
		result = subprocess.run(
			[str(python), "-E", "-s", "-u", str(entrypoint), *arguments],
			cwd=root, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
			shell=False, pass_fds=(fd,), check=False,
		)
		return {
			"command": command, "returncode": result.returncode,
			"stdout": output_tail(stdout), "stderr": output_tail(stderr),
		}


def file_hash(path):
	with path.open("rb") as stream:
		return hashlib.file_digest(stream, "sha256").hexdigest()


def regular_file(path):
	info = path.lstat()
	if not stat.S_ISREG(info.st_mode):
		raise AdapterError("Only regular data files are accepted")
	return info


def list_files(root, request):
	path = data_path(root, request.get("path"), WORK_ROOTS, relative_only=True)
	offset = number(request.get("offset", 0), 0, 10**9)
	limit = number(request.get("limit", 50), 1, MAX_LIST)
	if not path.is_dir():
		raise AdapterError("Data directory not found")
	entries = []
	for child in sorted(path.iterdir(), key=lambda p: p.name):
		try:
			data_path(root, child, WORK_ROOTS)
			info = child.lstat()
		except (AdapterError, OSError):
			continue
		if stat.S_ISDIR(info.st_mode):
			entries.append({"name": child.name, "kind": "directory"})
		elif stat.S_ISREG(info.st_mode):
			entries.append({"name": child.name, "kind": "file", "bytes": info.st_size})
	return {"path": path.relative_to(root).as_posix(), "entries": entries[offset:offset+limit],
			"next_offset": offset + limit if offset + limit < len(entries) else None}


def read_file(root, request):
	path = data_path(root, request.get("path"), WORK_ROOTS, relative_only=True)
	info = regular_file(path)
	offset = number(request.get("offset", 0), 0, info.st_size)
	limit = number(request.get("limit", MAX_READ), 1, MAX_READ)
	with path.open("rb") as stream:
		digest = hashlib.file_digest(stream, "sha256").hexdigest() if offset == 0 else None
		stream.seek(offset)
		chunk = stream.read(limit)
	return {"path": path.relative_to(root).as_posix(), "bytes": info.st_size,
			"sha256": digest, "offset": offset,
			"next_offset": offset + len(chunk) if offset + len(chunk) < info.st_size else None,
			"content_base64": base64.b64encode(chunk).decode("ascii")}


def put_file(root, request):
	path = data_path(root, request.get("path"), WRITE_ROOTS, relative_only=True)
	relative = path.relative_to(root)
	if within(relative, (".state/editorial-workspaces", ".state/corpus-builds")):
		# A Work has debate/work identifiers; a graph build has a debate ID.
		# Allow its actual editable review paths, not audits or control files.
		parts = relative.parts
		tail = parts[4:] if parts[1] == "editorial-workspaces" else parts[3:]
		if not tail or (tail[0] not in {"reviews", "working-copy"}
				and tail != ("data", "keyword_vocabulary_working.json")):
			raise AdapterError("Use a review, working-copy or working vocabulary path")
	if path.suffix.lower() not in {".json", ".jsonl", ".txt", ".md", ".wiki", ".wikitext", ".zip", ".csv"}:
		raise AdapterError("Unsupported editorial data format")
	encoded = request.get("content_base64")
	if not isinstance(encoded, str) or len(encoded) > ((MAX_UPLOAD + 2) // 3) * 4:
		raise AdapterError("Invalid or oversized upload")
	try:
		content = base64.b64decode(encoded, validate=True)
	except (ValueError, TypeError) as exc:
		raise AdapterError("Invalid base64 upload") from exc
	if len(content) > MAX_UPLOAD:
		raise AdapterError("Oversized upload")
	expected = request.get("expected_sha256")
	if path.exists():
		regular_file(path)
		if not isinstance(expected, str) or expected != file_hash(path):
			raise AdapterError("Existing file changed; provide its current sha256")
	elif expected is not None:
		raise AdapterError("Expected file is absent")
	path.parent.mkdir(parents=True, exist_ok=True)
	with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".mcp-", delete=False) as stream:
		temporary = Path(stream.name)
		try:
			stream.write(content)
			stream.flush()
			os.fsync(stream.fileno())
			stream.close()
			os.replace(temporary, path)
		finally:
			temporary.unlink(missing_ok=True)
	return {"path": relative.as_posix(), "bytes": len(content),
			"sha256": hashlib.sha256(content).hexdigest()}


def handle(root, parser, request):
	if not isinstance(request, dict):
		raise AdapterError("A JSON request object is required")
	op = request.get("operation")
	schemas = {
		"catalog": {"operation"}, "command.help": {"operation", "command"},
		"command.run": {"operation", "argv"},
		"file.list": {"operation", "path", "offset", "limit"},
		"file.read": {"operation", "path", "offset", "limit"},
		"file.put": {"operation", "path", "content_base64", "expected_sha256"},
	}
	if not isinstance(op, str) or op not in schemas or set(request) - schemas[op]:
		raise AdapterError("Unknown operation or request field")
	if op == "catalog":
		commands = exposed(parser, root)
		return {"version": 1, "scope": SCOPE, "commands": commands,
				"entrypoints": {name: "script" if direct_entrypoint(root, name) else "cli" for name in commands},
				"operations": sorted(schemas), "read_roots": list(WORK_ROOTS),
				"write_roots": list(WRITE_ROOTS), "max_upload_bytes": MAX_UPLOAD}
	if op == "command.help":
		command = request.get("command")
		if not isinstance(command, str) or command not in exposed(parser, root):
			raise AdapterError("Command not exposed")
		return {"command": command, "help": selected_parser(root, parser, command).format_help()}
	with project_lock(root) as fd:
		if op == "command.run":
			return run_command(root, parser, request.get("argv"), fd)
		if op == "file.list":
			return list_files(root, request)
		if op == "file.read":
			return read_file(root, request)
		return put_file(root, request)


def main():
	if os.geteuid() == 0:
		print(json.dumps({"ok": False, "error": "Run as the existing project owner, not root"}))
		return 2
	root = Path(__file__).resolve().parents[1]
	try:
		request_bytes = sys.stdin.buffer.read(MAX_REQUEST + 1)
		if len(request_bytes) > MAX_REQUEST:
			raise AdapterError("Request too large")
		request = json.loads(request_bytes)
		sys.path.insert(0, str(root / "kit/scripts"))
		from wikidebia_manage import build_parser
		result = handle(root, build_parser(), request)
	except (AdapterError, json.JSONDecodeError, UnicodeError) as exc:
		print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
		return 2
	except (OSError, ImportError) as exc:
		# Avoid echoing environment-dependent or secret-bearing error paths.
		print(json.dumps({"ok": False, "error": type(exc).__name__}))
		return 2
	print(json.dumps({"ok": True, "result": result}, ensure_ascii=False))
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
